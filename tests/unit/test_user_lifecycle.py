"""F3 U6 (S6, S15/D-2, S4, S5) — domain-level user lifecycle guards.

DB-free coverage for the static pieces of the lifecycle contract: the new
error code, the reference-carrying refusal, and the actor revalidation helper
used at every sensitive assistant boundary. Real-database behaviour (delete
catalog, session revocation, MCP, locks and concurrency) lives in
``tests/integration/test_user_deletion.py`` and ``tests/functional/test_api_users.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.chat.assistant.approval import (
    ActorAuthorizationRevoked,
    revalidate_actor_authorization,
)
from app.errors import ERROR_SPECS, ErrorCategory, ErrorCode, ErrorSpec, error_payload
from app.services.users import UserDeleteBlocked
from app.chat.assistant.tools import registry as tool_registry
from app.chat.assistant.tools.registry import TOOL_REGISTRY, ApprovalClass, ToolDefinition, execute_tool
from pydantic import BaseModel, ConfigDict


def test_user_delete_blocked_has_a_409_conflict_catalog_entry():
    assert ErrorCode.USER_DELETE_BLOCKED.value == "USER_DELETE_BLOCKED"
    spec = ERROR_SPECS[ErrorCode.USER_DELETE_BLOCKED]
    assert isinstance(spec, ErrorSpec)
    assert spec.http_status == 409
    assert spec.category is ErrorCategory.CONFLICT
    payload = error_payload(ErrorCode.USER_DELETE_BLOCKED)
    assert payload["code"] == "USER_DELETE_BLOCKED"
    assert payload["category"] == "conflict"


def test_user_delete_blocked_carries_the_structured_reference_list():
    references = [
        {"reference": "cases", "kind": "operational", "count": 1, "open": 1},
        {"reference": "appointments", "kind": "operational", "count": 2},
    ]

    exc = UserDeleteBlocked(references)

    assert exc.references == references
    text = str(exc)
    assert "cases" in text and "appointments" in text
    assert "1" in text and "2" in text


def test_revalidate_actor_refuses_inactive_actor_and_role_change():
    inactive = SimpleNamespace(id=1, active=False, role=SimpleNamespace(value="admin"))
    with pytest.raises(ActorAuthorizationRevoked):
        revalidate_actor_authorization(None, inactive, expected_role="admin")

    downgraded = SimpleNamespace(id=1, active=True, role=SimpleNamespace(value="tecnico"))
    with pytest.raises(ActorAuthorizationRevoked):
        revalidate_actor_authorization(None, downgraded, expected_role="admin")

    active_admin = SimpleNamespace(id=1, active=True, role=SimpleNamespace(value="admin"))
    assert revalidate_actor_authorization(None, active_admin, expected_role="admin") is active_admin


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _install_actor_tool(monkeypatch, called):
    def handler(_session, _args, *, actor=None):
        called.append(actor)
        return {"ok": True}

    definition = ToolDefinition(
        "lifecycle.missing_actor",
        _NoArgs,
        False,
        handler,
        "A9 actor test write",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE,
        justification="A9 actor test write",
    )
    monkeypatch.setitem(TOOL_REGISTRY, "lifecycle.missing_actor", definition)
    monkeypatch.setattr(tool_registry, "is_tool_allowed_for_role", lambda _name, _role: True)


def test_execute_tool_refuses_user_owned_execution_when_actor_row_is_missing(monkeypatch):
    called: list = []
    _install_actor_tool(monkeypatch, called)

    class MissingActorSession:
        def get(self, _model, _ident):
            return None

    with pytest.raises(ActorAuthorizationRevoked):
        execute_tool(
            MissingActorSession(), "lifecycle.missing_actor", {}, role="admin", owner_id=99
        )
    assert called == []


def test_execute_tool_allows_internal_context_without_owner(monkeypatch):
    called: list = []
    _install_actor_tool(monkeypatch, called)

    class SessionWithoutActor:
        def get(self, _model, _ident):
            raise AssertionError("owner_id=None must not look up an actor")

    result = execute_tool(
        SessionWithoutActor(), "lifecycle.missing_actor", {}, role="admin", owner_id=None
    )

    assert result["status"] == "completed"
    assert called == [None]
