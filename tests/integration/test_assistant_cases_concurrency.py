"""Two-session concurrency coverage for the six approved case writes (T1/S1).

Each test approves a case write in session A, lets an independent session B commit an
incompatible change, and then executes the approved tool in session A while its identity
map still holds the approval-time objects. The write must be rejected as stale with no
business effect, and session A must observe B's committed state.
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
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


def test_cases_create_rejects_concurrent_customer_archive_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}
        approval = _approve(session, "cases.create", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"] == {
            "customer": {"id": customer_id, "archived": False}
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
