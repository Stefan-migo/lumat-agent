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
    envelope = realtime_routes._sidebar_envelope("files", "ops", 7)
    assert isinstance(envelope, RealtimeEnvelope)
    assert envelope.model_dump(mode="json") == EXPECTED_FILES
    assert envelope.recipient == 7
    assert realtime_routes._sidebar_envelope("projects", None, 7).model_dump(mode="json") == EXPECTED_PROJECTS
    assert realtime_routes._sidebar_envelope("memories", "ops", 7).model_dump(mode="json") == EXPECTED_MEMORIES
    assert realtime_routes._sidebar_envelope("memories", None, 7).model_dump(mode="json") == EXPECTED_USER_MEMORIES

    # The frame is the shared validated contract: a typo in the event name, an extra
    # field or an unknown change kind fails here instead of reaching a client.
    with pytest.raises(ValueError, match="unsupported sidebar change kind"):
        realtime_routes._sidebar_envelope("other", None, 7)
    with pytest.raises(ValueError):
        RealtimeEnvelope(type="sidebar", data={"kind": "files"}, extra="nope")
    with pytest.raises(ValueError):
        RealtimeEnvelope(type="siedbar", data={"kind": "files"})


def test_publish_sidebar_change_goes_through_the_shared_publisher_as_a_real_envelope(monkeypatch):
    published = _capture_published(monkeypatch)

    realtime_routes.publish_sidebar_change("files", "ops", recipient=7)

    assert [type(event) for event in published] == [RealtimeEnvelope]
    assert [event.recipient for event in published] == [7]
    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_FILES]


def test_publish_memories_sidebar_change_carries_the_project_slug_or_no_slug_for_the_user_axis(monkeypatch):
    published = _capture_published(monkeypatch)

    realtime_routes.publish_sidebar_change("memories", "ops", recipient=7)
    realtime_routes.publish_sidebar_change("memories", recipient=7)

    assert [event.recipient for event in published] == [7, 7]
    assert [event.model_dump(mode="json") for event in published] == [
        EXPECTED_MEMORIES,
        EXPECTED_USER_MEMORIES,
    ]


def test_staged_sidebar_change_is_published_only_after_the_commit_dispatch(monkeypatch):
    published = _capture_published(monkeypatch)

    class Session:
        info: dict = {}

    session = Session()
    realtime_routes.stage_sidebar_change(session, "projects", recipient=7)

    # Staged, not sent: the transaction that made the change has not committed yet.
    assert published == []
    assert [type(event) for event in session.info["realtime_events"]] == [RealtimeEnvelope]
    assert [event.recipient for event in session.info["realtime_events"]] == [7]
    assert [event.model_dump(mode="json") for event in session.info["realtime_events"]] == [EXPECTED_PROJECTS]

    dispatch_staged_events(session)

    assert [type(event) for event in published] == [RealtimeEnvelope]
    assert [event.recipient for event in published] == [7]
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
        lambda kind, project_slug=None, *, recipient=None: events.append((kind, project_slug, recipient)),
    )

    response = projects_routes.project_archive(
        "ops", session=Session(), current=SimpleNamespace(id=1, username="operador")
    )

    assert response == {"project": {"slug": "ops"}}
    assert events == ["commit", ("projects", None, 1)]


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
        lambda kind, project_slug=None, *, recipient=None: events.append((kind, project_slug, recipient)),
    )

    project_files_routes.remove_project_file(
        "ops", 7, session=Session(), current=SimpleNamespace(id=1, username="operador")
    )

    assert events == ["commit", ("files", "ops", 1)]


def test_finished_assistant_run_publishes_sidebar_changes_after_its_commit(monkeypatch):
    events: list = []

    class Session:
        def __init__(self):
            self.info: dict = {}

        def get(self, _model, key):
            return SimpleNamespace(id=key, user_id=2, assistant_state={}, proyecto="ops")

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
        lambda kind, project_slug=None, *, recipient=None: events.append((kind, project_slug, recipient)),
    )

    agent_chat.run_agent_turn(
        thread_id=4, run_id="run-1", user_id=2, attachment_ids=[], sdb_requested=None
    )

    assert events == ["commit", ("files", "ops", 2), "close"]


