"""Runtime coverage for customer write execution-context preconditions (T1, S0-S1/S4)."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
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
    User,
    UserRole,
)
from app.services import customers
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin", username=None) -> User:
    user = User(
        username=username or f"customer-writer-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(session, *, phone=None, name="Ana", state=CustomerState.NUEVO, archived_at=None):
    customer = Customer(
        phone_e164=phone or f"+569{uuid4().hex[:10]}",
        name=name,
        state=state,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _approve(session, tool, arguments, *, actor=None, scope=None) -> dict:
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=(actor.role.value if actor is not None else "admin"),
        scope=scope if scope is not None else SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor=None, scope=None) -> dict:
    scope = scope if scope is not None else SCOPE
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=(actor.role.value if actor is not None else "admin"),
        owner_id=(actor.id if actor is not None else None),
        trusted_thread_id=scope.get("thread_id"),
        proyecto=scope.get("proyecto", "default"),
    )


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _write_snapshot(customer) -> dict:
    return {
        "id": customer.id,
        "phone_e164": customer.phone_e164,
        "name": customer.name,
        "email": customer.email,
        "comuna": customer.comuna,
        "address": customer.address,
        "state": customer.state.value if hasattr(customer.state, "value") else customer.state,
        "archived_at": customer.archived_at.isoformat() if customer.archived_at else None,
        "merged_into_customer_id": customer.merged_into_customer_id,
    }


def _state_snapshot(customer) -> dict:
    return {
        "id": customer.id,
        "state": customer.state.value if hasattr(customer.state, "value") else customer.state,
        "archived_at": customer.archived_at.isoformat() if customer.archived_at else None,
        "merged_into_customer_id": customer.merged_into_customer_id,
    }


# ---------------------------------------------------------------------------
# S0/S1/S4 — providers capture deterministic snapshots and effects
# ---------------------------------------------------------------------------


def test_customer_execution_context_providers_capture_snapshots_deterministically(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        operator = _user(session, role="operador")
        active = _seed_customer(session, phone="+56911110001", name="Ana")
        active.email = "ana@example.com"
        active.address = "Calle 1"
        archived = _seed_customer(
            session, phone="+56911110002", name="Archivada", archived_at=archived_at
        )
        merge_first = _seed_customer(session, phone="+56911110003", name="Primera")
        merge_second = _seed_customer(session, phone="+56911110004", name="Segunda")
        session.add(Conversation(customer_id=merge_first.id, wa_phone=merge_first.phone_e164))
        session.commit()
        active_id, archived_id = active.id, archived.id
        first_id, second_id = merge_first.id, merge_second.id
        active_snapshot = _write_snapshot(active)
        archived_snapshot = _write_snapshot(archived)
        first_snapshot = _write_snapshot(merge_first)
        second_snapshot = _write_snapshot(merge_second)

        cases = [
            (
                "customers.create",
                {"phone": "+56 9 1234 5678", "name": "Nueva"},
                {"phone_e164": "+56912345678", "existing_customer_id": None},
                {"entity": "customer", "operation": "create"},
            ),
            (
                "customers.update",
                {"customer_id": active_id, "name": "Nuevo", "email": "nuevo@example.com"},
                {"customer": active_snapshot},
                {"entity": "customer", "operation": "update", "fields": ["email", "name"]},
            ),
            (
                "customers.set_state",
                {"customer_id": active_id, "state": "finalizado"},
                {
                    "customer": _state_snapshot(active),
                    "unresolved_work": {"open_cases": False, "booked_visits": False},
                },
                {
                    "entity": "customer",
                    "operation": "set_state",
                    "from_state": "nuevo",
                    "to_state": "finalizado",
                },
            ),
            (
                "customers.archive",
                {"customer_id": active_id},
                {"customer": {"id": active_id, "archived_at": None}},
                {"entity": "customer", "operation": "archive"},
            ),
            (
                "customers.unarchive",
                {"customer_id": archived_id},
                {"customer": {"id": archived_id, "archived_at": archived_at.isoformat()}},
                {"entity": "customer", "operation": "unarchive"},
            ),
            (
                "customers.merge",
                {"customer_id": first_id, "other_customer_id": second_id},
                {
                    "first": first_snapshot,
                    "second": second_snapshot,
                    "resolution": {"survivor_id": first_id, "loser_id": second_id},
                    "survivor": {
                        "id": first_id,
                        "archived": False,
                        "state": "nuevo",
                    },
                    "incoming_open_work": {
                        "open_cases": [],
                        "booked_visits": [],
                        "has_open_work": False,
                    },
                },
                {
                    "entity": "customer",
                    "operation": "merge",
                    "survivor_id": first_id,
                    "loser_id": second_id,
                    "new_cycle": False,
                    "new_cycle_message": None,
                },
            ),
        ]
        for tool, arguments, expected_preconditions, expected_effects in cases:
            first = execution_context_inputs(
                session, tool, arguments, actor=operator,
                actor_role="operador", scope=SCOPE,
            )
            second = execution_context_inputs(
                session, tool, arguments, actor=operator,
                actor_role="operador", scope=SCOPE,
            )
            assert first["preconditions"] == expected_preconditions, tool
            for key, value in expected_effects.items():
                assert first["effects"][key] == value, (tool, key)
            assert first["recipient"] is None, tool
            assert first["preconditions"] == second["preconditions"], tool
            assert first["effects"] == second["effects"], tool


def test_approve_plan_rejects_stale_customer_approval_without_consuming(migrated_db):
    run_id = f"customer-stale-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, name="Ana")
        customer_id = customer.id
        plan = {
            "kind": "tool",
            "tool": "customers.update",
            "arguments": {"customer_id": customer_id, "name": "Nueva"},
            "summary": "Renombrar cliente",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(user_id=admin.id, proyecto="default", active_run_id=run_id)
        session.add(thread)
        session.flush()
        inputs = execution_context_inputs(
            session, plan["tool"], plan["arguments"], actor=admin,
            actor_role="admin", scope={"thread_id": thread.id, "proyecto": "default"},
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
            "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
        }
        session.add(InternalChatMessage(
            thread_id=thread.id, author="admin", content="renombrá",
            status="approval_pending", assistant_metadata={"run_id": run_id, "approval": approval},
        ))
        session.commit()

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).name = "Concurrente"
            concurrent.commit()
        session.expire_all()

        with pytest.raises(ApprovalStaleError, match="preconditions are no longer satisfied"):
            approve_plan(session, thread, admin, run_id, approval["token"])
        session.rollback()

        stored = session.get(InternalChatThread, thread.id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(select(func.count(InternalChatMessage.id))) == 1
        assert session.get(Customer, customer_id).name == "Concurrente"
        assert _audits(session, "customer.profile_updated", str(customer_id)) == []
        assert _audits(session, "internal_chat.execution_started") == []


# ---------------------------------------------------------------------------
# S1 — handler revalidates the approved snapshot under row lock
# ---------------------------------------------------------------------------


def test_customers_create_rejects_duplicate_phone_under_lock_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        arguments = {"phone": "+56911112222", "name": "Nueva"}
        approval = _approve(session, "customers.create", arguments, actor=actor)
        with SessionLocal() as concurrent:
            concurrent.add(Customer(
                phone_e164="+56911112222", name="Intrusa", state=CustomerState.NUEVO,
            ))
            concurrent.commit()
        with pytest.raises(ToolValidationError, match=STALE):
            registry._create_customer(
                session,
                registry.CustomerCreateArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(Customer.id))) == 1
        assert reader.scalar(select(Customer.phone_e164)) == "+56911112222"
        assert _audits(reader, "customer.created") == []


def test_customers_update_rejects_concurrent_edit_under_lock_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)
        stale_customer = session.get(Customer, customer_id)
        assert stale_customer.name == "Ana"

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).name = "Concurrente"
            concurrent.commit()
        assert stale_customer.name == "Ana"
        with pytest.raises(ToolValidationError, match=STALE):
            registry._update_customer(
                session,
                registry.CustomerUpdateArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).name == "Concurrente"
        assert _audits(reader, "customer.profile_updated", str(customer_id)) == []


@pytest.mark.parametrize("mutation", ["state", "open_case", "booked_visit"])
def test_customers_set_state_rejects_changed_state_or_unresolved_work_under_lock(
    migrated_db, mutation
):
    archived_at = None
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "state": "finalizado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

        with SessionLocal() as concurrent:
            row = concurrent.get(Customer, customer_id)
            if mutation == "state":
                row.state = CustomerState.PENDIENTE
            else:
                case = Case(customer_id=customer_id, service="reparacion", status="cerrado")
                concurrent.add(case)
                concurrent.flush()
                if mutation == "open_case":
                    case.status = "abierto"
                else:
                    technician = _user(concurrent, role="tecnico")
                    start = datetime.now(timezone.utc) + timedelta(days=2)
                    concurrent.add(Appointment(
                        customer_id=customer_id,
                        case_id=case.id,
                        service="reparacion",
                        technician_id=technician.id,
                        local_start=start.replace(tzinfo=None),
                        timezone="UTC",
                        starts_at=start,
                        ends_at=start + timedelta(hours=1),
                        duration_minutes=60,
                        status=AppointmentStatus.BOOKED,
                    ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._set_customer_state(
                session,
                registry.CustomerSetStateArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Customer, customer_id)
        if mutation == "state":
            assert row.state is CustomerState.PENDIENTE
        else:
            assert row.state is CustomerState.NUEVO
        assert _audits(reader, "customer.state_change", str(customer_id)) == []


def test_customers_archive_rejects_concurrent_archive_under_lock_without_effect(migrated_db):
    concurrent_at = datetime(2026, 2, 2, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id}
        approval = _approve(session, "customers.archive", arguments, actor=actor)

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).archived_at = concurrent_at
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._archive_customer(
                session,
                registry.CustomerIdArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at == concurrent_at
        assert _audits(reader, "customer.archived", str(customer_id)) == []


def test_customers_unarchive_rejects_concurrent_unarchive_under_lock_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(
            session, name="Ana", archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id}
        approval = _approve(session, "customers.unarchive", arguments, actor=actor)

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).archived_at = None
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._unarchive_customer(
                session,
                registry.CustomerIdArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at is None
        assert _audits(reader, "customer.unarchived", str(customer_id)) == []


def test_customers_merge_rejects_changed_resolution_under_lock_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        first = _seed_customer(session, name="Primera")
        second = _seed_customer(session, name="Segunda")
        for _ in range(3):
            session.add(Conversation(customer_id=first.id, wa_phone=first.phone_e164))
        session.commit()
        first_id, second_id = first.id, second.id
        arguments = {"customer_id": first_id, "other_customer_id": second_id}
        approval = _approve(session, "customers.merge", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["resolution"] == {
            "survivor_id": first_id,
            "loser_id": second_id,
        }

        with SessionLocal() as concurrent:
            concurrent.get(Customer, second_id)
            loser = concurrent.get(Customer, second_id)
            for _ in range(5):
                concurrent.add(Conversation(customer_id=second_id, wa_phone=loser.phone_e164))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._merge_customer(
                session,
                registry.CustomerMergeArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        first_row = reader.get(Customer, first_id)
        second_row = reader.get(Customer, second_id)
        assert first_row.merged_into_customer_id is None
        assert second_row.merged_into_customer_id is None
        assert second_row.archived_at is None
        assert _audits(reader, "customer.merged") == []
        assert reader.scalar(
            select(func.count(Conversation.id)).where(Conversation.customer_id == first_id)
        ) == 3
        assert reader.scalar(
            select(func.count(Conversation.id)).where(Conversation.customer_id == second_id)
        ) == 5


def test_customer_write_executes_with_captured_context_via_execute_tool(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        arguments = {"customer_id": customer.id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)
        result = _run(session, "customers.update", arguments, approval, actor=actor)
        session.commit()
        assert result["status"] == "completed"
        assert result["result"]["name"] == "Nueva"
        assert session.get(Customer, customer.id).name == "Nueva"
