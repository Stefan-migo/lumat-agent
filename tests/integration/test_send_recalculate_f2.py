"""F2 R1 — recalculate_customer_state concurrency on both send.py call paths.

Real PostgreSQL, two independent sessions and deterministic synchronization:
- the recalc session is parked by a SQLAlchemy before_flush hook between its
  read/derivation and its write flush while the concurrent writer runs;
- when the fix holds the Customer row lock the writer can no longer commit
  first: a pg_stat_activity lock-wait probe observes it waiting on the lock,
  then the recalc commits and the writer proceeds against refreshed state.

Covers both call paths:
- A: accepted-reply recalc inside `deliver_message`;
- B: `deliver_outbound` recalc in the caller's session.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session as OrmSession

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    CustomerState,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import cases, customers, scheduling, send


def _phone() -> str:
    return f"+569{uuid4().int % 10**8:08d}"


def _user(session, *, role: str = "operador") -> User:
    user = User(
        username=f"send-f2-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _customer(
    session,
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived_at: datetime | None = None,
) -> Customer:
    customer = Customer(
        phone_e164=_phone(),
        name="Cliente send F2",
        state=state,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _case(
    session,
    *,
    customer: Customer,
    status: str = "cerrado",
    service: str = "reparacion",
) -> Case:
    closing = status in cases.CLOSING_CASE_STATUSES
    case = Case(
        customer_id=customer.id,
        service=service,
        status=status,
        closed_at=datetime.now(timezone.utc) if closing else None,
    )
    session.add(case)
    session.flush()
    return case


def _conversation(session, *, customer: Customer) -> Conversation:
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        state=ConversationState.HUMAN,
    )
    session.add(conversation)
    session.flush()
    session.add(
        Message(
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="hola",
            status=MessageStatus.PROCESSED,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
    )
    session.flush()
    return conversation


def _outbound_message(session, *, conversation: Conversation, text_value: str = "respuesta") -> Message:
    message = Message(
        conversation_id=conversation.id,
        direction=MessageDirection.OUTBOUND,
        msg_type=MessageType.TEXT,
        text=text_value,
        status=MessageStatus.PROCESSED,
    )
    session.add(message)
    session.flush()
    return message


def _seed(
    session,
    *,
    state: CustomerState,
    closed_case: bool = True,
) -> tuple[int, int, int, int | None]:
    customer = _customer(session, state=state)
    case = _case(session, customer=customer, status="cerrado") if closed_case else None
    conversation = _conversation(session, customer=customer)
    message = _outbound_message(session, conversation=conversation)
    session.commit()
    return customer.id, case.id if case else None, conversation.id, message.id


def _state_derived_audits(session, customer_id: int) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action == "customer.state_derived",
                AuditLog.entity_id == str(customer_id),
            )
            .order_by(AuditLog.id)
        ).all()
    )


def _closed_with_open_work(session, customer_id: int) -> bool:
    customer = session.get(Customer, customer_id)
    assert customer is not None
    work = customers.customer_unresolved_work(session, customer_id)
    return bool(
        customer.state in customers.CLOSED_CUSTOMER_STATES
        and (work["open_cases"] or work["booked_visits"])
    )


def _customer_lock_held(customer_id: int) -> bool:
    try:
        with SessionLocal() as probe:
            probe.scalar(
                select(Customer.id)
                .where(Customer.id == customer_id)
                .with_for_update(nowait=True)
            )
            probe.rollback()
        return False
    except OperationalError:
        return True


def _wait_for_lock_wait_or_finish(pid: int, finished: threading.Event, *, timeout: float = 10.0) -> str:
    """Busy lock-wait probe (no sleeps): wait_event_type == Lock while blocked."""
    deadline = time.monotonic() + timeout
    with SessionLocal() as observer:
        while True:
            if finished.is_set():
                return "completed"
            wait_type = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
            if wait_type == "Lock":
                return "blocked"
            if time.monotonic() >= deadline:
                raise AssertionError(
                    "timed out observing the concurrent writer lock state "
                    f"(finished={finished.is_set()}, wait_event_type={wait_type!r})"
                )


@contextmanager
def _park_state_derived(customer_id: int, thread_name: str, parked: threading.Event, release: threading.Event):
    def handler(session, _flush_context, _instances):
        if threading.current_thread().name != thread_name:
            return
        if session.info.get("parked_state_derived"):
            return
        if any(
            isinstance(obj, AuditLog)
            and obj.action == "customer.state_derived"
            and obj.entity_id == str(customer_id)
            for obj in session.new
        ):
            session.info["parked_state_derived"] = True
            parked.set()
            if not release.wait(timeout=15):
                raise RuntimeError("state-derived recalculation was not released")

    event.listen(OrmSession, "before_flush", handler)
    try:
        yield
    finally:
        event.remove(OrmSession, "before_flush", handler)


def _run_recalc_race(*, path: str, customer_id: int, conversation_id: int, message_id: int, writer_op):
    """Run a send recalc path concurrently with `writer_op` at the stale-read point.

    Before the fix (no Customer lock): the recalc parks before its flush, the writer
    commits, then the recalc resumes and overwrites the newer committed state.
    After the fix: the recalc already holds the Customer row lock when parked; the
    writer is observed waiting on that lock, then serializes after the recalc commit.
    """
    thread_name = f"recalc-{path}-{uuid4().hex[:8]}"
    parked = threading.Event()
    release = threading.Event()
    recalc_result: dict = {}

    def recalc():
        try:
            if path == "A":
                recalc_result["value"] = send.deliver_message(message_id)
            else:
                with SessionLocal() as session:
                    recalc_result["value"] = send.deliver_outbound(session, conversation_id)
                    session.commit()
        except BaseException as exc:  # pragma: no cover - asserted below
            recalc_result["error"] = exc

    with _park_state_derived(customer_id, thread_name, parked, release):
        recalc_thread = threading.Thread(target=recalc, name=thread_name, daemon=True)
        recalc_thread.start()
        assert parked.wait(timeout=10), "recalc did not reach its state-derived flush"

        lock_held = _customer_lock_held(customer_id)
        writer_result: dict = {"error": None}
        if lock_held:
            pid_ready = threading.Event()
            writer_finished = threading.Event()
            pid_box: dict[str, int] = {}

            def writer():
                with SessionLocal() as session:
                    try:
                        pid_box["pid"] = session.execute(
                            text("SELECT pg_backend_pid()")
                        ).scalar_one()
                        pid_ready.set()
                        writer_op(session)
                        session.commit()
                    except BaseException as exc:
                        session.rollback()
                        writer_result["error"] = exc
                    finally:
                        writer_finished.set()

            writer_thread = threading.Thread(
                target=writer, name=f"writer-{path}-{uuid4().hex[:8]}", daemon=True
            )
            writer_thread.start()
            assert pid_ready.wait(timeout=10), "concurrent writer did not start"
            state = _wait_for_lock_wait_or_finish(pid_box["pid"], writer_finished)
            assert state == "blocked", f"writer did not wait on the customer lock: {state}"
            release.set()
            recalc_thread.join(timeout=15)
            assert not recalc_thread.is_alive(), "recalc thread did not finish after release"
            writer_thread.join(timeout=15)
            assert not writer_thread.is_alive(), "writer thread did not finish after release"
        else:
            # Pre-fix: the writer commits while the recalc is parked before flush.
            with SessionLocal() as session:
                try:
                    writer_op(session)
                    session.commit()
                except BaseException as exc:
                    session.rollback()
                    writer_result["error"] = exc
            release.set()
            recalc_thread.join(timeout=15)
            assert not recalc_thread.is_alive(), "recalc thread did not finish after release"

        assert "error" not in recalc_result, recalc_result.get("error")
        return lock_held, writer_result["error"]


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_does_not_overwrite_concurrent_customer_finalize(migrated_db, monkeypatch, path):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        # Accepted reply with no cases: recalc derives CONTACTADO.
        customer_id, _case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.NUEVO, closed_case=False
        )

    def writer(session):
        customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operator1",
        )

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    assert error is None
    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO, (
            f"stale recalc overwrote concurrent FINALIZADO (lock_held={lock_held})"
        )
        assert not _closed_with_open_work(reader, customer_id)


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_does_not_overwrite_concurrent_customer_cancel(migrated_db, monkeypatch, path):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        # Closed latest case: recalc derives FINALIZADO.
        customer_id, _case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )

    def writer(session):
        customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.CANCELADO,
            actor="operator1",
        )

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    assert error is None
    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.CANCELADO, (
            f"stale recalc overwrote concurrent CANCELADO (lock_held={lock_held})"
        )
        assert not _closed_with_open_work(reader, customer_id)


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_vs_manual_case_never_leaves_closed_customer_with_open_case(
    migrated_db, monkeypatch, path
):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        customer_id, _case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )

    def writer(session):
        cases.create_manual_case(session, customer_id, "reparacion", actor="operator1")

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    with SessionLocal() as reader:
        if lock_held:
            assert isinstance(error, customers.NewCycleConfirmationRequired)
            assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        else:
            assert error is None
        assert not _closed_with_open_work(reader, customer_id), (
            f"closed customer with open case (lock_held={lock_held})"
        )


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_vs_booking_never_leaves_closed_customer_with_booked_visit(
    migrated_db, monkeypatch, path
):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    slot = (datetime.now(timezone.utc) + timedelta(days=5)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer_id, case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )
        technician = _user(session, role="tecnico")
        session.commit()
        technician_id = technician.id

    def writer(session):
        scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=technician_id,
            local_date=slot.date(),
            local_time=slot.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operator1",
        )

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    with SessionLocal() as reader:
        if lock_held:
            assert isinstance(error, customers.NewCycleConfirmationRequired)
            assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        else:
            assert error is None
        assert not _closed_with_open_work(reader, customer_id), (
            f"closed customer with booked visit (lock_held={lock_held})"
        )


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_vs_case_reopen_never_leaves_closed_customer_with_open_case(
    migrated_db, monkeypatch, path
):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        customer_id, case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )

    def writer(session):
        cases.update_case(
            session,
            session.get(Case, case_id),
            status="abierto",
            actor="operator1",
        )

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    with SessionLocal() as reader:
        if lock_held:
            assert isinstance(error, customers.NewCycleConfirmationRequired)
            assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
            assert reader.get(Case, case_id).status == "cerrado"
        else:
            assert error is None
        assert not _closed_with_open_work(reader, customer_id), (
            f"closed customer with reopened open case (lock_held={lock_held})"
        )


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_vs_merge_never_leaves_closed_survivor_with_open_case(
    migrated_db, monkeypatch, path
):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        customer_id, _case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )
        loser = _customer(session, state=CustomerState.NUEVO)
        _case(session, customer=loser, status="abierto")
        session.commit()
        loser_id = loser.id

    def writer(session):
        customers.merge_customers(
            session,
            session.get(Customer, customer_id),
            session.get(Customer, loser_id),
            actor="operator1",
            expected_survivor_id=customer_id,
        )

    lock_held, error = _run_recalc_race(
        path=path,
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_id=message_id,
        writer_op=writer,
    )
    with SessionLocal() as reader:
        if lock_held:
            assert isinstance(error, customers.NewCycleConfirmationRequired)
            assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
            assert reader.get(Customer, loser_id).merged_into_customer_id is None
        else:
            assert error is None
        assert not _closed_with_open_work(reader, customer_id), (
            f"closed survivor with merged open case (lock_held={lock_held})"
        )


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_concurrent_with_confirmed_explicit_reopen_stays_consistent(
    migrated_db, monkeypatch, path
):
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        customer_id, case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.FINALIZADO
        )

    authorization = customers.NewCycleAuthorization(
        expected_state=CustomerState.FINALIZADO,
        actor="operator1",
        channel="panel",
        reason="case_reopened",
        operation="cases.update",
        approved_customer_id=customer_id,
        relation={"case_id": case_id},
    )
    start = threading.Event()
    results: dict = {"recalc_error": None, "writer_error": None}

    def recalc():
        start.wait(timeout=10)
        try:
            if path == "A":
                send.deliver_message(message_id)
            else:
                with SessionLocal() as session:
                    send.deliver_outbound(session, conversation_id)
                    session.commit()
        except BaseException as exc:  # pragma: no cover - asserted below
            results["recalc_error"] = exc

    def writer():
        start.wait(timeout=10)
        try:
            with SessionLocal() as session:
                cases.update_case(
                    session,
                    session.get(Case, case_id),
                    status="abierto",
                    actor="operator1",
                    new_cycle=authorization,
                    operation="cases.update",
                )
                session.commit()
        except BaseException as exc:  # pragma: no cover - asserted below
            results["writer_error"] = exc

    recalc_thread = threading.Thread(target=recalc, name=f"recalc-reopen-{path}", daemon=True)
    writer_thread = threading.Thread(target=writer, name=f"writer-reopen-{path}", daemon=True)
    recalc_thread.start()
    writer_thread.start()
    start.set()
    recalc_thread.join(timeout=15)
    writer_thread.join(timeout=15)
    assert not recalc_thread.is_alive() and not writer_thread.is_alive()
    assert results["recalc_error"] is None, results["recalc_error"]
    assert results["writer_error"] is None, results["writer_error"]

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "abierto"
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert not _closed_with_open_work(reader, customer_id)
        audits = _state_derived_audits(reader, customer_id)
        assert len(audits) == 1
        assert audits[0].after["channel"] == "panel"
        assert audits[0].after["reason"] == "case_reopened"
        assert audits[0].after["operation"] == "cases.update"


@pytest.mark.parametrize("path", ["A", "B"])
def test_accepted_reply_recalc_finalizes_customer_without_open_work(
    migrated_db, monkeypatch, path
):
    """Regression: normal accepted-reply recalc still finalizes a closed-case customer."""
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    with SessionLocal() as session:
        customer_id, case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.PENDIENTE
        )

    if path == "A":
        delivered = send.deliver_message(message_id)
        assert delivered.wamid is not None
        assert delivered.delivered_at is not None
        assert delivered.delivery_status is send.DeliveryStatus.SENT
    else:
        with SessionLocal() as session:
            assert send.deliver_outbound(session, conversation_id) == 1
            session.commit()
        with SessionLocal() as reader:
            delivered = reader.get(Message, message_id)
            assert delivered.wamid is not None
            assert delivered.delivered_at is not None

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO
        audits = _state_derived_audits(reader, customer_id)
        assert len(audits) == 1
        assert audits[0].after["state"] == "finalizado"
        assert audits[0].after["closing_case_id"] == case_id
        assert not _closed_with_open_work(reader, customer_id)


@pytest.mark.parametrize("path", ["A", "B"])
def test_recalc_acquires_customer_lock_only_after_provider_send(
    migrated_db, monkeypatch, path
):
    with SessionLocal() as session:
        customer_id, _case_id, conversation_id, message_id = _seed(
            session, state=CustomerState.NUEVO, closed_case=False
        )

    observed: list[bool] = []

    def provider(phone, text_body):
        observed.append(_customer_lock_held(customer_id))
        return f"wamid.{uuid4().hex}"

    monkeypatch.setattr(send, "send_text", provider)
    if path == "A":
        send.deliver_message(message_id)
    else:
        with SessionLocal() as session:
            assert send.deliver_outbound(session, conversation_id) == 1
            session.commit()

    assert observed == [False], "customer lock must never be held during provider I/O"
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.CONTACTADO
        assert len(_state_derived_audits(reader, customer_id)) == 1


@pytest.mark.parametrize("path", ["A", "B"])
def test_accepted_reply_recalc_derives_agendado_with_booked_visit(
    migrated_db, monkeypatch, path
):
    """Regression: open booked visit keeps the customer AGENDADO (no total count drift)."""
    monkeypatch.setattr(send, "send_text", lambda phone, text: f"wamid.{uuid4().hex}")
    start_at = (datetime.now(timezone.utc) + timedelta(days=6)).replace(
        hour=11, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _customer(session, state=CustomerState.PENDIENTE)
        case = _case(session, customer=customer, status="cerrado")
        conversation = _conversation(session, customer=customer)
        message = _outbound_message(session, conversation=conversation)
        technician = _user(session, role="tecnico")
        session.add(
            Appointment(
                service="reparacion",
                customer_id=customer.id,
                case_id=case.id,
                technician_id=technician.id,
                local_start=start_at.replace(tzinfo=None),
                timezone="UTC",
                starts_at=start_at,
                ends_at=start_at + timedelta(hours=1),
                duration_minutes=60,
                status=AppointmentStatus.BOOKED,
            )
        )
        session.commit()
        customer_id, conversation_id, message_id = customer.id, conversation.id, message.id

    if path == "A":
        send.deliver_message(message_id)
    else:
        with SessionLocal() as session:
            assert send.deliver_outbound(session, conversation_id) == 1
            session.commit()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.AGENDADO
        assert not _closed_with_open_work(reader, customer_id)
        assert reader.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.action == "customer.state_derived",
                AuditLog.entity_id == str(customer_id),
            )
        ) == 1
