"""F2 panel HTTP contracts A, B and D (S12, S13, S15).

Exercises the panel routes end to end: structured 409 error mapping, committed
confirmation challenges, explicit new-cycle execution, request_id replay and
reuse, archived handling, legacy requests and merge confirmation/revalidation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
    DomainEvent,
    TechnicianAvailability,
)
from app.services import customers, idempotency

CHALLENGE_ACTION = idempotency.CONFIRMATION_CHALLENGE_ACTION


def _login(client, username: str, password: str) -> None:
    resp = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 200, f"login failed: {resp.status_code} {resp.text}"


def _request_id() -> str:
    return f"req-{uuid4().hex}"


def _bookable_technician(make_user, username="tech", password="tech-pass"):
    """F3 U5 (S4): an active TECNICO with configured availability for the booking window."""
    technician_id = make_user(username, password, role="tecnico")
    with SessionLocal() as session:
        now = datetime.now(timezone.utc)
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=now - timedelta(days=1),
            ends_at=now + timedelta(days=30),
        ))
        session.commit()
    return technician_id


def _seed_customer(
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived: bool = False,
    case_status: str | None = None,
    conversations: int = 0,
) -> tuple[int, int | None]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Cliente Contrato F2",
            state=state,
            archived_at=now if archived else None,
        )
        session.add(customer)
        session.flush()
        for _ in range(conversations):
            session.add(
                Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
            )
        case_id = None
        if case_status is not None:
            case = Case(
                customer_id=customer.id,
                service="reparacion",
                status=case_status,
                closed_at=now if case_status in {"cerrado", "closed", "finalizado", "cancelado"} else None,
            )
            session.add(case)
            session.flush()
            case_id = case.id
        session.commit()
        return customer.id, case_id


def _audit_count(action: str, entity_id: int | None = None) -> int:
    with SessionLocal() as session:
        statement = select(func.count(AuditLog.id)).where(AuditLog.action == action)
        if entity_id is not None:
            statement = statement.where(AuditLog.entity_id == str(entity_id))
        return session.scalar(statement) or 0


def _audit(action: str, entity_id: int) -> AuditLog:
    with SessionLocal() as session:
        entry = session.scalar(
            select(AuditLog)
            .where(AuditLog.action == action, AuditLog.entity_id == str(entity_id))
            .order_by(AuditLog.id)
        )
        assert entry is not None, f"missing audit {action} for {entity_id}"
        return entry


def _audit_total() -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count(AuditLog.id))) or 0


def _event_count(event_type: str | None = None) -> int:
    with SessionLocal() as session:
        statement = select(func.count(DomainEvent.id))
        if event_type is not None:
            statement = statement.where(DomainEvent.event_type == event_type)
        return session.scalar(statement) or 0


def _challenge_rows() -> list[dict]:
    with SessionLocal() as session:
        entries = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == CHALLENGE_ACTION)
            .order_by(AuditLog.id)
        ).all()
        return [(entry.after or {})["challenge"] for entry in entries]


def _rollback_unrelated_operation() -> None:
    """Run an unrelated mutating transaction that rolls back, then verify it vanished."""
    with SessionLocal() as session:
        discarded = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Operación descartada",
            state=CustomerState.NUEVO,
        )
        session.add(discarded)
        session.flush()
        discarded_id = discarded.id
        session.rollback()
    with SessionLocal() as session:
        assert session.get(Customer, discarded_id) is None


def _booking_payload(
    customer_id: int,
    case_id: int,
    technician_id: int,
    *,
    days: int = 3,
    local_time: str = "10:00",
) -> dict:
    day = (datetime.now(timezone.utc) + timedelta(days=days)).date()
    return {
        "service": "reparacion",
        "customer_id": customer_id,
        "case_id": case_id,
        "technician_id": technician_id,
        "local_date": day.isoformat(),
        "local_time": local_time,
        "timezone": "UTC",
        "duration_minutes": 60,
    }


def _seed_merge_pair(
    *,
    survivor_state: CustomerState = CustomerState.FINALIZADO,
    survivor_archived: bool = False,
    loser_archived: bool = False,
    survivor_conversations: int = 3,
    loser_case_statuses: tuple[str, ...] = ("abierto",),
) -> tuple[int, int]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        survivor = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Superviviente F2",
            state=survivor_state,
            archived_at=now if survivor_archived else None,
        )
        loser = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Perdedor F2",
            state=CustomerState.PENDIENTE,
            archived_at=now if loser_archived else None,
        )
        session.add_all([survivor, loser])
        session.flush()
        for _ in range(survivor_conversations):
            session.add(
                Conversation(customer_id=survivor.id, wa_phone=survivor.phone_e164)
            )
        for status in loser_case_statuses:
            closed = status in {"cerrado", "closed", "finalizado", "cancelado"}
            session.add(
                Case(
                    customer_id=loser.id,
                    service="reparacion",
                    status=status,
                    closed_at=datetime.now(timezone.utc) if closed else None,
                )
            )
        session.commit()
        return survivor.id, loser.id


# ---------------------------------------------------------------------------
# Active customers, request validation and success shapes
# ---------------------------------------------------------------------------


def test_active_customer_existing_success_shapes_are_preserved(client, make_user):
    technician_id = _bookable_technician(make_user)
    customer_id, case_id = _seed_customer(
        state=CustomerState.NUEVO, case_status="abierto"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    case_response = client.post(
        "/panel/api/cases",
        json={"customer_id": customer_id, "service": "reparacion", "summary": "manual"},
    )

    assert case_response.status_code == 200, case_response.text
    case_body = case_response.json()
    assert set(case_body) == {"ok", "case"}
    assert case_body["ok"] is True
    assert case_body["case"]["customer_id"] == customer_id
    assert case_body["case"]["service"] == "reparacion"
    assert case_body["case"]["summary"] == "manual"
    assert case_body["case"]["conversation_id"] is None

    appointment_response = client.post(
        "/panel/api/appointments",
        json=_booking_payload(customer_id, case_id, technician_id),
    )

    assert appointment_response.status_code == 200, appointment_response.text
    appointment_body = appointment_response.json()
    assert set(appointment_body) == {"ok", "appointment"}
    assert appointment_body["ok"] is True
    appointment = appointment_body["appointment"]
    assert appointment["customer_id"] == customer_id
    assert appointment["case_id"] == case_id
    assert appointment["service"] == "reparacion"
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.AGENDADO


@pytest.mark.parametrize("bad_request_id", ["", "   ", "x" * 129])
def test_panel_request_bodies_reject_invalid_request_id(
    client, make_user, bad_request_id
):
    technician_id = _bookable_technician(make_user)
    customer_id, case_id = _seed_customer(case_status="abierto")
    other_id, _ = _seed_customer(state=CustomerState.NUEVO)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    case_response = client.post(
        "/panel/api/cases",
        json={
            "customer_id": customer_id,
            "service": "reparacion",
            "request_id": bad_request_id,
        },
    )
    appointment_response = client.post(
        "/panel/api/appointments",
        json={
            **_booking_payload(customer_id, case_id, technician_id),
            "request_id": bad_request_id,
        },
    )
    merge_response = client.post(
        f"/panel/api/clients/{customer_id}/merge",
        json={"other_id": other_id, "request_id": bad_request_id},
    )

    assert case_response.status_code == 422, case_response.text
    assert appointment_response.status_code == 422, appointment_response.text
    assert merge_response.status_code == 422, merge_response.text


# ---------------------------------------------------------------------------
# Closed customer confirmation, replay and request_id reuse
# ---------------------------------------------------------------------------


def test_closed_case_confirmation_roundtrip_replay_and_request_id_reuse(
    client, make_user
):
    customer_id, _ = _seed_customer(state=CustomerState.FINALIZADO)
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {
        "customer_id": customer_id,
        "service": "reparacion",
        "summary": "manual",
        "request_id": request_id,
    }

    initial = client.post("/panel/api/cases", json=initial_body)

    assert initial.status_code == 409, initial.text
    detail = initial.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert "nuevo ciclo" in detail["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    challenges = _challenge_rows()
    assert len(challenges) == 1
    assert challenges[0]["request_id"] == request_id
    assert challenges[0]["operation"] == "panel.cases.create"
    assert challenges[0]["customer_id"] == customer_id
    assert challenges[0]["state"] == "finalizado"
    _rollback_unrelated_operation()
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    assert _audit_count("case.created") == 0

    confirmed_body = {**initial_body, "confirm_new_cycle": True}
    confirmed = client.post("/panel/api/cases", json=confirmed_body)

    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert set(body) == {"ok", "case"}
    assert body["ok"] is True
    case_id = body["case"]["id"]
    assert body["case"]["customer_id"] == customer_id
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("case.created") == 1
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    created = _audit("case.created", case_id)
    assert created.after["request"]["request_id"] == request_id
    assert created.after["request"]["operation"] == "panel.cases.create"
    assert created.after["request"]["actor_id"] == str(operator_id)
    state_audit = _audit("customer.state_derived", customer_id)
    assert state_audit.after["channel"] == "panel"
    assert state_audit.after["reason"] == "operator_confirmed_new_cycle"
    assert state_audit.after["operation"] == "panel.cases.create"
    assert state_audit.after["relation"]["case_id"] == case_id

    replay = client.post("/panel/api/cases", json=confirmed_body)

    assert replay.status_code == 200, replay.text
    assert replay.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
    assert _audit_count("case.created") == 1
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    incompatible = client.post(
        "/panel/api/cases", json={**confirmed_body, "service": "otra-cosa"}
    )

    assert incompatible.status_code == 409, incompatible.text
    assert incompatible.json()["detail"]["code"] == "request_id_reused"
    assert "solicitud" in incompatible.json()["detail"]["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
    assert _audit_count("case.created") == 1
    assert _audit_count("customer.state_derived", customer_id) == 1


def test_closed_appointment_confirmation_roundtrip_replay_and_request_id_reuse(
    client, make_user
):
    technician_id = _bookable_technician(make_user)
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {
        **_booking_payload(customer_id, case_id, technician_id),
        "request_id": request_id,
    }

    initial = client.post("/panel/api/appointments", json=initial_body)

    assert initial.status_code == 409, initial.text
    detail = initial.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert "nuevo ciclo" in detail["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("appointment.booked") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    challenges = _challenge_rows()
    assert len(challenges) == 1
    assert challenges[0]["request_id"] == request_id
    assert challenges[0]["operation"] == "panel.appointments.create"
    assert challenges[0]["customer_id"] == customer_id
    assert challenges[0]["state"] == "finalizado"
    _rollback_unrelated_operation()
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    assert _audit_count("appointment.booked") == 0

    confirmed_body = {**initial_body, "confirm_new_cycle": True}
    confirmed = client.post("/panel/api/appointments", json=confirmed_body)

    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert set(body) == {"ok", "appointment"}
    assert body["ok"] is True
    appointment_id = body["appointment"]["id"]
    assert body["appointment"]["customer_id"] == customer_id
    assert body["appointment"]["case_id"] == case_id
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 1
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert session.get(Customer, customer_id).state is CustomerState.AGENDADO
    assert _audit_count("appointment.booked") == 1
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    booked = _audit("appointment.booked", appointment_id)
    assert booked.after["request"]["request_id"] == request_id
    assert booked.after["request"]["operation"] == "panel.appointments.create"
    assert booked.after["request"]["actor_id"] == str(operator_id)
    state_audit = _audit("customer.state_derived", customer_id)
    assert state_audit.after["channel"] == "panel"
    assert state_audit.after["reason"] == "operator_confirmed_new_cycle"
    assert state_audit.after["operation"] == "panel.appointments.create"
    assert state_audit.after["relation"]["appointment_id"] == appointment_id

    replay = client.post("/panel/api/appointments", json=confirmed_body)

    assert replay.status_code == 200, replay.text
    assert replay.json()["appointment"]["id"] == appointment_id
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 1
    assert _audit_count("appointment.booked") == 1
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    incompatible = client.post(
        "/panel/api/appointments",
        json={**confirmed_body, "local_time": "11:00"},
    )

    assert incompatible.status_code == 409, incompatible.text
    assert incompatible.json()["detail"]["code"] == "request_id_reused"
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 1
    assert _audit_count("appointment.booked") == 1


# ---------------------------------------------------------------------------
# Archived customers and stale confirmations
# ---------------------------------------------------------------------------


def test_archived_closed_requires_explicit_unarchive_then_new_cycle_confirmation(
    client, make_user
):
    customer_id, _ = _seed_customer(
        state=CustomerState.FINALIZADO, archived=True
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    body = {
        "customer_id": customer_id,
        "service": "reparacion",
        "request_id": _request_id(),
        "confirm_new_cycle": True,
    }

    archived = client.post("/panel/api/cases", json=body)

    assert archived.status_code == 409, archived.text
    assert archived.json()["detail"]["code"] == "customer_archived"
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO
        assert customer.archived_at is not None
    assert _audit_count("case.created") == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0

    unarchived = client.post(f"/panel/api/clients/{customer_id}/unarchive")

    assert unarchived.status_code == 200, unarchived.text
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.archived_at is None
        assert customer.state is CustomerState.FINALIZADO
    assert _audit_count("customer.unarchived", customer_id) == 1

    still_needs_confirmation = client.post("/panel/api/cases", json=body)

    assert still_needs_confirmation.status_code == 409, still_needs_confirmation.text
    detail = still_needs_confirmation.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("case.created") == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    confirmed = client.post("/panel/api/cases", json=body)

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1


def test_stale_confirmation_after_state_change_requires_new_confirmation(
    client, make_user
):
    customer_id, _ = _seed_customer(state=CustomerState.FINALIZADO)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {
        "customer_id": customer_id,
        "service": "reparacion",
        "request_id": request_id,
    }

    initial = client.post("/panel/api/cases", json=initial_body)
    assert initial.status_code == 409, initial.text
    assert initial.json()["detail"]["customer_state"] == "finalizado"

    state_change = client.post(
        f"/panel/api/clients/{customer_id}/state", json={"state": "cancelado"}
    )
    assert state_change.status_code == 200, state_change.text

    stale = client.post(
        "/panel/api/cases", json={**initial_body, "confirm_new_cycle": True}
    )

    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "cancelado"
    assert "nuevo ciclo" in detail["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is CustomerState.CANCELADO
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2

    confirmed = client.post(
        "/panel/api/cases", json={**initial_body, "confirm_new_cycle": True}
    )

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2


def test_stale_booking_confirmation_after_state_change_requires_new_confirmation(
    client, make_user
):
    technician_id = _bookable_technician(make_user)
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {
        **_booking_payload(customer_id, case_id, technician_id),
        "request_id": request_id,
    }

    initial = client.post("/panel/api/appointments", json=initial_body)
    assert initial.status_code == 409, initial.text

    state_change = client.post(
        f"/panel/api/clients/{customer_id}/state", json={"state": "cancelado"}
    )
    assert state_change.status_code == 200, state_change.text

    stale = client.post(
        "/panel/api/appointments", json={**initial_body, "confirm_new_cycle": True}
    )

    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "cancelado"
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is CustomerState.CANCELADO
    assert _audit_count("appointment.booked") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2

    confirmed = client.post(
        "/panel/api/appointments", json={**initial_body, "confirm_new_cycle": True}
    )

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 1
        assert session.get(Customer, customer_id).state is CustomerState.AGENDADO
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2


# ---------------------------------------------------------------------------
# Legacy compatibility without request_id
# ---------------------------------------------------------------------------


def test_legacy_requests_without_request_id_active_works_closed_cannot_confirm(
    client, make_user
):
    technician_id = _bookable_technician(make_user)
    active_id, active_case_id = _seed_customer(
        state=CustomerState.NUEVO, case_status="abierto"
    )
    closed_id, closed_case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    active_case = client.post(
        "/panel/api/cases", json={"customer_id": active_id, "service": "reparacion"}
    )
    active_appointment = client.post(
        "/panel/api/appointments",
        json=_booking_payload(active_id, active_case_id, technician_id),
    )

    assert active_case.status_code == 200, active_case.text
    assert active_appointment.status_code == 200, active_appointment.text

    closed_case = client.post(
        "/panel/api/cases",
        json={
            "customer_id": closed_id,
            "service": "reparacion",
            "confirm_new_cycle": True,
        },
    )
    closed_appointment = client.post(
        "/panel/api/appointments",
        json={
            **_booking_payload(closed_id, closed_case_id, technician_id),
            "confirm_new_cycle": True,
        },
    )

    for response in (closed_case, closed_appointment):
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "new_cycle_confirmation_required"
        assert detail["customer_state"] == "finalizado"
    with SessionLocal() as session:
        closed_cases = session.scalars(
            select(Case).where(Case.customer_id == closed_id)
        ).all()
        assert [case.id for case in closed_cases] == [closed_case_id]
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == closed_id)
        ) == 0
        assert session.get(Customer, closed_id).state is CustomerState.FINALIZADO
    assert _audit_count("case.created") == 1
    assert _audit_count("appointment.booked") == 1
    assert _audit_count("customer.state_derived", closed_id) == 0
    assert _audit_count(CHALLENGE_ACTION, closed_id) == 0


# ---------------------------------------------------------------------------
# Merge contract D: confirmation, revalidation, archive axis, retries
# ---------------------------------------------------------------------------


def test_panel_merge_confirmation_revalidates_open_work_and_prevents_duplicate_merge(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        loser_case_statuses=("abierto",),
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    initial = client.post(
        f"/panel/api/clients/{loser_id}/merge", json={"other_id": survivor_id}
    )

    assert initial.status_code == 409, initial.text
    detail = initial.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert detail["survivor_id"] == survivor_id
    assert detail["loser_id"] == loser_id
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert session.get(Customer, loser_id).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0
    assert _audit_count("customer.state_derived", survivor_id) == 0
    assert _audit_count(CHALLENGE_ACTION) == 1
    challenges = _challenge_rows()
    assert challenges[0]["operation"] == "panel.customers.merge"
    assert challenges[0]["customer_id"] == survivor_id
    assert challenges[0]["state"] == "finalizado"
    _rollback_unrelated_operation()
    assert _audit_count(CHALLENGE_ACTION) == 1
    assert _audit_count("customer.merged") == 0

    # More open work arrives on the loser before the operator confirms.
    with SessionLocal() as session:
        session.add(
            Case(customer_id=loser_id, service="caldera", status="abierto")
        )
        session.commit()

    stale = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "confirm_new_cycle": True},
    )

    assert stale.status_code == 409, stale.text
    stale_detail = stale.json()["detail"]
    assert stale_detail["code"] == "new_cycle_confirmation_required"
    assert stale_detail["customer_state"] == "finalizado"
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert session.get(Customer, loser_id).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0
    assert _audit_count("customer.state_derived", survivor_id) == 0
    assert _audit_count(CHALLENGE_ACTION) == 2

    confirmed = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "confirm_new_cycle": True},
    )

    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["survivor"]["id"] == survivor_id
    assert body["moved"]["cases"] == 2
    with SessionLocal() as session:
        survivor_row = session.get(Customer, survivor_id)
        loser_row = session.get(Customer, loser_id)
        work = customers.customer_unresolved_work(session, survivor_id)
        assert survivor_row.state is CustomerState.PENDIENTE
        assert survivor_row.archived_at is None
        assert loser_row.merged_into_customer_id == survivor_id
        assert not (
            survivor_row.state in customers.CLOSED_CUSTOMER_STATES
            and (work["open_cases"] or work["booked_visits"])
        )
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count(CHALLENGE_ACTION) == 2
    state_audit = _audit("customer.state_derived", survivor_id)
    assert state_audit.after["channel"] == "panel"
    assert state_audit.after["reason"] == "operator_confirmed_merge_new_cycle"
    assert state_audit.after["operation"] == "panel.customers.merge"
    assert state_audit.after["relation"]["survivor_id"] == survivor_id
    assert state_audit.after["relation"]["loser_id"] == loser_id

    retry = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "confirm_new_cycle": True},
    )

    assert retry.status_code == 400, retry.text
    with SessionLocal() as session:
        assert session.get(Customer, loser_id).merged_into_customer_id == survivor_id
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count(CHALLENGE_ACTION) == 2


def test_panel_merge_archived_closed_survivor_preserves_archive_and_requires_confirmation(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        survivor_archived=True,
        loser_archived=True,
        loser_case_statuses=("abierto",),
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    initial = client.post(
        f"/panel/api/clients/{loser_id}/merge", json={"other_id": survivor_id}
    )

    assert initial.status_code == 409, initial.text
    assert initial.json()["detail"]["code"] == "new_cycle_confirmation_required"
    with SessionLocal() as session:
        survivor = session.get(Customer, survivor_id)
        assert survivor.state is CustomerState.FINALIZADO
        assert survivor.archived_at is not None
        assert session.get(Customer, loser_id).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0

    confirmed = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "confirm_new_cycle": True},
    )

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as session:
        survivor = session.get(Customer, survivor_id)
        assert survivor.state is CustomerState.PENDIENTE
        assert survivor.archived_at is not None
        loser = session.get(Customer, loser_id)
        assert loser.merged_into_customer_id == survivor_id
        assert loser.archived_at is not None
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count("customer.unarchived", survivor_id) == 0
    assert _audit_count("customer.unarchived", loser_id) == 0


def test_panel_merge_closed_survivor_without_open_work_needs_no_confirmation(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        loser_case_statuses=("cerrado",),
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    response = client.post(
        f"/panel/api/clients/{loser_id}/merge", json={"other_id": survivor_id}
    )

    assert response.status_code == 200, response.text
    assert response.json()["survivor"]["id"] == survivor_id
    with SessionLocal() as session:
        survivor = session.get(Customer, survivor_id)
        assert survivor.state is CustomerState.FINALIZADO
        assert session.get(Customer, loser_id).merged_into_customer_id == survivor_id
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 0
    assert _audit_count(CHALLENGE_ACTION) == 0


def test_panel_merge_request_id_replay_after_lost_response_returns_original_without_effects(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        loser_case_statuses=("abierto",),
    )
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    url = f"/panel/api/clients/{loser_id}/merge"
    initial_body = {"other_id": survivor_id, "request_id": request_id}

    initial = client.post(url, json=initial_body)
    assert initial.status_code == 409, initial.text
    detail = initial.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["survivor_id"] == survivor_id
    assert detail["loser_id"] == loser_id
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert session.get(Customer, loser_id).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0
    assert _audit_count("customer.state_derived", survivor_id) == 0
    challenges = _challenge_rows()
    assert len(challenges) == 1
    assert challenges[0]["operation"] == "panel.customers.merge"
    assert challenges[0]["request_id"] == request_id
    assert challenges[0]["customer_id"] == survivor_id
    assert challenges[0]["state"] == "finalizado"

    _rollback_unrelated_operation()
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1
    assert _audit_count("customer.merged") == 0

    confirmed_body = {**initial_body, "confirm_new_cycle": True}
    first = client.post(url, json=confirmed_body)
    assert first.status_code == 200, first.text
    original = first.json()
    assert original["survivor"]["id"] == survivor_id
    assert original["moved"] == {
        "conversations": 0,
        "cases": 1,
        "customer_notes": 0,
        "customer_equipment": 0,
        "appointments": 0,
    }
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).state is CustomerState.PENDIENTE
        assert session.get(Customer, loser_id).merged_into_customer_id == survivor_id
        merged_audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "customer.merged",
                AuditLog.entity_id == str(survivor_id),
            )
        )
        assert merged_audit is not None
        assert merged_audit.after["survivor_id"] == survivor_id
        assert merged_audit.after["moved"] == original["moved"]
        assert merged_audit.after["request"]["request_id"] == request_id
        assert merged_audit.after["request"]["operation"] == "panel.customers.merge"
        assert merged_audit.after["request"]["actor_id"] == str(operator_id)
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1

    audit_total = _audit_total()
    events_total = _event_count()
    replay = client.post(url, json=confirmed_body)

    assert replay.status_code == 200, replay.text
    assert replay.json() == original
    assert _audit_total() == audit_total
    assert _event_count() == events_total
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1
    with SessionLocal() as session:
        assert session.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == survivor_id)
        ) == 1
        assert session.scalar(select(func.count(Conversation.id))) == 3


def test_panel_merge_request_id_incompatible_reuse_and_operation_isolation(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.NUEVO,
        loser_case_statuses=(),
    )
    third_id, _ = _seed_customer(state=CustomerState.NUEVO)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    merged = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "request_id": request_id},
    )
    assert merged.status_code == 200, merged.text
    assert _audit_count("customer.merged") == 1

    incompatible = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": third_id, "request_id": request_id},
    )
    assert incompatible.status_code == 409, incompatible.text
    assert incompatible.json()["detail"]["code"] == "request_id_reused"
    assert "solicitud" in incompatible.json()["detail"]["message"].lower()
    with SessionLocal() as session:
        assert session.get(Customer, third_id).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 1

    case_response = client.post(
        "/panel/api/cases",
        json={
            "customer_id": third_id,
            "service": "reparacion",
            "summary": "manual",
            "request_id": request_id,
        },
    )
    assert case_response.status_code == 200, case_response.text
    created_case_id = case_response.json()["case"]["id"]
    created_audit = _audit("case.created", created_case_id)
    assert created_audit.after["request"]["request_id"] == request_id
    assert created_audit.after["request"]["operation"] == "panel.cases.create"
    assert _audit_count("customer.merged") == 1

    new_survivor_id, new_loser_id = _seed_merge_pair(
        survivor_state=CustomerState.NUEVO,
        loser_case_statuses=(),
    )
    case_request_id = _request_id()
    created = client.post(
        "/panel/api/cases",
        json={
            "customer_id": new_loser_id,
            "service": "reparacion",
            "summary": "manual",
            "request_id": case_request_id,
        },
    )
    assert created.status_code == 200, created.text
    merged_later = client.post(
        f"/panel/api/clients/{new_loser_id}/merge",
        json={"other_id": new_survivor_id, "request_id": case_request_id},
    )
    assert merged_later.status_code == 200, merged_later.text
    assert merged_later.json()["survivor"]["id"] == new_survivor_id
    assert merged_later.json()["moved"]["cases"] == 1
    merged_audit = _audit("customer.merged", new_survivor_id)
    assert merged_audit.after["request"]["request_id"] == case_request_id
    assert merged_audit.after["request"]["operation"] == "panel.customers.merge"
    assert _audit_count("customer.merged") == 2


def test_panel_merge_request_id_cannot_be_reused_for_another_pair(client, make_user):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        loser_case_statuses=("abierto",),
    )
    other_survivor, other_loser = _seed_merge_pair(
        survivor_state=CustomerState.NUEVO,
        loser_case_statuses=(),
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    challenged = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "request_id": request_id},
    )
    assert challenged.status_code == 409, challenged.text
    assert challenged.json()["detail"]["code"] == "new_cycle_confirmation_required"
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1

    incompatible = client.post(
        f"/panel/api/clients/{other_loser}/merge",
        json={
            "other_id": other_survivor,
            "request_id": request_id,
            "confirm_new_cycle": True,
        },
    )
    assert incompatible.status_code == 409, incompatible.text
    assert incompatible.json()["detail"]["code"] == "request_id_reused"
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).merged_into_customer_id is None
        assert session.get(Customer, loser_id).merged_into_customer_id is None
        assert session.get(Customer, other_survivor).merged_into_customer_id is None
        assert session.get(Customer, other_loser).merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0
    assert _audit_count(CHALLENGE_ACTION) == 1


def test_panel_merge_request_id_actor_isolation(client, make_user):
    survivor_a, loser_a = _seed_merge_pair(
        survivor_state=CustomerState.NUEVO,
        loser_case_statuses=(),
    )
    survivor_b, loser_b = _seed_merge_pair(
        survivor_state=CustomerState.NUEVO,
        loser_case_statuses=(),
    )
    operator_a = make_user("oper", "oper-pass", role="operador")
    operator_b = make_user("otro", "otro-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    first = client.post(
        f"/panel/api/clients/{loser_a}/merge",
        json={"other_id": survivor_a, "request_id": request_id},
    )
    assert first.status_code == 200, first.text
    assert first.json()["survivor"]["id"] == survivor_a

    logout = client.post("/panel/api/logout", follow_redirects=False)
    assert logout.status_code in {200, 204}, logout.text
    _login(client, "otro", "otro-pass")
    second = client.post(
        f"/panel/api/clients/{loser_b}/merge",
        json={"other_id": survivor_b, "request_id": request_id},
    )
    assert second.status_code == 200, second.text
    assert second.json()["survivor"]["id"] == survivor_b
    assert _audit_count("customer.merged") == 2

    logout = client.post("/panel/api/logout", follow_redirects=False)
    assert logout.status_code in {200, 204}, logout.text
    _login(client, "oper", "oper-pass")
    replay_a = client.post(
        f"/panel/api/clients/{loser_a}/merge",
        json={"other_id": survivor_a, "request_id": request_id},
    )
    assert replay_a.status_code == 200, replay_a.text
    assert replay_a.json()["survivor"]["id"] == survivor_a
    assert _audit_count("customer.merged") == 2
    with SessionLocal() as session:
        audits = {
            entry.entity_id: entry
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action == "customer.merged")
            ).all()
        }
        assert audits[str(survivor_a)].after["request"]["actor_id"] == str(operator_a)
        assert audits[str(survivor_b)].after["request"]["actor_id"] == str(operator_b)
        assert audits[str(survivor_a)].after["request"]["request_id"] == request_id
        assert audits[str(survivor_b)].after["request"]["request_id"] == request_id


def test_panel_merge_simultaneous_same_request_id_merges_once_and_replays(
    client, make_user
):
    survivor_id, loser_id = _seed_merge_pair(
        survivor_state=CustomerState.FINALIZADO,
        loser_case_statuses=("abierto",),
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    url = f"/panel/api/clients/{loser_id}/merge"
    initial_body = {"other_id": survivor_id, "request_id": request_id}
    initial = client.post(url, json=initial_body)
    assert initial.status_code == 409, initial.text
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1

    confirmed_body = {**initial_body, "confirm_new_cycle": True}
    first_client = TestClient(client.app)
    second_client = TestClient(client.app)
    _login(first_client, "oper", "oper-pass")
    _login(second_client, "oper", "oper-pass")
    barrier = threading.Barrier(2)

    def submit(http_client):
        barrier.wait(timeout=10)
        response = http_client.post(url, json=confirmed_body)
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, item) for item in (first_client, second_client)]
        results = [future.result(timeout=30) for future in futures]

    assert [status for status, _ in results] == [200, 200], results
    assert results[0][1] == results[1][1]
    assert results[0][1]["survivor"]["id"] == survivor_id
    assert _audit_count("customer.merged") == 1
    assert _audit_count("customer.state_derived", survivor_id) == 1
    assert _audit_count(CHALLENGE_ACTION, survivor_id) == 1
    with SessionLocal() as session:
        assert session.get(Customer, survivor_id).state is CustomerState.PENDIENTE
        assert session.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert session.scalar(select(func.count(Case.id))) == 1
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == survivor_id)
        ) == 1
        assert session.scalar(select(func.count(Conversation.id))) == 3


# ---------------------------------------------------------------------------
# Panel cases.update reopening contract (L9)
# ---------------------------------------------------------------------------


def _case_update_url(case_id: int) -> str:
    return f"/panel/api/cases/{case_id}/update"


def test_panel_case_update_reopen_requires_confirmation_then_reopens_same_case(
    client, make_user
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    with SessionLocal() as session:
        original_closed_at = session.get(Case, case_id).closed_at
        assert original_closed_at is not None
    request_id = _request_id()
    body = {"status": "abierto", "request_id": request_id}

    initial = client.post(_case_update_url(case_id), json=body)

    assert initial.status_code == 409, initial.text
    detail = initial.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert detail["message"] == (
        "Este caso pertenece a un cliente finalizado. Al reabrirlo, el cliente "
        "volverá a tener atención activa. Se conservará el historial del caso."
    )
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at == original_closed_at
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
    assert _audit_count("case.updated", case_id) == 0
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    challenge = _audit(CHALLENGE_ACTION, customer_id).after["challenge"]
    assert challenge["operation"] == "panel.cases.update"
    assert challenge["actor_id"] == str(operator_id)
    assert challenge["state"] == "finalizado"
    assert challenge["context"] == {"case_id": case_id, "case_status": "cerrado"}
    _rollback_unrelated_operation()
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    assert _audit_count("case.updated", case_id) == 0

    confirmed = client.post(
        _case_update_url(case_id), json={**body, "confirm_new_cycle": True}
    )

    assert confirmed.status_code == 200, confirmed.text
    updated_case = confirmed.json()["case"]
    assert updated_case["id"] == case_id
    assert updated_case["status"] == "abierto"
    assert updated_case["closed_at"] is None
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
    assert _audit_count("case.created") == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    assert _audit_count("case.updated", case_id) == 1
    audit = _audit("case.updated", case_id)
    assert audit.actor == "oper"
    assert audit.after["reopen"] is True
    assert audit.after["channel"] == "panel"
    assert audit.after["reason"] == "operator_confirmed_new_cycle"
    assert audit.after["operation"] == "panel.cases.update"
    assert audit.after["approved_customer_id"] == customer_id
    assert audit.after["request"] == {
        "actor_id": str(operator_id),
        "actor": "oper",
        "operation": "panel.cases.update",
        "request_id": request_id,
        "args_digest": audit.after["request"]["args_digest"],
    }
    state_audit = _audit("customer.state_derived", customer_id)
    assert state_audit.after["channel"] == "panel"
    assert state_audit.after["reason"] == "operator_confirmed_new_cycle"
    assert state_audit.after["operation"] == "panel.cases.update"
    assert state_audit.after["relation"]["case_id"] == case_id


def test_panel_case_update_replay_and_request_id_reuse_without_duplicate_audits(
    client, make_user
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {"status": "abierto", "request_id": request_id}
    assert client.post(_case_update_url(case_id), json=initial_body).status_code == 409
    confirmed_body = {**initial_body, "confirm_new_cycle": True}
    confirmed = client.post(_case_update_url(case_id), json=confirmed_body)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["case"]["id"] == case_id

    replay = client.post(_case_update_url(case_id), json=confirmed_body)

    assert replay.status_code == 200, replay.text
    assert replay.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("case.updated", case_id) == 1
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    incompatible = client.post(
        _case_update_url(case_id),
        json={**confirmed_body, "amount": 12345},
    )

    assert incompatible.status_code == 409, incompatible.text
    assert incompatible.json()["detail"]["code"] == "request_id_reused"
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.amount is None
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("case.updated", case_id) == 1
    assert _audit_count("customer.state_derived", customer_id) == 1


def test_panel_case_update_active_customer_reopens_without_confirmation(
    client, make_user
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.PENDIENTE, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    response = client.post(_case_update_url(case_id), json={"status": "abierto"})

    assert response.status_code == 200, response.text
    assert response.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0
    assert _audit_count("case.created") == 0
    assert _audit_count("case.updated", case_id) == 1


def test_panel_case_update_archived_closed_requires_unarchive_then_confirmation(
    client, make_user
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, archived=True, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    body = {
        "status": "abierto",
        "request_id": request_id,
        "confirm_new_cycle": True,
    }

    archived = client.post(_case_update_url(case_id), json=body)

    assert archived.status_code == 409, archived.text
    detail = archived.json()["detail"]
    assert detail["code"] == "customer_archived"
    assert "reabrir el caso" in detail["message"]
    assert "archivado" in detail["message"].lower()
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO
        assert customer.archived_at is not None
        case = session.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
    assert _audit_count("case.updated", case_id) == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count("customer.unarchived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0

    unarchived = client.post(f"/panel/api/clients/{customer_id}/unarchive")

    assert unarchived.status_code == 200, unarchived.text
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.archived_at is None
        assert customer.state is CustomerState.FINALIZADO
        case = session.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
    assert _audit_count("customer.unarchived", customer_id) == 1
    assert _audit_count("case.updated", case_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0

    still_requires_confirmation = client.post(_case_update_url(case_id), json=body)

    assert still_requires_confirmation.status_code == 409, still_requires_confirmation.text
    assert (
        still_requires_confirmation.json()["detail"]["code"]
        == "new_cycle_confirmation_required"
    )
    with SessionLocal() as session:
        assert session.get(Case, case_id).status == "cerrado"
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("case.updated", case_id) == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    confirmed = client.post(_case_update_url(case_id), json=body)

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("customer.state_derived", customer_id) == 1


def test_panel_case_update_stale_confirmation_after_case_change_refreshes_challenge(
    client, make_user
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()
    initial_body = {"status": "abierto", "request_id": request_id}
    initial = client.post(_case_update_url(case_id), json=initial_body)
    assert initial.status_code == 409, initial.text
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    intermediate = client.post(
        _case_update_url(case_id), json={"status": "finalizado"}
    )
    assert intermediate.status_code == 200, intermediate.text
    assert _audit_count("case.updated", case_id) == 1

    stale = client.post(
        _case_update_url(case_id), json={**initial_body, "confirm_new_cycle": True}
    )

    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert "cambió" in detail["message"]
    assert "reabrir este caso" in detail["message"]
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "finalizado"
        assert case.closed_at is not None
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2
    with SessionLocal() as session:
        challenges = list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.action == CHALLENGE_ACTION)
                .order_by(AuditLog.id)
            ).all()
        )
        assert [
            entry.after["challenge"]["context"]["case_status"] for entry in challenges
        ] == ["cerrado", "finalizado"]
        assert all(
            (entry.after or {}).get("request") is None
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action == "case.updated")
            ).all()
        )

    confirmed = client.post(
        _case_update_url(case_id), json={**initial_body, "confirm_new_cycle": True}
    )

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    assert _audit_count("customer.state_derived", customer_id) == 1
    assert _audit_count("case.updated", case_id) == 2
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 2


def test_panel_case_update_non_reopening_edits_never_require_confirmation(
    client, make_user
):
    technician_id = _bookable_technician(make_user)
    closed_customer_id, closed_case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    active_customer_id, active_case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="abierto"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    for body in (
        {"amount": 500},
        {"responsible_id": technician_id},
        {"priority": "urgente"},
        {"status": "finalizado"},
    ):
        response = client.post(_case_update_url(closed_case_id), json=body)
        assert response.status_code == 200, (body, response.text)

    with SessionLocal() as session:
        case = session.get(Case, closed_case_id)
        assert case.status == "finalizado"
        assert case.closed_at is not None
        assert case.amount == 500
        assert case.responsible_id == technician_id
        assert case.priority == "urgente"
        assert session.get(Customer, closed_customer_id).state is CustomerState.FINALIZADO
    assert _audit_count(CHALLENGE_ACTION, closed_customer_id) == 0
    assert _audit_count("customer.state_derived", closed_customer_id) == 0

    open_to_open = client.post(
        _case_update_url(active_case_id), json={"status": "pendiente"}
    )
    assert open_to_open.status_code == 200, open_to_open.text
    closing = client.post(
        _case_update_url(active_case_id), json={"status": "cerrado"}
    )
    assert closing.status_code == 200, closing.text
    with SessionLocal() as session:
        case = session.get(Case, active_case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert session.get(Customer, active_customer_id).state is CustomerState.FINALIZADO
    assert _audit_count(CHALLENGE_ACTION, active_customer_id) == 0
    assert _audit_count("customer.state_derived", active_customer_id) == 0


def test_priority_only_update_request_id_replays_and_rejects_incompatible_args(
    client, make_user
):
    """S13/L9: a priority-only update carrying request_id reaches the idempotency gate."""
    customer_id, case_id = _seed_customer(
        state=CustomerState.PENDIENTE, case_status="abierto"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    first = client.post(
        _case_update_url(case_id), json={"priority": "alta", "request_id": request_id}
    )

    assert first.status_code == 200, first.text
    assert first.json()["case"]["priority"] == "alta"
    audits_after_first = _audit_count("case.updated", case_id)
    assert audits_after_first >= 1

    replay = client.post(
        _case_update_url(case_id), json={"priority": "alta", "request_id": request_id}
    )

    assert replay.status_code == 200, replay.text
    assert replay.json()["case"]["id"] == case_id
    assert replay.json()["case"]["priority"] == "alta"
    assert _audit_count("case.updated", case_id) == audits_after_first

    reused = client.post(
        _case_update_url(case_id), json={"priority": "baja", "request_id": request_id}
    )

    assert reused.status_code == 409, reused.text
    assert reused.json()["detail"]["code"] == "request_id_reused"
    with SessionLocal() as session:
        assert session.get(Case, case_id).priority == "alta"
    assert _audit_count("case.updated", case_id) == audits_after_first


def test_priority_replay_does_not_overwrite_a_newer_priority_or_duplicate_audits(
    client, make_user
):
    """S13: a delayed replay of a priority-bearing update is a no-op, not a rewrite."""
    customer_id, case_id = _seed_customer(
        state=CustomerState.PENDIENTE, case_status="abierto"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    first = client.post(
        _case_update_url(case_id), json={"priority": "alta", "request_id": request_id}
    )
    assert first.status_code == 200, first.text
    audits_after_first = _audit_count("case.updated", case_id)

    newer = client.post(_case_update_url(case_id), json={"priority": "baja"})
    assert newer.status_code == 200, newer.text
    audits_after_newer = _audit_count("case.updated", case_id)
    assert audits_after_newer > audits_after_first

    replay = client.post(
        _case_update_url(case_id), json={"priority": "alta", "request_id": request_id}
    )

    assert replay.status_code == 200, replay.text
    with SessionLocal() as session:
        assert session.get(Case, case_id).priority == "baja"
    assert _audit_count("case.updated", case_id) == audits_after_newer


def test_case_reopen_challenge_is_bound_to_authenticated_actor(client, make_user):
    """S12/L9: another operator cannot confirm a challenge opened by someone else."""
    customer_id, case_id = _seed_customer(
        state=CustomerState.FINALIZADO, case_status="cerrado"
    )
    make_user("oper", "oper-pass", role="operador")
    make_user("otro", "otro-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    initial = client.post(
        _case_update_url(case_id), json={"status": "abierto", "request_id": request_id}
    )

    assert initial.status_code == 409, initial.text
    assert initial.json()["detail"]["code"] == "new_cycle_confirmation_required"
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1

    logout = client.post("/panel/api/logout", follow_redirects=False)
    assert logout.status_code in {200, 204}, logout.text
    _login(client, "otro", "otro-pass")
    stolen = client.post(
        _case_update_url(case_id),
        json={
            "status": "abierto",
            "request_id": request_id,
            "confirm_new_cycle": True,
        },
    )

    assert stolen.status_code == 409, stolen.text
    assert stolen.json()["detail"]["code"] == "new_cycle_confirmation_required"
    with SessionLocal() as session:
        assert session.get(Case, case_id).status == "cerrado"
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("case.updated", case_id) == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
