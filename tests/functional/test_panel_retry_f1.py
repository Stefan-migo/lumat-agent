"""F1/U4 (S19-S23) — panel HTTP retry matrix, replay outcome, media mapping and projection."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import notify
from app.services.conversations import RETRY_REASON_DETAILS
from app.services.settings import set_setting
from app.services.templates import publish
from app.services.users import hash_password

CONFIRMATION_EVENT = "appointment.confirmation"


def _login(client, username: str, password: str = "pass") -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def _seed(
    *,
    state: ConversationState = ConversationState.HUMAN,
    inbound_age: timedelta | None = timedelta(minutes=5),
    archived: bool = False,
    merged: bool = False,
    with_actor: bool = True,
) -> dict:
    phone = f"+569{str(uuid4().int)[:8]}"
    with SessionLocal() as session:
        actor = None
        if with_actor:
            actor = User(
                username=f"f1-retry-{uuid4().hex[:10]}",
                password_hash=hash_password("pass"),
                role=UserRole.OPERADOR,
            )
            session.add(actor)
        customer = Customer(phone_e164=phone, name="Cliente F1 Panel")
        if archived:
            customer.archived_at = datetime.now(timezone.utc)
        session.add(customer)
        session.flush()
        if merged:
            survivor = Customer(phone_e164=f"+568{str(uuid4().int)[:8]}", name="Survivor")
            session.add(survivor)
            session.flush()
            customer.merged_into_customer_id = survivor.id
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=phone,
            state=state,
            last_message_at=datetime.now(timezone.utc),
        )
        session.add(conversation)
        session.flush()
        inbound = None
        if inbound_age is not None:
            inbound = Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="hola",
                status=MessageStatus.PROCESSED,
                created_at=datetime.now(timezone.utc) - inbound_age,
            )
            session.add(inbound)
        session.commit()
        return {
            "username": actor.username if actor is not None else None,
            "actor_id": actor.id if actor is not None else None,
            "conversation_id": conversation.id,
            "customer_id": customer.id,
            "phone": phone,
            "inbound_id": inbound.id if inbound is not None else None,
            "inbound_created_at": inbound.created_at if inbound is not None else None,
        }


def _add_message(
    seed: dict,
    *,
    delivery_status: DeliveryStatus = DeliveryStatus.FAILED,
    msg_type: MessageType = MessageType.TEXT,
    text: str = "Mensaje fallido",
    recipient_phone: str | None | str = "__current__",
    delivery_attempts: int = 1,
    payload: dict | None = None,
    stored_path: str | None = None,
    delivery_error: str | None = "Meta rejected delivery",
) -> int:
    phone = seed["phone"]
    if recipient_phone == "__current__":
        recipient_phone = phone
    with SessionLocal() as session:
        message = Message(
            conversation_id=seed["conversation_id"],
            author_id=seed["actor_id"],
            request_id=f"out-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=msg_type,
            text=text,
            status=MessageStatus.PROCESSED,
            delivery_status=delivery_status,
            delivery_error=delivery_error,
            delivery_attempts=delivery_attempts,
            recipient_phone=recipient_phone,
            payload=payload,
            stored_path=stored_path,
        )
        session.add(message)
        session.commit()
        return message.id


def _retry(client, seed: dict, message_id: int, *, request_id: str = "retry-1", expected_status: str = "failed"):
    return client.post(
        f"/panel/api/conversations/{seed['conversation_id']}/messages/{message_id}/retry",
        json={"request_id": request_id, "expected_status": expected_status},
    )


def _audits(action: str, message_id: int) -> list[AuditLog]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.entity_id == str(message_id))
                .order_by(AuditLog.id)
            )
        )


def _no_provider_calls(monkeypatch) -> list:
    calls: list = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("provider must not be called")

    monkeypatch.setattr("app.services.send.send_text", forbidden)
    monkeypatch.setattr("app.services.send.upload_media", forbidden)
    monkeypatch.setattr("app.services.send.send_media", forbidden)
    monkeypatch.setattr(notify, "send_template", forbidden)
    return calls


def _build_case(seed: dict, case: str) -> tuple[int, dict]:
    if case == "unknown":
        return _add_message(seed, delivery_status=DeliveryStatus.UNKNOWN), {
            "status": 409, "code": "message_outcome_unknown",
        }
    if case == "sent":
        return _add_message(seed, delivery_status=DeliveryStatus.SENT), {
            "status": 409, "code": "message_not_failed",
        }
    if case == "pending":
        return _add_message(seed, delivery_status=DeliveryStatus.PENDING), {
            "status": 409, "code": "message_in_progress",
        }
    if case == "sending":
        return _add_message(seed, delivery_status=DeliveryStatus.SENDING), {
            "status": 409, "code": "message_in_progress",
        }
    if case == "bot":
        return _add_message(seed), {"status": 422, "code": "conversation_not_human"}
    if case == "closed":
        return _add_message(seed), {"status": 422, "code": "conversation_closed"}
    if case == "expired_window":
        return _add_message(seed), {"status": 422, "code": "reply_window_expired"}
    if case == "archived":
        return _add_message(seed), {"status": 409, "code": "customer_archived"}
    if case == "merged":
        return _add_message(seed), {"status": 409, "code": "customer_merged"}
    if case == "template":
        return _add_message(
            seed,
            payload={
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": {"fecha": "28/12/2026", "hora": "10:00"},
                }
            },
        ), {"status": 422, "code": "template_requires_template_flow"}
    if case == "recipient_changed":
        return _add_message(seed, recipient_phone="+56900000001"), {
            "status": 409, "code": "recipient_changed",
        }
    if case == "original_recipient_unknown":
        return _add_message(seed, recipient_phone=None), {
            "status": 422, "code": "original_recipient_unknown",
        }
    if case == "media_unavailable":
        return _add_message(
            seed,
            msg_type=MessageType.IMAGE,
            text=None,
            stored_path=None,
        ), {"status": 422, "code": "media_unavailable"}
    if case == "expected_status_mismatch":
        return _add_message(seed), {
            "status": 409, "code": "expected_status_mismatch", "expected_status": "sent",
        }
    raise AssertionError(case)


@pytest.mark.parametrize(
    "case,seed_overrides",
    [
        ("unknown", {}),
        ("sent", {}),
        ("pending", {}),
        ("sending", {}),
        ("bot", {"state": ConversationState.BOT}),
        ("closed", {"state": ConversationState.CLOSED}),
        ("expired_window", {"inbound_age": timedelta(hours=25)}),
        ("archived", {"archived": True}),
        ("merged", {"merged": True}),
        ("template", {}),
        ("recipient_changed", {}),
        ("original_recipient_unknown", {}),
        ("media_unavailable", {}),
        ("expected_status_mismatch", {}),
    ],
)
def test_retry_http_rejection_matrix_is_structured_and_side_effect_free(
    client, monkeypatch, case, seed_overrides,
):
    seed = _seed(**seed_overrides)
    message_id, expected = _build_case(seed, case)
    calls = _no_provider_calls(monkeypatch)
    _login(client, seed["username"])

    with SessionLocal() as session:
        before = session.get(Message, message_id)
        snapshot = (
            before.delivery_status,
            before.delivery_attempts,
            before.delivery_error,
            before.recipient_phone,
        )

    response = _retry(
        client,
        seed,
        message_id,
        request_id=f"reject-{case}",
        expected_status=expected.get("expected_status", "failed"),
    )

    assert response.status_code == expected["status"], response.text
    code = expected["code"]
    assert response.json() == {
        "detail": {"code": code, "message": RETRY_REASON_DETAILS[code]}
    }
    assert calls == []
    with SessionLocal() as session:
        after = session.get(Message, message_id)
        assert (
            after.delivery_status,
            after.delivery_attempts,
            after.delivery_error,
            after.recipient_phone,
        ) == snapshot
    assert _audits("message.retry_requested", message_id) == []
    assert _audits("message.retry_outcome", message_id) == []


def test_retry_auth_and_missing_resource_contracts_unchanged(client, make_user):
    seed = _seed()
    message_id = _add_message(seed)
    response = _retry(client, seed, message_id)
    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}

    make_user("retry-tech", "tech-pass", role="tecnico")
    _login(client, "retry-tech", "tech-pass")
    forbidden = _retry(client, seed, message_id)
    assert forbidden.status_code == 403
    assert forbidden.json() == {"detail": "panel role required"}

    _login(client, seed["username"])
    missing = _retry(client, seed, 999999)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "message not found"}

    other = _seed()
    wrong_conversation = client.post(
        f"/panel/api/conversations/{other['conversation_id']}/messages/{message_id}/retry",
        json={"request_id": "wrong-conversation", "expected_status": "failed"},
    )
    assert wrong_conversation.status_code == 404
    assert wrong_conversation.json() == {"detail": "message not found"}


def test_request_id_reused_for_another_message_is_409_and_only_first_sends(
    client, monkeypatch,
):
    seed = _seed()
    first_id = _add_message(seed, text="Primero")
    second_id = _add_message(seed, text="Segundo")
    calls: list = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-first"

    monkeypatch.setattr("app.services.send.send_text", provider)
    _login(client, seed["username"])

    ok = _retry(client, seed, first_id, request_id="shared-id")
    assert ok.status_code == 200
    assert len(calls) == 1

    reused = _retry(client, seed, second_id, request_id="shared-id")
    assert reused.status_code == 409
    assert reused.json() == {
        "detail": {
            "code": "request_id_reused",
            "message": RETRY_REASON_DETAILS["request_id_reused"],
        }
    }
    assert len(calls) == 1
    assert _audits("message.retry_requested", first_id)[0].after["request_id"] == "shared-id"
    assert _audits("message.retry_requested", second_id) == []
    with SessionLocal() as session:
        second = session.get(Message, second_id)
        assert second.delivery_status == DeliveryStatus.FAILED
        assert second.delivery_attempts == 1


def test_retry_replay_returns_recorded_outcome_not_later_live_state(client, monkeypatch):
    seed = _seed()
    message_id = _add_message(seed, text="Replay original")
    outcomes = [
        httpx.HTTPStatusError(
            "rejected",
            request=httpx.Request("POST", "https://graph.facebook.com/test"),
            response=httpx.Response(400, request=httpx.Request("POST", "https://x")),
        ),
        "wamid-second",
    ]
    calls: list = []

    def provider(phone, text):
        calls.append((phone, text))
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("app.services.send.send_text", provider)
    _login(client, seed["username"])

    first = _retry(client, seed, message_id, request_id="replay-a")
    assert first.status_code == 502
    assert first.json() == {
        "detail": {"code": "delivery_failed", "message": RETRY_REASON_DETAILS["delivery_failed"]}
    }
    second = _retry(client, seed, message_id, request_id="replay-b")
    assert second.status_code == 200
    assert second.json()["message"]["delivery_status"] == "sent"
    assert second.json()["message"]["delivery_attempts"] == 3
    assert len(calls) == 2

    replay_a = _retry(client, seed, message_id, request_id="replay-a")
    assert replay_a.status_code == 502
    assert replay_a.json() == {
        "detail": {"code": "delivery_failed", "message": RETRY_REASON_DETAILS["delivery_failed"]}
    }
    assert len(calls) == 2

    with SessionLocal() as session:
        live = session.get(Message, message_id)
        live.delivery_attempts = 9
        session.commit()

    replay_b = _retry(client, seed, message_id, request_id="replay-b")
    assert replay_b.status_code == 200
    replayed = replay_b.json()["message"]
    assert replayed["delivery_status"] == "sent"
    assert replayed["delivery_attempts"] == 3
    assert replayed["text"] == "Replay original"
    assert len(calls) == 2
    assert [entry.after["request_id"] for entry in _audits("message.retry_requested", message_id)] == [
        "replay-a", "replay-b",
    ]
    assert [entry.after["request_id"] for entry in _audits("message.retry_outcome", message_id)] == [
        "replay-a", "replay-b",
    ]


def test_replay_keeps_full_message_text_for_long_messages(client, monkeypatch):
    seed = _seed()
    long_text = "Mensaje largo de reintento " + "x" * 240
    message_id = _add_message(seed, text=long_text)
    calls: list = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-long"

    monkeypatch.setattr("app.services.send.send_text", provider)
    _login(client, seed["username"])

    first = _retry(client, seed, message_id, request_id="long-replay")
    assert first.status_code == 200
    assert first.json()["message"]["text"] == long_text

    replay = _retry(client, seed, message_id, request_id="long-replay")
    assert replay.status_code == 200
    assert replay.json()["message"]["text"] == long_text
    assert replay.json()["message"]["delivery_status"] == "sent"
    assert len(calls) == 1


def test_replay_without_recorded_outcome_returns_unavailable_in_progress_or_unknown(client, monkeypatch):
    calls = _no_provider_calls(monkeypatch)
    seed = _seed()
    _login(client, seed["username"])

    with SessionLocal() as session:
        conversation_id = seed["conversation_id"]
        actor_id = seed["actor_id"]
        statuses = {
            "lost-sent": DeliveryStatus.SENT,
            "lost-sending": DeliveryStatus.SENDING,
            "lost-unknown": DeliveryStatus.UNKNOWN,
        }
        ids = {}
        for request_id, status in statuses.items():
            row = Message(
                conversation_id=conversation_id,
                author_id=actor_id,
                request_id=f"origin-{request_id}",
                direction=MessageDirection.OUTBOUND,
                msg_type=MessageType.TEXT,
                text="Sin outcome",
                status=MessageStatus.PROCESSED,
                delivery_status=status,
                delivery_attempts=1,
                recipient_phone=seed["phone"],
            )
            session.add(row)
            session.flush()
            session.add(
                AuditLog(
                    actor=seed["username"],
                    action="message.retry_requested",
                    entity="message",
                    entity_id=str(row.id),
                    after={"request_id": request_id, "conversation_id": conversation_id},
                )
            )
            ids[request_id] = row.id
        session.commit()

    expectations = {
        "lost-sent": (409, "retry_outcome_unavailable"),
        "lost-sending": (409, "message_in_progress"),
        "lost-unknown": (409, "message_outcome_unknown"),
    }
    for request_id, (status, code) in expectations.items():
        response = _retry(client, seed, ids[request_id], request_id=request_id)
        assert response.status_code == status
        assert response.json() == {
            "detail": {"code": code, "message": RETRY_REASON_DETAILS[code]}
        }
    assert calls == []


def test_media_send_maps_failed_to_502_and_unknown_to_409(client, monkeypatch):
    seed = _seed()
    _login(client, seed["username"])
    monkeypatch.setattr("app.services.send.upload_media", lambda *args, **kwargs: "media-1")

    def failing(phone, media_id, msg_type, caption, filename=None):
        raise httpx.HTTPStatusError(
            "rejected",
            request=httpx.Request("POST", "https://graph.facebook.com/test"),
            response=httpx.Response(400, request=httpx.Request("POST", "https://x")),
        )

    monkeypatch.setattr("app.services.send.send_media", failing)
    failed = client.post(
        f"/panel/api/conversations/{seed['conversation_id']}/media",
        data={"request_id": "media-failed-1", "caption": "hola"},
        files={"file": ("foto.png", b"image-bytes", "image/png")},
    )
    assert failed.status_code == 502
    assert failed.json() == {
        "detail": {"code": "delivery_failed", "message": RETRY_REASON_DETAILS["delivery_failed"]}
    }

    def timeout(phone, media_id, msg_type, caption, filename=None):
        raise httpx.ReadTimeout(
            "timeout", request=httpx.Request("POST", "https://graph.facebook.com/test")
        )

    monkeypatch.setattr("app.services.send.send_media", timeout)
    unknown = client.post(
        f"/panel/api/conversations/{seed['conversation_id']}/media",
        data={"request_id": "media-unknown-1", "caption": "hola"},
        files={"file": ("foto2.png", b"image-bytes-2", "image/png")},
    )
    assert unknown.status_code == 409
    assert unknown.json() == {
        "detail": {
            "code": "message_outcome_unknown",
            "message": RETRY_REASON_DETAILS["message_outcome_unknown"],
        }
    }
    with SessionLocal() as session:
        rows = {
            row.request_id: row
            for row in session.scalars(
                select(Message).where(Message.request_id.in_(["media-failed-1", "media-unknown-1"]))
            )
        }
    assert rows["media-failed-1"].delivery_status == DeliveryStatus.FAILED
    assert rows["media-unknown-1"].delivery_status == DeliveryStatus.UNKNOWN


def test_conversation_thread_projects_retry_eligibility_window_and_hides_recipient(client):
    seed = _seed(inbound_age=timedelta(minutes=5))
    _login(client, seed["username"])
    eligible_id = _add_message(seed, text="Elegible")
    template_id = _add_message(
        seed,
        payload={
            "template": {
                "event": CONFIRMATION_EVENT,
                "name": "appointment_confirmation",
                "language": "es",
                "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            }
        },
    )
    sent_id = _add_message(seed, delivery_status=DeliveryStatus.SENT, delivery_error=None)
    no_inbound_seed = _seed(inbound_age=None)
    _login(client, no_inbound_seed["username"])

    response = client.get(f"/panel/api/conversations/{seed['conversation_id']}")
    assert response.status_code == 200
    body = response.json()
    conversation = body["conversation"]
    expected_expiry = seed["inbound_created_at"] + timedelta(hours=24)
    assert datetime.fromisoformat(conversation["reply_window_expires_at"]) == expected_expiry.astimezone(timezone.utc)
    assert conversation["reply_window_open"] is True
    messages = {item["id"]: item for item in body["messages"]}
    eligible = messages[eligible_id]
    assert eligible["retry_eligible"] is True
    assert eligible["retry_reason"] is None
    assert eligible["retry_detail"] is None
    assert eligible["retry_next_step"] is None
    template = messages[template_id]
    assert template["retry_eligible"] is False
    assert template["retry_reason"] == "template_requires_template_flow"
    assert template["retry_detail"] == RETRY_REASON_DETAILS["template_requires_template_flow"]
    assert template["retry_next_step"] == "use_approved_template"
    sent = messages[sent_id]
    assert sent["retry_eligible"] is False
    assert sent["retry_reason"] == "message_not_failed"
    assert sent["retry_next_step"] == "none"
    assert "recipient_phone" not in json.dumps(body)
    assert all("recipient_phone" not in item for item in body["messages"])

    other = client.get(f"/panel/api/conversations/{no_inbound_seed['conversation_id']}")
    assert other.status_code == 200
    assert other.json()["conversation"]["reply_window_expires_at"] is None


def test_template_flow_still_sends_new_template_after_generic_retry_rejection(client, monkeypatch):
    seed = _seed()
    _login(client, seed["username"])
    with SessionLocal() as session:
        set_setting(session, "notify.confirmation_template_name", "confirmacion_clinica", actor="test")
        publish(
            session,
            event=CONFIRMATION_EVENT,
            channel="whatsapp",
            locale="es",
            content="Hola, tu visita es el {fecha} a las {hora}.",
            required_variables=["fecha", "hora"],
            approved=True,
            actor="test",
            smtp_allowed=True,
        )
        session.commit()
    calls: list[str] = []

    def template_provider(phone, params, *, template_name=""):
        calls.append(template_name)
        if len(calls) == 1:
            raise ValueError("provider down")
        return "wamid-new-template"

    monkeypatch.setattr(notify, "send_template", template_provider)
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("free text forbidden")),
    )
    template_body = {
        "event": CONFIRMATION_EVENT,
        "variables": {"fecha": "28/12/2026", "hora": "10:00"},
    }
    first = client.post(
        f"/panel/api/conversations/{seed['conversation_id']}/messages/template",
        json={**template_body, "request_id": "template-origin"},
    )
    assert first.status_code == 502
    with SessionLocal() as session:
        original_id = session.scalar(
            select(Message.id).where(Message.request_id == "template-origin")
        )

    rejected = _retry(client, seed, original_id, request_id="generic-template-retry")
    assert rejected.status_code == 422
    assert rejected.json() == {
        "detail": {
            "code": "template_requires_template_flow",
            "message": RETRY_REASON_DETAILS["template_requires_template_flow"],
        }
    }
    assert calls == ["confirmacion_clinica"]

    fresh = client.post(
        f"/panel/api/conversations/{seed['conversation_id']}/messages/template",
        json={**template_body, "request_id": "template-new"},
    )
    assert fresh.status_code == 200
    assert fresh.json()["message"]["id"] != original_id
    assert fresh.json()["message"]["delivery_status"] == "sent"
    assert len(calls) == 2
    with SessionLocal() as session:
        original = session.get(Message, original_id)
        assert original.delivery_status == DeliveryStatus.FAILED
        assert original.delivery_attempts == 1
        assert original.wamid is None