def test_submit_message_stages_sidebar_changes_for_the_thread_owner(monkeypatch):
    published = _capture_published(monkeypatch)

    class Session:
        info: dict = {}

    session = Session()
    thread = SimpleNamespace(id=4, user_id=8, proyecto="ops")
    user = SimpleNamespace(id=8)
    message = SimpleNamespace(id=1)
    monkeypatch.setattr(agent_chat, "create_run_message", lambda *args, **kwargs: message)
    monkeypatch.setattr(
        agent_chat, "_run_agent_turn_session", lambda *args, **kwargs: [("files", "ops")]
    )

    assert agent_chat.submit_message(session, thread, user, "hola") is message
    assert published == []
    staged = session.info["realtime_events"]
    assert [event.model_dump(mode="json") for event in staged] == [EXPECTED_FILES]
    assert [event.recipient for event in staged] == [8]

    dispatch_staged_events(session)

    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_FILES]
    assert [event.recipient for event in published] == [8]


def test_approved_plan_resume_stages_sidebar_changes_for_the_thread_owner(monkeypatch):
    published = _capture_published(monkeypatch)
    message = SimpleNamespace(
        id=3, status="processing", completed_at=None, content="x", assistant_metadata={}
    )

    class Session:
        info: dict = {}

        def execute(self, *args, **kwargs):
            return SimpleNamespace(scalar_one_or_none=lambda: 9)

        def refresh(self, thread):
            pass

        def scalar(self, query):
            return message

        def add(self, row):
            pass

        def flush(self):
            pass

    session = Session()
    thread = SimpleNamespace(
        id=9,
        user_id=11,
        proyecto="ops",
        active_run_id="run-1",
        current_plan={"tool": "project_file.save", "arguments": {"filename": "notes.md", "content": "x"}},
        assistant_state={"approval": {"status": "pending", "tool": "project_file.save", "arguments": {"filename": "notes.md", "content": "x"}}},
    )
    user = SimpleNamespace(username="op", role=SimpleNamespace(value="operador"))
    monkeypatch.setattr(agent_chat, "validate_approval", lambda *args, **kwargs: True)
    monkeypatch.setattr(agent_chat, "claim_execution", lambda *args, **kwargs: True)
    monkeypatch.setattr(agent_chat, "_execution_events", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        agent_chat,
        "_run_approved_plan",
        lambda *args, **kwargs: {
            "response": "ok",
            "tool_results": [
                {"tool": "project_file.save", "status": "completed", "arguments": {}}
            ],
        },
    )
    monkeypatch.setattr(agent_chat, "_persist_resumed_result", lambda *args, **kwargs: "completed")

    assert agent_chat.approve_plan(session, thread, user, "run-1", "token") is message
    assert published == []
    staged = session.info["realtime_events"]
    assert [event.model_dump(mode="json") for event in staged] == [EXPECTED_FILES]
    assert [event.recipient for event in staged] == [11]

    dispatch_staged_events(session)

    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_FILES]
    assert [event.recipient for event in published] == [11]


def test_resumed_thread_stages_sidebar_changes_for_the_thread_owner(monkeypatch):
    published = _capture_published(monkeypatch)
    message = SimpleNamespace(
        id=3, status="processing", completed_at=None, content="x", assistant_metadata={}
    )

    class Session:
        info: dict = {}

        def scalar(self, query):
            return message

        def add(self, row):
            pass

        def flush(self):
            pass

    session = Session()
    thread = SimpleNamespace(
        id=9,
        user_id=12,
        proyecto="ops",
        active_run_id="run-1",
        current_plan={},
        assistant_state={"stage": "executing"},
    )
    user = SimpleNamespace(username="op", role=SimpleNamespace(value="operador"))
    monkeypatch.setattr(agent_chat, "claim_execution", lambda *args, **kwargs: True)
    monkeypatch.setattr(agent_chat, "_execution_events", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        agent_chat,
        "_run_approved_plan",
        lambda *args, **kwargs: {
            "response": "ok",
            "tool_results": [
                {"tool": "project_file.save", "status": "completed", "arguments": {}}
            ],
        },
    )
    monkeypatch.setattr(agent_chat, "_persist_resumed_result", lambda *args, **kwargs: "completed")

    assert agent_chat.resume_thread(session, thread, user) is True
    assert published == []
    staged = session.info["realtime_events"]
    assert [event.model_dump(mode="json") for event in staged] == [EXPECTED_FILES]
    assert [event.recipient for event in staged] == [12]

    dispatch_staged_events(session)

    assert [event.model_dump(mode="json") for event in published] == [EXPECTED_FILES]
    assert [event.recipient for event in published] == [12]
