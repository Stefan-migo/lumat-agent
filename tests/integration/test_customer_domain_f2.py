"""F2 domain foundation integration tests over real PostgreSQL.

Covers the centralized domain contract (T2) and transactional locks/idempotency
(T3) through public services: archived/closed guards, explicit new-cycle
authorization, reopen audit metadata, merge invariants, rollback, request_id
idempotency and deterministic concurrency in both orders.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text

from app.chat.nodes import classify_intent
from app.chat.state import ConversationState as ChatConversationState
from app.db import SessionLocal, engine
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
    DomainEvent,
    User,
    UserRole,
)
from app.services import cases, customers, idempotency, scheduling

CHALLENGE_ACTION = idempotency.CONFIRMATION_CHALLENGE_ACTION


def _user(session, *, role="operador") -> User:
    user = User(
        username=f"domain-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    if role == "tecnico":
        # F3 U5 (S4): bookings validated against this user need configured availability.
        scheduling.add_availability(
            session,
            technician_id=user.id,
            starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
        )
    return user


def _seed_customer(
    session,
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived_at: datetime | None = None,
) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().int % 10**8:08d}",
        name="Cliente Dominio F2",
        state=state,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_case(
    session,
    *,
    customer: Customer,
    conversation_id: int | None = None,
    status: str | None = "abierto",
    service: str = "reparacion",
) -> Case:
    closing = status in {"cerrado", "closed", "finalizado", "cancelado"}
    case = Case(
        customer_id=customer.id,
        conversation_id=conversation_id,
        service=service,
        status=status,
        closed_at=datetime.now(timezone.utc) if closing else None,
    )
    session.add(case)
    session.flush()
    return case


def _seed_conversation(session, *, customer: Customer) -> Conversation:
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    return conversation


def _seed_future_appointment(session, *, customer: Customer, case: Case, technician: User) -> Appointment:
    start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    appointment = Appointment(
        customer_id=customer.id,
        case_id=case.id,
        service="reparacion",
        technician_id=technician.id,
        local_start=start.replace(tzinfo=None),
        timezone="UTC",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        duration_minutes=60,
        status=AppointmentStatus.BOOKED,
    )
    session.add(appointment)
    session.flush()
    return appointment


def _audits(session, action: str, entity_id: str | int | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == str(entity_id))
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _all_audits(session) -> list[AuditLog]:
    return list(session.scalars(select(AuditLog).order_by(AuditLog.id)).all())


def _count(session, model, *conditions) -> int:
    return session.scalar(
        select(func.count(model.id)).where(*conditions)
    ) or 0


def _assert_no_closed_with_open_work(customer_id: int) -> None:
    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer is not None
        work = customers.customer_unresolved_work(reader, customer_id)
        assert not (
            customer.state in customers.CLOSED_CUSTOMER_STATES
            and (work["open_cases"] or work["booked_visits"])
        ), f"inconsistent customer {customer_id}: {customer.state} {work}"


def _wait_for_lock_or_finish(pid_box, pid_ready, finished, *, timeout=10.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if finished.is_set():
            return "completed"
        if pid_ready.is_set():
            pid = pid_box.get("pid")
            if pid:
                with SessionLocal() as observer:
                    wait_type = observer.execute(
                        text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                        {"pid": pid},
                    ).scalar_one_or_none()
                if wait_type == "Lock":
                    return "blocked"
        time.sleep(0.01)
    raise AssertionError("timed out observing the concurrent transaction lock state")


def _spawn_parked(operation, errors, key, release):
    parked = threading.Event()

    def run():
        with SessionLocal() as session:
            try:
                operation(session)
                session.flush()
            except BaseException as exc:
                errors[key] = exc
                session.rollback()
                parked.set()
                return
            parked.set()
            if not release.wait(timeout=15):
                errors[key] = RuntimeError(f"{key} timed out waiting for release")
                session.rollback()
                return
            try:
                session.commit()
            except BaseException as exc:
                errors[key] = exc
                session.rollback()

    thread = threading.Thread(target=run)
    thread.start()
    assert parked.wait(timeout=10), f"{key} did not reach the parked flush point"
    return thread


def _run_second_with_unblock(operation, errors, key, release_first):
    finished = threading.Event()
    pid_ready = threading.Event()
    pid_box: dict[str, int] = {}

    def run():
        with SessionLocal() as session:
            try:
                pid_box["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                pid_ready.set()
                operation(session)
                session.commit()
            except BaseException as exc:
                errors[key] = exc
                session.rollback()
            finally:
                finished.set()

    thread = threading.Thread(target=run)
    thread.start()
    assert pid_ready.wait(timeout=10), f"{key} did not start"
    _wait_for_lock_or_finish(pid_box, pid_ready, finished)
    release_first.set()
    thread.join(timeout=15)
    assert not thread.is_alive(), f"{key} thread did not finish"


def _join(thread, label: str) -> None:
    thread.join(timeout=15)
    assert not thread.is_alive(), f"{label} thread did not finish"


def _only_domain_value_errors(errors) -> None:
    for key, error in errors.items():
        assert isinstance(error, ValueError), f"{key} raised {type(error).__name__}: {error}"


# ---------------------------------------------------------------------------
# Archived / closed guards + explicit authorization
# ---------------------------------------------------------------------------


def test_archived_blocks_manual_case_even_with_explicit_new_cycle_authorization(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        customer = _seed_customer(
            session, state=CustomerState.FINALIZADO, archived_at=archived_at
        )
        session.commit()
        customer_id = customer.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="new_cycle_confirmed",
            operation="cases.create",
            approved_customer_id=customer_id,
        )
        with pytest.raises(customers.CustomerArchivedError):
            cases.create_manual_case(
                session, customer_id, "reparacion",
                actor="operator1", actor_id=7, operation="cases.create",
                new_cycle=auth,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at == archived_at
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_archived_blocks_booking_even_with_explicit_new_cycle_authorization(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(
            session, state=CustomerState.FINALIZADO, archived_at=archived_at
        )
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="new_cycle_confirmed",
            operation="appointments.book",
            approved_customer_id=customer_id,
        )
        with pytest.raises(customers.CustomerArchivedError):
            scheduling.book(
                session,
                service="reparacion",
                customer_id=customer_id,
                case_id=case_id,
                technician_id=tech_id,
                local_date=slot.date(),
                local_time=slot.time(),
                timezone_name="UTC",
                duration_minutes=60,
                actor="operator1",
                actor_id=7,
                operation="appointments.book",
                new_cycle=auth,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at == archived_at
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 0
        assert _audits(reader, "appointment.booked") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
    ids=["finalizado", "postventa", "cancelado"],
)
def test_closed_customer_rejects_manual_case_without_authorization(migrated_db, state):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=state)
        session.commit()
        customer_id = customer.id

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(session, customer_id, "reparacion")
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is state
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
    ids=["finalizado", "postventa", "cancelado"],
)
def test_closed_customer_rejects_booking_without_authorization(migrated_db, state):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=state)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id

        with pytest.raises(customers.NewCycleConfirmationRequired):
            scheduling.book(
                session,
                service="reparacion",
                customer_id=customer_id,
                case_id=case_id,
                technician_id=tech_id,
                local_date=slot.date(),
                local_time=slot.time(),
                timezone_name="UTC",
                duration_minutes=60,
                actor="operator1",
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is state
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 0
        assert _audits(reader, "appointment.booked") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_closed_customer_with_valid_authorization_creates_manual_case_and_reopen_audit(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="cases.create",
            approved_customer_id=customer_id,
        )

        case = cases.create_manual_case(
            session,
            customer_id,
            "reparacion",
            summary="manual",
            amount=12000,
            actor="operator1",
            actor_id=7,
            operation="cases.create",
            new_cycle=auth,
        )
        session.commit()
        case_id = case.id

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert reader.get(Case, case_id).customer_id == customer_id
        assert _audits(reader, "case.created", case_id)[0].actor == "operator1"
        state_audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(state_audits) == 1
        audit = state_audits[0]
        assert audit.actor == "operator1"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "pendiente"
        assert audit.after["channel"] == "panel"
        assert audit.after["reason"] == "operator_confirmed_new_cycle"
        assert audit.after["operation"] == "cases.create"
        assert audit.after["trigger_operation"] == "cases.create"
        assert audit.after["relation"]["case_id"] == case_id
        assert audit.after["facts"]["caso_abierto"] is True
        events = reader.scalars(
            select(DomainEvent).where(
                DomainEvent.event_type == "case.created",
                DomainEvent.entity_id == str(case_id),
            )
        ).all()
        assert len(events) == 1


def test_closed_customer_with_valid_authorization_books_visit_and_reopen_audit(migrated_db):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="appointments.book",
            approved_customer_id=customer_id,
        )

        appointment = scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=tech_id,
            local_date=slot.date(),
            local_time=slot.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operator1",
            actor_id=7,
            operation="appointments.book",
            new_cycle=auth,
        )
        session.commit()
        appointment_id = appointment.id

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.AGENDADO
        assert reader.get(Appointment, appointment_id).status is AppointmentStatus.BOOKED
        booked = _audits(reader, "appointment.booked", appointment_id)
        assert len(booked) == 1
        state_audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(state_audits) == 1
        audit = state_audits[0]
        assert audit.actor == "operator1"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "agendado"
        assert audit.after["channel"] == "panel"
        assert audit.after["reason"] == "operator_confirmed_new_cycle"
        assert audit.after["operation"] == "appointments.book"
        assert audit.after["relation"]["appointment_id"] == appointment_id
        assert audit.after["relation"]["case_id"] == case_id


def test_stale_expected_state_is_rejected_without_effects(migrated_db):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id
        stale_auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.CANCELADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="cases.create",
            approved_customer_id=customer_id,
        )

        with pytest.raises(customers.NewCycleAuthorizationInvalid):
            cases.create_manual_case(
                session, customer_id, "reparacion",
                actor="operator1", actor_id=7, operation="cases.create",
                new_cycle=stale_auth,
            )
        session.rollback()

        stale_booking = customers.NewCycleAuthorization(
            expected_state=CustomerState.CANCELADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="appointments.book",
            approved_customer_id=customer_id,
        )
        with pytest.raises(customers.NewCycleAuthorizationInvalid):
            scheduling.book(
                session,
                service="reparacion",
                customer_id=customer_id,
                case_id=case_id,
                technician_id=tech_id,
                local_date=slot.date(),
                local_time=slot.time(),
                timezone_name="UTC",
                duration_minutes=60,
                actor="operator1",
                actor_id=7,
                operation="appointments.book",
                new_cycle=stale_booking,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "appointment.booked") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_forced_failure_after_reopen_rolls_back_case_state_and_audits(migrated_db, monkeypatch):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="cases.create",
            approved_customer_id=customer_id,
        )
        original_publish = cases.publish_event

        def fail_after_work(*args, **kwargs):
            raise RuntimeError("forced failure after work creation")

        monkeypatch.setattr(cases, "publish_event", fail_after_work)
        with pytest.raises(RuntimeError, match="forced failure"):
            cases.create_manual_case(
                session, customer_id, "reparacion",
                actor="operator1", actor_id=7, operation="cases.create",
                new_cycle=auth,
            )
        session.rollback()
        monkeypatch.setattr(cases, "publish_event", original_publish)

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_forced_failure_after_booking_reopen_rolls_back_visit_state_and_audits(
    migrated_db, monkeypatch
):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="operator_confirmed_new_cycle",
            operation="appointments.book",
            approved_customer_id=customer_id,
        )
        original_recalc = customers.recalculate_customer_state

        def recalc_then_fail(*args, **kwargs):
            original_recalc(*args, **kwargs)
            raise RuntimeError("forced failure after reopen recalc")

        monkeypatch.setattr(
            customers, "recalculate_customer_state", recalc_then_fail
        )
        with pytest.raises(RuntimeError, match="forced failure"):
            scheduling.book(
                session,
                service="reparacion",
                customer_id=customer_id,
                case_id=case_id,
                technician_id=tech_id,
                local_date=slot.date(),
                local_time=slot.time(),
                timezone_name="UTC",
                duration_minutes=60,
                actor="operator1",
                actor_id=7,
                operation="appointments.book",
                new_cycle=auth,
            )
        session.rollback()
        monkeypatch.setattr(customers, "recalculate_customer_state", original_recalc)

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 0
        assert _audits(reader, "appointment.booked") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


# ---------------------------------------------------------------------------
# Merge invariants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["case", "visit"], ids=["open_case", "booked_visit"])
def test_merge_closed_survivor_with_open_work_requires_authorization_or_reopens_atomically(
    migrated_db, kind
):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        if kind == "case":
            _seed_case(session, customer=loser, status="abierto")
        else:
            technician = _user(session, role="tecnico")
            loser_case = _seed_case(session, customer=loser, status="cerrado")
            _seed_future_appointment(
                session, customer=loser, case=loser_case, technician=technician
            )
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                expected_survivor_id=survivor_id,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert reader.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        assert _audits(reader, "customer.state_derived", survivor_id) == []
        assert customers.customer_unresolved_work(reader, survivor_id) == {
            "open_cases": False, "booked_visits": False
        }
        loser_work = customers.customer_unresolved_work(reader, loser_id)
        assert loser_work["open_cases"] is (kind == "case")
        assert loser_work["booked_visits"] is (kind == "visit")

    with SessionLocal() as session:
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="merge_new_cycle_confirmed",
            operation="customers.merge",
            approved_customer_id=survivor_id,
        )
        survivor = customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
            new_cycle=auth,
        )
        session.commit()
        assert survivor.id == survivor_id

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is not CustomerState.FINALIZADO
        assert reader.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert len(_audits(reader, "customer.merged")) == 1
        state_audits = _audits(reader, "customer.state_derived", survivor_id)
        assert len(state_audits) == 1
        audit = state_audits[0]
        assert audit.actor == "operator1"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["channel"] == "panel"
        assert audit.after["reason"] == "merge_new_cycle_confirmed"
        assert audit.after["operation"] == "customers.merge"
        relation = audit.after["relation"]
        assert set(relation["customer_ids"]) == {survivor_id, loser_id}
        assert relation["survivor_id"] == survivor_id
        assert relation["loser_id"] == loser_id
        _assert_no_closed_with_open_work(survivor_id)


def test_merge_archived_survivor_preserves_archive_axis_and_does_not_unarchive(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        survivor = _seed_customer(
            session, state=CustomerState.PENDIENTE, archived_at=archived_at
        )
        loser = _seed_customer(session, state=CustomerState.NUEVO)
        _seed_case(session, customer=loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
        )
        session.commit()

    with SessionLocal() as reader:
        survivor_row = reader.get(Customer, survivor_id)
        assert survivor_row.archived_at == archived_at
        assert survivor_row.state is CustomerState.PENDIENTE
        assert reader.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert len(_audits(reader, "customer.state_derived", survivor_id)) == 0


def test_merge_archived_closed_survivor_reopens_state_only_with_authorization(
    migrated_db,
):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        survivor = _seed_customer(
            session, state=CustomerState.FINALIZADO, archived_at=archived_at
        )
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _seed_case(session, customer=loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                expected_survivor_id=survivor_id,
            )
        session.rollback()

    with SessionLocal() as session:
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="merge_new_cycle_confirmed",
            operation="customers.merge",
            approved_customer_id=survivor_id,
        )
        customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
            new_cycle=auth,
        )
        session.commit()

    with SessionLocal() as reader:
        survivor_row = reader.get(Customer, survivor_id)
        assert survivor_row.archived_at == archived_at
        assert survivor_row.state is CustomerState.PENDIENTE
        assert len(_audits(reader, "customer.state_derived", survivor_id)) == 1


def test_merge_closed_survivor_without_incoming_open_work_does_not_reopen_or_audit_state(
    migrated_db,
):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.NUEVO)
        _seed_case(session, customer=loser, status="cerrado")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
        )
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert len(_audits(reader, "customer.state_derived", survivor_id)) == 0
        assert len(_audits(reader, "customer.merged")) == 1


def test_merge_stale_expected_state_authorization_rejected_without_effects(migrated_db):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _seed_case(session, customer=loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        stale_auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.CANCELADO,
            actor="operator1",
            channel="panel",
            reason="merge_new_cycle_confirmed",
            operation="customers.merge",
            approved_customer_id=survivor_id,
        )

        with pytest.raises(customers.NewCycleAuthorizationInvalid):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                expected_survivor_id=survivor_id,
                new_cycle=stale_auth,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert reader.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        assert _audits(reader, "customer.state_derived", survivor_id) == []


# ---------------------------------------------------------------------------
# update_case closing transitions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    ["finalizado", "cancelado", "cerrado", "closed"],
    ids=["finalizado", "cancelado", "cerrado", "closed"],
)
def test_update_case_closing_status_recalculates_with_canonical_set(migrated_db, status):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        customer_id, case_id = customer.id, case.id

        cases.update_case(session, case, status=status, actor="operator1")
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == status
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        assert audits[0].after["state"] == "finalizado"
        assert audits[0].after["closing_case_id"] == case_id


def test_update_case_closing_to_open_on_closed_customer_requires_authorization(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.update_case(session, case, status="abierto", actor="operator1")
        session.rollback()
        assert session.get(Case, case_id).status == "cerrado"
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "cerrado"
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(reader, "customer.state_derived", customer_id) == []

    with SessionLocal() as session:
        auth = customers.NewCycleAuthorization(
            expected_state=CustomerState.FINALIZADO,
            actor="operator1",
            channel="panel",
            reason="case_reopened",
            operation="cases.update",
            approved_customer_id=customer_id,
            relation={"case_id": case_id},
        )
        cases.update_case(
            session,
            session.get(Case, case_id),
            status="abierto",
            actor="operator1",
            new_cycle=auth,
        )
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "abierto"
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        state_audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(state_audits) == 1
        assert state_audits[0].after["channel"] == "panel"
        assert state_audits[0].after["reason"] == "case_reopened"
        assert state_audits[0].after["operation"] == "cases.update"


# ---------------------------------------------------------------------------
# Concurrency: locks serialize close vs create/book in both orders
# ---------------------------------------------------------------------------


def test_concurrent_manual_case_then_close_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    errors: dict[str, BaseException] = {}
    release_create = threading.Event()
    creator = _spawn_parked(
        lambda session: cases.create_manual_case(session, customer_id, "reparacion"),
        errors,
        "create",
        release_create,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_create,
    )
    release_create.set()
    _join(creator, "create")
    _only_domain_value_errors(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_close_then_manual_case_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_close,
    )
    _run_second_with_unblock(
        lambda session: cases.create_manual_case(session, customer_id, "reparacion"),
        errors,
        "create",
        release_close,
    )
    release_close.set()
    _join(closer, "close")
    _only_domain_value_errors(errors)
    _assert_no_closed_with_open_work(customer_id)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 0


def test_concurrent_booking_then_close_no_closed_with_booked_visit(migrated_db):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id

    errors: dict[str, BaseException] = {}
    release_book = threading.Event()
    booker = _spawn_parked(
        lambda session: scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=tech_id,
            local_date=slot.date(),
            local_time=slot.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operator1",
        ),
        errors,
        "book",
        release_book,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_book,
    )
    release_book.set()
    _join(booker, "book")
    _only_domain_value_errors(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_close_then_booking_no_closed_with_booked_visit(migrated_db):
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id

    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_close,
    )
    _run_second_with_unblock(
        lambda session: scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=tech_id,
            local_date=slot.date(),
            local_time=slot.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operator1",
        ),
        errors,
        "book",
        release_close,
    )
    release_close.set()
    _join(closer, "close")
    _only_domain_value_errors(errors)
    _assert_no_closed_with_open_work(customer_id)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 0


# ---------------------------------------------------------------------------
# Transactional request_id idempotency and panel confirmation challenges
# ---------------------------------------------------------------------------


def _run_concurrently(operations):
    barrier = threading.Barrier(len(operations))
    results: list[object] = [None] * len(operations)
    errors: list[BaseException | None] = [None] * len(operations)

    def worker(index, operation):
        try:
            barrier.wait(timeout=10)
            with SessionLocal() as session:
                results[index] = operation(session)
                session.commit()
        except BaseException as exc:
            errors[index] = exc

    threads = [
        threading.Thread(target=worker, args=(index, operation))
        for index, operation in enumerate(operations)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive(), "concurrent operation did not finish"
    return results, errors


def test_simultaneous_same_request_id_manual_case_creates_one_case_and_audit(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        session.commit()
        customer_id = customer.id

    request_id = f"req-{uuid4().hex[:12]}"

    def operation(session):
        return cases.create_manual_case(
            session,
            customer_id,
            "reparacion",
            summary="manual",
            actor="operator1",
            actor_id=7,
            operation="cases.create",
            request_id=request_id,
            confirm_new_cycle=False,
        ).id

    results, errors = _run_concurrently([operation, operation])
    assert errors == [None, None]
    assert results[0] == results[1]

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        created = _audits(reader, "case.created")
        assert len(created) == 1
        request_meta = created[0].after["request"]
        assert request_meta["request_id"] == request_id
        assert request_meta["actor_id"] == "7"
        assert request_meta["operation"] == "cases.create"
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1
        events = reader.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "case.created")
        ).all()
        assert len(events) == 1


def test_simultaneous_same_request_id_booking_creates_one_appointment_and_audit(migrated_db):
    slot = (datetime.now(timezone.utc) + timedelta(days=4)).replace(
        hour=11, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        case = _seed_case(session, customer=customer, status="abierto")
        technician = _user(session, role="tecnico")
        session.commit()
        customer_id, case_id, tech_id = customer.id, case.id, technician.id
    request_id = f"req-{uuid4().hex[:12]}"

    def operation(session):
        return scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=tech_id,
            local_date=slot.date(),
            local_time=slot.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operator1",
            actor_id=7,
            operation="appointments.book",
            request_id=request_id,
        ).id

    results, errors = _run_concurrently([operation, operation])
    assert errors == [None, None]
    assert results[0] == results[1]

    with SessionLocal() as reader:
        assert _count(reader, Appointment, Appointment.customer_id == customer_id) == 1
        booked = _audits(reader, "appointment.booked")
        assert len(booked) == 1
        assert booked[0].after["request"]["request_id"] == request_id
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1


def test_request_id_incompatible_args_raises_request_id_reused(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        session.commit()
        customer_id = customer.id
        request_id = f"req-{uuid4().hex[:12]}"

        case = cases.create_manual_case(
            session, customer_id, "reparacion", summary="manual",
            actor="operator1", actor_id=7, operation="cases.create",
            request_id=request_id,
        )
        session.commit()
        case_id = case.id

        with pytest.raises(customers.RequestIdReusedError):
            cases.create_manual_case(
                session, customer_id, "otra-cosa", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        assert len(_audits(reader, "case.created")) == 1
        assert reader.get(Case, case_id) is not None


def test_update_case_priority_is_part_of_the_request_id_digest(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        case_id = case.id
        request_id = f"req-{uuid4().hex[:12]}"

        updated = cases.update_case(
            session,
            case,
            priority="alta",
            actor="operator1",
            actor_id=7,
            operation="cases.update",
            request_id=request_id,
        )
        assert updated.id == case_id
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).priority == "alta"
        audits_after_first = len(_audits(reader, "case.updated"))

    with SessionLocal() as session:
        replayed = cases.update_case(
            session,
            session.get(Case, case_id),
            priority="alta",
            actor="operator1",
            actor_id=7,
            operation="cases.update",
            request_id=request_id,
        )
        assert replayed.id == case_id
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).priority == "alta"
        assert len(_audits(reader, "case.updated")) == audits_after_first

    with SessionLocal() as session:
        with pytest.raises(customers.RequestIdReusedError):
            cases.update_case(
                session,
                session.get(Case, case_id),
                priority="baja",
                actor="operator1",
                actor_id=7,
                operation="cases.update",
                request_id=request_id,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).priority == "alta"
        assert len(_audits(reader, "case.updated")) == audits_after_first


def test_request_id_prompt_incompatible_args_raises_request_id_reused(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id
        request_id = f"req-{uuid4().hex[:12]}"

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(
                session, customer_id, "reparacion", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id, confirm_new_cycle=False,
            )
        session.commit()

        with pytest.raises(customers.RequestIdReusedError):
            cases.create_manual_case(
                session, customer_id, "otra-cosa", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id, confirm_new_cycle=False,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert len(_audits(reader, CHALLENGE_ACTION, customer_id)) == 1


def test_confirmation_rejection_then_confirmed_retry_same_request_id_succeeds_and_replays(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id
        request_id = f"req-{uuid4().hex[:12]}"

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(
                session, customer_id, "reparacion", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id, confirm_new_cycle=False,
            )
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        challenge = _audits(reader, CHALLENGE_ACTION, customer_id)
        assert len(challenge) == 1
        assert challenge[0].after["challenge"]["state"] == "finalizado"
        assert challenge[0].after["challenge"]["operation"] == "cases.create"

    with SessionLocal() as session:
        case = cases.create_manual_case(
            session, customer_id, "reparacion", summary="manual",
            actor="operator1", actor_id=7, operation="cases.create",
            request_id=request_id, confirm_new_cycle=True,
        )
        session.commit()
        case_id = case.id

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        created = _audits(reader, "case.created")
        assert len(created) == 1
        assert created[0].after["request"]["request_id"] == request_id
        state_audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(state_audits) == 1
        assert state_audits[0].after["channel"] == "panel"
        assert state_audits[0].after["reason"] == "operator_confirmed_new_cycle"
        assert len(_audits(reader, CHALLENGE_ACTION, customer_id)) == 1

    with SessionLocal() as session:
        replayed = cases.create_manual_case(
            session, customer_id, "reparacion", summary="manual",
            actor="operator1", actor_id=7, operation="cases.create",
            request_id=request_id, confirm_new_cycle=True,
        )
        session.commit()
        assert replayed.id == case_id

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        assert len(_audits(reader, "case.created")) == 1
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1
        assert len(_audits(reader, CHALLENGE_ACTION, customer_id)) == 1


def test_confirmation_retry_without_request_id_is_rejected_on_closed_customer(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(
                session,
                customer_id,
                "reparacion",
                actor="operator1",
                actor_id=7,
                operation="cases.create",
                request_id=None,
                confirm_new_cycle=True,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        assert _audits(reader, CHALLENGE_ACTION, customer_id) == []


def test_stale_confirmation_challenge_is_refreshed_and_requires_new_confirmation(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        customer_id = customer.id
        request_id = f"req-{uuid4().hex[:12]}"

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(
                session, customer_id, "reparacion", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id, confirm_new_cycle=False,
            )
        session.commit()

    # Closed customer moves to another closed state before the operator confirms.
    with SessionLocal() as session:
        customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.CANCELADO,
            actor="operator2",
        )
        session.commit()

    with SessionLocal() as session:
        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.create_manual_case(
                session, customer_id, "reparacion", summary="manual",
                actor="operator1", actor_id=7, operation="cases.create",
                request_id=request_id, confirm_new_cycle=True,
            )
        session.commit()

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []
        challenges = _audits(reader, CHALLENGE_ACTION, customer_id)
        assert [entry.after["challenge"]["state"] for entry in challenges] == [
            "finalizado", "cancelado"
        ]

    with SessionLocal() as session:
        case = cases.create_manual_case(
            session, customer_id, "reparacion", summary="manual",
            actor="operator1", actor_id=7, operation="cases.create",
            request_id=request_id, confirm_new_cycle=True,
        )
        session.commit()
        assert case.customer_id == customer_id

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1


def test_merge_panel_merge_confirmation_rejects_stale_resolution_then_reopens_with_valid_challenge(
    migrated_db,
):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _seed_case(session, customer=loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        request_id = f"req-{uuid4().hex[:12]}"

        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                actor_id=7,
                operation="customers.merge",
                request_id=request_id,
                confirm_new_cycle=False,
                expected_survivor_id=survivor_id,
            )
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert reader.get(Customer, loser_id).merged_into_customer_id is None
        challenges = _audits(reader, CHALLENGE_ACTION)
        assert len(challenges) == 1
        challenge = challenges[0].after["challenge"]
        assert challenge["resolution"]["survivor_id"] == survivor_id
        assert challenge["open_work"]["has_open_work"] is True

    # A different open work arrives on the loser before confirmation: stale challenge.
    with SessionLocal() as session:
        loser = session.get(Customer, loser_id)
        _seed_case(session, customer=loser, status="abierto", service="caldera")
        session.commit()

    with SessionLocal() as session:
        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                actor_id=7,
                operation="customers.merge",
                request_id=request_id,
                confirm_new_cycle=True,
                expected_survivor_id=survivor_id,
            )
        session.commit()

    with SessionLocal() as reader:
        assert _count(reader, AuditLog, AuditLog.action == "customer.merged") == 0
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        challenges = _audits(reader, CHALLENGE_ACTION)
        assert len(challenges) == 2
        assert len(challenges[-1].after["challenge"]["open_work"]["open_cases"]) == 2

    with SessionLocal() as session:
        survivor = customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            actor_id=7,
            operation="customers.merge",
            request_id=request_id,
            confirm_new_cycle=True,
            expected_survivor_id=survivor_id,
        )
        session.commit()
        assert survivor.id == survivor_id

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.PENDIENTE
        assert reader.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert len(_audits(reader, "customer.merged")) == 1
        state_audits = _audits(reader, "customer.state_derived", survivor_id)
        assert len(state_audits) == 1
        assert state_audits[0].after["channel"] == "panel"
        assert state_audits[0].after["reason"] == "operator_confirmed_merge_new_cycle"
        assert state_audits[0].after["relation"]["survivor_id"] == survivor_id
        _assert_no_closed_with_open_work(survivor_id)


# ---------------------------------------------------------------------------
# Automatic classification still reopens via explicit authorization
# ---------------------------------------------------------------------------


def test_classified_new_need_reopens_closed_customer_via_explicit_authorization(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id = (
            customer.id, conversation.id, old_case.id
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone="+56900000000",
        window=[{"id": 1, "direction": "inbound", "msg_type": "text", "text": "mi calefont no enciende"}],
    )
    with SessionLocal() as session:
        classify_intent._store_classification(
            session,
            state,
            {"service": "calefont", "priority": "alta", "status": "abierto"},
        )
        session.commit()

    with SessionLocal() as reader:
        customer_row = reader.get(Customer, customer_id)
        assert customer_row.state is CustomerState.PENDIENTE
        rows = list(
            reader.scalars(
                select(Case).where(Case.customer_id == customer_id).order_by(Case.id)
            )
        )
        assert len(rows) == 2
        assert rows[0].id == old_case_id and rows[0].status == "cerrado"
        assert rows[1].status == "abierto"
        state_audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(state_audits) == 1
        audit = state_audits[0]
        assert audit.actor == "system"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "pendiente"
        assert audit.after["channel"] == "auto_new_need"
        assert audit.after["reason"] == "classified_new_need"
        assert audit.after["operation"] == "whatsapp.classify_intent"
        assert audit.after["relation"] == {"case_id": rows[1].id}


# ---------------------------------------------------------------------------
# update_case reopening contract (L9): rollback, concurrency, non-reopen edits
# ---------------------------------------------------------------------------


def test_forced_failure_after_reopen_update_rolls_back_case_customer_and_audits(
    migrated_db, monkeypatch
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id
        original_closed_at = session.get(Case, case_id).closed_at
        assert original_closed_at is not None
        request_id = f"req-{uuid4().hex[:12]}"
        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.update_case(
                session,
                session.get(Case, case_id),
                status="abierto",
                actor="operator1",
                actor_id=7,
                operation="panel.cases.update",
                request_id=request_id,
                confirm_new_cycle=False,
            )
        session.commit()

    with SessionLocal() as session:
        original_publish = cases.publish_event

        def fail_after_work(*args, **kwargs):
            raise RuntimeError("forced failure after reopen update")

        monkeypatch.setattr(cases, "publish_event", fail_after_work)
        with pytest.raises(RuntimeError, match="forced failure after reopen update"):
            cases.update_case(
                session,
                session.get(Case, case_id),
                status="abierto",
                actor="operator1",
                actor_id=7,
                operation="panel.cases.update",
                request_id=request_id,
                confirm_new_cycle=True,
            )
        session.rollback()
        monkeypatch.setattr(cases, "publish_event", original_publish)

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at == original_closed_at
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(reader, "case.updated") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []
        assert len(_audits(reader, CHALLENGE_ACTION, customer_id)) == 1


def test_concurrent_case_reopen_then_manual_customer_close_rejects_close(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

    errors: dict[str, BaseException] = {}
    release_reopen = threading.Event()
    reopener = _spawn_parked(
        lambda session: cases.update_case(
            session, session.get(Case, case_id), status="abierto", actor="operator1"
        ),
        errors,
        "reopen",
        release_reopen,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_reopen,
    )
    release_reopen.set()
    _join(reopener, "reopen")
    _only_domain_value_errors(errors)
    assert "close" in errors

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE


def test_concurrent_manual_customer_close_then_case_reopen_requires_confirmation(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        ),
        errors,
        "close",
        release_close,
    )
    _run_second_with_unblock(
        lambda session: cases.update_case(
            session, session.get(Case, case_id), status="abierto", actor="operator1"
        ),
        errors,
        "reopen",
        release_close,
    )
    release_close.set()
    _join(closer, "close")
    _only_domain_value_errors(errors)
    assert isinstance(errors.get("reopen"), customers.NewCycleConfirmationRequired)

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(reader, "case.updated") == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_concurrent_confirmed_case_reopens_distinct_request_ids_do_not_duplicate(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id
    request_ids = (
        f"req-{uuid4().hex[:12]}",
        f"req-{uuid4().hex[:12]}",
    )
    for request_id in request_ids:
        with SessionLocal() as session:
            with pytest.raises(customers.NewCycleConfirmationRequired):
                cases.update_case(
                    session,
                    session.get(Case, case_id),
                    status="abierto",
                    actor="operator1",
                    actor_id=7,
                    operation="panel.cases.update",
                    request_id=request_id,
                    confirm_new_cycle=False,
                )
            session.commit()

    def operation(request_id):
        def run(session):
            return cases.update_case(
                session,
                session.get(Case, case_id),
                status="abierto",
                actor="operator1",
                actor_id=7,
                operation="panel.cases.update",
                request_id=request_id,
                confirm_new_cycle=True,
            ).id

        return run

    results, errors = _run_concurrently(
        [operation(request_ids[0]), operation(request_ids[1])]
    )
    assert errors == [None, None]
    assert results == [case_id, case_id]

    with SessionLocal() as reader:
        assert _count(reader, Case, Case.customer_id == customer_id) == 1
        case = reader.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        updates = _audits(reader, "case.updated", case_id)
        reopen_audits = [
            entry for entry in updates if (entry.after or {}).get("reopen") is True
        ]
        assert len(reopen_audits) == 1
        assert reopen_audits[0].after["channel"] == "panel"
        assert reopen_audits[0].after["reason"] == "operator_confirmed_new_cycle"
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1
        assert len(_audits(reader, CHALLENGE_ACTION, customer_id)) == 2


def test_update_case_non_reopening_edits_on_closed_customer_do_not_audit_state_derived(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

        cases.update_case(session, session.get(Case, case_id), amount=500, actor="operator1")
        cases.update_case(
            session, session.get(Case, case_id), responsible_id=None, actor="operator1"
        )
        cases.update_case(
            session, session.get(Case, case_id), status="finalizado", actor="operator1"
        )
        session.commit()

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "finalizado"
        assert case.closed_at is not None
        assert case.amount == 500
        assert case.responsible_id is None
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert len(_audits(reader, "case.updated", case_id)) == 3
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_start_case_evaluation_locks_customer_then_case(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        customer_id, case_id = customer.id, case.id

    seen: list[str] = []

    def listen(conn, cursor, statement, parameters, context, executemany):
        low = statement.lower()
        if "for update" not in low:
            return
        for table in ("customers", "cases"):
            if f"from {table}" in low and table not in seen:
                seen.append(table)

    event.listen(engine, "before_cursor_execute", listen)
    try:
        with SessionLocal() as session:
            cases.start_case_evaluation(
                session, session.get(Case, case_id), actor="operator1"
            )
            session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", listen)

    assert seen == ["customers", "cases"]
    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.evaluation_started_by == "operator1"
        assert reader.get(Customer, customer_id).state is CustomerState.EN_EVALUACION


def test_merge_rejects_concurrent_tombstone_even_with_pending_local_edit(migrated_db):
    with SessionLocal() as session:
        first = _seed_customer(session, state=CustomerState.PENDIENTE)
        second = _seed_customer(session, state=CustomerState.PENDIENTE)
        third = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        first_id, second_id, third_id = first.id, second.id, third.id

    with SessionLocal() as session:
        first = session.get(Customer, first_id)
        second = session.get(Customer, second_id)
        assert second.merged_into_customer_id is None

        with SessionLocal() as concurrent:
            customers.merge_customers(
                concurrent,
                concurrent.get(Customer, second_id),
                concurrent.get(Customer, third_id),
                actor="operator2",
                expected_survivor_id=third_id,
            )
            concurrent.commit()

        # A pending in-memory edit must not disable the locked refresh of the pair.
        first.name = "pending local edit"
        with pytest.raises(ValueError, match="tombstone"):
            customers.merge_customers(
                session,
                first,
                second,
                actor="operator1",
                expected_survivor_id=first_id,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, first_id).merged_into_customer_id is None
        assert reader.get(Customer, second_id).merged_into_customer_id == third_id
        assert len(_audits(reader, "customer.merged")) == 1


def test_merge_request_id_replay_binds_new_cycle_authorization(migrated_db):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _seed_case(session, customer=loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    request_id = f"merge-replay-{uuid4().hex}"
    authorization = customers.NewCycleAuthorization(
        expected_state=CustomerState.FINALIZADO,
        actor="operator1",
        channel="panel",
        reason="merge_new_cycle_confirmed",
        operation="customers.merge",
        approved_customer_id=survivor_id,
    )
    with SessionLocal() as session:
        merged = customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
            new_cycle=authorization,
            request_id=request_id,
            actor_id="operator1",
        )
        session.commit()
        assert merged.id == survivor_id

    with SessionLocal() as session:
        replay = customers.merge_customers(
            session,
            session.get(Customer, survivor_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=survivor_id,
            new_cycle=authorization,
            request_id=request_id,
            actor_id="operator1",
        )
        session.commit()
        assert replay.id == survivor_id

    different_authorization = customers.NewCycleAuthorization(
        expected_state=CustomerState.FINALIZADO,
        actor="operator1",
        channel="panel",
        reason="merge_new_cycle_confirmed_other",
        operation="customers.merge",
        approved_customer_id=survivor_id,
    )
    with SessionLocal() as session:
        with pytest.raises(customers.RequestIdReusedError):
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operator1",
                expected_survivor_id=survivor_id,
                new_cycle=different_authorization,
                request_id=request_id,
                actor_id="operator1",
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert len(_audits(reader, "customer.merged")) == 1
        state_audits = _audits(reader, "customer.state_derived", survivor_id)
        assert len(state_audits) == 1
        assert state_audits[0].after["reason"] == "merge_new_cycle_confirmed"


# ---------------------------------------------------------------------------
# Single-row and multi-row locks: refresh after lock, re-apply pending edits
# ---------------------------------------------------------------------------


def test_lock_customer_refreshes_concurrent_close_and_preserves_pending_edit(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    with SessionLocal() as session:
        stale = session.get(Customer, customer_id)
        assert stale.state is CustomerState.PENDIENTE
        stale.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.set_customer_state(
                concurrent,
                concurrent.get(Customer, customer_id),
                CustomerState.FINALIZADO,
                actor="operator2",
            )
            concurrent.commit()

        locked = customers.lock_customer(session, customer_id)
        assert locked is not None
        assert locked.state is CustomerState.FINALIZADO
        assert locked.name == "pending local name"
        session.commit()

    with SessionLocal() as reader:
        row = reader.get(Customer, customer_id)
        assert row.state is CustomerState.FINALIZADO
        assert row.name == "pending local name"


def test_lock_customer_refreshes_concurrent_archive_and_manual_case_refuses(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    with SessionLocal() as session:
        stale = session.get(Customer, customer_id)
        stale.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.archive_customer(
                concurrent, concurrent.get(Customer, customer_id), actor="operator2"
            )
            concurrent.commit()

        with pytest.raises(customers.CustomerArchivedError):
            cases.create_manual_case(
                session,
                customer_id,
                "reparacion",
                actor="operator1",
                confirm_new_cycle=True,
                request_id=f"req-{uuid4().hex}",
            )
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Customer, customer_id)
        assert row.archived_at is not None
        assert row.name == "Cliente Dominio F2"
        assert _count(reader, Case, Case.customer_id == customer_id) == 0
        assert _audits(reader, "case.created") == []


def test_lock_customer_refreshes_concurrent_merge_tombstone_and_paths_reject(migrated_db):
    with SessionLocal() as session:
        victim = _seed_customer(session, state=CustomerState.PENDIENTE)
        survivor = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        victim_id, survivor_id = victim.id, survivor.id

    with SessionLocal() as session:
        stale_victim = session.get(Customer, victim_id)
        stale_survivor = session.get(Customer, survivor_id)
        stale_victim.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.merge_customers(
                concurrent,
                concurrent.get(Customer, victim_id),
                concurrent.get(Customer, survivor_id),
                actor="operator2",
                expected_survivor_id=survivor_id,
            )
            concurrent.commit()

        locked = customers.lock_customer(session, victim_id)
        assert locked is not None
        assert locked.merged_into_customer_id == survivor_id
        assert locked.archived_at is not None
        assert locked.name == "pending local name"

        with pytest.raises(ValueError, match="tombstone"):
            customers.merge_customers(
                session,
                stale_victim,
                stale_survivor,
                actor="operator1",
                expected_survivor_id=survivor_id,
            )
        with pytest.raises(customers.CustomerArchivedError):
            cases.create_manual_case(session, victim_id, "reparacion", actor="operator1")
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Customer, victim_id)
        assert row.merged_into_customer_id == survivor_id
        assert row.name == "Cliente Dominio F2"
        assert _count(reader, Case, Case.customer_id == victim_id) == 0
        assert len(_audits(reader, "customer.merged")) == 1


def test_lock_customers_refreshes_other_row_and_preserves_dirty_row_pending_edit(
    migrated_db,
):
    with SessionLocal() as session:
        dirty = _seed_customer(session, state=CustomerState.PENDIENTE)
        other = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        dirty_id, other_id = dirty.id, other.id

    with SessionLocal() as session:
        dirty_row = session.get(Customer, dirty_id)
        session.get(Customer, other_id)
        dirty_row.name = "pending local name"
        with SessionLocal() as concurrent:
            concurrent_dirty = concurrent.get(Customer, dirty_id)
            concurrent_dirty.email = "dirty-concurrent@example.com"
            concurrent_other = concurrent.get(Customer, other_id)
            concurrent_other.state = CustomerState.FINALIZADO
            concurrent_other.email = "other-concurrent@example.com"
            concurrent.commit()

        locked = customers.lock_customers(session, (other_id, dirty_id))
        assert set(locked) == {dirty_id, other_id}
        assert locked[dirty_id].name == "pending local name"
        assert locked[dirty_id].email == "dirty-concurrent@example.com"
        assert locked[other_id].state is CustomerState.FINALIZADO
        assert locked[other_id].email == "other-concurrent@example.com"
        session.commit()

    with SessionLocal() as reader:
        dirty_row = reader.get(Customer, dirty_id)
        assert dirty_row.name == "pending local name"
        assert dirty_row.email == "dirty-concurrent@example.com"
        other_row = reader.get(Customer, other_id)
        assert other_row.state is CustomerState.FINALIZADO
        assert other_row.email == "other-concurrent@example.com"


def test_lock_customer_pending_value_wins_same_attribute_conflict_and_refreshes_rest(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    with SessionLocal() as session:
        stale = session.get(Customer, customer_id)
        stale.name = "local pending wins"
        with SessionLocal() as concurrent:
            row = concurrent.get(Customer, customer_id)
            row.name = "concurrent committed"
            row.email = "concurrent@example.com"
            concurrent.commit()

        locked = customers.lock_customer(session, customer_id)
        assert locked is not None
        assert locked.name == "local pending wins"
        assert locked.email == "concurrent@example.com"
        session.commit()

    with SessionLocal() as reader:
        row = reader.get(Customer, customer_id)
        assert row.name == "local pending wins"
        assert row.email == "concurrent@example.com"


def test_lock_case_refreshes_concurrent_close_and_reopen_preserving_pending_edit(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        customer_id, case_id = customer.id, case.id

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        case.summary = "pending local summary"
        with SessionLocal() as concurrent:
            cases.update_case(
                concurrent,
                concurrent.get(Case, case_id),
                status="cerrado",
                actor="operator2",
            )
            concurrent.commit()

        locked = cases.lock_case(session, case_id)
        assert locked is not None
        assert locked.status == "cerrado"
        assert locked.closed_at is not None
        assert locked.summary == "pending local summary"
        with pytest.raises(cases.CaseValidationError, match="only open cases"):
            cases.start_case_evaluation(session, locked, actor="operator1")
        session.commit()

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.summary == "pending local summary"
        assert case.evaluation_started_at is None

    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        case.summary = "pending reopened summary"
        with SessionLocal() as concurrent:
            cases.update_case(
                concurrent,
                concurrent.get(Case, case_id),
                status="abierto",
                actor="operator2",
            )
            concurrent.commit()

        locked = cases.lock_case(session, case_id)
        assert locked is not None
        assert locked.status == "abierto"
        assert locked.closed_at is None
        assert locked.summary == "pending reopened summary"
        session.commit()

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert case.summary == "pending reopened summary"


def test_rollback_after_lock_with_reapply_leaves_db_unchanged(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        customer_id, case_id = customer.id, case.id

    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        case = session.get(Case, case_id)
        customer.name = "rolled back name"
        case.summary = "rolled back summary"
        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).email = "committed@example.com"
            concurrent.get(Case, case_id).amount = 500
            concurrent.commit()

        locked_customer = customers.lock_customer(session, customer_id)
        locked_case = cases.lock_case(session, case_id)
        assert locked_customer.name == "rolled back name"
        assert locked_customer.email == "committed@example.com"
        assert locked_case.summary == "rolled back summary"
        assert locked_case.amount == 500
        session.rollback()

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.name == "Cliente Dominio F2"
        assert customer.email == "committed@example.com"
        case = reader.get(Case, case_id)
        assert case.summary is None
        assert case.amount == 500


def test_concurrent_closed_or_archived_state_with_pending_edit_never_authorizes_active(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    with SessionLocal() as session:
        stale = session.get(Customer, customer_id)
        stale.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.archive_customer(
                concurrent, concurrent.get(Customer, customer_id), actor="operator2"
            )
            concurrent.commit()

        locked = cases.lock_customer(session, customer_id)
        assert locked is not None
        assert locked.archived_at is not None
        assert locked.name == "pending local name"
        with pytest.raises(customers.CustomerArchivedError):
            customers.authorize_closed_customer_work(locked, operation="cases.create")
        session.rollback()

    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    with SessionLocal() as session:
        stale = session.get(Customer, customer_id)
        stale.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.set_customer_state(
                concurrent,
                concurrent.get(Customer, customer_id),
                CustomerState.FINALIZADO,
                actor="operator2",
            )
            concurrent.commit()

        locked = customers.lock_customer(session, customer_id)
        assert locked is not None
        assert locked.state is CustomerState.FINALIZADO
        assert locked.name == "pending local name"
        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.authorize_closed_customer_work(locked, operation="cases.create")
        session.rollback()

    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        customer_id, case_id = customer.id, case.id

    with SessionLocal() as session:
        stale_customer = session.get(Customer, customer_id)
        stale_case = session.get(Case, case_id)
        stale_customer.name = "pending local name"
        with SessionLocal() as concurrent:
            customers.set_customer_state(
                concurrent,
                concurrent.get(Customer, customer_id),
                CustomerState.FINALIZADO,
                actor="operator2",
            )
            concurrent.commit()

        with pytest.raises(customers.NewCycleConfirmationRequired):
            cases.update_case(session, stale_case, status="abierto", actor="operator1")
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "cerrado"
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _count(reader, Case, Case.customer_id == customer_id) == 1


def test_merge_challenge_digest_binds_expected_survivor_resolution(migrated_db):
    with SessionLocal() as session:
        first = _seed_customer(session, state=CustomerState.FINALIZADO)
        second = _seed_customer(session, state=CustomerState.FINALIZADO)
        _seed_case(session, customer=first, status="abierto")
        _seed_case(session, customer=second, status="abierto")
        session.commit()
        first_id, second_id = first.id, second.id

    request_id = f"merge-resolution-{uuid4().hex}"
    with SessionLocal() as session:
        with pytest.raises(customers.NewCycleConfirmationRequired):
            customers.merge_customers(
                session,
                session.get(Customer, first_id),
                session.get(Customer, second_id),
                actor="operator1",
                actor_id=7,
                operation="customers.merge",
                request_id=request_id,
                confirm_new_cycle=False,
                expected_survivor_id=first_id,
            )
        session.commit()

    with SessionLocal() as session:
        with pytest.raises(customers.RequestIdReusedError):
            customers.merge_customers(
                session,
                session.get(Customer, first_id),
                session.get(Customer, second_id),
                actor="operator1",
                actor_id=7,
                operation="customers.merge",
                request_id=request_id,
                confirm_new_cycle=True,
                expected_survivor_id=second_id,
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, first_id).merged_into_customer_id is None
        assert reader.get(Customer, second_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        challenges = _audits(reader, CHALLENGE_ACTION)
        assert len(challenges) == 1
        assert challenges[0].after["challenge"]["resolution"]["survivor_id"] == first_id


def test_merge_customers_refreshes_pair_and_preserves_each_pending_local_edit(
    migrated_db,
):
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.PENDIENTE)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        survivor = session.get(Customer, survivor_id)
        loser = session.get(Customer, loser_id)
        survivor.name = "pending survivor name"
        loser.name = "pending loser name"
        with SessionLocal() as concurrent:
            concurrent.get(Customer, survivor_id).email = "survivor-concurrent@example.com"
            concurrent.get(Customer, loser_id).email = "loser-concurrent@example.com"
            concurrent.commit()

        merged = customers.merge_customers(
            session,
            survivor,
            loser,
            actor="operator1",
            expected_survivor_id=survivor_id,
        )
        assert merged.id == survivor_id
        assert merged.name == "pending survivor name"
        assert merged.email == "survivor-concurrent@example.com"
        session.commit()

    with SessionLocal() as reader:
        survivor_row = reader.get(Customer, survivor_id)
        loser_row = reader.get(Customer, loser_id)
        assert survivor_row.name == "pending survivor name"
        assert survivor_row.email == "survivor-concurrent@example.com"
        assert loser_row.name == "pending loser name"
        assert loser_row.email == "loser-concurrent@example.com"
        assert loser_row.merged_into_customer_id == survivor_id
