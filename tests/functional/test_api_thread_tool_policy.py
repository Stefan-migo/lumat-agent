"""Owner-scoped per-thread tool policy: read-only after its writers were retired (S12, S13).

The thread `tool_policy` is no longer writable through the API, because a ceiling that can
still be created would change what a thread may execute. It is still read from
`assistant_state` exactly as before, so these tests seed it through the ORM and verify the
read path never stopped reflecting it.
"""

import json

from app.db import SessionLocal
from app.models import InternalChatThread, Project, UserRole
from app.services.project_config import resolve_effective_config


def _login(client, username, password="policy-pass"):
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def _seed_thread(owner_id, *, slug="policy-project", policy=None, state=None):
    with SessionLocal() as session:
        project = Project(
            slug=slug, name="Policy Project", purpose="Thread tool policy test",
            purpose_embedding=[0.0] * 384, owner_id=owner_id,
            # No policy keyword means no inherited project ceiling at all (S12); an
            # explicit list — including an empty one — is a ceiling that only subtracts.
            config={} if policy is None else {"tool_policy": {"opt_in_enabled": policy}},
        )
        session.add(project)
        session.flush()
        thread = InternalChatThread(user_id=owner_id, proyecto=slug, assistant_state=state or {})
        session.add(thread)
        session.commit()
        return thread.id


def _stored_state(thread_id):
    """The stored `assistant_state` as an order-insensitive snapshot."""
    with SessionLocal() as session:
        return json.dumps(session.get(InternalChatThread, thread_id).assistant_state, sort_keys=True)


def test_get_inherits_project_policy_and_lists_available_opt_in_tools(client, make_user):
    owner = make_user("policy-get-owner", "policy-pass")
    thread_id = _seed_thread(owner, policy=["web.fetch"])
    _login(client, "policy-get-owner")

    response = client.get(f"/panel/api/chat/threads/{thread_id}/tool-policy")

    assert response.status_code == 200
    body = response.json()
    assert body["inherited"] is True
    assert body["opt_in_enabled"] == ["web.fetch"]
    assert {"web.search", "web.fetch", "project.create"} <= set(body["available"])
    assert "automation.create_rule" not in body["available"]


def test_get_reflects_a_thread_ceiling_seeded_through_the_orm(client, make_user):
    owner = make_user("policy-seeded-owner", "policy-pass")
    thread_id = _seed_thread(
        owner, policy=["web.search", "web.fetch"],
        state={"tool_policy": {"opt_in_enabled": ["web.fetch"]}},
    )
    _login(client, "policy-seeded-owner")

    response = client.get(f"/panel/api/chat/threads/{thread_id}/tool-policy")

    assert response.status_code == 200
    body = response.json()
    assert body["inherited"] is False
    assert body["opt_in_enabled"] == ["web.fetch"]


def test_get_reports_an_empty_thread_ceiling_as_a_valid_ceiling(client, make_user):
    """S12: a present and empty ceiling excludes every opt-in tool; it is not "no ceiling"."""
    owner = make_user("policy-empty-owner", "policy-pass")
    thread_id = _seed_thread(owner, state={"tool_policy": {"opt_in_enabled": []}})
    _login(client, "policy-empty-owner")

    response = client.get(f"/panel/api/chat/threads/{thread_id}/tool-policy")

    assert response.status_code == 200
    body = response.json()
    assert body["inherited"] is False
    assert body["opt_in_enabled"] == []
    assert body["available"] != []


def test_thread_policy_writers_are_retired_and_leave_the_stored_state_unchanged(client, make_user):
    owner = make_user("policy-writer-owner", "policy-pass")
    thread_id = _seed_thread(owner, state={"live": {"status": "completed"}, "approval": {"status": "none"}})
    before = _stored_state(thread_id)
    _login(client, "policy-writer-owner")
    url = f"/panel/api/chat/threads/{thread_id}/tool-policy"

    put = client.put(url, json={"opt_in_enabled": ["web.fetch"]})
    delete = client.delete(url)

    assert put.status_code in (404, 405)
    assert delete.status_code in (404, 405)
    assert _stored_state(thread_id) == before


def test_thread_policy_is_hidden_from_other_owners(client, make_user):
    owner = make_user("policy-private-owner", "policy-pass")
    make_user("policy-other-owner", "policy-pass")
    thread_id = _seed_thread(owner, state={"tool_policy": {"opt_in_enabled": ["web.fetch"]}})
    before = _stored_state(thread_id)
    _login(client, "policy-other-owner")
    url = f"/panel/api/chat/threads/{thread_id}/tool-policy"

    assert client.get(url).status_code == 404
    assert client.put(url, json={"opt_in_enabled": []}).status_code in (404, 405)
    assert client.delete(url).status_code in (404, 405)
    assert _stored_state(thread_id) == before


def test_stored_thread_ceiling_still_narrows_the_resolved_tool_set(client, make_user):
    owner = make_user("policy-effective-owner", "policy-pass")
    thread_id = _seed_thread(owner, state={"tool_policy": {"opt_in_enabled": ["web.fetch"]}})
    _login(client, "policy-effective-owner")

    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        effective = resolve_effective_config(session, thread, UserRole.OPERADOR)

    assert "web.fetch" in effective.tools_whitelist
    assert "web.search" not in effective.tools_whitelist


def test_thread_ceiling_cannot_widen_the_project_ceiling(client, make_user):
    """S12: the two ceilings intersect, so a thread cannot restore a tool the project removed."""
    owner = make_user("policy-ceiling-owner", "policy-pass")
    thread_id = _seed_thread(
        owner, policy=["web.search"], state={"tool_policy": {"opt_in_enabled": ["web.fetch"]}},
    )
    _login(client, "policy-ceiling-owner")

    response = client.get(f"/panel/api/chat/threads/{thread_id}/tool-policy")

    assert response.status_code == 200
    assert response.json()["opt_in_enabled"] == []
