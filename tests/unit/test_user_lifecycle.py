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
