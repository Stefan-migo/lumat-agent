"""Slice 3 unit contracts: case domain rules, argument models, registry and approval digests.

No database is touched here: the domain validators, Pydantic argument models, registry
definitions and canonical approval digests are exercised directly.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import consume_approval, issue_approval, validate_execution
from app.chat.assistant.tools import registry
from app.mcp.catalog import CATALOG_NAMES
from app.models import UserRole
from app.services import cases, users

CASE_WRITES = (
    "cases.create",
    "cases.update",
    "cases.archive",
    "cases.unarchive",
    "cases.ack",
    "cases.start_evaluation",
)


# ---------------------------------------------------------------------------
# S1 — canonical domain vocabulary and shared validators
# ---------------------------------------------------------------------------


def test_canonical_vocabularies_and_clp_bound_are_defined_in_the_domain():
    assert cases.CASE_STATUS_VALUES == frozenset({
        "abierto", "pendiente", "en_evaluacion", "escalado",
        "cerrado", "closed", "finalizado", "cancelado",
    })
    assert cases.CASE_PRIORITY_VALUES == frozenset({"baja", "media", "alta", "urgente"})
    assert cases.MAX_CLP_AMOUNT == 2**53 - 1
    assert issubclass(cases.CaseValidationError, ValueError)


@pytest.mark.parametrize("value", sorted(cases.CASE_STATUS_VALUES))
def test_validate_case_status_accepts_canonical_values(value):
    assert cases.validate_case_status(value) == value


@pytest.mark.parametrize("value", [None, 1, [], "", "   ", "en_atencion", " EN_ATENCION "])
def test_validate_case_status_rejects_invalid_values_naming_the_field(value):
    with pytest.raises(cases.CaseValidationError, match="status"):
        cases.validate_case_status(value)


def test_validate_case_status_normalizes_case_and_whitespace_syntactically():
    # U1 (L6): normalization runs before the vocabulary check, so the uppercase
    # spelling of a canonical status resolves to the canonical value.
    assert cases.validate_case_status("ESCALADO") == "escalado"
    assert cases.validate_case_status(" ABIERTO ") == "abierto"


@pytest.mark.parametrize("value", sorted(cases.CASE_PRIORITY_VALUES))
def test_validate_case_priority_accepts_canonical_values(value):
    assert cases.validate_case_priority(value) == value


@pytest.mark.parametrize("value", [None, 1, [], "", "  ", "critica", "normal", "Normal"])
def test_validate_case_priority_rejects_invalid_values_naming_the_field(value):
    with pytest.raises(cases.CaseValidationError, match="priority"):
        cases.validate_case_priority(value)


def test_validate_case_priority_normalizes_case_and_whitespace_syntactically():
    assert cases.validate_case_priority("ALTA") == "alta"
    assert cases.validate_case_priority(" MEDIA ") == "media"
    with pytest.raises(cases.CaseValidationError, match="priority"):
        cases.validate_case_priority("Normal")


@pytest.mark.parametrize("value", [0, 1, 125000, cases.MAX_CLP_AMOUNT])
def test_validate_clp_amount_accepts_non_negative_integers_up_to_the_exact_bound(value):
    assert cases.validate_clp_amount(value) == value


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        1.0,
        float("nan"),
        float("inf"),
        float("-inf"),
        "100",
        Decimal("10"),
        Decimal("10.5"),
        -1,
        cases.MAX_CLP_AMOUNT + 1,
    ],
)
def test_validate_clp_amount_rejects_booleans_non_integers_non_finite_negative_and_overflow(value):
    with pytest.raises(cases.CaseValidationError, match="amount"):
        cases.validate_clp_amount(value)


def test_validate_case_amount_keeps_none_and_zero_semantics():
    assert cases.validate_case_amount(None) is None
    assert cases.validate_case_amount(0) == 0
    assert cases.validate_case_amount(cases.MAX_CLP_AMOUNT) == cases.MAX_CLP_AMOUNT
    with pytest.raises(cases.CaseValidationError, match="amount"):
        cases.validate_case_amount(True)


@pytest.mark.parametrize("value", ["oper", "a" * 100])
def test_validate_actor_identifier_accepts_non_empty_strings_up_to_the_column(value):
    assert cases.validate_actor_identifier(value) == value


@pytest.mark.parametrize("value", [None, 1, "", "   ", "a" * 101])
def test_validate_actor_identifier_rejects_blank_non_string_and_overlong_values(value):
    with pytest.raises(cases.CaseValidationError, match="actor"):
        cases.validate_actor_identifier(value)


def test_case_guards_return_the_domain_messages():
    open_case = SimpleNamespace(
        status="abierto", archived_at=None, emergency=False,
        acknowledged_at=None, evaluation_started_at=None,
    )
    with pytest.raises(cases.CaseValidationError, match="^only closed cases can be archived$"):
        cases.assert_case_archivable(open_case)
    with pytest.raises(cases.CaseValidationError, match="^case is not archived$"):
        cases.assert_case_unarchivable(open_case)
    with pytest.raises(cases.CaseValidationError, match="^only emergency cases can be acknowledged$"):
        cases.assert_case_acknowledgeable(open_case)
    with pytest.raises(cases.CaseValidationError, match="^case evaluation has already started$"):
        cases.assert_case_evaluation_startable(
            SimpleNamespace(status="abierto", evaluation_started_at="2026-01-01T00:00:00+00:00")
        )
    with pytest.raises(cases.CaseValidationError, match="^only open cases can start evaluation$"):
        cases.assert_case_evaluation_startable(
            SimpleNamespace(status="cerrado", evaluation_started_at=None)
        )

    closed = SimpleNamespace(
        status="cerrado", archived_at="2026-01-01T00:00:00+00:00", emergency=True,
        acknowledged_at="2026-01-01T00:00:00+00:00", evaluation_started_at=None,
    )
    cases.assert_case_archivable(closed)
    cases.assert_case_unarchivable(closed)
    with pytest.raises(cases.CaseValidationError, match="^case is already acknowledged$"):
        cases.assert_case_acknowledgeable(closed)
    cases.assert_case_acknowledgeable(
        SimpleNamespace(status="abierto", emergency=True, acknowledged_at=None)
    )
    cases.assert_case_evaluation_startable(open_case)


def test_pending_emergency_and_team_acknowledgeable_rules():
    pending = SimpleNamespace(
        status="abierto", emergency=True, acknowledged_at=None, ack_by=None
    )
    assert cases.is_pending_emergency(pending) is True
    assert cases.case_acknowledgeable_by_team(pending) is True
    cases.assert_case_acknowledgeable(pending)

    legacy = SimpleNamespace(
        status="pendiente",
        emergency=True,
        acknowledged_at="2025-01-01T00:00:00+00:00",
        ack_by="customer_reply",
    )
    assert cases.CUSTOMER_REPLY_ACTOR == "customer_reply"
    assert cases.is_pending_emergency(legacy) is False
    assert cases.case_acknowledgeable_by_team(legacy) is True
    cases.assert_case_acknowledgeable(legacy)

    team_acked = SimpleNamespace(
        status="abierto",
        emergency=True,
        acknowledged_at="2025-01-01T00:00:00+00:00",
        ack_by="oper",
    )
    assert cases.is_pending_emergency(team_acked) is False
    assert cases.case_acknowledgeable_by_team(team_acked) is False
    with pytest.raises(cases.CaseValidationError, match="^case is already acknowledged$"):
        cases.assert_case_acknowledgeable(team_acked)

    closed_pending = SimpleNamespace(
        status="cerrado", emergency=True, acknowledged_at=None, ack_by=None
    )
    assert cases.is_pending_emergency(closed_pending) is False
    assert cases.case_acknowledgeable_by_team(closed_pending) is False
    with pytest.raises(
        cases.CaseValidationError,
        match="^only open emergency cases can be acknowledged$",
    ):
        cases.assert_case_acknowledgeable(closed_pending)

    closed_legacy = SimpleNamespace(
        status="cancelado",
        emergency=True,
        acknowledged_at="2025-01-01T00:00:00+00:00",
        ack_by="customer_reply",
    )
    assert cases.case_acknowledgeable_by_team(closed_legacy) is False
    with pytest.raises(
        cases.CaseValidationError,
        match="^only open emergency cases can be acknowledged$",
    ):
        cases.assert_case_acknowledgeable(closed_legacy)

    non_emergency = SimpleNamespace(
        status="abierto", emergency=False, acknowledged_at=None, ack_by=None
    )
    assert cases.is_pending_emergency(non_emergency) is False
    assert cases.case_acknowledgeable_by_team(non_emergency) is False


def test_pending_emergency_expressions_accept_an_aliased_case():
    from sqlalchemy import select
    from sqlalchemy.orm import aliased

    from app.models import Case

    alias = aliased(Case)
    sql = str(select(alias.id).where(cases.pending_emergency_expr(alias)))
    assert "cases_1.emergency IS true" in sql
    assert "cases_1.acknowledged_at IS NULL" in sql
    assert "cases_1.status IS NULL" in sql


class _FakeSession:
    def __init__(self, user=None):
        self.user = user

    def get(self, _model, ident):
        if self.user is None or self.user.id != ident:
            return None
        return self.user


def test_validate_case_responsible_accepts_none_and_active_eligible_users():
    user = SimpleNamespace(id=5, username="tec", role=UserRole.TECNICO, active=True)
    session = _FakeSession(user)
    assert cases.validate_case_responsible(session, None) is None
    assert cases.validate_case_responsible(session, 5) == 5


@pytest.mark.parametrize("value", [True, False, 0, -1, "5"])
def test_validate_case_responsible_rejects_invalid_identifiers(value):
    with pytest.raises(cases.CaseValidationError, match="responsible_id"):
        cases.validate_case_responsible(_FakeSession(), value)


def test_validate_case_responsible_rejects_missing_and_inactive_users():
    with pytest.raises(cases.CaseValidationError, match="^responsible user is not eligible for cases$"):
        cases.validate_case_responsible(_FakeSession(None), 5)
    inactive = SimpleNamespace(id=5, username="tec", role=UserRole.TECNICO, active=False)
    with pytest.raises(cases.CaseValidationError, match="^responsible user is not eligible for cases$"):
        cases.validate_case_responsible(_FakeSession(inactive), 5)


def test_eligible_responsible_user_rejects_bad_inputs_and_enforces_conversation_actor_rule():
    technician = SimpleNamespace(id=5, username="tec", role=UserRole.TECNICO, active=True)
    operator = SimpleNamespace(id=7, username="oper", role=UserRole.OPERADOR, active=True)
    session = _FakeSession(technician)
    with pytest.raises(ValueError, match="domain"):
        users.eligible_responsible_user(session, domain="nope", user_id=5)
    assert users.eligible_responsible_user(session, domain="cases", user_id=True) is None
    assert users.eligible_responsible_user(session, domain="cases", user_id="5") is None
    assert users.eligible_responsible_user(session, domain="cases", user_id=0) is None
    assert users.eligible_responsible_user(session, domain="cases", user_id=5) is technician

    operator_session = _FakeSession(operator)
    assert users.eligible_responsible_user(
        operator_session, domain="conversations", user_id=7, actor=None
    ) is None
    assert users.eligible_responsible_user(
        operator_session, domain="conversations", user_id=7, actor=operator
    ) is operator
    admin = SimpleNamespace(id=1, username="admin", role=UserRole.ADMIN, active=True)
    assert users.eligible_responsible_user(
        operator_session, domain="conversations", user_id=7, actor=admin
    ) is operator
    # S4/U4: conversations admit active admins as eligible destinations.
    assert users.eligible_responsible_user(
        _FakeSession(admin), domain="conversations", user_id=1, actor=admin
    ) is admin


def test_set_case_priority_moves_the_audited_contract_into_the_domain():
    class _AuditSession:
        def __init__(self):
            self.added = []
            self.flushed = 0

        def add(self, obj):
            self.added.append(obj)

        def flush(self):
            self.flushed += 1

    session = _AuditSession()
    case = SimpleNamespace(id=9, priority="media")
    assert cases.set_case_priority(session, case, "alta", actor="oper") is case
    assert case.priority == "alta"
    assert len(session.added) == 1
    audit = session.added[0]
    assert audit.action == "case.updated"
    assert audit.actor == "oper"
    assert audit.entity == "case"
    assert audit.entity_id == "9"
    assert audit.before == {"priority": "media"}
    assert audit.after == {"priority": "alta"}
    assert session.flushed == 1

    cases.set_case_priority(session, case, "alta", actor="oper")
    assert len(session.added) == 1
    assert session.flushed == 1


# ---------------------------------------------------------------------------
# S2/S4/S5 — argument models and type/identity boundaries
# ---------------------------------------------------------------------------


def test_case_create_args_validates_fields_bounds_and_identity_rejection():
    model = registry.CaseCreateArgs
    parsed = model.model_validate({"customer_id": 3, "service": "reparacion", "summary": "hola"})
    assert parsed.customer_id == 3
    assert parsed.service == "reparacion"
    assert parsed.summary == "hola"
    assert parsed.amount is None

    assert model.model_validate({"customer_id": 3, "service": "reparacion", "amount": 0}).amount == 0
    assert model.model_validate({"customer_id": 3, "service": "reparacion", "amount": None}).amount is None

    for invalid in (
        {"customer_id": 0, "service": "reparacion"},
        {"customer_id": 3, "service": ""},
        {"customer_id": 3, "service": "   "},
        {"customer_id": 3, "service": "x" * 101},
        {"customer_id": 3, "service": "reparacion", "summary": "x" * 6001},
        {"customer_id": 3, "service": "reparacion", "amount": True},
        {"customer_id": 3, "service": "reparacion", "amount": 1.5},
        {"customer_id": 3, "service": "reparacion", "amount": -1},
    ):
        with pytest.raises(ValueError):
            model.model_validate(invalid)

    for forbidden in (
        "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
        "expected_version", "preconditions",
    ):
        with pytest.raises(ValueError):
            model.model_validate({"customer_id": 3, "service": "reparacion", forbidden: "x"})


def test_case_update_args_requires_a_meaningful_field_and_accepts_explicit_nulls():
    model = registry.CaseUpdateArgs
    assert model.model_validate({"case_id": 1, "priority": "alta"}).priority == "alta"
    assert model.model_validate({"case_id": 1, "status": "en_evaluacion"}).status == "en_evaluacion"
    assert model.model_validate({"case_id": 1, "priority": None}).priority is None
    assert model.model_validate({"case_id": 1, "responsible_id": None}).responsible_id is None
    assert model.model_validate({"case_id": 1, "amount": None}).amount is None
    assert model.model_validate({"case_id": 1, "amount": 0}).amount == 0
    # An explicit status=null is not by itself a meaningful update.
    assert model.model_validate(
        {"case_id": 1, "status": None, "priority": "alta"}
    ).status is None

    for invalid in (
        {"case_id": 1},
        {"case_id": 1, "status": None},
        {"case_id": 0, "priority": "alta"},
        {"case_id": 1, "status": "en_atencion"},
        {"case_id": 1, "priority": "critica"},
    ):
        with pytest.raises(ValueError):
            model.model_validate(invalid)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount", True),
        ("amount", False),
        ("amount", 1.0),
        ("amount", "100"),
        ("amount", Decimal("10")),
        ("amount", -1),
        ("amount", cases.MAX_CLP_AMOUNT + 1),
        ("responsible_id", True),
        ("responsible_id", 1.0),
        ("responsible_id", "1"),
        ("responsible_id", Decimal("1")),
        ("responsible_id", 0),
        ("responsible_id", -1),
    ],
)
def test_case_update_args_rejects_non_strict_types_and_out_of_range_values(field, value):
    with pytest.raises(ValueError):
        registry.CaseUpdateArgs.model_validate({"case_id": 1, field: value})


def test_case_update_args_rejects_identity_and_execution_context_arguments():
    for forbidden in (
        "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
        "expected_version", "preconditions",
    ):
        with pytest.raises(ValueError):
            registry.CaseUpdateArgs.model_validate(
                {"case_id": 1, "priority": "alta", forbidden: "x"}
            )


def test_case_update_model_dump_preserves_omitted_versus_explicit_null_round_trip():
    omitted = registry.CaseUpdateArgs.model_validate({"case_id": 1, "priority": "alta"})
    assert omitted.model_dump() == {"case_id": 1, "priority": "alta"}

    explicit_null = registry.CaseUpdateArgs.model_validate({"case_id": 1, "amount": None})
    assert explicit_null.model_dump() == {"case_id": 1, "amount": None}

    zero = registry.CaseUpdateArgs.model_validate({"case_id": 1, "amount": 0})
    assert zero.model_dump() == {"case_id": 1, "amount": 0}

    for model in (omitted, explicit_null, zero):
        reparsed = registry.CaseUpdateArgs.model_validate(model.model_dump())
        assert reparsed.model_fields_set == model.model_fields_set


def test_all_case_write_args_models_forbid_identity_and_context_fields():
    for name in CASE_WRITES:
        model = registry.TOOL_REGISTRY[name].args_model
        for forbidden in (
            "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
            "expected_version", "preconditions",
        ):
            assert forbidden not in model.model_fields, (name, forbidden)


# ---------------------------------------------------------------------------
# S4 — registry, role allowlist, closed MCP catalog and execution providers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CASE_WRITES)
def test_case_write_tools_are_approved_default_writes_for_admin_and_operador_only(name):
    definition = registry.get_tool(name)
    assert definition.read_only is False
    assert definition.tier == "default"
    assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
    assert definition.justification.strip()
    assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
    assert registry.is_tool_allowed_for_role(name, "admin") is True
    assert registry.is_tool_allowed_for_role(name, "operador") is True
    assert registry.is_tool_allowed_for_role(name, "tecnico") is False
    assert name not in CATALOG_NAMES
    assert approval_module.EXECUTION_CONTEXT_PROVIDERS.get(name) is not None


def test_case_write_descriptions_explain_d3_and_d7_distinctions():
    update = registry.get_tool("cases.update").description
    lowered = update.lower()
    assert "clp" in lowered
    assert "null" in update and "0" in update
    assert "en_evaluacion" in update
    assert "escalado" in update
    assert "urgente" in update
    assert "start_evaluation" in lowered
    assert "handoff" in lowered
    assert "emergency" in lowered

    create = registry.get_tool("cases.create").description.lower()
    assert "no conversation" in create
    assert "start evaluation" in create or "start_evaluation" in create

    archive = registry.get_tool("cases.archive").description.lower()
    assert "only closed cases" in archive
    unarchive = registry.get_tool("cases.unarchive").description.lower()
    assert "only archived" in unarchive

    ack = registry.get_tool("cases.ack").description.lower()
    assert "emergency" in ack
    assert "open" in ack
    assert "ack_by" in ack
    assert "does not change status" in ack

    evaluation = registry.get_tool("cases.start_evaluation").description.lower()
    assert "evaluation_started_by" in evaluation
    assert "evaluation_started_at" in evaluation
    assert "recalculate" in evaluation


def test_case_update_approval_digest_distinguishes_omitted_null_and_zero():
    omitted_plan = {"tool": "cases.update", "arguments": {"case_id": 1, "priority": "alta"}}
    omitted = issue_approval(omitted_plan)
    assert omitted["arguments"] == {"case_id": 1, "priority": "alta"}
    assert consume_approval(omitted, omitted["token"]) is True
    assert validate_execution(omitted_plan, omitted) is True

    explicit_null_plan = {"tool": "cases.update", "arguments": {"case_id": 1, "amount": None}}
    explicit_null = issue_approval(explicit_null_plan)
    assert explicit_null["arguments"] == {"case_id": 1, "amount": None}
    assert explicit_null["arguments_sha256"] != omitted["arguments_sha256"]
    assert consume_approval(explicit_null, explicit_null["token"]) is True
    assert validate_execution(explicit_null_plan, explicit_null) is True

    zero_plan = {"tool": "cases.update", "arguments": {"case_id": 1, "amount": 0}}
    zero = issue_approval(zero_plan)
    assert zero["arguments"] == {"case_id": 1, "amount": 0}
    assert zero["arguments_sha256"] != explicit_null["arguments_sha256"]

    reordered = issue_approval(
        {"tool": "cases.update", "arguments": {"amount": None, "case_id": 1}}
    )
    assert reordered["arguments"] == explicit_null["arguments"]
    assert reordered["arguments_sha256"] == explicit_null["arguments_sha256"]


@pytest.mark.parametrize(
    ("handler_name", "args_model", "arguments", "execution_context"),
    [
        ("_create_case", registry.CaseCreateArgs, {"customer_id": 1, "service": "reparacion"}, None),
        ("_create_case", registry.CaseCreateArgs, {"customer_id": 1, "service": "reparacion"}, {"preconditions": {}}),
        ("_create_case", registry.CaseCreateArgs, {"customer_id": 1, "service": "reparacion"}, {"preconditions": {"customer": {"id": 1}}}),
        ("_create_case", registry.CaseCreateArgs, {"customer_id": 1, "service": "reparacion"}, {"preconditions": {"customer": {"id": "1", "archived": False}}}),
        ("_update_case_tool", registry.CaseUpdateArgs, {"case_id": 1, "priority": "alta"}, None),
        ("_update_case_tool", registry.CaseUpdateArgs, {"case_id": 1, "priority": "alta"}, {"preconditions": {}}),
        ("_update_case_tool", registry.CaseUpdateArgs, {"case_id": 1, "priority": "alta"}, {"preconditions": {"case": {"id": "1"}}}),
        ("_update_case_tool", registry.CaseUpdateArgs, {"case_id": 1, "priority": "alta"}, {"preconditions": {"case": {"id": 1}, "responsible_target": "bad"}}),
        ("_archive_case_tool", registry.CaseGetArgs, {"case_id": 1}, None),
        ("_unarchive_case_tool", registry.CaseGetArgs, {"case_id": 1}, {"preconditions": {}}),
        ("_ack_case_tool", registry.CaseGetArgs, {"case_id": 1}, {"preconditions": {"case": {}}}),
        ("_start_evaluation_tool", registry.CaseGetArgs, {"case_id": 1}, None),
        ("_start_evaluation_tool", registry.CaseGetArgs, {"case_id": 1}, {"preconditions": {"case": {"id": True}}}),
    ],
)
def test_case_write_handlers_require_approved_preconditions(
    handler_name, args_model, arguments, execution_context
):
    handler = getattr(registry, handler_name)
    with pytest.raises(
        registry.ToolValidationError, match="^approval preconditions are required$"
    ):
        handler(
            None,
            args_model.model_validate(arguments),
            actor={"username": "oper"},
            execution_context=execution_context,
        )


def test_public_approval_keeps_existing_and_new_cycle_effect_keys():
    """F2: public approval effects keep baseline tool-specific keys plus new-cycle keys."""
    from app.services import agent_chat

    approval = {
        "tool": "cases.update",
        "execution_context": {
            "effects": {
                "entity": "case",
                "operation": "update",
                "fields": ["status", "priority"],
                "reopen": True,
                "new_cycle": True,
                "new_cycle_message": "Se iniciará un nuevo ciclo de atención.",
            }
        },
    }
    public = agent_chat._public_approval(approval)
    assert public["effects"] == {
        "entity": "case",
        "operation": "update",
        "fields": ["status", "priority"],
        "reopen": True,
        "new_cycle": True,
        "new_cycle_message": "Se iniciará un nuevo ciclo de atención.",
    }
