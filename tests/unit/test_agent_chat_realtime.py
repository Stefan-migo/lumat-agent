"""A10 — streaming delivery stays gated by the thread owner's authorization."""

from types import SimpleNamespace
import asyncio

from app.models import InternalChatThread, User
from app.services import agent_chat


def _revoked_session(owner_active, *, owner_present=True):
    run_id = "run-revoked"
    thread = SimpleNamespace(
        id=1,
        user_id=7,
        assistant_state={
            "live": {"run_id": run_id, "stage": "completed", "preview": "SENSITIVE-PREVIEW", "status": "completed"},
            "events": [{
                "type": "response", "thread_id": 1, "run_id": run_id, "sequence": 0,
                "content": "SENSITIVE-RESULT",
            }],
        },
    )
    owner = SimpleNamespace(id=7, active=owner_active, role=SimpleNamespace(value="admin"))

    class Session:
        def get(self, model, ident, **_kwargs):
            if model is InternalChatThread:
                return thread
            if model is User and owner_present and ident == 7:
                return owner
            return None

        def close(self):
            pass

    return Session


def test_stream_events_withholds_stored_content_for_revoked_owner():
    events = list(
        agent_chat.stream_events(_revoked_session(False), 1, "run-revoked", timeout=0.05, interval=0)
    )

    assert events == []


def test_stream_events_withholds_stored_content_for_missing_owner_row():
    events = list(
        agent_chat.stream_events(
            _revoked_session(False, owner_present=False), 1, "run-revoked", timeout=0.05, interval=0
        )
    )

    assert events == []


def test_stream_events_async_withholds_stored_content_for_revoked_owner():
    async def collect():
        return [
            event
            async for event in agent_chat.stream_events_async(
                _revoked_session(False), 1, "run-revoked", timeout=0.05, interval=0
            )
        ]

    assert asyncio.run(collect()) == []


def test_stream_events_delivers_content_for_authorized_owner():
    events = list(
        agent_chat.stream_events(_revoked_session(True), 1, "run-revoked", timeout=0.05, interval=0)
    )
    rendered = str(events)

    assert "SENSITIVE-PREVIEW" in rendered
    assert "SENSITIVE-RESULT" in rendered
