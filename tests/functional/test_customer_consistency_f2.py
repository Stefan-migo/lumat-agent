"""F2 panel reproductions: closed/archived customer guards and closing-state recalc.

These tests assert the approved invariants and HTTP contract (S1, S2, S4, S6,
S8, S12, S13, S15): a closed or archived customer cannot receive new panel work
without the explicit new-cycle path, every rejection uses the structured 409
contract without partial effects, and every closing case status recalculates
the customer state consistently.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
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


def _seed_customer(
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived: bool = False,
    case_status: str | None = None,
) -> tuple[int, int | None]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Cliente F2",
            state=state,
            archived_at=now if archived else None,
        )
        session.add(customer)
        session.flush()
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


def _booking_payload(customer_id: int, case_id: int, technician_id: int) -> dict:
    start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    return {
        "service": "reparacion",
        "customer_id": customer_id,
        "case_id": case_id,
        "technician_id": technician_id,
        "local_date": start.date().isoformat(),
        "local_time": "10:00",
        "timezone": "UTC",
        "duration_minutes": 60,
    }


def _request_id() -> str:
    return f"req-{uuid4().hex}"


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
    ids=["finalizado", "postventa", "cancelado"],
)
def test_panel_booking_rejects_closed_customer_without_new_cycle_confirmation(
    client, make_user, state
):
    technician_id = make_user("tech", "tech-pass", role="tecnico")
    customer_id, case_id = _seed_customer(state=state, case_status="cerrado")
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    response = client.post(
        "/panel/api/appointments",
        json={
            **_booking_payload(customer_id, case_id, technician_id),
            "request_id": request_id,
        },
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == state.value
    assert "nuevo ciclo" in detail["message"].lower()
    assert state.value in detail["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is state
    assert _audit_count("appointment.booked") == 0
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count("customer.state_change", customer_id) == 0
    # The confirmation challenge is committed so a later confirm can bind to it;
    # it is not a success audit and no work was created.
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1
    assert _audit_count("panel.new_cycle_confirmation_requested") == 1


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
    ids=["finalizado", "postventa", "cancelado"],
)
def test_panel_manual_case_rejects_closed_customer_without_new_cycle_confirmation(
    client, make_user, state
):
    customer_id, _ = _seed_customer(state=state)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    request_id = _request_id()

    response = client.post(
        "/panel/api/cases",
        json={
            "customer_id": customer_id,
            "service": "reparacion",
            "summary": "manual",
            "request_id": request_id,
        },
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == state.value
    assert "nuevo ciclo" in detail["message"].lower()
    assert state.value in detail["message"].lower()
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert session.get(Customer, customer_id).state is state
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count("customer.state_change", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 1


@pytest.mark.parametrize(
    "state",
    [CustomerState.NUEVO, CustomerState.FINALIZADO],
    ids=["active", "closed"],
)
def test_panel_manual_case_rejects_archived_customer(client, make_user, state):
    customer_id, _ = _seed_customer(state=state, archived=True)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    response = client.post(
        "/panel/api/cases",
        json={
            "customer_id": customer_id,
            "service": "reparacion",
            "summary": "manual",
            "request_id": _request_id(),
            "confirm_new_cycle": True,
        },
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "customer_archived"
    assert "archivado" in detail["message"].lower()
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert session.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert customer.state is state
        assert customer.archived_at is not None
    assert _audit_count("case.created") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0


@pytest.mark.parametrize(
    ("state", "case_status"),
    [(CustomerState.PENDIENTE, "abierto"), (CustomerState.FINALIZADO, "cerrado")],
    ids=["active", "closed"],
)
def test_panel_booking_rejects_archived_customer(
    client, make_user, state, case_status
):
    technician_id = make_user("tech", "tech-pass", role="tecnico")
    customer_id, case_id = _seed_customer(
        state=state, archived=True, case_status=case_status
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    response = client.post(
        "/panel/api/appointments",
        json={
            **_booking_payload(customer_id, case_id, technician_id),
            "request_id": _request_id(),
            "confirm_new_cycle": True,
        },
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "customer_archived"
    assert "archivado" in detail["message"].lower()
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert session.scalar(
            select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
        ) == 0
        assert customer.state is state
        assert customer.archived_at is not None
    assert _audit_count("appointment.booked") == 0
    assert _audit_count("customer.state_derived", customer_id) == 0
    assert _audit_count(CHALLENGE_ACTION, customer_id) == 0


@pytest.mark.parametrize(
    "status",
    ["finalizado", "cancelado"],
    ids=["finalizado", "cancelado"],
)
def test_panel_update_case_closing_status_recalculates_customer_state(
    client, make_user, status
):
    customer_id, case_id = _seed_customer(
        state=CustomerState.PENDIENTE, case_status="abierto"
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    response = client.post(
        f"/panel/api/cases/{case_id}/update", json={"status": status}
    )

    assert response.status_code == 200, response.text
    with SessionLocal() as session:
        assert session.get(Case, case_id).status == status
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
    assert _audit_count("customer.state_derived", customer_id) == 1


def test_panel_merge_closed_survivor_requires_confirmation_and_reopens_atomically(
    client, make_user
):
    with SessionLocal() as session:
        survivor = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Superviviente cerrado",
            state=CustomerState.FINALIZADO,
        )
        loser = Customer(
            phone_e164=f"+569{uuid4().int % 10**8:08d}",
            name="Perdedor con trabajo",
            state=CustomerState.PENDIENTE,
        )
        session.add_all([survivor, loser])
        session.flush()
        # Make the closed customer the deterministic activity-selected survivor.
        for _ in range(3):
            session.add(
                Conversation(customer_id=survivor.id, wa_phone=survivor.phone_e164)
            )
        session.add(
            Case(
                customer_id=loser.id,
                service="reparacion",
                status="abierto",
            )
        )
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    response = client.post(
        f"/panel/api/clients/{loser_id}/merge", json={"other_id": survivor_id}
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "new_cycle_confirmation_required"
    assert detail["customer_state"] == "finalizado"
    assert detail["survivor_id"] == survivor_id
    assert detail["loser_id"] == loser_id
    with SessionLocal() as session:
        survivor_row = session.get(Customer, survivor_id)
        loser_row = session.get(Customer, loser_id)
        assert survivor_row.state is CustomerState.FINALIZADO
        assert loser_row.merged_into_customer_id is None
    assert _audit_count("customer.merged") == 0
    assert _audit_count("customer.state_derived", survivor_id) == 0
    assert _audit_count(CHALLENGE_ACTION) == 1

    confirmed = client.post(
        f"/panel/api/clients/{loser_id}/merge",
        json={"other_id": survivor_id, "confirm_new_cycle": True},
    )

    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["survivor"]["id"] == survivor_id
    assert body["moved"]["cases"] == 1
    with SessionLocal() as session:
        survivor_row = session.get(Customer, survivor_id)
        loser_row = session.get(Customer, loser_id)
        work = customers.customer_unresolved_work(session, survivor_id)
        assert survivor_row.state is CustomerState.PENDIENTE
        assert loser_row.merged_into_customer_id == survivor_id
        assert not (
            survivor_row.state in customers.CLOSED_CUSTOMER_STATES
            and (work["open_cases"] or work["booked_visits"])
        )
    assert _audit_count("customer.merged") == 1
    state_audits = _audit_count("customer.state_derived", survivor_id)
    assert state_audits == 1
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "customer.state_derived",
                AuditLog.entity_id == str(survivor_id),
            )
        )
        assert audit.actor == "oper"
        assert audit.after["channel"] == "panel"
        assert audit.after["reason"] == "operator_confirmed_merge_new_cycle"
        assert audit.after["operation"] == "panel.customers.merge"
        assert audit.after["relation"]["survivor_id"] == survivor_id
        assert audit.after["relation"]["loser_id"] == loser_id
    assert _audit_count(CHALLENGE_ACTION) == 1
