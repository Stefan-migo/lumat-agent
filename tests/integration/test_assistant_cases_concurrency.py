"""Two-session concurrency coverage for the six approved case writes (T1/S1).

Each test approves a case write in session A, lets an independent session B commit an
incompatible change, and then executes the approved tool in session A while its identity
map still holds the approval-time objects. The write must be rejected as stale with no
business effect, and session A must observe B's committed state.
"""

from datetime import datetime, timezone
import re
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text

from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal, engine
from app.models import AuditLog, Case, Customer, CustomerState, User, UserRole
from app.services import cases, customers
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE_PRECONDITIONS = "^preconditions are no longer satisfied$"


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin", username=None, active=True) -> User:
    user = User(
        username=username or f"case-concurrency-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
        active=active,
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(session, *, state=CustomerState.NUEVO) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}",
        name="Cliente Concurrencia",
        state=state,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_case(
    session,
    *,
    customer,
    status="abierto",
    priority="media",
    emergency=False,
    amount=None,
    summary="resumen",
    service="reparacion",
    archived_at=None,
    acknowledged_at=None,
    ack_by=None,
    evaluation_started_at=None,
    evaluation_started_by=None,
) -> Case:
    case = Case(
        conversation_id=None,
        customer_id=customer.id,
        service=service,
        summary=summary,
        status=status,
        priority=priority,
        emergency=emergency,
        amount=amount,
        archived_at=archived_at,
        acknowledged_at=acknowledged_at,
        ack_by=ack_by,
        evaluation_started_at=evaluation_started_at,
        evaluation_started_by=evaluation_started_by,
    )
    session.add(case)
    session.flush()
    return case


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


# ---------------------------------------------------------------------------
# S1 — one stale-approval concurrency case per approved write
# ---------------------------------------------------------------------------


def test_cases_update_rejects_concurrent_change_and_refreshes_stale_case_object(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="abierto", priority="media")
        session.commit()
        case_id = case.id
        arguments = {"case_id": case_id, "status": "pendiente", "priority": "alta"}
        approval = _approve(session, "cases.update", arguments, actor=actor)

        # Session A's identity map holds the approval-time case object.
        stale_case = session.get(Case, case_id)
        assert (stale_case.status, stale_case.priority) == ("abierto", "media")

        with SessionLocal() as concurrent:
            row = concurrent.get(Case, case_id)
            row.status = "escalado"
            row.priority = "urgente"
            concurrent.commit()

        assert session.get(Case, case_id) is stale_case
        assert (stale_case.status, stale_case.priority) == ("abierto", "media")

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority) == ("escalado", "urgente")
        assert _audits(reader, "case.updated", str(case_id)) == []


def test_cases_archive_rejects_concurrent_reopen_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()
        case_id = case.id
        arguments = {"case_id": case_id}
        approval = _approve(session, "cases.archive", arguments, actor=actor)

        with SessionLocal() as concurrent:
            row = concurrent.get(Case, case_id)
            row.status = "abierto"
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.archive", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.status == "abierto"
        assert row.archived_at is None
        assert _audits(reader, "case.archived", str(case_id)) == []


def test_cases_unarchive_rejects_concurrent_unarchive_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        case = _seed_case(
            session,
            customer=customer,
            status="cerrado",
            archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        session.commit()
        case_id = case.id
        arguments = {"case_id": case_id}
        approval = _approve(session, "cases.unarchive", arguments, actor=actor)

        with SessionLocal() as concurrent:
            row = concurrent.get(Case, case_id)
            row.archived_at = None
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.unarchive", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.archived_at is None
        assert _audits(reader, "case.unarchived", str(case_id)) == []


def test_cases_ack_rejects_concurrent_acknowledgement_without_effect(migrated_db):
    concurrent_ack_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="escalado", emergency=True)
        session.commit()
        case_id = case.id
        arguments = {"case_id": case_id}
        approval = _approve(session, "cases.ack", arguments, actor=actor)

        with SessionLocal() as concurrent:
            row = concurrent.get(Case, case_id)
            row.acknowledged_at = concurrent_ack_at
            row.ack_by = "concurrent-operator"
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.ack", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.acknowledged_at == concurrent_ack_at
        assert row.ack_by == "concurrent-operator"
        assert _audits(reader, "case.acknowledged", str(case_id)) == []


def test_cases_start_evaluation_rejects_concurrent_start_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        case_id = case.id
        arguments = {"case_id": case_id}
        approval = _approve(session, "cases.start_evaluation", arguments, actor=actor)

        with SessionLocal() as concurrent:
            row = concurrent.get(Case, case_id)
            cases.start_case_evaluation(concurrent, row, actor="concurrent-operator")
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.start_evaluation", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.evaluation_started_at is not None
        assert row.evaluation_started_by == "concurrent-operator"
        audits = _audits(reader, "case.evaluation_started", str(case_id))
        assert [(audit.actor, audit.after["evaluation_started_by"]) for audit in audits] == [
            ("concurrent-operator", "concurrent-operator")
        ]
        assert reader.get(Customer, row.customer_id).state is CustomerState.EN_EVALUACION


