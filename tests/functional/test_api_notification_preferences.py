from sqlalchemy import select

from app.db import SessionLocal
from app.models import NotificationOperation, PanelNotification, User
from app.services.notifications import notify_admins

EVENTS = (
    "visits.booked",
    "visits.cancelled",
    "visits.rescheduled",
    "visits.no_show",
    "emergency.detected",
    "cost.threshold_alert",
    "notification.delivery_failed",
)


def login(client, username, password):
    assert client.post("/panel/api/login", json={"username": username, "password": password}).status_code == 200


def test_preferences_require_authentication(client):
    assert client.get("/panel/api/notifications/preferences").status_code == 401
    assert client.put("/panel/api/notifications/preferences/visits.booked", json={"enabled": False}).status_code == 401


def test_preferences_default_enabled_are_isolated_and_filter_only_panel_rows(client, make_user):
    first_id = make_user("preference-first", "preference-first-pass", role="admin")
    second_id = make_user("preference-second", "preference-second-pass", role="admin")
    login(client, "preference-first", "preference-first-pass")

    initial = client.get("/panel/api/notifications/preferences")
    assert initial.status_code == 200
    assert {row["event"]: row["enabled"] for row in initial.json()["preferences"]} == {event: True for event in EVENTS}
    saved = client.put("/panel/api/notifications/preferences/visits.booked", json={"enabled": False})
    assert saved.status_code == 200
    assert saved.json()["preference"]["event"] == "visits.booked"
    assert saved.json()["preference"]["enabled"] is False
    assert saved.json()["preference"]["updated_at"]

    with SessionLocal() as session:
        first = session.get(User, first_id)
        from app.models import PushSubscription
        session.add(PushSubscription(user_id=first.id, endpoint="https://push.example.test/preferences", p256dh="key", auth="auth"))
        session.commit()
        notify_admins(session, title="Booked", content="Visit booked", source="appointment", event="visits.booked", source_id=41, dedupe_key="preferences:booked")
        session.commit()
        rows = session.scalars(select(PanelNotification)).all()
        assert len(rows) == 1 and rows[0].user_id == second_id
        operations = session.scalars(select(NotificationOperation).order_by(NotificationOperation.id)).all()
        assert any(operation.idempotency_key == "panel:preferences:booked" and operation.channel == "panel" for operation in operations)
        assert any(operation.channel == "push" and operation.user_id is None for operation in operations)


def test_user_cannot_read_or_write_another_users_preferences(client, make_user):
    make_user("preference-owner", "preference-owner-pass", role="admin")
    make_user("preference-other", "preference-other-pass", role="admin")
    login(client, "preference-owner", "preference-owner-pass")
    client.put("/panel/api/notifications/preferences/visits.booked", json={"enabled": False})
    client.post("/panel/api/logout")
    login(client, "preference-other", "preference-other-pass")
    assert {row["event"]: row["enabled"] for row in client.get("/panel/api/notifications/preferences").json()["preferences"]}["visits.booked"] is True
    assert client.put("/panel/api/notifications/preferences/visits.booked", json={"enabled": True}).status_code == 200
    client.post("/panel/api/logout")
    login(client, "preference-owner", "preference-owner-pass")
    assert {row["event"]: row["enabled"] for row in client.get("/panel/api/notifications/preferences").json()["preferences"]}["visits.booked"] is False


def test_disabling_event_preserves_historical_rows(client, make_user):
    user_id = make_user("preference-history", "preference-history-pass", role="admin")
    login(client, "preference-history", "preference-history-pass")
    with SessionLocal() as session:
        notify_admins(session, title="Historical", content="Already delivered", source="appointment", event="visits.booked", source_id=1, dedupe_key="preferences:history:old")
        session.commit()
        before = session.scalars(select(PanelNotification).where(PanelNotification.user_id == user_id)).all()
        assert len(before) == 1 and before[0].event == "visits.booked"
    assert client.put("/panel/api/notifications/preferences/visits.booked", json={"enabled": False}).status_code == 200
    with SessionLocal() as session:
        notify_admins(session, title="New", content="Suppressed", source="appointment", event="visits.booked", source_id=2, dedupe_key="preferences:history:new")
        session.commit()
        after = session.scalars(select(PanelNotification).where(PanelNotification.user_id == user_id)).all()
        assert [(row.id, row.title, row.event) for row in after] == [(before[0].id, "Historical", "visits.booked")]


def test_emergency_producer_uses_stable_event_identifier(monkeypatch):
    from app.chat.nodes import emergency as emergency_node
    from app.chat.state import ConversationState
    from app.models import Conversation, Customer

    events = []
    monkeypatch.setattr(emergency_node, "send_emergency_notification", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(emergency_node, "notify_admins", lambda _session, **kwargs: events.append(kwargs["event"]))
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56907400007", name="Emergency customer")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        customer_id, conversation_id, phone = customer.id, conversation.id, customer.phone_e164
        session.commit()
    result = emergency_node.emergency(ConversationState(
        customer_id=customer_id, conversation_id=conversation_id, phone=phone,
        window=[{"text": "gas"}],
    ))
    assert result
    assert events == ["emergency.detected"]


def test_unknown_preference_event_is_rejected_without_creating_a_row(client, make_user):
    user_id = make_user("preference-invalid", "preference-invalid-pass", role="admin")
    login(client, "preference-invalid", "preference-invalid-pass")
    assert client.put("/panel/api/notifications/preferences/unknown.event", json={"enabled": False}).status_code == 422
    with SessionLocal() as session:
        from app.models import NotificationPreference
        assert session.scalar(select(NotificationPreference.id).where(NotificationPreference.user_id == user_id)) is None
