import asyncio

import pytest

from app.services.realtime import (
    ACTIVITY_EVENTS,
    RealtimeEnvelope,
    RealtimePublisher,
    validate_activity_event,
    dispatch_staged_events,
    stage_event,
)


def test_activity_validator_accepts_only_activity_vocabulary():
    assert ACTIVITY_EVENTS == {
        "classified",
        "kb_retrieved",
        "kb_miss",
        "escalation",
        "gas_instruction_guard",
        "appliance_valve_guard",
    }
    for event in ACTIVITY_EVENTS:
        assert validate_activity_event(event) == event
    with pytest.raises(ValueError, match="unsupported activity event"):
        validate_activity_event("state_change")


def test_envelope_serializes_the_shared_contract_and_rejects_unknown_type():
    envelope = RealtimeEnvelope(
        type="activity", conversation_id=42, data={"event": "classified"}
    )
    assert envelope.model_dump() == {
        "type": "activity",
        "conversation_id": 42,
        "data": {"event": "classified"},
    }
    with pytest.raises(ValueError):
        RealtimeEnvelope(type="unknown", data={})

    assert RealtimeEnvelope(type="snapshot", data=[{"id": 1}]).conversation_id is None


def test_recipient_is_delivery_only_and_never_reaches_the_wire():
    envelope = RealtimeEnvelope(
        type="sidebar", data={"kind": "memories", "slug": "ops"}, recipient=7
    )

    assert envelope.model_dump() == {
        "type": "sidebar",
        "conversation_id": None,
        "data": {"kind": "memories", "slug": "ops"},
    }
    assert envelope.model_dump(mode="json") == {
        "type": "sidebar",
        "conversation_id": None,
        "data": {"kind": "memories", "slug": "ops"},
    }
    assert "recipient" not in envelope.model_dump_json()


def test_publisher_delivers_recipient_announcements_only_to_that_operator():
    async def scenario():
        publisher = RealtimePublisher(queue_size=4)
        owner = await publisher.subscribe(operator_id=1)
        other = await publisher.subscribe(operator_id=2)
        anonymous = await publisher.subscribe()
        announcement = RealtimeEnvelope(
            type="sidebar", data={"kind": "memories", "slug": "ops"}, recipient=1
        )

        await publisher.publish(announcement)

        received = await asyncio.wait_for(owner.queue.get(), timeout=1)
        assert received.model_dump(mode="json") == {
            "type": "sidebar",
            "conversation_id": None,
            "data": {"kind": "memories", "slug": "ops"},
        }
        assert other.queue.empty()
        assert anonymous.queue.empty()

        broadcast = RealtimeEnvelope(type="message", conversation_id=7, data={"n": 1})
        await publisher.publish(broadcast)
        for subscriber in (owner, other, anonymous):
            event = await asyncio.wait_for(subscriber.queue.get(), timeout=1)
            assert event.model_dump(mode="json") == {
                "type": "message",
                "conversation_id": 7,
                "data": {"n": 1},
            }
        await owner.close()
        await other.close()
        await anonymous.close()
        assert publisher.subscriber_count == 0

    asyncio.run(scenario())


def test_panel_websocket_subscribes_with_the_authenticated_operator(monkeypatch):
    from types import SimpleNamespace

    from app.panel.api.routes import realtime as realtime_routes
    from app.services.realtime import publisher

    seen: dict = {}
    original = publisher.subscribe

    async def spy(*, conversation_id=None, operator_id=None):
        seen["operator_id"] = operator_id
        if operator_id is None:
            return await original(conversation_id=conversation_id)
        return await original(conversation_id=conversation_id, operator_id=operator_id)

    class FakeSocket:
        async def accept(self):
            pass

        async def send_json(self, payload):
            pass

        async def receive(self):
            return {"type": "websocket.disconnect"}

    monkeypatch.setattr(realtime_routes, "_snapshot", lambda session: {})
    monkeypatch.setattr(publisher, "subscribe", spy)
    current = SimpleNamespace(id=7, role=SimpleNamespace(value="operador"), active=True)

    asyncio.run(realtime_routes.panel_websocket(FakeSocket(), object(), current))

    assert seen == {"operator_id": 7}
    assert publisher.subscriber_count == 0


def test_publisher_filters_by_conversation_and_preserves_order():
    async def scenario():
        publisher = RealtimePublisher(queue_size=4)
        matching = await publisher.subscribe(conversation_id=42)
        global_subscriber = await publisher.subscribe()

        await publisher.publish(RealtimeEnvelope(type="message", conversation_id=42, data={"n": 1}))
        await publisher.publish(RealtimeEnvelope(type="activity", conversation_id=7, data={"n": 2}))

        assert (await matching.queue.get()).data == {"n": 1}
        assert (await global_subscriber.queue.get()).data == {"n": 1}
        assert (await global_subscriber.queue.get()).data == {"n": 2}
        await matching.close()
        await global_subscriber.close()
        assert publisher.subscriber_count == 0

    asyncio.run(scenario())


def test_publisher_drops_full_subscribers_and_cleans_them_up():
    async def scenario():
        publisher = RealtimePublisher(queue_size=1)
        subscriber = await publisher.subscribe(conversation_id=42)
        event = RealtimeEnvelope(type="conversation", conversation_id=42, data={})

        await publisher.publish(event)
        await publisher.publish(event)

        assert publisher.subscriber_count == 0
        assert subscriber.closed

    asyncio.run(scenario())


def test_publication_failure_does_not_escape_the_commit_boundary(monkeypatch):
    class Session:
        info = {}

    async def fail(_envelope):
        raise RuntimeError("subscriber disappeared")

    monkeypatch.setattr("app.services.realtime.publisher.publish", fail)
    session = Session()
    stage_event(session, type="message", conversation_id=9, data={"id": 1})

    dispatch_staged_events(session)
    assert "realtime_events" not in session.info