def test_cases_start_evaluation_rejects_case_moved_by_concurrent_customer_merge(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        loser = _seed_customer(session)
        survivor = _seed_customer(session)
        # Give the survivor more activity so the merge deterministically moves the loser's case.
        _seed_case(session, customer=survivor, status="abierto")
        _seed_case(session, customer=survivor, status="abierto")
        moved_case = _seed_case(session, customer=loser, status="abierto")
        session.commit()
        case_id = moved_case.id
        loser_id, survivor_id = loser.id, survivor.id
        arguments = {"case_id": case_id}
        approval = _approve(session, "cases.start_evaluation", arguments, actor=actor)

        with SessionLocal() as concurrent:
            customers.merge_customers(
                concurrent,
                concurrent.get(Customer, loser_id),
                concurrent.get(Customer, survivor_id),
                actor="concurrent-operator",
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.start_evaluation", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.customer_id == survivor_id
        assert row.evaluation_started_at is None
        assert row.evaluation_started_by is None
        assert _audits(reader, "case.evaluation_started", str(case_id)) == []
        assert reader.get(Customer, survivor_id).state is CustomerState.NUEVO


def test_cases_update_rejects_concurrently_deactivated_responsible_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        technician = _user(session, role="tecnico", active=True)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        case_id, technician_id = case.id, technician.id
        arguments = {"case_id": case_id, "responsible_id": technician_id}
        approval = _approve(session, "cases.update", arguments, actor=actor)
        assert session.get(User, technician_id).active is True

        with SessionLocal() as concurrent:
            concurrent.get(User, technician_id).active = False
            concurrent.commit()

        # Session A still sees the active target in its stale identity map.
        assert session.get(User, technician_id).active is True

        with pytest.raises(
            ToolValidationError, match="^responsible user is not eligible for cases$"
        ):
            _run(session, "cases.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).responsible_id is None
        assert _audits(reader, "case.updated", str(case_id)) == []


def test_cases_update_rejects_concurrently_changed_responsible_target_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        technician = _user(session, role="tecnico", active=True, username="original-tech")
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        case_id, technician_id = case.id, technician.id
        arguments = {"case_id": case_id, "responsible_id": technician_id}
        approval = _approve(session, "cases.update", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["responsible_target"] == {
            "id": technician_id,
            "username": "original-tech",
            "role": "tecnico",
            "active": True,
        }

        with SessionLocal() as concurrent:
            concurrent.get(User, technician_id).username = "renamed-tech"
            concurrent.commit()

        assert session.get(User, technician_id).username == "original-tech"

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).responsible_id is None
        assert _audits(reader, "case.updated", str(case_id)) == []


def test_cases_update_rejects_concurrently_changed_responsible_role_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        technician = _user(session, role="tecnico", active=True, username="role-tech")
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()
        case_id, technician_id = case.id, technician.id
        arguments = {"case_id": case_id, "responsible_id": technician_id}
        approval = _approve(session, "cases.update", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["responsible_target"]["role"] == "tecnico"

        with SessionLocal() as concurrent:
            concurrent.get(User, technician_id).role = UserRole.OPERADOR
            concurrent.commit()

        assert session.get(User, technician_id).role is UserRole.TECNICO

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).responsible_id is None
        assert _audits(reader, "case.updated", str(case_id)) == []
        assert reader.get(User, technician_id).role is UserRole.OPERADOR


def _wait_for_lock_wait_or_completion(pid, finished, *, timeout=10) -> str:
    """Wait until the concurrent transaction blocks on a lock or finishes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if finished.is_set():
            return "completed"
        with SessionLocal() as observer:
            wait_type = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
        if wait_type == "Lock":
            return "blocked"
        time.sleep(0.01)
    raise AssertionError("timed out observing the concurrent transaction lock state")


def _run_case_update_race(migrated_db, mutate_target):
    """Pause an approved cases.update before its write while B edits the target user."""
    with SessionLocal() as setup:
        actor = _user(setup, role="operador")
        customer = _seed_customer(setup)
        technician = _user(setup, role="tecnico", active=True)
        case = _seed_case(setup, customer=customer, status="abierto")
        setup.commit()
        actor_id, case_id, technician_id = actor.id, case.id, technician.id
        arguments = {"case_id": case_id, "responsible_id": technician_id}
        approval = _approve(setup, "cases.update", arguments, actor=actor)

    validated = threading.Event()
    allow_write = threading.Event()
    b_ready = threading.Event()
    b_finished = threading.Event()
    errors: dict[str, BaseException] = {}
    b_state: dict[str, int] = {}

    def write_case():
        with SessionLocal() as session:
            def park_before_write(sess, flush_context, instances):
                pending_case_write = (
                    any(isinstance(obj, Case) for obj in sess.dirty)
                    or any(isinstance(obj, AuditLog) for obj in sess.new)
                )
                if not pending_case_write or validated.is_set():
                    return
                validated.set()
                if not allow_write.wait(timeout=15):
                    raise RuntimeError("timed out waiting for case write release")

            event.listen(session, "before_flush", park_before_write)
            try:
                _run(
                    session,
                    "cases.update",
                    arguments,
                    approval,
                    actor=session.get(User, actor_id),
                )
                session.commit()
            except BaseException as exc:
                errors["a"] = exc
            finally:
                event.remove(session, "before_flush", park_before_write)

    def change_technician():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                b_state["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                technician = session.get(User, technician_id)
                mutate_target(technician)
                b_ready.set()
                session.commit()
            except BaseException as exc:
                errors["b"] = exc
                b_ready.set()
            finally:
                b_finished.set()

    thread_a = threading.Thread(target=write_case)
    thread_b = threading.Thread(target=change_technician)
    try:
        thread_a.start()
        assert validated.wait(timeout=10), "case write did not reach the pre-commit pause"
        thread_b.start()
        assert b_ready.wait(timeout=10), "concurrent target change did not start"
        outcome = _wait_for_lock_wait_or_completion(b_state["pid"], b_finished, timeout=10)
        assert outcome == "blocked", (
            "concurrent target change completed before the parked case write committed"
        )
    finally:
        allow_write.set()
        thread_a.join(timeout=15)
        thread_b.join(timeout=15)
    assert not thread_a.is_alive(), "case write thread did not finish"
    assert not thread_b.is_alive(), "concurrent target change thread did not finish"
    assert "a" not in errors, errors.get("a")
    assert "b" not in errors, errors.get("b")

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.responsible_id == technician_id
        audits = _audits(reader, "case.updated", str(case_id))
        assert [audit.after["responsible_id"] for audit in audits] == [technician_id]
        return reader.get(User, technician_id)


def test_cases_update_serializes_with_concurrent_responsible_deactivation(migrated_db):
    def deactivate(technician):
        technician.active = False

    user = _run_case_update_race(migrated_db, deactivate)
    assert user.active is False


@pytest.mark.parametrize("change", ["username", "role"])
def test_cases_update_serializes_with_concurrent_responsible_identity_change(migrated_db, change):
    changed: dict[str, str] = {}

    def mutate(technician):
        if change == "username":
            changed["username"] = f"runtime-renamed-{uuid4().hex[:10]}"
            technician.username = changed["username"]
        else:
            technician.role = UserRole.OPERADOR

    user = _run_case_update_race(migrated_db, mutate)
    if change == "username":
        assert user.username == changed["username"]
    else:
        assert user.role is UserRole.OPERADOR


def _for_update_tables(statements: list[str]) -> list[str]:
    tables: list[str] = []
    for statement in statements:
        low = statement.lower()
        if "for update" not in low:
            continue
        for table in ("customers", "cases", "users"):
            if re.search(rf"\bfrom\s+{table}\b", low) or re.search(
                rf"\bupdate\s+{table}\b", low
            ):
                if table not in tables:
                    tables.append(table)
    return tables


def test_cases_update_locks_customer_case_user_in_order(migrated_db):
    scenarios = [
        ({"responsible_id": True}, ["cases", "users"]),
        (
            {"status": "cerrado", "responsible_id": True},
            ["customers", "cases", "users"],
        ),
    ]
    for fields, expected in scenarios:
        with SessionLocal() as session:
            actor = _user(session, role="operador")
            customer = _seed_customer(session)
            technician = _user(session, role="tecnico", active=True)
            case = _seed_case(session, customer=customer, status="abierto")
            session.commit()
            actor_id, case_id, technician_id = actor.id, case.id, technician.id
            arguments = {"case_id": case_id}
            if "status" in fields:
                arguments["status"] = fields["status"]
            if "responsible_id" in fields:
                arguments["responsible_id"] = technician_id
            approval = _approve(session, "cases.update", arguments, actor=actor)

        statements: list[str] = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            if "for update" in statement.lower():
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            with SessionLocal() as session:
                _run(
                    session,
                    "cases.update",
                    arguments,
                    approval,
                    actor=session.get(User, actor_id),
                )
                session.commit()
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert _for_update_tables(statements) == expected


def test_cases_create_rejects_concurrent_customer_archive_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}
        approval = _approve(session, "cases.create", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"] == {
            "customer": {"id": customer_id, "archived": False, "state": "nuevo"}
        }

        with SessionLocal() as concurrent:
            row = concurrent.get(Customer, customer_id)
            row.archived_at = datetime.now(timezone.utc)
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE_PRECONDITIONS):
            _run(session, "cases.create", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert (
            reader.scalar(
                select(func.count()).select_from(Case).where(Case.customer_id == customer_id)
            )
            == 0
        )
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []
        assert reader.get(Customer, customer_id).state is CustomerState.NUEVO
