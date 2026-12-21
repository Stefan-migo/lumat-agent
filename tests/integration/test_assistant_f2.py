"""T5/S14 assistant approval contract for cases.create and customers.merge.

Covers server-derived new-cycle effects, single human approval authorization,
stale approvals after context changes, archived-customer refusals, merge
resolution/incoming-work revalidation and additive approval event effects.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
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
from app.services.agent_chat import _events_for, approve_plan, message_dict, thread_dict
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="operador") -> User:
    user = User(
        username=f"assistant-f2-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
        active=True,
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(
    session,
    *,
    state: CustomerState = CustomerState.NUEVO,
    archived_at: datetime | None = None,
    name: str = "Cliente F2",
) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}",
        name=name,
        state=state,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_case(session, customer: Customer, *, status: str = "abierto") -> Case:
    case = Case(
        customer_id=customer.id,
        service="reparacion",
        summary="resumen",
        status=status,
    )
    session.add(case)
    session.flush()
    return case


def _add_conversations(session, customer: Customer, count: int = 4) -> None:
    for _ in range(count):
        session.add(Conversation(customer_id=customer.id, wa_phone=customer.phone_e164))


def _seed_future_visit(session, customer: Customer, technician: User, case: Case) -> Appointment:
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


def _approve(session, tool: str, arguments: dict, *, actor: User) -> dict:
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


def _run(session, tool: str, arguments: dict, approval: dict, *, actor: User) -> dict:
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


def _park_approval(
    session,
    admin: User,
    *,
    tool: str,
    arguments: dict,
    approval: dict,
) -> tuple[int, int, str]:
    run_id = f"assistant-f2-{uuid4().hex[:10]}"
    plan = {
        "kind": "tool",
        "tool": tool,
        "arguments": arguments,
        "summary": "Acción asistida",
        "requires_approval": True,
        "follow_up": False,
    }
    thread = InternalChatThread(user_id=admin.id, proyecto="default", active_run_id=run_id)
    session.add(thread)
    session.flush()
    thread.current_plan = plan
    thread.assistant_state = {
        "stage": "approval_pending",
        "execution_status": "pending",
        "approval": approval,
        "actor_role": admin.role.value,
        "tool_results": [],
        "tool_steps": 0,
        "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
    }
    session.add(
        InternalChatMessage(
            thread_id=thread.id,
            author=admin.role.value,
            content="ejecutá la acción",
            status="approval_pending",
            assistant_metadata={"run_id": run_id, "approval": approval},
        )
    )
    session.commit()
    return thread.id, admin.id, approval["token"]


def _legacy_approval(session, admin: User, tool: str, arguments: dict, preconditions: dict, effects: dict) -> dict:
    current = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=admin,
        actor_role=admin.role.value,
        scope=SCOPE,
    )
    context = {
        "actor": current["actor"],
        "scope": current["scope"],
        "preconditions": preconditions,
        "effects": effects,
        "recipient": None,
    }
    return issue_approval({"tool": tool, "arguments": arguments}, context=context)


# ---------------------------------------------------------------------------
# cases.create
# ---------------------------------------------------------------------------


def test_cases_create_closed_provider_effect_message_and_single_approval(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        arguments = {"customer_id": customer.id, "service": "reparacion", "summary": "manual"}
        approval = _approve(session, "cases.create", arguments, actor=actor)
        effects = approval["execution_context"]["effects"]
        assert effects["entity"] == "case"
        assert effects["operation"] == "create"
        assert effects["new_cycle"] is True
        assert effects["new_cycle_message"] == (
            "El cliente está finalizado. Para crear este caso se iniciará un nuevo "
            "ciclo de atención. ¿Confirmás ambas acciones?"
        )
        result = _run(session, "cases.create", arguments, approval, actor=actor)
        session.commit()
        case_id = result["result"]["id"]

    with SessionLocal() as reader:
        assert len(_audits(reader, "case.created", str(case_id))) == 1
        assert len(_audits(reader, "case.created")) == 1
        assert _audits(reader, "case.created", str(case_id))[0].after["channel"] == "assistant_approval"


def test_cases_create_archived_proposal_and_execution_reject_without_effect(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session)
        archived = _seed_customer(session, archived_at=archived_at)
        active = _seed_customer(session)
        session.commit()
        archived_id, active_id = archived.id, active.id
        arguments = {"customer_id": archived_id, "service": "reparacion", "summary": "manual"}

        with pytest.raises(ToolValidationError, match="unarchive.*new proposal"):
            execution_context_inputs(
                session,
                "cases.create",
                arguments,
                actor=actor,
                actor_role=actor.role.value,
                scope=SCOPE,
            )

        active_arguments = {"customer_id": active_id, "service": "reparacion", "summary": "manual"}
        approval = _approve(session, "cases.create", active_arguments, actor=actor)
        with SessionLocal() as concurrent:
            concurrent.get(Customer, active_id).archived_at = archived_at
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "cases.create", active_arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(Case.id))) == 0
        assert reader.get(Customer, archived_id).archived_at == archived_at
        assert reader.get(Customer, active_id).archived_at == archived_at
        assert _audits(reader, "case.created") == []
        assert _audits(reader, "customer.state_derived", str(archived_id)) == []
        assert _audits(reader, "customer.state_derived", str(active_id)) == []


def test_cases_create_state_change_after_proposal_is_stale_pending_unconsumed(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("must not execute")))
            )
        ),
    )
    run_id_holder: dict = {}
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}
        context = execution_context_inputs(
            session, "cases.create", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        approval = issue_approval({"tool": "cases.create", "arguments": arguments}, context=context)
        thread_id, admin_id, token = _park_approval(
            session, admin, tool="cases.create", arguments=arguments, approval=approval
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id
        run_id_holder["run_id"] = run_id

    with SessionLocal() as closer:
        customers.set_customer_state(
            closer, closer.get(Customer, customer_id), CustomerState.FINALIZADO, actor="closer"
        )
        closer.commit()

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id_holder["run_id"], token)
        session.rollback()

        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert _audits(session, "internal_chat.execution_started") == []
        assert session.scalar(select(func.count(Case.id)).where(Case.customer_id == customer_id)) == 0
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(session, "customer.state_derived", str(customer_id)) == []
        assert _audits(session, "case.created") == []


def test_old_cases_create_approval_lacking_state_becomes_stale_on_recompute(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "service": "reparacion", "summary": "manual"}
        approval = _legacy_approval(
            session,
            admin,
            "cases.create",
            arguments,
            {"customer": {"id": customer_id, "archived": False}},
            {"entity": "case", "operation": "create"},
        )
        thread_id, admin_id, token = _park_approval(
            session, admin, tool="cases.create", arguments=arguments, approval=approval
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()
        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(select(func.count(Case.id))) == 0
        assert _audits(session, "case.created") == []


# ---------------------------------------------------------------------------
# customers.merge
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["case", "visit"], ids=["open_case", "booked_visit"])
def test_merge_closed_survivor_incoming_open_work_single_approval_reopens_and_audits(
    migrated_db, kind
):
    with SessionLocal() as session:
        actor = _user(session)
        technician = _user(session, role="tecnico")
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO, name="Superviviente")
        loser = _seed_customer(session, state=CustomerState.PENDIENTE, name="Perdedor")
        _add_conversations(session, survivor)
        if kind == "case":
            _seed_case(session, loser, status="abierto")
        else:
            loser_case = _seed_case(session, loser, status="cerrado")
            _seed_future_visit(session, loser, technician, loser_case)
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}
        approval = _approve(session, "customers.merge", arguments, actor=actor)
        preconditions = approval["execution_context"]["preconditions"]
        assert preconditions["survivor"] == {
            "id": survivor_id, "archived": False, "state": "finalizado",
        }
        assert preconditions["incoming_open_work"]["has_open_work"] is True
        effects = approval["execution_context"]["effects"]
        assert effects["new_cycle"] is True
        assert effects["survivor_id"] == survivor_id and effects["loser_id"] == loser_id
        assert "finalizado" in effects["new_cycle_message"]
        assert "nuevo ciclo" in effects["new_cycle_message"]

        result = _run(session, "customers.merge", arguments, approval, actor=actor)
        session.commit()
        assert result["status"] == "completed"
        assert result["result"]["survivor"]["id"] == survivor_id

    with SessionLocal() as reader:
        merged = reader.get(Customer, survivor_id)
        loser_row = reader.get(Customer, loser_id)
        assert loser_row.merged_into_customer_id == survivor_id
        expected_state = CustomerState.PENDIENTE if kind == "case" else CustomerState.AGENDADO
        assert merged.state is expected_state
        assert len(_audits(reader, "customer.merged")) == 1
        assert _audits(reader, "customer.merged")[0].entity_id == str(survivor_id)
        state_audits = _audits(reader, "customer.state_derived", str(survivor_id))
        assert len(state_audits) == 1
        audit = state_audits[0]
        assert audit.actor == actor.username
        assert audit.before == {"state": "finalizado"}
        assert audit.after["state"] == expected_state.value
        assert audit.after["channel"] == "assistant_approval"
        assert audit.after["reason"] == "assistant_approved_merge_new_cycle"
        assert audit.after["operation"] == "assistant.customers.merge"
        relation = audit.after["relation"]
        assert set(relation["customer_ids"]) == {survivor_id, loser_id}
        assert relation["survivor_id"] == survivor_id
        assert relation["loser_id"] == loser_id
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == loser_id)
        ) == 0


def test_merge_active_survivor_without_new_cycle_effect_unchanged(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        survivor = _seed_customer(session, state=CustomerState.NUEVO, name="Activo")
        loser = _seed_customer(session, state=CustomerState.PENDIENTE, name="Loser")
        _add_conversations(session, survivor)
        _seed_case(session, loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}
        approval = _approve(session, "customers.merge", arguments, actor=actor)
        effects = approval["execution_context"]["effects"]
        assert effects["new_cycle"] is False
        assert effects["new_cycle_message"] is None

        result = _run(session, "customers.merge", arguments, approval, actor=actor)
        session.commit()
        assert result["status"] == "completed"

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).state is CustomerState.NUEVO
        assert reader.get(Customer, loser_id).merged_into_customer_id == survivor_id
        assert _audits(reader, "customer.state_derived", str(survivor_id)) == []
        assert len(_audits(reader, "customer.merged")) == 1


def test_merge_archived_survivor_requires_explicit_unarchive_and_new_proposal(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session)
        survivor = _seed_customer(
            session, state=CustomerState.PENDIENTE, archived_at=archived_at, name="ArchA"
        )
        loser = _seed_customer(
            session, state=CustomerState.PENDIENTE, archived_at=archived_at, name="ArchB"
        )
        _add_conversations(session, survivor)
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}

        with pytest.raises(ToolValidationError, match="unarchive.*new proposal"):
            execution_context_inputs(
                session,
                "customers.merge",
                arguments,
                actor=actor,
                actor_role=actor.role.value,
                scope=SCOPE,
            )

    with SessionLocal() as reader:
        assert reader.get(Customer, survivor_id).archived_at == archived_at
        assert reader.get(Customer, loser_id).archived_at == archived_at
        assert reader.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        assert _audits(reader, "customer.state_derived", str(survivor_id)) == []


def test_merge_incoming_open_work_change_after_approval_rejects_stale_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _add_conversations(session, survivor)
        _seed_case(session, loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}
        approval = _approve(session, "customers.merge", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["incoming_open_work"]["open_cases"]

        with SessionLocal() as concurrent:
            _seed_case(concurrent, concurrent.get(Customer, loser_id), status="abierto")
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
        assert reader.get(Customer, survivor_id).state is CustomerState.FINALIZADO
        assert reader.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        assert _audits(reader, "customer.state_derived", str(survivor_id)) == []


def test_merge_state_change_after_proposal_is_stale_on_approval(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _add_conversations(session, survivor)
        _seed_case(session, loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}
        context = execution_context_inputs(
            session, "customers.merge", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        approval = issue_approval({"tool": "customers.merge", "arguments": arguments}, context=context)
        thread_id, admin_id, token = _park_approval(
            session, admin, tool="customers.merge", arguments=arguments, approval=approval
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id

    with SessionLocal() as closer:
        customers.set_customer_state(
            closer, closer.get(Customer, survivor_id), CustomerState.CANCELADO, actor="closer"
        )
        closer.commit()

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()
        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.get(Customer, survivor_id).state is CustomerState.CANCELADO
        assert session.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(session, "customer.merged") == []
        assert _audits(session, "customer.state_derived", str(survivor_id)) == []


def test_old_merge_approval_lacking_new_preconditions_is_stale_on_recompute(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        survivor = _seed_customer(session, state=CustomerState.FINALIZADO)
        loser = _seed_customer(session, state=CustomerState.PENDIENTE)
        _add_conversations(session, survivor)
        _seed_case(session, loser, status="abierto")
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": survivor_id, "other_customer_id": loser_id}
        current = execution_context_inputs(
            session, "customers.merge", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        legacy_preconditions = {
            "first": current["preconditions"]["first"],
            "second": current["preconditions"]["second"],
            "resolution": current["preconditions"]["resolution"],
        }
        approval = _legacy_approval(
            session,
            admin,
            "customers.merge",
            arguments,
            legacy_preconditions,
            {"entity": "customer", "operation": "merge"},
        )
        thread_id, admin_id, token = _park_approval(
            session, admin, tool="customers.merge", arguments=arguments, approval=approval
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()
        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.get(Customer, loser_id).merged_into_customer_id is None
        assert _audits(session, "customer.merged") == []


# ---------------------------------------------------------------------------
# additive approval serialization
# ---------------------------------------------------------------------------


def test_approval_serialization_exposes_only_effects_and_handles_old_approvals(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        session.commit()
        arguments = {"customer_id": customer.id, "service": "reparacion", "summary": "manual"}
        context = execution_context_inputs(
            session, "cases.create", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        approval = issue_approval({"tool": "cases.create", "arguments": arguments}, context=context)
        thread_id, admin_id, _token = _park_approval(
            session, admin, tool="cases.create", arguments=arguments, approval=approval
        )
        thread = session.get(InternalChatThread, thread_id)
        message = session.scalar(
            select(InternalChatMessage).where(InternalChatMessage.thread_id == thread_id)
        )
        thread.assistant_state = {
            **thread.assistant_state,
            "events": _events_for(
                {"plan": thread.current_plan, "approval": approval, "status": "approval_pending"},
                thread_id,
                thread.active_run_id,
            ),
        }
        session.commit()

        serialized_thread = thread_dict(thread)
        public = serialized_thread["assistant_state"]["approval"]
        assert public["token_sha256"] == approval["token_sha256"]
        assert public["tool"] == "cases.create"
        assert public["arguments_sha256"] == approval["arguments_sha256"]
        context_effects = approval["execution_context"]["effects"]
        assert public["effects"] == context_effects
        assert public["effects"]["new_cycle"] is True
        assert public["effects"]["new_cycle_message"] == context_effects["new_cycle_message"]
        assert "preconditions" not in public["effects"]
        assert "context_sha256" not in public["effects"]
        event_approval = serialized_thread["assistant_state"]["events"][1]["approval"]
        assert event_approval["effects"] == public["effects"]
        serialized_message = message_dict(message)
        assert serialized_message["assistant_metadata"]["approval"]["effects"] == public["effects"]

        old_thread = SimpleNamespace(
            id=99,
            user_id=admin_id,
            status="active",
            proyecto="default",
            assistant_state={
                "approval": {"token": "old", "status": "pending", "tool": "cases.create"},
                "events": [
                    {
                        "type": "approval",
                        "approval": {"token": "old", "status": "pending"},
                    }
                ],
            },
            current_plan=None,
            active_run_id="old-run",
            created_at=None,
            updated_at=None,
        )
        old_serialized = thread_dict(old_thread)
        assert old_serialized["assistant_state"]["approval"]["effects"] == {}
        assert old_serialized["assistant_state"]["approval"]["token"] == "old"
        assert old_serialized["assistant_state"]["events"][0]["approval"]["effects"] == {}
        old_message = message_dict(
            SimpleNamespace(
                id=99,
                thread_id=99,
                author="admin",
                content="old",
                status="approval_pending",
                error=None,
                assistant_metadata={"approval": {"token": "old", "status": "pending"}},
                created_at=None,
                completed_at=None,
            )
        )
        assert old_message["assistant_metadata"]["approval"]["effects"] == {}


# ---------------------------------------------------------------------------
# cases.update reopening contract (L9)
# ---------------------------------------------------------------------------


def test_cases_update_reopen_closed_case_finalized_customer_single_approval(
    migrated_db,
):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer, status="cerrado")
        closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        case.closed_at = closed_at
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "status": "abierto"}

        approval = _approve(session, "cases.update", arguments, actor=actor)
        context = approval["execution_context"]
        preconditions = context["preconditions"]
        assert preconditions["case"]["id"] == case_id
        assert preconditions["case"]["status"] == "cerrado"
        assert preconditions["case"]["closed_at"] == closed_at.isoformat()
        assert preconditions["customer"] == {
            "id": customer_id,
            "archived": False,
            "state": "finalizado",
        }
        effects = context["effects"]
        assert effects["entity"] == "case"
        assert effects["operation"] == "update"
        assert effects["reopen"] is True
        assert effects["new_cycle"] is True
        assert effects["new_cycle_message"] == (
            "El cliente está finalizado. Para reabrir este caso se iniciará un nuevo "
            "ciclo de atención. ¿Confirmás ambas acciones?"
        )

        result = _run(session, "cases.update", arguments, approval, actor=actor)
        session.commit()

        assert result["status"] == "completed"
        assert result["result"]["id"] == case_id

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert _audits(reader, "case.created") == []
        updates = _audits(reader, "case.updated", str(case_id))
        assert len(updates) == 1
        audit = updates[0]
        assert audit.actor == actor.username
        assert audit.after["reopen"] is True
        assert audit.after["channel"] == "assistant_approval"
        assert audit.after["reason"] == "assistant_approved_new_cycle"
        assert audit.after["operation"] == "assistant.cases.update"
        assert audit.after["approved_customer_id"] == customer_id
        state_audits = _audits(reader, "customer.state_derived", str(customer_id))
        assert len(state_audits) == 1
        state_audit = state_audits[0]
        assert state_audit.actor == actor.username
        assert state_audit.before == {"state": "finalizado"}
        assert state_audit.after["state"] == "pendiente"
        assert state_audit.after["channel"] == "assistant_approval"
        assert state_audit.after["reason"] == "assistant_approved_new_cycle"
        assert state_audit.after["operation"] == "assistant.cases.update"
        assert state_audit.after["relation"]["case_id"] == case_id


def test_cases_update_reopen_closed_case_active_customer_has_no_new_cycle_authorization(
    migrated_db,
):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.PENDIENTE)
        case = _seed_case(session, customer, status="cerrado")
        case.closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "status": "abierto"}

        approval = _approve(session, "cases.update", arguments, actor=actor)
        preconditions = approval["execution_context"]["preconditions"]
        assert preconditions["customer"] == {
            "id": customer_id,
            "archived": False,
            "state": "pendiente",
        }
        effects = approval["execution_context"]["effects"]
        assert effects["reopen"] is True
        assert effects["new_cycle"] is False
        assert effects["new_cycle_message"] is None

        result = _run(session, "cases.update", arguments, approval, actor=actor)
        session.commit()
        assert result["status"] == "completed"

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert reader.scalar(
            select(func.count(Case.id)).where(Case.customer_id == customer_id)
        ) == 1
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []
        updates = _audits(reader, "case.updated", str(case_id))
        assert len(updates) == 1
        assert "reopen" not in updates[0].after
        assert "channel" not in updates[0].after
        assert "reason" not in updates[0].after


def test_cases_update_reopen_archived_customer_proposal_refused_and_execution_stale(
    migrated_db,
):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(
            session,
            state=CustomerState.FINALIZADO,
            archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        case = _seed_case(session, customer, status="cerrado")
        case.closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session.commit()
        arguments = {"case_id": case.id, "status": "abierto"}

        with pytest.raises(ToolValidationError, match="unarchive.*new proposal") as exc:
            execution_context_inputs(
                session,
                "cases.update",
                arguments,
                actor=actor,
                actor_role=actor.role.value,
                scope=SCOPE,
            )
        assert "cases.update" in str(exc.value)
        assert _audits(session, "case.updated") == []

    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer, status="cerrado")
        closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        case.closed_at = closed_at
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "status": "abierto"}
        approval = _approve(session, "cases.update", arguments, actor=actor)

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).archived_at = datetime.now(timezone.utc)
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "cases.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.archived_at is not None
        assert customer.state is CustomerState.FINALIZADO
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert _audits(reader, "case.updated") == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []


def test_cases_update_reopen_state_change_after_proposal_is_stale_pending_unconsumed(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("must not execute")))
            )
        ),
    )
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer, status="cerrado")
        case.closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "status": "abierto"}
        context = execution_context_inputs(
            session, "cases.update", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        assert context["preconditions"]["customer"]["state"] == "finalizado"
        approval = issue_approval(
            {"tool": "cases.update", "arguments": arguments}, context=context
        )
        thread_id, admin_id, token = _park_approval(
            session, admin, tool="cases.update", arguments=arguments, approval=approval
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id

    with SessionLocal() as changer:
        changer.get(Customer, customer_id).state = CustomerState.CANCELADO
        changer.commit()

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()

        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert _audits(session, "internal_chat.execution_started") == []
        case = session.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert session.get(Customer, customer_id).state is CustomerState.CANCELADO
        assert _audits(session, "case.updated") == []
        assert _audits(session, "customer.state_derived", str(customer_id)) == []

    # A fresh proposal against the persisted state requires the new-cycle effect.
    with SessionLocal() as session:
        session.expire_all()
        admin = session.get(User, admin_id)
        current = execution_context_inputs(
            session, "cases.update", arguments, actor=admin,
            actor_role="admin", scope=SCOPE,
        )
        assert current["preconditions"]["customer"]["state"] == "cancelado"
        assert current["effects"]["reopen"] is True
        assert current["effects"]["new_cycle"] is True


def test_old_cases_update_approval_lacking_customer_precondition_is_stale_unconsumed(
    migrated_db,
):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer, status="cerrado")
        case.closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "status": "abierto"}
        current = execution_context_inputs(
            session,
            "cases.update",
            arguments,
            actor=admin,
            actor_role=admin.role.value,
            scope=SCOPE,
        )
        approval = _legacy_approval(
            session,
            admin,
            "cases.update",
            arguments,
            {"case": current["preconditions"]["case"]},
            {"entity": "case", "operation": "update", "fields": ["status"]},
        )
        thread_id, admin_id, token = _park_approval(
            session,
            admin,
            tool="cases.update",
            arguments=arguments,
            approval=approval,
        )
        run_id = session.get(InternalChatThread, thread_id).active_run_id

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, run_id, token)
        session.rollback()
        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert _audits(session, "internal_chat.execution_started") == []

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(reader, "case.updated") == []
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []

    with SessionLocal() as session:
        admin = session.get(User, admin_id)
        current = execution_context_inputs(
            session,
            "cases.update",
            arguments,
            actor=admin,
            actor_role=admin.role.value,
            scope=SCOPE,
        )
        legacy_no_context = _legacy_approval(
            session,
            admin,
            "cases.update",
            arguments,
            {"case": current["preconditions"]["case"]},
            {"entity": "case", "operation": "update", "fields": ["status"]},
        )
        legacy_no_context["execution_context"] = None
        legacy_no_context["context_sha256"] = None
        second_thread_id, _, second_token = _park_approval(
            session,
            admin,
            tool="cases.update",
            arguments=arguments,
            approval=legacy_no_context,
        )
        second_run_id = session.get(
            InternalChatThread, second_thread_id
        ).active_run_id

    with SessionLocal() as session:
        session.expire_all()
        thread = session.get(InternalChatThread, second_thread_id)
        admin = session.get(User, admin_id)
        with pytest.raises(ApprovalStaleError, match=STALE):
            approve_plan(session, thread, admin, second_run_id, second_token)
        session.rollback()
        stored = session.get(InternalChatThread, second_thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert _audits(session, "case.updated") == []
        assert _audits(session, "customer.state_derived", str(customer_id)) == []


def test_cases_update_non_reopening_context_and_effects_unchanged(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        case = _seed_case(session, customer, status="cerrado")
        case.closed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session.commit()
        customer_id, case_id = customer.id, case.id
        arguments = {"case_id": case_id, "amount": 100}

        approval = _approve(session, "cases.update", arguments, actor=actor)
        preconditions = approval["execution_context"]["preconditions"]
        assert set(preconditions) == {"case"}
        effects = approval["execution_context"]["effects"]
        assert effects["entity"] == "case"
        assert effects["operation"] == "update"
        assert "reopen" not in effects
        assert "new_cycle" not in effects
        assert "new_cycle_message" not in effects

        result = _run(session, "cases.update", arguments, approval, actor=actor)
        session.commit()
        assert result["status"] == "completed"
        assert result["result"]["amount"] == 100

    with SessionLocal() as reader:
        case = reader.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert float(case.amount) == 100.0
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _audits(reader, "customer.state_derived", str(customer_id)) == []
