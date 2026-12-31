"""F2 reproductions over real PostgreSQL: sequential invariants, automatic paths, races.

Covers the approved F2 rules (S1, S2, S5, S6, S7, S8) as failing tests against current
code. Concurrency reproductions use two independent SessionLocal sessions synchronized
with Events and deterministic flush-before-commit parking, with bounded joins and
lock-wait probes so the suite cannot hang.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.chat.nodes.booking import booking
from app.chat.nodes.emergency import emergency
from app.chat.nodes.handoff import handoff
from app.chat.state import ConversationState as ChatConversationState
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
    InternalChatMessage,
    InternalChatThread,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import cases, customers, scheduling
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config
from app.services.settings import set_setting

SCOPE = {"thread_id": 1, "proyecto": "default"}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin", active=True) -> User:
    user = User(
        username=f"f2-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
        active=active,
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(
    session,
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived_at: datetime | None = None,
) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().int % 10**8:08d}",
        name="Cliente F2",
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
    emergency: bool = False,
    notified_at: datetime | None = None,
) -> Case:
    closing = status in {"cerrado", "closed", "finalizado", "cancelado"}
    case = Case(
        customer_id=customer.id,
        conversation_id=conversation_id,
        service=service,
        status=status,
        emergency=emergency,
        closed_at=datetime.now(timezone.utc) if closing else None,
        notified_at=notified_at,
    )
    session.add(case)
    session.flush()
    return case


def _seed_conversation(session, *, customer: Customer, **kwargs) -> Conversation:
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        **kwargs,
    )
    session.add(conversation)
    session.flush()
    return conversation


def _approve(session, tool, arguments, *, actor) -> dict:
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=actor.role.value,
        scope=SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor) -> dict:
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=actor.role.value,
        owner_id=actor.id,
        trusted_thread_id=SCOPE["thread_id"],
        proyecto=SCOPE["proyecto"],
    )


def _audits(session, action: str, entity_id: str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _open_case_count(session, customer_id: int) -> int:
    return session.scalar(
        select(func.count(Case.id)).where(
            Case.customer_id == customer_id, cases.case_is_open_expr()
        )
    ) or 0


def _booked_visit_count(session, customer_id: int) -> int:
    return session.scalar(
        select(func.count(Appointment.id)).where(
            Appointment.customer_id == customer_id,
            Appointment.status == AppointmentStatus.BOOKED,
        )
    ) or 0


def _assert_no_closed_with_open_work(customer_id: int) -> None:
    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer is not None
        open_cases = _open_case_count(reader, customer_id)
        booked_visits = _booked_visit_count(reader, customer_id)
        assert not (
            customer.state in customers.CLOSED_CUSTOMER_STATES
            and (open_cases or booked_visits)
        ), (
            f"inconsistent customer {customer_id}: state={customer.state.value}, "
            f"open_cases={open_cases}, booked_visits={booked_visits}"
        )


def _assert_only_domain_rejections(errors: dict[str, BaseException]) -> None:
    for key, error in errors.items():
        assert isinstance(error, ValueError), f"{key} raised {type(error).__name__}: {error}"


def _wait_for_lock_or_finish(
    pid_box: dict[str, int],
    pid_ready,
    finished,
    *,
    timeout: float = 10.0,
) -> str:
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


# ---------------------------------------------------------------------------
# Sequential rules (S1/S2/S5/S8)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
    ids=["finalizado", "postventa", "cancelado"],
)
def test_assistant_cases_create_closed_customer_uses_single_approval_effect_and_reopens(
    migrated_db, state
):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=state)
        session.commit()
        customer_id, actor_username = customer.id, actor.username
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}
        approval = _approve(session, "cases.create", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"] == {
            "customer": {"id": customer_id, "archived": False, "state": state.value}
        }
        effects = approval["execution_context"]["effects"]
        assert effects["entity"] == "case"
        assert effects["operation"] == "create"
        assert effects["new_cycle"] is True
        assert effects["new_cycle_message"] == (
            f"El cliente está {state.value}. Para crear este caso se iniciará "
            "un nuevo ciclo de atención. ¿Confirmás ambas acciones?"
        )

        result = _run(session, "cases.create", arguments, approval, actor=actor)
        session.commit()
        case_id = result["result"]["id"]

    with SessionLocal() as reader:
        assert _open_case_count(reader, customer_id) == 1
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        created = _audits(reader, "case.created", str(case_id))
        assert len(created) == 1
        assert created[0].actor == actor_username
        assert created[0].after["channel"] == "assistant_approval"
        assert created[0].after["reason"] == "assistant_approved_new_cycle"
        assert created[0].after["operation"] == "assistant.cases.create"
        derived = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(derived) == 1
        audit = derived[0]
        assert audit.actor == actor_username
        assert audit.before == {"state": state.value}
        assert audit.after["state"] == "pendiente"
        assert audit.after["channel"] == "assistant_approval"
        assert audit.after["reason"] == "assistant_approved_new_cycle"
        assert audit.after["operation"] == "assistant.cases.create"
        assert audit.after["relation"]["case_id"] == case_id


def test_assistant_cases_create_rejects_already_archived_customer_without_effect(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, archived_at=archived_at)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}

        with pytest.raises(ToolValidationError, match="unarchive.*new proposal"):
            _approve(session, "cases.create", arguments, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert customer.state is CustomerState.NUEVO
        assert customer.archived_at is not None
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []


@pytest.mark.parametrize(
    "status",
    ["finalizado", "cancelado"],
    ids=["finalizado", "cancelado"],
)
def test_update_case_closing_status_recalculates_customer_state(migrated_db, status):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        customer_id, case_id = customer.id, case.id

        cases.update_case(session, case, status=status, actor="operador")
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == status
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        audits = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(audits) == 1
        assert audits[0].after["state"] == "finalizado"
        assert audits[0].after["closing_case_id"] == case_id


@pytest.mark.parametrize("kind", ["case", "visit"], ids=["open_case", "booked_visit"])
def test_merge_closed_survivor_does_not_inherit_open_work(migrated_db, kind):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        if kind == "case":
            _seed_case(session, customer=loser, status="abierto")
        else:
            technician = _user(session, role="tecnico")
            loser_case = _seed_case(session, customer=loser, status="cerrado")
            start = now + timedelta(days=3)
            session.add(
                Appointment(
                    customer_id=loser.id,
                    case_id=loser_case.id,
                    service="reparacion",
                    technician_id=technician.id,
                    local_start=start.replace(tzinfo=None),
                    timezone="UTC",
                    starts_at=start,
                    ends_at=start + timedelta(hours=1),
                    duration_minutes=60,
                    status=AppointmentStatus.BOOKED,
                )
            )
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id

    with SessionLocal() as session:
        try:
            customers.merge_customers(
                session,
                session.get(Customer, survivor_id),
                session.get(Customer, loser_id),
                actor="operador",
                expected_survivor_id=survivor_id,
            )
            session.commit()
        except ValueError:
            session.rollback()

    with SessionLocal() as reader:
        survivor_row = reader.get(Customer, survivor_id)
        work = customers.customer_unresolved_work(reader, survivor_id)
        assert not (
            survivor_row.state in customers.CLOSED_CUSTOMER_STATES
            and (work["open_cases"] or work["booked_visits"])
        ), "merge left a closed survivor with open work"


# ---------------------------------------------------------------------------
# Automatic paths (S3/S6) and pinned inbound evidence
# ---------------------------------------------------------------------------


def test_emergency_on_closed_customer_does_not_leave_closed_with_open_case(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="cerrado",
            notified_at=now,
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": "hay una fuga de gas en la cocina",
            }
        ],
    )
    emergency(state)

    _assert_no_closed_with_open_work(customer_id)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = list(
            reader.scalars(select(Case).where(Case.customer_id == customer_id).order_by(Case.id))
        )
        assert [row.id for row in rows] == [old_case_id]
        assert rows[0].status == "escalado"
        assert rows[0].emergency is True
        audits = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "system"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "pendiente"
        assert audit.after["channel"] == "auto_emergency"
        assert audit.after["reason"] == "emergency_case"
        assert audit.after["operation"] == "chat.emergency"
        assert audit.after["relation"] == {"case_id": old_case_id}

    emergency(state)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert len(list(reader.scalars(select(Case).where(Case.customer_id == customer_id)))) == 1
        assert len(_audits(reader, "customer.state_derived", str(customer_id))) == 1


def test_handoff_on_closed_customer_does_not_leave_closed_with_open_case(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen"
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="cerrado",
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
        escalate_reason="persona",
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": "quiero hablar con una persona",
            }
        ],
    )
    handoff(state)

    _assert_no_closed_with_open_work(customer_id)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = list(
            reader.scalars(select(Case).where(Case.customer_id == customer_id).order_by(Case.id))
        )
        assert [row.id for row in rows] == [old_case_id]
        assert rows[0].status == "escalado"
        assert rows[0].bundle["escalate_reason"] == "persona"
        audits = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "rule"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "pendiente"
        assert audit.after["channel"] == "auto_handoff"
        assert audit.after["reason"] == "handoff_case"
        assert audit.after["operation"] == "chat.handoff"
        assert audit.after["relation"] == {"case_id": old_case_id}

    handoff(state)
    with SessionLocal() as reader:
        assert len(list(reader.scalars(select(Case).where(Case.customer_id == customer_id)))) == 1
        assert len(_audits(reader, "customer.state_derived", str(customer_id))) == 1


def test_chat_booking_on_closed_customer_does_not_leave_closed_with_booked_visit(
    migrated_db,
):
    now = datetime.now(timezone.utc)
    slot_start = (now + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="cerrado",
            service="Visita técnica",
        )
        technician = _user(session, role="tecnico")
        # F3 U5 (S4): the offered technician must be active and configured.
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=slot_start,
            ends_at=slot_start + timedelta(hours=3),
        )
        slot = {
            "technician_id": technician.id,
            "date": slot_start.date().isoformat(),
            "time": slot_start.time().isoformat(),
        }
        offer = {
            "slots": [slot],
            "universe": [slot],
            "shown": 1,
            "created_at": now.isoformat(),
            "attempts": 0,
        }
        conversation.captured_data = {"_booking_offer": offer}
        set_setting(session, "hours.timezone", "UTC")
        session.commit()
        customer_id, conversation_id, case_id, phone = (
            customer.id,
            conversation.id,
            case.id,
            customer.phone_e164,
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": "1",
            }
        ],
    )
    booking(state)

    _assert_no_closed_with_open_work(customer_id)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.AGENDADO
        appointments = list(
            reader.scalars(select(Appointment).where(Appointment.customer_id == customer_id))
        )
        assert len(appointments) == 1
        appointment = appointments[0]
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.case_id == case_id
        audits = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == "agendado"
        assert audit.after["channel"] == "auto_chat_booking"
        assert audit.after["reason"] == "chat_confirmed_new_visit"
        assert audit.after["operation"] == "chat.booking"
        assert audit.after["relation"] == {
            "appointment_id": appointment.id,
            "case_id": case_id,
        }

    booking(state)
    with SessionLocal() as reader:
        assert len(list(reader.scalars(select(Appointment).where(Appointment.customer_id == customer_id)))) == 1
        assert len(_audits(reader, "customer.state_derived", str(customer_id))) == 1


def test_pinned_inbound_contact_keeps_archived_without_reopening_closed_cycle(migrated_db):
    """F3 U9 / D-1 replaces the F2 auto-unarchive pin: no implicit reactivation."""
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        customer = _seed_customer(
            session, state=CustomerState.FINALIZADO, archived_at=archived_at
        )
        session.commit()
        customer_id, phone = customer.id, customer.phone_e164

    with SessionLocal() as session:
        returned = customers.get_or_create_customer(session, phone)
        session.commit()
        assert returned.id == customer_id

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.archived_at == archived_at
        assert customer.state is CustomerState.FINALIZADO
        assert _audits(reader, "customer.auto_unarchived", str(customer_id)) == []
        assert _audits(reader, "customer.state_change", str(customer_id)) == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []


def test_pinned_closed_inbound_new_need_creates_new_case_and_reopens(
    migrated_db, mock_openai_chat
):
    from app.chat.graph import run_conversation

    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="cerrado",
        )
        message = Message(
            wamid=f"wamid.f2.{uuid4().hex[:10]}",
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="mi calefont no enciende",
            status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        customer_id, conversation_id, old_case_id, message_id = (
            customer.id,
            conversation.id,
            old_case.id,
            message.id,
        )

    with SessionLocal() as session:
        run_conversation(session, session.get(Message, message_id))
        session.commit()

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.archived_at is None
        assert customer.state is CustomerState.PENDIENTE
        assert reader.get(Case, old_case_id).status == "cerrado"
        rows = list(
            reader.scalars(
                select(Case)
                .where(Case.customer_id == customer_id)
                .order_by(Case.id)
            )
        )
        assert len(rows) == 2
        assert rows[1].conversation_id == conversation_id
        assert cases.case_is_open(rows[1])
        assert len(_audits(reader, "customer.state_derived", str(customer_id))) == 1


# ---------------------------------------------------------------------------
# Concurrency races (S7): real PostgreSQL, two independent sessions
# ---------------------------------------------------------------------------


def test_concurrent_manual_case_creation_then_manual_close_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id

    errors: dict[str, BaseException] = {}
    release_creation = threading.Event()
    creator = _spawn_parked(
        lambda session: cases.create_manual_case(session, customer_id, "reparacion"),
        errors,
        "create",
        release_creation,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operador",
        ),
        errors,
        "close",
        release_creation,
    )
    release_creation.set()
    _join(creator, "create")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_manual_close_then_manual_case_creation_no_closed_open_state(migrated_db):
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
            actor="operador",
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
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_booking_then_manual_close_no_closed_with_booked_visit(migrated_db):
    now = datetime.now(timezone.utc)
    slot_start = (now + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.AGENDADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=slot_start,
            ends_at=slot_start + timedelta(hours=3),
        )
        session.commit()
        customer_id, case_id, technician_id = customer.id, case.id, technician.id

    errors: dict[str, BaseException] = {}
    release_booking = threading.Event()
    booker = _spawn_parked(
        lambda session: scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=technician_id,
            local_date=slot_start.date(),
            local_time=slot_start.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operador",
        ),
        errors,
        "book",
        release_booking,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operador",
        ),
        errors,
        "close",
        release_booking,
    )
    release_booking.set()
    _join(booker, "book")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_manual_close_then_booking_no_closed_with_booked_visit(migrated_db):
    now = datetime.now(timezone.utc)
    slot_start = (now + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.AGENDADO)
        case = _seed_case(session, customer=customer, status="cerrado")
        technician = _user(session, role="tecnico")
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=slot_start,
            ends_at=slot_start + timedelta(hours=3),
        )
        session.commit()
        customer_id, case_id, technician_id = customer.id, case.id, technician.id

    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operador",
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
            technician_id=technician_id,
            local_date=slot_start.date(),
            local_time=slot_start.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operador",
        ),
        errors,
        "book",
        release_close,
    )
    release_close.set()
    _join(closer, "close")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_panel_case_then_assistant_close_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        actor_id, customer_id = actor.id, customer.id
        arguments = {"customer_id": customer_id, "state": "finalizado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

    errors: dict[str, BaseException] = {}
    release_create = threading.Event()
    creator = _spawn_parked(
        lambda session: cases.create_manual_case(session, customer_id, "reparacion"),
        errors,
        "create",
        release_create,
    )
    _run_second_with_unblock(
        lambda session: _run(
            session,
            "customers.set_state",
            arguments,
            approval,
            actor=session.get(User, actor_id),
        ),
        errors,
        "assistant_close",
        release_create,
    )
    release_create.set()
    _join(creator, "create")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_assistant_close_then_panel_case_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        actor_id, customer_id = actor.id, customer.id
        arguments = {"customer_id": customer_id, "state": "finalizado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: _run(
            session,
            "customers.set_state",
            arguments,
            approval,
            actor=session.get(User, actor_id),
        ),
        errors,
        "assistant_close",
        release_close,
    )
    _run_second_with_unblock(
        lambda session: cases.create_manual_case(session, customer_id, "reparacion"),
        errors,
        "create",
        release_close,
    )
    release_close.set()
    _join(closer, "assistant_close")
    _assert_only_domain_rejections(errors)
    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0


def test_concurrent_chat_handoff_then_manual_close_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        conversation = _seed_conversation(session, customer=customer)
        session.commit()
        customer_id, conversation_id, phone = (
            customer.id,
            conversation.id,
            customer.phone_e164,
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
    )
    errors: dict[str, BaseException] = {}
    release_handoff = threading.Event()
    handoff_thread = _spawn_parked(
        lambda session: cases.create_handoff_case(
            session, state, summary_text="resumen", reason="persona"
        ),
        errors,
        "handoff",
        release_handoff,
    )
    _run_second_with_unblock(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operador",
        ),
        errors,
        "close",
        release_handoff,
    )
    release_handoff.set()
    _join(handoff_thread, "handoff")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


def test_concurrent_manual_close_then_chat_handoff_no_closed_open_state(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        conversation = _seed_conversation(session, customer=customer)
        session.commit()
        customer_id, conversation_id, phone = (
            customer.id,
            conversation.id,
            customer.phone_e164,
        )

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
    )
    errors: dict[str, BaseException] = {}
    release_close = threading.Event()
    closer = _spawn_parked(
        lambda session: customers.set_customer_state(
            session,
            session.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="operador",
        ),
        errors,
        "close",
        release_close,
    )
    _run_second_with_unblock(
        lambda session: cases.create_handoff_case(
            session, state, summary_text="resumen", reason="persona"
        ),
        errors,
        "handoff",
        release_close,
    )
    release_close.set()
    _join(closer, "close")
    _assert_only_domain_rejections(errors)
    _assert_no_closed_with_open_work(customer_id)


@pytest.mark.parametrize("kind", ["case", "booking"], ids=["case", "booking"])
def test_concurrent_archive_then_work_creation_creates_no_work_on_archived_customer(
    migrated_db, kind
):
    now = datetime.now(timezone.utc)
    slot_start = (now + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    with SessionLocal() as session:
        if kind == "case":
            customer = _seed_customer(session, state=CustomerState.PENDIENTE)
            case = None
            technician = None
        else:
            customer = _seed_customer(session, state=CustomerState.AGENDADO)
            case = _seed_case(session, customer=customer, status="cerrado")
            technician = _user(session, role="tecnico")
            scheduling.add_availability(
                session,
                technician_id=technician.id,
                starts_at=slot_start,
                ends_at=slot_start + timedelta(hours=3),
            )
        session.commit()
        customer_id = customer.id
        case_id = case.id if case is not None else None
        technician_id = technician.id if technician is not None else None

    errors: dict[str, BaseException] = {}
    release_archive = threading.Event()
    archiver = _spawn_parked(
        lambda session: customers.archive_customer(
            session, session.get(Customer, customer_id), actor="operador"
        ),
        errors,
        "archive",
        release_archive,
    )
    if kind == "case":
        operation = lambda session: cases.create_manual_case(
            session, customer_id, "reparacion"
        )
    else:
        operation = lambda session: scheduling.book(
            session,
            service="reparacion",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=technician_id,
            local_date=slot_start.date(),
            local_time=slot_start.time(),
            timezone_name="UTC",
            duration_minutes=60,
            actor="operador",
        )
    _run_second_with_unblock(operation, errors, "work", release_archive)
    release_archive.set()
    _join(archiver, "archive")
    _assert_only_domain_rejections(errors)

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.archived_at is not None
        assert _open_case_count(reader, customer_id) == 0
        assert _booked_visit_count(reader, customer_id) == 0


# ---------------------------------------------------------------------------
# Approval stale after state change (S5/S6/S7)
# ---------------------------------------------------------------------------


class _ResponderCompletions:
    def __init__(self, text="Listo."):
        self.text = text

    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        return [
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))]
            )
        ]


def test_approve_plan_cases_create_rejects_customer_finalized_after_approval(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=_ResponderCompletions())
        ),
    )
    run_id = f"f2-stale-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        customer_id = customer.id
        plan = {
            "kind": "tool",
            "tool": "cases.create",
            "arguments": {
                "customer_id": customer_id,
                "service": "reparacion",
                "summary": "manual",
            },
            "summary": "Crear caso",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=admin.id, proyecto="default", active_run_id=run_id
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        inputs = execution_context_inputs(
            session,
            plan["tool"],
            plan["arguments"],
            actor=admin,
            actor_role="admin",
            scope=scope,
        )
        approval = issue_approval(plan, context=inputs)
        thread.current_plan = plan
        thread.assistant_state = {
            "stage": "approval_pending",
            "execution_status": "pending",
            "approval": approval,
            "actor_role": "admin",
            "tool_results": [],
            "tool_steps": 0,
            "live": {
                "run_id": run_id,
                "stage": "approval_pending",
                "status": "approval_pending",
            },
        }
        session.add(
            InternalChatMessage(
                thread_id=thread.id,
                author="admin",
                content="creá el caso",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()
        thread_id, admin_id, token = thread.id, admin.id, approval["token"]

    with SessionLocal() as closer:
        customers.set_customer_state(
            closer,
            closer.get(Customer, customer_id),
            CustomerState.FINALIZADO,
            actor="closer",
        )
        closer.commit()

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()

        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(select(func.count(InternalChatMessage.id))) == 1
        assert _audits(session, "internal_chat.execution_started") == []
    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 0
        assert customer.state is CustomerState.FINALIZADO
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []
