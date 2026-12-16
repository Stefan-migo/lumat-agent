"""Slice 1 foundations: authenticated actor, approval execution context, idempotency limits."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from app.chat.assistant.approval import (
    EXECUTION_CONTEXT_PROVIDERS,
    ApprovalStaleError,
    consume_approval,
    execution_context_digest,
    execution_context_inputs,
    execution_context_mismatch,
    issue_approval,
    validate_approval,
    validate_execution,
)
from app.chat.assistant.nodes import _tool_failure_retryable
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import (
    TOOL_REGISTRY,
    ToolDefinition,
    ToolValidationError,
    execute_tool,
)
from app.models import User

FORBIDDEN_ARGUMENT_KEYS = {
    "owner_id",
    "user_id",
    "role",
    "actor",
    "request_id",
    "operation_id",
    "expected_version",
    "preconditions",
}
UPDATE_PLAN = {"tool": "settings.update", "arguments": {"key": "tone.style", "value": "formal"}}


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Session:
    def __init__(self, user=None):
        self.user = user
        self.get_calls = []

    def get(self, model, ident):
        self.get_calls.append((model, ident))
        return self.user if self.user is not None and getattr(self.user, "id", None) == ident else None


def _install_tool(monkeypatch, name, handler, *, read_only=True):
    definition = ToolDefinition(
        name, _NoArgs, read_only, handler, "test tool", tier="default"
    )
    monkeypatch.setitem(TOOL_REGISTRY, name, definition)
    monkeypatch.setattr(registry, "is_tool_allowed_for_role", lambda _name, _role: True)


def _schema_keys(node):
    keys = set()
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            keys |= set(properties)
        for value in node.values():
            keys |= _schema_keys(value)
    elif isinstance(node, list):
        for value in node:
            keys |= _schema_keys(value)
    return keys


def test_execute_tool_resolves_actor_once_and_delivers_it_to_a_declaring_handler(monkeypatch):
    owner = SimpleNamespace(id=42, username="ana")
    session = _Session(owner)
    seen = []

    def handler(_session, _args, *, actor=None):
        seen.append(actor)
        return {"ok": True}

    _install_tool(monkeypatch, "test.actor_tool", handler)

    result = execute_tool(session, "test.actor_tool", {}, role="admin", owner_id=42)

    assert result["status"] == "completed"
    assert seen == [owner]
    assert session.get_calls == [(User, 42)]


def test_execute_tool_does_not_deliver_actor_to_a_handler_that_does_not_declare_it(monkeypatch):
    owner = SimpleNamespace(id=42, username="ana")
    session = _Session(owner)
    seen = []

    def handler(_session, _args, **kwargs):
        seen.append(kwargs)
        return {"ok": True}

    _install_tool(monkeypatch, "test.no_actor_tool", handler)

    result = execute_tool(session, "test.no_actor_tool", {}, role="admin", owner_id=42)

    assert result["status"] == "completed"
    assert seen == [{}]


@pytest.mark.parametrize("key", sorted(FORBIDDEN_ARGUMENT_KEYS))
def test_identity_and_context_arguments_are_rejected_by_a_real_tool(key):
    arguments = {"key": "tone.style", "value": "formal", key: 1}

    with pytest.raises(ToolValidationError, match="invalid arguments for settings.update"):
        execute_tool(SimpleNamespace(), "settings.update", arguments, role="admin")


def test_no_tool_args_schema_exposes_identity_or_context_keys():
    exposed = {
        name: sorted(_schema_keys(definition.schema()) & FORBIDDEN_ARGUMENT_KEYS)
        for name, definition in TOOL_REGISTRY.items()
    }

    assert {name: keys for name, keys in exposed.items() if keys} == {}


def test_issue_approval_captures_execution_context_digest_and_operation_id():
    approval = issue_approval(UPDATE_PLAN)

    context = approval["execution_context"]
    assert context["version"] == 1
    assert context["tool"] == "settings.update"
    assert context["arguments"] == {"key": "tone.style", "value": "formal"}
    assert context["operation_id"] == approval["operation_id"]
    assert approval["operation_id"]
    assert approval["context_sha256"] == execution_context_digest(context)
    assert context["effects"] == {
        "read_only": False,
        "external_io": False,
        "approval_class": "approved_write",
    }
    assert validate_approval(UPDATE_PLAN, approval, approval["token"]) is True


def test_execution_context_digest_is_stable_and_canonical():
    first = {"tool": "settings.update", "arguments": {"key": "tone.style", "value": "formal"}}
    reordered = {"arguments": {"value": "formal", "key": "tone.style"}, "tool": "settings.update"}

    assert execution_context_digest(first) == execution_context_digest(reordered)
    approval = issue_approval(UPDATE_PLAN)
    assert approval["context_sha256"] == execution_context_digest(approval["execution_context"])


@pytest.mark.parametrize(
    ("field", "tampered"),
    [
        ("actor", {"id": 99, "username": "mallory", "role": "admin"}),
        ("scope", {"thread_id": 999, "proyecto": "default"}),
        ("preconditions", {"tone": "formal"}),
        ("effects", {"read_only": True, "external_io": True, "approval_class": "read_only"}),
        ("recipient", {"phone": "+56900000000"}),
        ("tool", "settings.revert"),
        ("arguments", {"key": "tone.style", "value": "otro"}),
    ],
)
def test_tampering_any_execution_context_field_fails_both_validators(field, tampered):
    approval = issue_approval(UPDATE_PLAN)
    assert consume_approval(approval, approval["token"]) is True
    broken = deepcopy(approval)
    broken["execution_context"][field] = tampered

    assert validate_approval(UPDATE_PLAN, broken, approval["token"]) is False
    assert validate_execution(UPDATE_PLAN, broken) is False


def _context_for(actor, scope, preconditions=None, recipient=None, session=None, arguments=None):
    inputs = execution_context_inputs(
        session,
        "settings.update",
        arguments or UPDATE_PLAN["arguments"],
        actor=actor,
        actor_role="admin",
        scope=scope,
    )
    if preconditions is not None:
        inputs["preconditions"] = preconditions
    if recipient is not None:
        inputs["recipient"] = recipient
    return inputs


def test_validate_execution_accepts_matching_context_and_rejects_every_stale_dimension():
    actor = SimpleNamespace(id=7, username="ana")
    inputs = _context_for(actor, {"thread_id": 3, "proyecto": "default"})
    approval = issue_approval(UPDATE_PLAN, context=inputs)
    assert consume_approval(approval, approval["token"]) is True
    current = {
        "tool": UPDATE_PLAN["tool"],
        "arguments": approval["arguments"],
        "actor": inputs["actor"],
        "scope": inputs["scope"],
        "preconditions": inputs["preconditions"],
        "effects": inputs["effects"],
        "recipient": inputs["recipient"],
    }

    assert validate_execution(UPDATE_PLAN, approval, current_context=current) is True

    stale_preconditions = {**current, "preconditions": {"version": 9}}
    assert validate_execution(UPDATE_PLAN, approval, current_context=stale_preconditions) is False
    assert execution_context_mismatch(approval["execution_context"], stale_preconditions) == (
        "preconditions are no longer satisfied"
    )

    other_actor = {**current, "actor": {**inputs["actor"], "id": 8}}
    assert validate_execution(UPDATE_PLAN, approval, current_context=other_actor) is False
    assert execution_context_mismatch(approval["execution_context"], other_actor) is not None

    other_scope = {**current, "scope": {**inputs["scope"], "thread_id": 4}}
    assert validate_execution(UPDATE_PLAN, approval, current_context=other_scope) is False
    assert execution_context_mismatch(approval["execution_context"], other_scope) is not None

    other_recipient = {**current, "recipient": {"phone": "+56911111111"}}
    assert validate_execution(UPDATE_PLAN, approval, current_context=other_recipient) is False
    assert execution_context_mismatch(approval["execution_context"], other_recipient) is not None


def test_execution_context_provider_preconditions_are_required_and_checked(monkeypatch):
    state = {"tone": "cercano"}

    def provider(session, arguments, *, actor=None, scope=None):
        assert arguments == {"key": "tone.style", "value": "formal"}
        return {
            "preconditions": {"tone": state["tone"]},
            "effects": {"changes_live_settings": True},
        }

    monkeypatch.setitem(EXECUTION_CONTEXT_PROVIDERS, "settings.update", provider)
    session = SimpleNamespace()
    actor = SimpleNamespace(id=5, username="ops")
    scope = {"thread_id": 11, "proyecto": "default"}
    inputs = _context_for(actor, scope, session=session)
    assert inputs["preconditions"] == {"tone": "cercano"}
    assert inputs["effects"]["changes_live_settings"] is True
    approval = issue_approval(UPDATE_PLAN, context=inputs)
    assert consume_approval(approval, approval["token"]) is True

    unchanged = _context_for(actor, scope, session=session)
    assert validate_execution(
        UPDATE_PLAN,
        approval,
        current_context={"tool": "settings.update", "arguments": approval["arguments"], **unchanged},
    ) is True

    state["tone"] = "formal"
    changed = _context_for(actor, scope, session=session)
    assert changed["preconditions"] == {"tone": "formal"}
    assert validate_execution(
        UPDATE_PLAN,
        approval,
        current_context={"tool": "settings.update", "arguments": approval["arguments"], **changed},
    ) is False


def test_approval_stale_error_is_a_value_error():
    assert issubclass(ApprovalStaleError, ValueError)


class _ReleasedSession(_Session):
    def __init__(self, user=None, *, active=False):
        super().__init__(user)
        self.active, self.committed, self.expunged = active, 0, []

    def in_transaction(self):
        return self.active

    def get(self, model, ident):
        self.active = True
        return super().get(model, ident)

    def expunge(self, obj):
        self.expunged.append(obj)

    def commit(self):
        self.committed += 1
        self.active = False


@pytest.mark.parametrize("active, expected_commit", [(False, 1), (True, 0)])
def test_external_io_dispatch_keeps_turn_transaction_and_releases_lookup(
    monkeypatch, active, expected_commit
):
    owner = SimpleNamespace(id=42, username="ana")
    session = _ReleasedSession(owner, active=active)
    seen = []

    def handler(_session, _args, *, actor=None):
        seen.append((actor, _session.in_transaction()))
        return {"ok": True}

    definition = ToolDefinition(
        "test.external_io", _NoArgs, True, handler, "test tool", tier="default", external_io=True
    )
    monkeypatch.setitem(TOOL_REGISTRY, "test.external_io", definition)
    monkeypatch.setattr(registry, "is_tool_allowed_for_role", lambda _name, _role: True)

    result = execute_tool(session, "test.external_io", {}, role="admin", owner_id=42)

    assert result["status"] == "completed"
    assert seen == [(owner, active)]
    assert session.committed == expected_commit
    assert session.expunged == ([owner] if not active else [])


def test_tool_failure_retryable_never_resends_an_external_io_write():
    base = {"status": "executing", "approval": {}, "tool_results": [], "tool_steps": 0}

    assert _tool_failure_retryable(base, "chatbot.simulate") is False
    assert _tool_failure_retryable(base, "settings.update") is True
    assert _tool_failure_retryable({**base, "status": "rejected"}, "settings.update") is False
    assert _tool_failure_retryable(
        {**base, "tool_results": [{"status": "error"}]}, "settings.update"
    ) is False
