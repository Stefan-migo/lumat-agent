"""Unit contracts for customer write execution-context preconditions (T1, S0-S1)."""

from datetime import datetime, timezone
import inspect
from types import SimpleNamespace

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import consume_approval, issue_approval, validate_execution
from app.chat.assistant.tools import registry
from app.mcp.catalog import CATALOG_NAMES
from app.models import CustomerState, UserRole

CUSTOMER_WRITES = (
    "customers.create",
    "customers.update",
    "customers.set_state",
    "customers.archive",
    "customers.unarchive",
    "customers.merge",
)

FORBIDDEN_ARGUMENTS = (
    "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
    "expected_version", "preconditions", "execution_context", "scope",
)

SAMPLE_ARGUMENTS = {
    "customers.create": {"phone": "+56 9 1234 5678", "name": "Ana"},
    "customers.update": {"customer_id": 1, "name": "Ana Nueva", "email": "ana@example.com"},
    "customers.set_state": {"customer_id": 1, "state": "contactado", "reason": "manual"},
    "customers.archive": {"customer_id": 1},
    "customers.unarchive": {"customer_id": 1},
    "customers.merge": {"customer_id": 1, "other_customer_id": 2},
}


def _customer_snapshot(customer_id: int) -> dict:
    return {
        "id": customer_id,
        "phone_e164": f"+5690000000{customer_id}",
        "name": "Ana",
        "email": None,
        "comuna": None,
        "address": None,
        "state": "nuevo",
        "archived_at": None,
        "merged_into_customer_id": None,
    }


def _state_snapshot(customer_id: int) -> dict:
    return {
        "id": customer_id,
        "state": "nuevo",
        "archived_at": None,
        "merged_into_customer_id": None,
    }


class _FakeProviderSession:
    def __init__(self, customers):
        self._customers = {customer.id: customer for customer in customers}

    def get(self, _model, key):
        return self._customers.get(key)

    def scalar(self, *_args, **_kwargs):
        return None

    def scalars(self, *_args, **_kwargs):
        return iter(())


def _customer(customer_id: int, *, created_at=None):
    return SimpleNamespace(
        id=customer_id,
        phone_e164=f"+5690000000{customer_id}",
        name="Ana",
        email=None,
        comuna=None,
        address=None,
        state=CustomerState.NUEVO,
        archived_at=None,
        merged_into_customer_id=None,
        created_at=created_at or datetime(2026, 1, customer_id, tzinfo=timezone.utc),
    )


