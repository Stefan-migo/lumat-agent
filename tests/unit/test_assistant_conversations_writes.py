"""Slice 4 unit contracts: conversation write args models, registry and approval digests.

No database is touched here: the Pydantic argument models, registry definitions and
canonical approval digests are exercised directly.
"""

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import consume_approval, issue_approval, validate_execution
from app.chat.assistant.tools import registry
from app.mcp.catalog import CATALOG_NAMES
from app.models import UserRole

CONVERSATION_WRITES = ("conversations.set_state", "conversations.assign")

FORBIDDEN_ARGUMENTS = (
    "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
    "expected_version", "preconditions",
)

SAMPLE_ARGUMENTS = {
    "conversations.set_state": {"conversation_id": 1, "state": "human"},
    "conversations.assign": {"conversation_id": 1, "responsible_id": None},
}


# ---------------------------------------------------------------------------
# S1/S3/S4 — argument models and type/identity boundaries
# ---------------------------------------------------------------------------


def test_conversation_set_state_args_accepts_only_canonical_states():
    model = registry.ConversationSetStateArgs
    for state in ("bot", "human", "closed"):
        parsed = model.model_validate({"conversation_id": 1, "state": state})
        assert parsed.conversation_id == 1
        assert parsed.state == state

    for invalid in (
        {"conversation_id": 0, "state": "human"},
        {"conversation_id": -1, "state": "human"},
        {"conversation_id": 1, "state": "open"},
        {"conversation_id": 1, "state": "HUMAN"},
        {"conversation_id": 1, "state": ""},
        {"conversation_id": 1, "state": None},
    ):
        with pytest.raises(ValueError):
            model.model_validate(invalid)


def test_conversation_assign_args_requires_nullable_responsible_id():
    model = registry.ConversationAssignArgs
    assert model.model_fields["responsible_id"].is_required()

    parsed = model.model_validate({"conversation_id": 1, "responsible_id": 7})
    assert parsed.responsible_id == 7
    assert parsed.model_dump() == {"conversation_id": 1, "responsible_id": 7}

    cleared = model.model_validate({"conversation_id": 1, "responsible_id": None})
    assert cleared.responsible_id is None
    assert cleared.model_dump() == {"conversation_id": 1, "responsible_id": None}

    for invalid in (
        {"conversation_id": 1},
        {"conversation_id": 0, "responsible_id": None},
        {"conversation_id": 1, "responsible_id": 0},
        {"conversation_id": 1, "responsible_id": -1},
    ):
        with pytest.raises(ValueError):
            model.model_validate(invalid)


@pytest.mark.parametrize("value", [True, False, 1.0, "1"])
def test_conversation_assign_args_strict_int_rejects_bool_float_and_string(value):
    with pytest.raises(ValueError):
        registry.ConversationAssignArgs.model_validate(
            {"conversation_id": 1, "responsible_id": value}
        )


@pytest.mark.parametrize("name", CONVERSATION_WRITES)
def test_conversation_write_args_models_forbid_identity_and_context_fields(name):
    model = registry.TOOL_REGISTRY[name].args_model
    for forbidden in FORBIDDEN_ARGUMENTS:
        assert forbidden not in model.model_fields, (name, forbidden)
        with pytest.raises(ValueError):
            model.model_validate({**SAMPLE_ARGUMENTS[name], forbidden: "x"})


# ---------------------------------------------------------------------------
# S1/S5 — registry, role allowlist, closed MCP catalog and execution providers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CONVERSATION_WRITES)
def test_conversation_write_tools_are_approved_default_writes_for_admin_and_operador_only(name):
    definition = registry.get_tool(name)
    assert definition.read_only is False
    assert definition.tier == "default"
    assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
    assert definition.external_io is False
    assert definition.justification.strip()
    assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
    assert registry.is_tool_allowed_for_role(name, "admin") is True
    assert registry.is_tool_allowed_for_role(name, "operador") is True
    assert registry.is_tool_allowed_for_role(name, "tecnico") is False
    assert name not in CATALOG_NAMES
    assert approval_module.EXECUTION_CONTEXT_PROVIDERS.get(name) is not None


def test_conversation_write_justifications_match_the_approval_table_contract():
    assert (
        registry.get_tool("conversations.set_state").justification
        == "Changes the state of a customer conversation every operator can see."
    )
    assert (
        registry.get_tool("conversations.assign").justification
        == "Assigns a customer conversation every operator can see to an operator."
    )


def test_conversation_write_descriptions_cover_states_eligibility_and_no_messages():
    set_state = registry.get_tool("conversations.set_state").description.lower()
    for token in (
        "bot", "human", "closed",
        "bot -> human", "human -> bot", "closed -> bot",
        "auto-assign", "never sends", "assistant",
    ):
        assert token in set_state, token

    assign = registry.get_tool("conversations.assign").description.lower()
    for token in (
        "active operator", "assign only themself", "clear only their own",
        "responsible_id", "null", "never sends",
    ):
        assert token in assign, token


def test_conversation_set_state_approval_digest_canonicalizes_state():
    plan = {
        "tool": "conversations.set_state",
        "arguments": {"conversation_id": 1, "state": "human"},
    }
    approval = issue_approval(plan)
    assert approval["arguments"] == {"conversation_id": 1, "state": "human"}
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True

    reordered = issue_approval(
        {"tool": "conversations.set_state", "arguments": {"state": "human", "conversation_id": 1}}
    )
    assert reordered["arguments"] == approval["arguments"]
    assert reordered["arguments_sha256"] == approval["arguments_sha256"]

    other_state = issue_approval(
        {"tool": "conversations.set_state", "arguments": {"conversation_id": 1, "state": "bot"}}
    )
    assert other_state["arguments_sha256"] != approval["arguments_sha256"]

    with pytest.raises(ValueError):
        issue_approval(
            {"tool": "conversations.set_state", "arguments": {"conversation_id": 1, "state": "open"}}
        )


def test_conversation_assign_approval_digest_distinguishes_null_from_value():
    null_plan = {
        "tool": "conversations.assign",
        "arguments": {"conversation_id": 1, "responsible_id": None},
    }
    null_approval = issue_approval(null_plan)
    assert null_approval["arguments"] == {"conversation_id": 1, "responsible_id": None}
    assert consume_approval(null_approval, null_approval["token"]) is True
    assert validate_execution(null_plan, null_approval) is True

    value_plan = {
        "tool": "conversations.assign",
        "arguments": {"conversation_id": 1, "responsible_id": 7},
    }
    value_approval = issue_approval(value_plan)
    assert value_approval["arguments"] == {"conversation_id": 1, "responsible_id": 7}
    assert value_approval["arguments_sha256"] != null_approval["arguments_sha256"]

    reordered = issue_approval(
        {"tool": "conversations.assign", "arguments": {"responsible_id": None, "conversation_id": 1}}
    )
    assert reordered["arguments"] == null_approval["arguments"]
    assert reordered["arguments_sha256"] == null_approval["arguments_sha256"]

    with pytest.raises(ValueError):
        issue_approval({"tool": "conversations.assign", "arguments": {"conversation_id": 1}})
