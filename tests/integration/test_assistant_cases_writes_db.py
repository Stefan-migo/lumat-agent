"""Runtime coverage for the approval-gated assistant case write tools (Slice 3, S1-S6)."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
    validate_execution,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool, get_tool
from app.db import SessionLocal
from app.models import (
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
from app.services import cases, notify
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

EXPECTED_CASE_FIELDS = [
    "id", "customer_id", "conversation_id", "origin_case_id", "service",
    "summary", "amount", "status", "priority", "emergency", "responsible_id",
    "created_at", "escalated_at", "closed_at", "evaluation_started_at",
    "evaluation_started_by", "archived_at", "notified_at", "acknowledged_at",
    "ack_by", "reminder_count",
]
CASE_WRITES = (
    "cases.create",
    "cases.update",
    "cases.archive",
    "cases.unarchive",
    "cases.ack",
    "cases.start_evaluation",
)
SCOPE = {"thread_id": 1, "proyecto": "default"}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin", username=None, active=True) -> User:
    user = User(
        username=username or f"case-writer-{uuid4().hex[:10]}",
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
        name="Cliente Caso",
        state=state,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_case(
    session,
    *,
    customer=None,
    status="abierto",
    priority="media",
    emergency=False,
    amount=None,
    summary="resumen",
    service="reparacion",
    responsible_id=None,
    evaluation_started_at=None,
    evaluation_started_by=None,
    escalated_at=None,
    bundle=None,
    archived_at=None,
    acknowledged_at=None,
    ack_by=None,
) -> Case:
    if customer is None:
        customer = _seed_customer(session)
    case = Case(
        conversation_id=None,
        customer_id=customer.id,
        service=service,
        summary=summary,
        status=status,
        priority=priority,
        emergency=emergency,
        amount=amount,
        responsible_id=responsible_id,
        evaluation_started_at=evaluation_started_at,
        evaluation_started_by=evaluation_started_by,
        escalated_at=escalated_at,
        bundle=bundle,
        archived_at=archived_at,
        acknowledged_at=acknowledged_at,
        ack_by=ack_by,
    )
    session.add(case)
    session.flush()
    return case


def _approve(session, tool, arguments, *, actor=None, role=None, scope=None) -> dict:
    role = role or (actor.role.value if actor is not None else "admin")
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=role,
        scope=scope if scope is not None else SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor=None, role=None, scope=None) -> dict:
    role = role or (actor.role.value if actor is not None else "admin")
    scope = scope if scope is not None else SCOPE
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=role,
        owner_id=actor.id if actor is not None else None,
        trusted_thread_id=scope.get("thread_id"),
        proyecto=scope.get("proyecto", "default"),
    )


def _execute(session, tool, arguments, *, actor=None, role=None, scope=None) -> dict:
    approval = _approve(session, tool, arguments, actor=actor, role=role, scope=scope)
    return _run(session, tool, arguments, approval, actor=actor, role=role, scope=scope)


def _audits(session, action: str, entity_id: str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


# ---------------------------------------------------------------------------
# T3/S4 — execution-context providers
# ---------------------------------------------------------------------------


def test_execution_context_providers_capture_preconditions_and_effects(migrated_db):
    with SessionLocal() as session:
        operator = _user(session, role="operador")
        customer = _seed_customer(session)
        target = _user(session, role="tecnico")
        case = _seed_case(
            session, customer=customer, status="abierto", priority="media", amount=125000
        )
        closed = _seed_case(session, customer=customer, status="cerrado", priority="alta")
        archived = _seed_case(
            session, customer=customer, status="cerrado",
            archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        emergency = _seed_case(session, customer=customer, status="escalado", emergency=True)
        evaluation = _seed_case(session, customer=customer, status="abierto")
        session.commit()

        inputs = execution_context_inputs(
            session,
            "cases.update",
            {
                "case_id": case.id,
                "status": "pendiente",
                "priority": "alta",
                "responsible_id": target.id,
                "amount": 0,
            },
            actor=operator,
            actor_role="operador",
            scope=SCOPE,
        )
        preconditions = inputs["preconditions"]
        assert preconditions["case"] == {
            "id": case.id,
            "customer_id": customer.id,
            "conversation_id": None,
            "status": "abierto",
            "priority": "media",
            "emergency": False,
            "responsible_id": None,
            "amount": 125000.0,
            "closed_at": None,
            "escalated_at": None,
            "evaluation_started_at": None,
            "evaluation_started_by": None,
            "archived_at": None,
            "acknowledged_at": None,
            "ack_by": None,
        }
        assert preconditions["responsible_target"] == {
            "id": target.id,
            "username": target.username,
            "role": "tecnico",
            "active": True,
        }
        assert inputs["effects"]["entity"] == "case"
        assert inputs["effects"]["operation"] == "update"
        assert inputs["effects"]["fields"] == ["amount", "priority", "responsible_id", "status"]
        assert inputs["recipient"] is None

        create_inputs = execution_context_inputs(
            session,
            "cases.create",
            {"customer_id": customer.id, "service": "reparacion"},
            actor=operator,
            actor_role="operador",
            scope=SCOPE,
        )
        assert create_inputs["preconditions"] == {
            "customer": {"id": customer.id, "archived": False, "state": "nuevo"}
        }
        assert create_inputs["effects"]["entity"] == "case"
        assert create_inputs["effects"]["operation"] == "create"
        assert create_inputs["effects"]["new_cycle"] is False
        assert create_inputs["effects"]["new_cycle_message"] is None

        for tool, arguments, operation in (
            ("cases.archive", {"case_id": closed.id}, "archive"),
            ("cases.unarchive", {"case_id": archived.id}, "unarchive"),
            ("cases.ack", {"case_id": emergency.id}, "ack"),
            ("cases.start_evaluation", {"case_id": evaluation.id}, "start_evaluation"),
        ):
            captured = execution_context_inputs(
                session, tool, arguments, actor=operator, actor_role="operador", scope=SCOPE
            )
            assert captured["effects"]["operation"] == operation
            assert list(captured["preconditions"]["case"]) == [
                "id", "customer_id", "conversation_id", "status", "priority",
                "emergency", "responsible_id", "amount", "closed_at", "escalated_at",
                "evaluation_started_at", "evaluation_started_by", "archived_at",
                "acknowledged_at", "ack_by",
            ]


# ---------------------------------------------------------------------------
# T4/S4/S5 — the six approved writes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_cases_create_creates_manual_open_case_from_prior_case_and_audits(migrated_db, role):
    with SessionLocal() as session:
        actor = _user(session, role=role)
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        prior = _seed_case(session, customer=customer, status="cerrado")
        session.commit()

        result = _execute(
            session,
            "cases.create",
            {"customer_id": customer.id, "service": "reparacion", "summary": "manual"},
            actor=actor,
        )
        session.commit()

        assert result["status"] == "completed"
        assert result["read_only"] is False
        payload = result["result"]
        assert list(payload) == EXPECTED_CASE_FIELDS
        assert payload["customer_id"] == customer.id
        assert payload["conversation_id"] is None
        assert payload["origin_case_id"] == prior.id
        assert payload["service"] == "reparacion"
        assert payload["summary"] == "manual"
        assert payload["status"] is None
        assert payload["priority"] is None
        assert payload["amount"] is None
        assert payload["responsible_id"] is None

        row = session.get(Case, payload["id"])
        assert row.conversation_id is None
        assert row.origin_case_id == prior.id
        assert row.service == "reparacion"
        assert row.summary == "manual"
        audits = _audits(session, "case.created", str(row.id))
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == actor.username
        assert audit.entity == "case"
        assert audit.after == {
            "customer_id": customer.id,
            "service": "reparacion",
            "summary": "manual",
            "status": None,
            "priority": None,
            "amount": None,
            "responsible_id": None,
        }
        assert customer.state is CustomerState.PENDIENTE


@pytest.mark.parametrize(
    ("amount_argument", "expected"),
    [({}, None), ({"amount": None}, None), ({"amount": 0}, 0)],
)
def test_cases_create_amount_omitted_null_and_zero(migrated_db, amount_argument, expected):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        session.commit()

        result = _execute(
            session,
            "cases.create",
            {"customer_id": customer.id, "service": "reparacion", **amount_argument},
            actor=actor,
        )
        session.commit()

        assert result["result"]["amount"] == expected
        row = session.get(Case, result["result"]["id"])
        assert (row.amount if row.amount is None else float(row.amount)) == expected


def test_cases_create_rejects_missing_customer_without_writing(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        session.commit()
        before_cases = session.scalar(select(func.count()).select_from(Case))

        with pytest.raises(ToolValidationError, match="^customer not found$"):
            _execute(
                session,
                "cases.create",
                {"customer_id": 999999, "service": "reparacion"},
                actor=actor,
            )

        assert session.scalar(select(func.count()).select_from(Case)) == before_cases
        assert _audits(session, "case.created") == []


def test_cases_update_writes_only_provided_fields_audits_and_returns_projection(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        technician = _user(session, role="tecnico")
        case = _seed_case(session, customer=customer, status="abierto", priority="media")
        session.commit()

        result = _execute(
            session,
            "cases.update",
            {
                "case_id": case.id,
                "status": "pendiente",
                "priority": "alta",
                "responsible_id": technician.id,
                "amount": 125000,
            },
            actor=actor,
        )
        session.commit()

        assert result["status"] == "completed"
        assert result["read_only"] is False
        payload = result["result"]
        assert list(payload) == EXPECTED_CASE_FIELDS
        assert payload["status"] == "pendiente"
        assert payload["priority"] == "alta"
        assert payload["responsible_id"] == technician.id
        assert payload["amount"] == 125000

        row = session.get(Case, case.id)
        assert (row.status, row.priority, row.responsible_id, row.amount) == (
            "pendiente", "alta", technician.id, 125000
        )
        audits = _audits(session, "case.updated", str(case.id))
        assert len(audits) == 2
        assert all(audit.actor == actor.username for audit in audits)
        priority_audit = next(audit for audit in audits if "priority" in audit.before)
        assert priority_audit.before == {"priority": "media"}
        assert priority_audit.after == {"priority": "alta"}
        fields_audit = next(audit for audit in audits if "status" in audit.before)
        assert fields_audit.before == {
            "status": "abierto", "responsible_id": None, "amount": None
        }
        assert fields_audit.after == {
            "status": "pendiente", "responsible_id": technician.id, "amount": 125000.0
        }


def test_cases_update_priority_only_writes_one_priority_audit(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="abierto", priority="media")
        session.commit()

        result = _execute(
            session,
            "cases.update",
            {"case_id": case.id, "priority": "alta"},
            actor=actor,
        )
        session.commit()

        assert result["result"]["priority"] == "alta"
        audits = _audits(session, "case.updated", str(case.id))
        assert len(audits) == 1
        assert audits[0].before == {"priority": "media"}
        assert audits[0].after == {"priority": "alta"}
        assert audits[0].actor == actor.username


def test_cases_update_state_and_priority_do_not_execute_domain_operations(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        case = _seed_case(
            session, customer=customer, status="abierto", priority="media", emergency=False
        )
        session.commit()

        _execute(
            session, "cases.update", {"case_id": case.id, "status": "en_evaluacion"}, actor=actor
        )
        session.commit()
        row = session.get(Case, case.id)
        assert row.status == "en_evaluacion"
        assert row.evaluation_started_at is None
        assert row.evaluation_started_by is None
        assert _audits(session, "case.evaluation_started", str(case.id)) == []
        assert customer.state is CustomerState.NUEVO

        _execute(session, "cases.update", {"case_id": case.id, "status": "escalado"}, actor=actor)
        session.commit()
        row = session.get(Case, case.id)
        assert row.status == "escalado"
        assert row.escalated_at is None
        assert row.bundle is None

        _execute(session, "cases.update", {"case_id": case.id, "priority": "urgente"}, actor=actor)
        session.commit()
        row = session.get(Case, case.id)
        assert row.priority == "urgente"
        assert row.emergency is False
        assert row.evaluation_started_at is None
        assert row.evaluation_started_by is None
        assert _audits(session, "case.evaluation_started", str(case.id)) == []


def test_cases_update_amount_omitted_keeps_null_clears_zero_sets_zero(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, amount=125000)
        session.commit()

        kept = _execute(
            session, "cases.update", {"case_id": case.id, "priority": "alta"}, actor=actor
        )
        session.commit()
        assert kept["result"]["amount"] == 125000

        cleared = _execute(
            session, "cases.update", {"case_id": case.id, "amount": None}, actor=actor
        )
        session.commit()
        assert cleared["result"]["amount"] is None
        assert session.get(Case, case.id).amount is None

        zero = _execute(
            session, "cases.update", {"case_id": case.id, "amount": 0}, actor=actor
        )
        session.commit()
        assert zero["result"]["amount"] == 0
        row = session.get(Case, case.id)
        assert row.amount is not None and float(row.amount) == 0.0


@pytest.mark.parametrize(
    "invalid_amount",
    [True, False, 1.5, float("nan"), float("inf"), "100", -1, cases.MAX_CLP_AMOUNT + 1],
)
def test_cases_update_rejects_invalid_amount_without_changes(migrated_db, invalid_amount):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="abierto", amount=125000)
        session.commit()
        before_audits = len(_audits(session, "case.updated", str(case.id)))

        with pytest.raises(ToolValidationError, match="invalid arguments for cases.update"):
            _execute(
                session,
                "cases.update",
                {"case_id": case.id, "amount": invalid_amount},
                actor=actor,
            )

        row = session.get(Case, case.id)
        assert float(row.amount) == 125000.0
        assert len(_audits(session, "case.updated", str(case.id))) == before_audits


def test_cases_update_preserves_legacy_status_and_rejects_noncanonical_status_or_priority(
    migrated_db,
):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(
            session, customer=customer, status="en_atencion", priority="critica", amount=10
        )
        session.commit()

        read = execute_tool(session, "cases.get", {"case_id": case.id}, whitelist=_whitelist(), role="admin")
        assert read["result"]["status"] == "en_atencion"
        assert read["result"]["priority"] == "critica"

        updated = _execute(
            session, "cases.update", {"case_id": case.id, "priority": "alta"}, actor=actor
        )
        session.commit()
        assert updated["result"]["status"] == "en_atencion"
        assert updated["result"]["priority"] == "alta"
        assert session.get(Case, case.id).status == "en_atencion"

        for payload in (
            {"case_id": case.id, "status": "en_atencion"},
            {"case_id": case.id, "priority": "critica"},
        ):
            before_audits = len(_audits(session, "case.updated", str(case.id)))
            with pytest.raises(ToolValidationError, match="invalid arguments for cases.update"):
                _execute(session, "cases.update", payload, actor=actor)
            assert session.get(Case, case.id).status == "en_atencion"
            assert session.get(Case, case.id).priority == "alta"
            assert len(_audits(session, "case.updated", str(case.id))) == before_audits


def test_cases_update_amount_only_and_responsible_only_preserve_status(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        technician = _user(session, role="tecnico", active=True)
        case = _seed_case(session, customer=customer, status="escalado", priority="alta")
        session.commit()
        _execute(session, "cases.update", {"case_id": case.id, "amount": 25000}, actor=actor)
        session.commit()
        session.expire_all()
        assert session.get(Case, case.id).status == "escalado"
        _execute(
            session, "cases.update", {"case_id": case.id, "responsible_id": technician.id}, actor=actor
        )
        session.commit()
        session.expire_all()
        row = session.get(Case, case.id)
        assert (row.status, row.priority, row.responsible_id) == ("escalado", "alta", technician.id)


def test_cases_update_revalidates_responsible_eligibility(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="abierto")
        active_technician = _user(session, role="tecnico", active=True)
        inactive = _user(session, role="tecnico", active=False)
        session.commit()

        approval = _approve(
            session,
            "cases.update",
            {"case_id": case.id, "responsible_id": active_technician.id},
            actor=actor,
        )
        assert approval["execution_context"]["preconditions"]["responsible_target"] == {
            "id": active_technician.id,
            "username": active_technician.username,
            "role": "tecnico",
            "active": True,
        }
        result = _run(
            session,
            "cases.update",
            {"case_id": case.id, "responsible_id": active_technician.id},
            approval,
            actor=actor,
        )
        session.commit()
        assert result["result"]["responsible_id"] == active_technician.id
        assert session.get(Case, case.id).responsible_id == active_technician.id

        # Eligible at approval time, deactivated before execution: rejected without effect.
        stale_approval = _approve(
            session,
            "cases.update",
            {"case_id": case.id, "responsible_id": active_technician.id},
            actor=actor,
        )
        active_technician.active = False
        session.commit()
        with pytest.raises(ToolValidationError, match="responsible user is not eligible for cases"):
            _run(
                session,
                "cases.update",
                {"case_id": case.id, "responsible_id": active_technician.id},
                stale_approval,
                actor=actor,
            )

        before_audits = len(_audits(session, "case.updated", str(case.id)))
        for ineligible_id in (inactive.id, 999999):
            with pytest.raises(
                ToolValidationError, match="responsible user is not eligible for cases"
            ):
                _execute(
                    session,
                    "cases.update",
                    {"case_id": case.id, "responsible_id": ineligible_id},
                    actor=actor,
                )
            assert session.get(Case, case.id).responsible_id == active_technician.id
            assert len(_audits(session, "case.updated", str(case.id))) == before_audits

        cleared = _execute(
            session,
            "cases.update",
            {"case_id": case.id, "responsible_id": None},
            actor=actor,
        )
        session.commit()
        assert cleared["result"]["responsible_id"] is None
        assert session.get(Case, case.id).responsible_id is None


def test_cases_archive_and_unarchive_guards_audit_and_projection(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        open_case = _seed_case(session, customer=customer, status="abierto")
        closed_case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()

        with pytest.raises(ToolValidationError, match="^only closed cases can be archived$"):
            _execute(session, "cases.archive", {"case_id": open_case.id}, actor=actor)
        assert session.get(Case, open_case.id).archived_at is None
        assert _audits(session, "case.archived", str(open_case.id)) == []

        archived = _execute(session, "cases.archive", {"case_id": closed_case.id}, actor=actor)
        session.commit()
        assert list(archived["result"]) == EXPECTED_CASE_FIELDS
        archived_at = session.get(Case, closed_case.id).archived_at
        assert archived_at is not None
        assert archived["result"]["archived_at"] == archived_at.isoformat()
        audits = _audits(session, "case.archived", str(closed_case.id))
        assert len(audits) == 1
        assert audits[0].actor == actor.username
        assert audits[0].before == {"archived_at": None}
        assert audits[0].after == {"archived_at": archived_at.isoformat()}

        with pytest.raises(ToolValidationError, match="^case is not archived$"):
            _execute(session, "cases.unarchive", {"case_id": open_case.id}, actor=actor)
        assert _audits(session, "case.unarchived", str(open_case.id)) == []

        unarchived = _execute(session, "cases.unarchive", {"case_id": closed_case.id}, actor=actor)
        session.commit()
        assert list(unarchived["result"]) == EXPECTED_CASE_FIELDS
        assert unarchived["result"]["archived_at"] is None
        assert session.get(Case, closed_case.id).archived_at is None
        audits = _audits(session, "case.unarchived", str(closed_case.id))
        assert len(audits) == 1
        assert audits[0].actor == actor.username
        assert audits[0].before == {"archived_at": archived_at.isoformat()}
        assert audits[0].after == {"archived_at": None}


def test_cases_ack_guards_emergency_ack_raw_actor_and_audit(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        non_emergency = _seed_case(session, customer=customer, status="escalado", emergency=False)
        already_acked = _seed_case(
            session, customer=customer, status="escalado", emergency=True,
            acknowledged_at=datetime(2026, 1, 1, tzinfo=timezone.utc), ack_by="legacy-actor",
        )
        emergency = _seed_case(session, customer=customer, status="escalado", emergency=True)
        session.commit()

        with pytest.raises(
            ToolValidationError, match="^only emergency cases can be acknowledged$"
        ):
            _execute(session, "cases.ack", {"case_id": non_emergency.id}, actor=actor)
        with pytest.raises(ToolValidationError, match="^case is already acknowledged$"):
            _execute(session, "cases.ack", {"case_id": already_acked.id}, actor=actor)
        assert _audits(session, "case.acknowledged") == []

        result = _execute(session, "cases.ack", {"case_id": emergency.id}, actor=actor)
        session.commit()
        payload = result["result"]
        assert list(payload) == EXPECTED_CASE_FIELDS
        assert isinstance(payload["ack_by"], str)
        assert payload["ack_by"] == actor.username
        assert payload["acknowledged_at"] is not None
        assert payload["status"] == "escalado"

        row = session.get(Case, emergency.id)
        assert row.ack_by == actor.username
        assert row.acknowledged_at is not None
        assert row.status == "escalado"
        audits = _audits(session, "case.acknowledged", str(emergency.id))
        assert len(audits) == 1
        assert audits[0].actor == actor.username
        assert audits[0].before == {"acknowledged_at": None}
        assert audits[0].after["ack_by"] == actor.username
        assert audits[0].after["acknowledged_at"] == row.acknowledged_at.isoformat()
        assert audits[0].after["channel"] == "panel"


def test_cases_ack_rejects_closed_and_claims_legacy_customer_reply(migrated_db):
    legacy_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        closed = _seed_case(
            session, customer=customer, status="cerrado", emergency=True
        )
        legacy = _seed_case(
            session,
            customer=customer,
            status="escalado",
            emergency=True,
            acknowledged_at=legacy_at,
            ack_by="customer_reply",
        )
        session.commit()

        with pytest.raises(
            ToolValidationError,
            match="^only open emergency cases can be acknowledged$",
        ):
            _execute(session, "cases.ack", {"case_id": closed.id}, actor=actor)
        assert session.get(Case, closed.id).acknowledged_at is None
        assert _audits(session, "case.acknowledged", str(closed.id)) == []

        result = _execute(session, "cases.ack", {"case_id": legacy.id}, actor=actor)
        session.commit()
        assert result["result"]["ack_by"] == actor.username
        assert result["result"]["acknowledged_at"] != legacy_at.isoformat()
        row = session.get(Case, legacy.id)
        assert row.ack_by == actor.username
        assert row.acknowledged_at > legacy_at
        audits = _audits(session, "case.acknowledged", str(legacy.id))
        assert len(audits) == 1
        assert audits[0].actor == actor.username
        assert audits[0].before == {
            "acknowledged_at": legacy_at.isoformat(),
            "ack_by": "customer_reply",
        }
        assert audits[0].after["ack_by"] == actor.username
        assert audits[0].after["channel"] == "panel"


def test_cases_start_evaluation_records_raw_actor_audits_recalculates_customer(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, state=CustomerState.NUEVO)
        closed = _seed_case(session, customer=customer, status="cerrado")
        started = _seed_case(
            session, customer=customer, status="abierto",
            evaluation_started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            evaluation_started_by="legacy-actor",
        )
        open_case = _seed_case(session, customer=customer, status="abierto")
        session.commit()

        with pytest.raises(ToolValidationError, match="^only open cases can start evaluation$"):
            _execute(session, "cases.start_evaluation", {"case_id": closed.id}, actor=actor)
        with pytest.raises(ToolValidationError, match="^case evaluation has already started$"):
            _execute(session, "cases.start_evaluation", {"case_id": started.id}, actor=actor)
        assert _audits(session, "case.evaluation_started") == []

        result = _execute(
            session, "cases.start_evaluation", {"case_id": open_case.id}, actor=actor
        )
        session.commit()
        payload = result["result"]
        assert list(payload) == EXPECTED_CASE_FIELDS
        assert payload["evaluation_started_by"] == actor.username
        assert isinstance(payload["evaluation_started_by"], str)
        assert payload["evaluation_started_at"] is not None
        assert payload["status"] == "abierto"

        row = session.get(Case, open_case.id)
        assert row.evaluation_started_by == actor.username
        assert row.evaluation_started_at is not None
        audits = _audits(session, "case.evaluation_started", str(open_case.id))
        assert len(audits) == 1
        assert audits[0].actor == actor.username
        assert audits[0].after == {
            "evaluation_started_at": row.evaluation_started_at.isoformat(),
            "evaluation_started_by": actor.username,
        }
        assert customer.state is CustomerState.EN_EVALUACION
        derived = _audits(session, "customer.state_derived", str(customer.id))
        assert len(derived) == 1
        assert derived[0].actor == actor.username
        assert derived[0].after["state"] == "en_evaluacion"


def test_historical_actor_columns_reject_overlong_identifiers_without_writing(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session)
        open_case = _seed_case(session, customer=customer, status="abierto")
        emergency = _seed_case(session, customer=customer, status="escalado", emergency=True)
        session.commit()
        overlong = "x" * 101

        with pytest.raises(cases.CaseValidationError, match="actor"):
            cases.start_case_evaluation(session, open_case, actor=overlong)
        assert session.get(Case, open_case.id).evaluation_started_at is None
        assert session.get(Case, open_case.id).evaluation_started_by is None
        assert _audits(session, "case.evaluation_started", str(open_case.id)) == []

        with pytest.raises(cases.CaseValidationError, match="actor"):
            notify.acknowledge_case(session, emergency, actor=overlong)
        assert session.get(Case, emergency.id).acknowledged_at is None
        assert session.get(Case, emergency.id).ack_by is None
        assert _audits(session, "case.acknowledged", str(emergency.id)) == []


# ---------------------------------------------------------------------------
# T3/T4 — stale context, execution revalidation, replay, role and actor gates
# ---------------------------------------------------------------------------


def test_stale_case_preconditions_reject_execution_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="abierto")
        session.commit()

        arguments = {"case_id": case.id, "status": "pendiente"}
        approval = _approve(session, "cases.update", arguments, actor=actor)
        stored_plan = {"tool": "cases.update", "arguments": approval["arguments"]}

        cases.update_case(session, case, status="escalado", actor="other")
        session.commit()
        before_audits = len(_audits(session, "case.updated", str(case.id)))

        current_inputs = execution_context_inputs(
            session,
            "cases.update",
            arguments,
            actor=actor,
            actor_role=actor.role.value,
            scope=SCOPE,
        )
        current_context = {
            "tool": "cases.update",
            "arguments": approval["arguments"],
            **current_inputs,
        }
        assert validate_execution(stored_plan, approval, current_context=current_context) is False

        with pytest.raises(
            ToolValidationError, match="approval does not match exact tool arguments"
        ):
            _run(session, "cases.update", arguments, approval, actor=actor)

        assert session.get(Case, case.id).status == "escalado"
        assert len(_audits(session, "case.updated", str(case.id))) == before_audits


def test_execution_revalidates_guard_when_case_changed_after_approval(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="cerrado")
        session.commit()

        approval = _approve(session, "cases.archive", {"case_id": case.id}, actor=actor)
        cases.update_case(session, case, status="abierto", actor="other")
        session.commit()

        with pytest.raises(ToolValidationError, match="^only closed cases can be archived$"):
            _run(session, "cases.archive", {"case_id": case.id}, approval, actor=actor)
        assert session.get(Case, case.id).archived_at is None
        assert _audits(session, "case.archived", str(case.id)) == []


class _ResponderCompletions:
    def __init__(self, text="Listo."):
        self.text = text

    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))])
        ]


def test_approve_plan_replay_of_case_write_executes_once_and_keeps_recorded_result(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=_ResponderCompletions())
        ),
    )
    run_id = f"case-replay-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = _user(session, role="admin")
        customer = _seed_customer(session)
        case = _seed_case(session, customer=customer, status="escalado", emergency=True)
        case_id = case.id
        plan = {
            "kind": "tool",
            "tool": "cases.ack",
            "arguments": {"case_id": case_id},
            "summary": "Reconocer emergencia",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=user.id, proyecto="default", active_run_id=run_id, current_plan=plan
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        inputs = execution_context_inputs(
            session, plan["tool"], plan["arguments"], actor=user, actor_role="admin", scope=scope
        )
        approval = issue_approval(plan, context=inputs)
        thread.assistant_state = {
            "stage": "approval_pending",
            "execution_status": "pending",
            "approval": approval,
            "actor_role": "admin",
            "tool_results": [],
            "tool_steps": 0,
            "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
        }
        session.add(
            InternalChatMessage(
                thread_id=thread.id,
                author="admin",
                content="reconocé la emergencia",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()

        first = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()
        assert first is not None and first.status == "processed"
        original_id = first.id
        session.refresh(thread)

        replay = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()

        assert replay is not None and replay.id == original_id
        row = session.get(Case, case_id)
        assert row.ack_by == user.username
        assert row.acknowledged_at is not None
        audits = _audits(session, "case.acknowledged", str(case_id))
        assert len(audits) == 1
        assert audits[0].actor == user.username


@pytest.mark.parametrize("tool", CASE_WRITES)
def test_case_writes_are_denied_to_tecnico_role(migrated_db, tool):
    arguments = {
        "cases.create": {"customer_id": 1, "service": "reparacion"},
        "cases.update": {"case_id": 1, "priority": "alta"},
        "cases.archive": {"case_id": 1},
        "cases.unarchive": {"case_id": 1},
        "cases.ack": {"case_id": 1},
        "cases.start_evaluation": {"case_id": 1},
    }[tool]
    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="not authorized"):
            execute_tool(
                session,
                tool,
                arguments,
                whitelist=_whitelist(),
                role="tecnico",
                owner_id=1,
                trusted_thread_id=1,
            )


def test_case_write_handler_requires_authenticated_actor(migrated_db):
    with SessionLocal() as session:
        customer = _seed_customer(session)
        session.commit()
        arguments = {"customer_id": customer.id, "service": "reparacion"}
        approval = _approve(session, "cases.create", arguments, actor=None, role="admin")
        with pytest.raises(ToolValidationError, match="^authenticated actor required$"):
            _run(session, "cases.create", arguments, approval, actor=None, role="admin")
        assert session.scalar(select(func.count()).select_from(Case)) == 0
        assert _audits(session, "case.created") == []