# ---------------------------------------------------------------------------
# S0/S4 — registration, contract and argument isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CUSTOMER_WRITES)
def test_customer_write_tools_register_execution_context_provider(name):
    definition = registry.get_tool(name)
    assert definition.read_only is False
    assert definition.tier == "default"
    assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
    assert definition.justification.strip()
    assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
    assert name not in CATALOG_NAMES
    provider = approval_module.EXECUTION_CONTEXT_PROVIDERS.get(name)
    assert provider is not None
    signature = inspect.signature(provider)
    assert list(signature.parameters)[:2] == ["session", "arguments"]
    assert signature.parameters["actor"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["actor"].default is None
    assert signature.parameters["scope"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["scope"].default is None


def test_existing_case_and_conversation_providers_remain_registered():
    expected = {
        "conversations.set_state", "conversations.assign", "conversations.reply",
        "conversations.retry_message", "cases.create", "cases.update", "cases.archive",
        "cases.unarchive", "cases.ack", "cases.start_evaluation",
    }
    assert expected <= set(approval_module.EXECUTION_CONTEXT_PROVIDERS)
    assert set(CUSTOMER_WRITES).isdisjoint(
        {"conversations.set_state", "conversations.assign", "conversations.reply",
         "conversations.retry_message", "cases.create", "cases.update", "cases.archive",
         "cases.unarchive", "cases.ack", "cases.start_evaluation"}
    )


@pytest.mark.parametrize("name", CUSTOMER_WRITES)
def test_customer_write_args_models_forbid_identity_and_context_fields(name):
    model = registry.TOOL_REGISTRY[name].args_model
    for forbidden in FORBIDDEN_ARGUMENTS:
        assert forbidden not in model.model_fields, (name, forbidden)
        with pytest.raises(ValueError):
            model.model_validate({**SAMPLE_ARGUMENTS[name], forbidden: "x"})


@pytest.mark.parametrize("name", CUSTOMER_WRITES)
def test_customer_write_preconditions_are_deterministic_and_server_derived(name):
    session = _FakeProviderSession([_customer(1), _customer(2)])
    actor = SimpleNamespace(id=7, username="oper", role=UserRole.OPERADOR)
    first = approval_module.execution_context_inputs(
        session, name, SAMPLE_ARGUMENTS[name], actor=actor,
        actor_role="operador", scope={"thread_id": 1, "proyecto": "default"},
    )
    second = approval_module.execution_context_inputs(
        session, name, SAMPLE_ARGUMENTS[name], actor=actor,
        actor_role="operador", scope={"thread_id": 1, "proyecto": "default"},
    )
    assert first["preconditions"]
    assert first["preconditions"] == second["preconditions"]
    assert first["effects"] == second["effects"]
    assert first["recipient"] is None
    assert first["effects"]["entity"] == "customer"
    assert "preconditions" not in registry.TOOL_REGISTRY[name].args_model.model_fields


def test_customer_create_provider_normalizes_phone_in_preconditions_only():
    session = _FakeProviderSession([])
    raw = approval_module.execution_context_inputs(
        session, "customers.create", {"phone": "+56 9 1234 5678"},
    )
    compact = approval_module.execution_context_inputs(
        session, "customers.create", {"phone": "+56912345678"},
    )
    assert raw["preconditions"] == {
        "phone_e164": "+56912345678",
        "existing_customer_id": None,
    }
    assert raw["preconditions"] == compact["preconditions"]
    assert raw["effects"]["entity"] == "customer"
    assert raw["effects"]["operation"] == "create"


def test_customer_merge_provider_captures_both_customers_and_resolution():
    session = _FakeProviderSession([_customer(1), _customer(2)])
    captured = approval_module.execution_context_inputs(
        session, "customers.merge", {"customer_id": 1, "other_customer_id": 2},
    )
    assert captured["preconditions"] == {
        "first": _customer_snapshot(1),
        "second": _customer_snapshot(2),
        "resolution": {"survivor_id": 1, "loser_id": 2},
        "survivor": {"id": 1, "archived": False, "state": "nuevo"},
        "incoming_open_work": {
            "open_cases": [], "booked_visits": [], "has_open_work": False,
        },
    }
    assert captured["effects"]["entity"] == "customer"
    assert captured["effects"]["operation"] == "merge"
    assert captured["effects"]["survivor_id"] == 1
    assert captured["effects"]["loser_id"] == 2
    assert captured["effects"]["new_cycle"] is False
    assert captured["effects"]["new_cycle_message"] is None


def test_customer_write_approval_context_round_trip_uses_preconditions():
    session = _FakeProviderSession([_customer(1)])
    arguments = {"customer_id": 1, "name": "Ana Nueva"}
    inputs = approval_module.execution_context_inputs(
        session, "customers.update", arguments,
        actor=SimpleNamespace(id=1, username="admin", role=UserRole.ADMIN),
        actor_role="admin", scope={"thread_id": 1, "proyecto": "default"},
    )
    plan = {"tool": "customers.update", "arguments": arguments}
    approval = issue_approval(plan, context=inputs)
    assert approval["execution_context"]["preconditions"] == {
        "customer": _customer_snapshot(1),
    }
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True


# ---------------------------------------------------------------------------
# S0/S4 — contract table: missing or malformed snapshots are refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("handler_name", "args_model", "arguments", "execution_context"),
    [
        ("_create_customer", registry.CustomerCreateArgs, {"phone": "+56912345678"}, None),
        ("_create_customer", registry.CustomerCreateArgs, {"phone": "+56912345678"}, {"preconditions": {}}),
        ("_create_customer", registry.CustomerCreateArgs, {"phone": "+56912345678"}, {"preconditions": {"phone_e164": "+56912345678"}}),
        ("_create_customer", registry.CustomerCreateArgs, {"phone": "+56912345678"}, {"preconditions": {"phone_e164": "+56912345678", "existing_customer_id": 9}}),
        ("_create_customer", registry.CustomerCreateArgs, {"phone": "+56912345678"}, {"preconditions": {"phone_e164": "  ", "existing_customer_id": None}}),
        ("_update_customer", registry.CustomerUpdateArgs, {"customer_id": 1, "name": "Ana"}, None),
        ("_update_customer", registry.CustomerUpdateArgs, {"customer_id": 1, "name": "Ana"}, {"preconditions": {}}),
        ("_update_customer", registry.CustomerUpdateArgs, {"customer_id": 1, "name": "Ana"}, {"preconditions": {"customer": {"id": 1}}}),
        ("_update_customer", registry.CustomerUpdateArgs, {"customer_id": 1, "name": "Ana"}, {"preconditions": {"customer": {**_customer_snapshot(1), "id": "1"}}}),
        ("_set_customer_state", registry.CustomerSetStateArgs, {"customer_id": 1, "state": "contactado"}, None),
        ("_set_customer_state", registry.CustomerSetStateArgs, {"customer_id": 1, "state": "contactado"}, {"preconditions": {}}),
        ("_set_customer_state", registry.CustomerSetStateArgs, {"customer_id": 1, "state": "contactado"}, {"preconditions": {"customer": _state_snapshot(1)}}),
        ("_set_customer_state", registry.CustomerSetStateArgs, {"customer_id": 1, "state": "finalizado"}, {"preconditions": {"customer": _state_snapshot(1)}}),
        ("_archive_customer", registry.CustomerIdArgs, {"customer_id": 1}, None),
        ("_archive_customer", registry.CustomerIdArgs, {"customer_id": 1}, {"preconditions": {}}),
        ("_archive_customer", registry.CustomerIdArgs, {"customer_id": 1}, {"preconditions": {"customer": {"id": 1}}}),
        ("_archive_customer", registry.CustomerIdArgs, {"customer_id": 1}, {"preconditions": {"customer": {"id": "1", "archived_at": None}}}),
        ("_unarchive_customer", registry.CustomerIdArgs, {"customer_id": 1}, None),
        ("_unarchive_customer", registry.CustomerIdArgs, {"customer_id": 1}, {"preconditions": {"customer": {"id": 1}}}),
        ("_merge_customer", registry.CustomerMergeArgs, {"customer_id": 1, "other_customer_id": 2}, None),
        ("_merge_customer", registry.CustomerMergeArgs, {"customer_id": 1, "other_customer_id": 2}, {"preconditions": {}}),
        ("_merge_customer", registry.CustomerMergeArgs, {"customer_id": 1, "other_customer_id": 2}, {"preconditions": {"first": _customer_snapshot(1), "second": _customer_snapshot(2)}}),
        ("_merge_customer", registry.CustomerMergeArgs, {"customer_id": 1, "other_customer_id": 2}, {"preconditions": {"first": {"id": 1}, "second": _customer_snapshot(2), "resolution": {"survivor_id": 1, "loser_id": 2}}}),
        ("_merge_customer", registry.CustomerMergeArgs, {"customer_id": 1, "other_customer_id": 2}, {"preconditions": {"first": _customer_snapshot(1), "second": _customer_snapshot(2), "resolution": {"survivor_id": 1, "loser_id": 1}}}),
    ],
)
def test_customer_write_handlers_require_approved_preconditions(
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
