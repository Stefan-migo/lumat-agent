"""Sidebar refresh after project and file changes (T6, S2).

The sidebar must reflect a new project state in the same session. The server
side publishes a `sidebar` envelope on the panel WebSocket from where the change
is known to have landed: after a committed panel mutation, or after a finished
assistant run. These tests pin the wire contract, the post-commit ordering and
the derivation from persisted tool results without needing a database.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.panel.api.routes import project_files as project_files_routes
from app.panel.api.routes import projects as projects_routes
from app.panel.api.routes import realtime as realtime_routes
from app.services import agent_chat
from app.services.realtime import RealtimeEnvelope, dispatch_staged_events

EXPECTED_FILES = {
    "type": "sidebar",
    "conversation_id": None,
    "data": {"kind": "files", "slug": "ops"},
}
EXPECTED_PROJECTS = {
    "type": "sidebar",
    "conversation_id": None,
    "data": {"kind": "projects"},
}
EXPECTED_MEMORIES = {
    "type": "sidebar",
    "conversation_id": None,
    "data": {"kind": "memories", "slug": "ops"},
}
EXPECTED_USER_MEMORIES = {
    "type": "sidebar",
    "conversation_id": None,
    "data": {"kind": "memories"},
}


def _capture_published(monkeypatch) -> list:
    published: list = []

    async def capture(envelope):
        published.append(envelope)

    monkeypatch.setattr("app.services.realtime.publisher.publish", capture)
    return published


def test_sidebar_change_envelope_is_a_validated_realtime_envelope():
    envelope = realtime_routes._sidebar_envelope("files", "ops")
    assert isinstance(envelope, RealtimeEnvelope)
    assert envelope.model_dump(mode="json") == EXPECTED_FILES
    assert realtime_routes._sidebar_envelope("projects", None).model_dump(mode="json") == EXPECTED_PROJECTS
    assert realtime_routes._sidebar_envelope("memories", "ops").model_dump(mode="json") == EXPECTED_MEMORIES
    assert realtime_routes._sidebar_envelope("memories", None).model_dump(mode="json") == EXPECTED_USER_MEMORIES

    # The frame is the shared validated contract: a typo in the event name, an extra
    # field or an unknown change kind fails here instead of reaching a client.
    with pytest.raises(ValueError, match="unsupported sidebar change kind"):
        realtime_routes._sidebar_envelope("other", None)
    with pytest.raises(ValueError):
        RealtimeEnvelope(type="sidebar", data={"kind": "files"}, extra="nope")
    with pytest.raises(ValueError):
        RealtimeEnvelope(type="siedbar", data={"kind": "files"})


def test_publish_sidebar_change_goes_through_the_shared_publisher_as_a_real_envelope(monkeypatch):
    published = _capture_published(monkeypatch)

    realtime_routes.publish_sidebar_change("files", "ops")

    assert [type(event) for event in published] == [RealtimeEnvelope]
    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_FILES]


def test_publish_memories_sidebar_change_carries_the_project_slug_or_no_slug_for_the_user_axis(monkeypatch):
    published = _capture_published(monkeypatch)

    realtime_routes.publish_sidebar_change("memories", "ops")
    realtime_routes.publish_sidebar_change("memories")

    assert [event.model_dump(mode="json") for event in published] == [
        EXPECTED_MEMORIES,
        EXPECTED_USER_MEMORIES,
    ]


def test_staged_sidebar_change_is_published_only_after_the_commit_dispatch(monkeypatch):
    published = _capture_published(monkeypatch)

    class Session:
        info: dict = {}

    session = Session()
    realtime_routes.stage_sidebar_change(session, "projects")

    # Staged, not sent: the transaction that made the change has not committed yet.
    assert published == []
    assert [type(event) for event in session.info["realtime_events"]] == [RealtimeEnvelope]
    assert [event.model_dump(mode="json") for event in session.info["realtime_events"]] == [EXPECTED_PROJECTS]

    dispatch_staged_events(session)

    assert [type(event) for event in published] == [RealtimeEnvelope]
    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_PROJECTS]
    assert "realtime_events" not in session.info


def test_sidebar_changes_are_derived_from_persisted_completed_writes():
    results = [
        {"tool": "project.read", "status": "completed", "result": {}},
        {"tool": "project_file.save", "status": "completed", "arguments": {"filename": "a.md"}},
        {"tool": "project_file.update", "status": "error", "error": "denied"},
        {"tool": "project.rename", "status": "approval_pending"},
        {"tool": "project.rename", "status": "completed", "arguments": {"project": "ops", "name": "Operaciones"}},
        {"tool": "project.merge", "status": "completed", "arguments": {"source": "viejo", "target": "ops"}},
        {"tool": "project_file.update", "status": "completed", "arguments": {"file_id": 2}},
        {"tool": "project.list", "status": "completed", "result": {}},
        "not an entry",
    ]

    assert agent_chat.sidebar_changes(results, "ops") == [
        ("files", "ops"),
        ("projects", None),
        ("files", "viejo"),
    ]


def test_sidebar_changes_ignore_a_payload_without_tool_results():
    assert agent_chat.sidebar_changes(None, "ops") == []
    assert agent_chat.sidebar_changes([], "ops") == []


def test_project_archive_publishes_the_sidebar_change_after_commit(monkeypatch):
    events: list = []
    project = SimpleNamespace(id=3, slug="ops", owner_id=1)

    class Session:
        def __init__(self):
            self.info: dict = {}

        def scalar(self, *_args, **_kwargs):
            return project

        def commit(self):
            events.append("commit")

        def rollback(self):
            events.append("rollback")

    monkeypatch.setattr(projects_routes.project_service, "archive", lambda session, row, **_kwargs: row)
    monkeypatch.setattr(projects_routes, "to_project_dict", lambda row: {"slug": row.slug})
    monkeypatch.setattr(
        projects_routes,
        "publish_sidebar_change",
        lambda kind, project_slug=None: events.append((kind, project_slug)),
    )

    response = projects_routes.project_archive(
        "ops", session=Session(), current=SimpleNamespace(id=1, username="operador")
    )

    assert response == {"project": {"slug": "ops"}}
    assert events == ["commit", ("projects", None)]


def test_file_delete_publishes_the_sidebar_change_after_commit(monkeypatch):
    events: list = []
    project = SimpleNamespace(id=3, slug="ops", owner_id=1)

    class Session:
        def __init__(self):
            self.info: dict = {}

        def scalar(self, *_args, **_kwargs):
            return project

        def commit(self):
            events.append("commit")

        def rollback(self):
            events.append("rollback")

    monkeypatch.setattr(project_files_routes, "delete_project_file", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        project_files_routes,
        "publish_sidebar_change",
        lambda kind, project_slug=None: events.append((kind, project_slug)),
    )

    project_files_routes.remove_project_file(
        "ops", 7, session=Session(), current=SimpleNamespace(id=1, username="operador")
    )

    assert events == ["commit", ("files", "ops")]


def test_finished_assistant_run_publishes_sidebar_changes_after_its_commit(monkeypatch):
    events: list = []

    class Session:
        def __init__(self):
            self.info: dict = {}

        def get(self, _model, key):
            return SimpleNamespace(id=key, assistant_state={}, proyecto="ops")

        def scalar(self, *_args, **_kwargs):
            return SimpleNamespace(id=1)

        def commit(self):
            events.append("commit")

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("close")

    monkeypatch.setattr(agent_chat, "_session_factory", lambda: Session)
    monkeypatch.setattr(agent_chat, "_run_agent_turn_session", lambda *_args, **_kwargs: [("files", "ops")])
    monkeypatch.setattr(agent_chat, "publish_live", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        agent_chat,
        "publish_sidebar_change",
        lambda kind, project_slug=None: events.append((kind, project_slug)),
    )

    agent_chat.run_agent_turn(
        thread_id=4, run_id="run-1", user_id=2, attachment_ids=[], sdb_requested=None
    )

    assert events == ["commit", ("files", "ops"), "close"]
