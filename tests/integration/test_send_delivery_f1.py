"""F1/U3 (S23) — delivery classification, claim revalidation and preclaimed attempts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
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
from app.services import conversations, notify
from app.services.conversations import (
    retry_operator_message,
    send_operator_template,
)
from app.services.send import (
    APPROVED_RECIPIENT_CHANGED_ERROR,
    deliver_message,
    deliver_retry_message,
    deliver_template_message,
)
from app.services.templates import publish
from app.services.users import hash_password

CONFIRMATION_EVENT = "appointment.confirmation"
TEMPLATE_CONTENT = "Hola, tu visita es el {fecha} a las {hora}."
TEMPLATE_PARAMS = ["28/12/2026", "10:00"]
TEMPLATE_NAME = "appointment_confirmation"


def _seed(
    *,
    phone: str = "+56913000001",
    state: ConversationState = ConversationState.HUMAN,
    inbound_age: timedelta | None = timedelta(minutes=5),
    archived: bool = False,
    merged: bool = False,
) -> tuple[int, int, str]:
    with SessionLocal() as session:
        actor = User(
            username=f"f1-delivery-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role=UserRole.OPERADOR,
        )
        session.add(actor)
        customer = Customer(phone_e164=phone, name="Cliente F1 Delivery")
        if archived:
            customer.archived_at = datetime.now(timezone.utc)
        session.add(customer)
        session.flush()
        if merged:
            survivor = Customer(phone_e164="+56913999999", name="Cliente F1 Survivor")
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
        if inbound_age is not None:
            session.add(
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text="hola",
                    status=MessageStatus.PROCESSED,
                    created_at=datetime.now(timezone.utc) - inbound_age,
                )
            )
        session.commit()
        return actor.id, conversation.id, phone


def _pending_message(
    conversation_id: int,
    actor_id: int,
    *,
    text: str = "Hola",
    msg_type: MessageType = MessageType.TEXT,
    stored_path: str | None = None,
    content_type: str | None = None,
    payload: dict | None = None,
    recipient_phone: str | None = None,
    meta_media_id: str | None = None,
    delivery_status: DeliveryStatus = DeliveryStatus.PENDING,
    delivery_attempts: int = 0,
    delivery_error: str | None = None,
) -> int:
    with SessionLocal() as session:
        row = Message(
            conversation_id=conversation_id,
            author_id=actor_id,
            request_id=f"f1-delivery-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=msg_type,
            text=text,
            status=MessageStatus.PROCESSED,
            delivery_status=delivery_status,
            delivery_error=delivery_error,
            delivery_attempts=delivery_attempts,
            recipient_phone=recipient_phone,
            stored_path=stored_path,
            content_type=content_type,
            payload=payload,
            meta_media_id=meta_media_id,
        )
        session.add(row)
        session.commit()
        return row.id


def _publish_template(session, *, approved: bool = True) -> None:
    publish(
        session,
        event=CONFIRMATION_EVENT,
        channel="whatsapp",
        locale="es",
        content=TEMPLATE_CONTENT,
        required_variables=["fecha", "hora"],
        approved=approved,
        actor="test",
        smtp_allowed=True,
    )


def _pending_template(actor_id: int, conversation_id: int) -> int:
    with SessionLocal() as session:
        _publish_template(session)
        message = send_operator_template(
            session,
            conversation_id,
            session.get(User, actor_id),
            CONFIRMATION_EVENT,
            {"fecha": "28/12/2026", "hora": "10:00"},
            f"f1-template-{uuid4().hex[:10]}",
            commit=False,
        )
        session.commit()
        return message.id


def _audits(action: str, entity_id: int) -> list[AuditLog]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.entity_id == str(entity_id))
                .order_by(AuditLog.id)
            )
        )


def _timeout_error() -> httpx.ReadTimeout:
    return httpx.ReadTimeout(
        "timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")
    )


def _http_status_error() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://graph.facebook.com/test")
    response = httpx.Response(400, request=request, json={"error": {"message": "rejected"}})
    return httpx.HTTPStatusError("provider rejected", request=request, response=response)


def test_template_timeout_is_unknown_and_status_blocks_resend(monkeypatch):
    actor_id, conversation_id, phone = _seed()
    message_id = _pending_template(actor_id, conversation_id)
    calls = []

    def fake_send_template(phone_e164, body_params, *, template_name=""):
        calls.append((phone_e164, list(body_params), template_name))
        raise _timeout_error()

    monkeypatch.setattr(notify, "send_template", fake_send_template)

    delivered = deliver_template_message(
        message_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )

    assert delivered.delivery_status == DeliveryStatus.UNKNOWN
    assert delivered.delivery_attempts == 1
    assert delivered.wamid is None
    assert len(_audits("message.delivery_unknown", message_id)) == 1
    assert _audits("message.delivery_failed", message_id) == []

    replay = deliver_template_message(
        message_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )
    assert replay.delivery_status == DeliveryStatus.UNKNOWN
    assert replay.delivery_attempts == 1
    assert len(calls) == 1

    with SessionLocal() as session:
        with pytest.raises(HTTPException) as rejected:
            retry_operator_message(
                session,
                conversation_id,
                message_id,
                session.get(User, actor_id),
                "retry-unknown-template",
                "failed",
            )
    assert rejected.value.status_code == 409


def test_template_http_status_error_is_failed(monkeypatch):
    actor_id, conversation_id, phone = _seed()
    message_id = _pending_template(actor_id, conversation_id)

    def fake_send_template(phone_e164, body_params, *, template_name=""):
        raise _http_status_error()

    monkeypatch.setattr(notify, "send_template", fake_send_template)

    delivered = deliver_template_message(
        message_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_attempts == 1
    assert delivered.delivery_error
    failed = _audits("message.delivery_failed", message_id)
    assert len(failed) == 1
    assert failed[0].after["cause"] == "template"
    assert _audits("message.delivery_unknown", message_id) == []


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (ValueError("provider rejected template"), DeliveryStatus.FAILED),
        (RuntimeError("unexpected provider shape"), DeliveryStatus.UNKNOWN),
    ],
)
def test_template_error_classification_is_conservative(monkeypatch, error, expected_status):
    actor_id, conversation_id, phone = _seed()
    message_id = _pending_template(actor_id, conversation_id)

    def fake_send_template(phone_e164, body_params, *, template_name=""):
        raise error

    monkeypatch.setattr(notify, "send_template", fake_send_template)

    delivered = deliver_template_message(
        message_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )

    assert delivered.delivery_status == expected_status
    assert delivered.delivery_attempts == 1
    assert delivered.delivery_error


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (httpx.ConnectError("refused", request=httpx.Request("POST", "https://graph.facebook.com/test")), DeliveryStatus.FAILED),
        (httpx.ConnectTimeout("connect timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")), DeliveryStatus.FAILED),
        (httpx.PoolTimeout("pool timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")), DeliveryStatus.FAILED),
        (httpx.ReadTimeout("read timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")), DeliveryStatus.UNKNOWN),
        (httpx.RemoteProtocolError("connection closed", request=httpx.Request("POST", "https://graph.facebook.com/test")), DeliveryStatus.UNKNOWN),
    ],
)
def test_transport_failure_before_meta_http_is_failed_for_template_and_text(
    monkeypatch, error, expected_status
):
    actor_id, conversation_id, phone = _seed()
    template_id = _pending_template(actor_id, conversation_id)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(notify, "send_template", fail)
    template = deliver_template_message(
        template_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )
    assert template.delivery_status == expected_status
    assert template.delivery_attempts == 1
    if expected_status == DeliveryStatus.FAILED:
        assert len(_audits("message.delivery_failed", template_id)) == 1
        assert _audits("message.delivery_unknown", template_id) == []
    else:
        assert len(_audits("message.delivery_unknown", template_id)) == 1
        assert _audits("message.delivery_failed", template_id) == []

    text_id = _pending_message(
        conversation_id, actor_id, text="Hola", recipient_phone=phone
    )
    monkeypatch.setattr("app.services.send.send_text", fail)
    text = deliver_message(text_id, recipient=phone)
    assert text.delivery_status == expected_status
    assert text.delivery_attempts == 1
    if expected_status == DeliveryStatus.FAILED:
        assert len(_audits("message.delivery_failed", text_id)) == 1
        assert _audits("message.delivery_unknown", text_id) == []
    else:
        assert len(_audits("message.delivery_unknown", text_id)) == 1
        assert _audits("message.delivery_failed", text_id) == []


def test_cached_meta_media_id_sends_without_local_file(tmp_path, monkeypatch):
    uploads = []
    sends = []
    monkeypatch.setattr("app.services.send.upload_media", lambda *a, **k: uploads.append(a))
    monkeypatch.setattr(
        "app.services.send.send_media",
        lambda phone, media_id, *a, **k: sends.append((phone, media_id)) or "wamid.cached",
    )
    actor_id, conversation_id, phone = _seed()
    missing = tmp_path / "gone.png"
    direct_id = _pending_message(
        conversation_id, actor_id, msg_type=MessageType.IMAGE,
        stored_path=str(missing), content_type="image/png",
        recipient_phone=phone, meta_media_id="cached-media-id",
    )
    direct = deliver_message(direct_id, recipient=phone)
    assert direct.delivery_status == DeliveryStatus.SENT
    assert direct.wamid == "wamid.cached"
    assert uploads == []
    assert sends == [(phone, "cached-media-id")]

    present = tmp_path / "present.png"
    present.write_bytes(b"png")
    retry_id = _pending_message(
        conversation_id, actor_id, msg_type=MessageType.IMAGE,
        stored_path=str(present), content_type="image/png",
        recipient_phone=phone, meta_media_id="cached-retry",
        delivery_status=DeliveryStatus.FAILED, delivery_error="Meta rejected delivery",
    )
    retried = deliver_retry_message(
        retry_id,
        conversation_id=conversation_id,
        request_id="cached-retry-request",
        actor_id=actor_id,
        expected_status="failed",
    )
    assert retried.created is True
    assert retried.message.delivery_status == DeliveryStatus.SENT
    assert retried.message.wamid == "wamid.cached"
    assert uploads == []
    assert sends == [(phone, "cached-media-id"), (phone, "cached-retry")]


def test_missing_media_file_on_disk_fails_without_provider_call(tmp_path, monkeypatch):
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr("app.services.send.upload_media", record)
    monkeypatch.setattr("app.services.send.send_media", record)
    actor_id, conversation_id, phone = _seed()
    missing_path = tmp_path / "missing-image.png"
    message_id = _pending_message(
        conversation_id,
        actor_id,
        msg_type=MessageType.IMAGE,
        stored_path=str(missing_path),
        content_type="image/png",
    )

    delivered = deliver_message(message_id, recipient=phone)

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error
    assert delivered.delivery_attempts == 0
    assert delivered.last_attempt_at is not None
    assert calls == []
    assert len(_audits("message.delivery_failed", message_id)) == 1


@pytest.mark.parametrize(
    "case",
    ["bot", "expired_window", "archived_customer", "merged_customer", "recipient_mismatch"],
)
def test_claim_revalidation_rejects_ineligible_direct_delivery(case, monkeypatch):
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr("app.services.send.send_text", record)
    phone = "+56913000101"
    seed_kwargs = {"phone": phone}
    recipient = phone
    if case == "bot":
        seed_kwargs["state"] = ConversationState.BOT
    elif case == "expired_window":
        seed_kwargs["inbound_age"] = timedelta(hours=24, seconds=1)
    elif case == "archived_customer":
        seed_kwargs["archived"] = True
    elif case == "merged_customer":
        seed_kwargs["merged"] = True
    elif case == "recipient_mismatch":
        recipient = "+56913000199"
    actor_id, conversation_id, _ = _seed(**seed_kwargs)
    message_id = _pending_message(conversation_id, actor_id)

    delivered = deliver_message(message_id, recipient=recipient)

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error
    assert delivered.delivery_attempts == 0
    assert delivered.last_attempt_at is not None
    assert delivered.wamid is None
    assert calls == []
    failed = _audits("message.delivery_failed", message_id)
    assert len(failed) == 1
    assert failed[0].after["status"] == "failed"
    if case == "recipient_mismatch":
        assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR


def test_claim_revalidation_rejects_stored_recipient_mismatch(monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.send.send_text", lambda *a, **k: calls.append(a))
    actor_id, conversation_id, phone = _seed(phone="+56913000201")
    message_id = _pending_message(
        conversation_id, actor_id, recipient_phone="+56913000299"
    )

    delivered = deliver_message(message_id)

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error
    assert delivered.delivery_attempts == 0
    assert calls == []
    assert _audits("message.delivery_failed", message_id)


def test_claim_revalidation_rejects_revoked_template_without_provider(monkeypatch):
    actor_id, conversation_id, phone = _seed(phone="+56913000301")
    calls = []
    monkeypatch.setattr(
        notify, "send_template", lambda *a, **k: calls.append((a, k))
    )
    with SessionLocal() as session:
        _publish_template(session)
        message = send_operator_template(
            session,
            conversation_id,
            session.get(User, actor_id),
            CONFIRMATION_EVENT,
            {"fecha": "28/12/2026", "hora": "10:00"},
            "f1-revoked-template",
            commit=False,
        )
        session.commit()
        message_id = message.id
    with SessionLocal() as session:
        _publish_template(session, approved=False)
        session.commit()

    delivered = deliver_template_message(
        message_id, phone=phone, params=TEMPLATE_PARAMS, template_name=TEMPLATE_NAME
    )

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error
    assert delivered.delivery_attempts == 0
    assert delivered.last_attempt_at is not None
    assert calls == []
    assert _audits("message.delivery_failed", message_id)


def test_claim_revalidation_rejects_template_argument_mismatch(monkeypatch):
    actor_id, conversation_id, phone = _seed(phone="+56913000401")
    message_id = _pending_template(actor_id, conversation_id)
    calls = []
    monkeypatch.setattr(
        notify, "send_template", lambda *a, **k: calls.append((a, k))
    )

    delivered = deliver_template_message(
        message_id,
        phone=phone,
        params=TEMPLATE_PARAMS,
        template_name="another_template",
    )

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error
    assert delivered.delivery_attempts == 0
    assert calls == []
    assert _audits("message.delivery_failed", message_id)


def test_retry_preserves_generation_and_recipient_capture(monkeypatch):
    calls = []

    def provider(phone_e164, text):
        calls.append((phone_e164, text))
        return "wamid-retried"

    monkeypatch.setattr("app.services.send.send_text", provider)
    actor_id, conversation_id, phone = _seed(phone="+56913000501")
    message_id = _pending_message(
        conversation_id,
        actor_id,
        text="Reintento reclamado",
        recipient_phone=phone,
        delivery_status=DeliveryStatus.FAILED,
        delivery_error="Meta rejected delivery",
        delivery_attempts=3,
    )

    result = deliver_retry_message(
        message_id,
        conversation_id=conversation_id,
        request_id="retry-generation",
        actor_id=actor_id,
        expected_status="failed",
    )

    assert result.created is True
    assert result.message.delivery_status == DeliveryStatus.SENT
    assert result.message.delivery_attempts == 4
    assert result.message.wamid == "wamid-retried"
    assert result.message.recipient_phone == phone
    assert calls == [(phone, "Reintento reclamado")]
    requested = _audits("message.retry_requested", message_id)
    outcomes = _audits("message.retry_outcome", message_id)
    assert [entry.after["request_id"] for entry in requested] == ["retry-generation"]
    assert [entry.after["request_id"] for entry in outcomes] == ["retry-generation"]
    assert outcomes[0].after["result"]["delivery_attempts"] == 4


def test_retry_fences_stale_attempt_finalization(monkeypatch):
    from threading import Event, Thread

    entered = Event()
    release = Event()
    calls = []

    def provider(phone_e164, text):
        calls.append((phone_e164, text))
        entered.set()
        assert release.wait(timeout=10)
        return "wamid-stale"

    monkeypatch.setattr("app.services.send.send_text", provider)
    actor_id, conversation_id, phone = _seed(phone="+56913000502")
    message_id = _pending_message(
        conversation_id,
        actor_id,
        text="Generación más nueva",
        recipient_phone=phone,
        delivery_status=DeliveryStatus.FAILED,
        delivery_error="Meta rejected delivery",
    )
    results = {}

    def run_retry():
        results["retry"] = deliver_retry_message(
            message_id,
            conversation_id=conversation_id,
            request_id="stale-attempt",
            actor_id=actor_id,
            expected_status="failed",
        )

    thread = Thread(target=run_retry, daemon=True)
    thread.start()
    assert entered.wait(timeout=10), "retry never reached the provider"
    with SessionLocal() as concurrent:
        row = concurrent.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1
        row.delivery_status = DeliveryStatus.SENDING
        row.delivery_attempts = 2
        concurrent.commit()
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 2
        assert row.wamid is None
        assert _audits("message.delivery_sent", message_id) == []
        assert _audits("message.delivery_failed", message_id) == []
        assert _audits("message.delivery_unknown", message_id) == []


def test_retry_media_missing_file_is_rejected_without_provider(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.send.upload_media", lambda *a, **k: calls.append(a))
    monkeypatch.setattr("app.services.send.send_media", lambda *a, **k: calls.append(a))
    actor_id, conversation_id, phone = _seed(phone="+56913000601")
    message_id = _pending_message(
        conversation_id,
        actor_id,
        msg_type=MessageType.IMAGE,
        stored_path=str(tmp_path / "gone.png"),
        content_type="image/png",
        recipient_phone=phone,
        delivery_status=DeliveryStatus.FAILED,
        delivery_error="Meta rejected delivery",
    )

    from app.services.conversations import RetryRejectedError

    with pytest.raises(RetryRejectedError) as rejected:
        deliver_retry_message(
            message_id,
            conversation_id=conversation_id,
            request_id="missing-media",
            actor_id=actor_id,
            expected_status="failed",
        )

    assert rejected.value.code == "media_unavailable"
    assert rejected.value.status == 422
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert _audits("message.retry_requested", message_id) == []


def test_template_on_finalized_success_and_failure(monkeypatch):
    actor_id, conversation_id, phone = _seed(phone="+56913000701")
    success_id = _pending_template(actor_id, conversation_id)
    monkeypatch.setattr(notify, "send_template", lambda *a, **k: "wamid-template-callback")
    success_seen = []

    delivered = deliver_template_message(
        success_id,
        phone=phone,
        params=TEMPLATE_PARAMS,
        template_name=TEMPLATE_NAME,
        on_finalized=lambda session, row: success_seen.append(
            (row.delivery_status, row.delivery_attempts)
        ),
    )

    assert delivered.delivery_status == DeliveryStatus.SENT
    assert success_seen == [(DeliveryStatus.SENT, 1)]

    failure_id = _pending_template(actor_id, conversation_id)

    def failing(*args, **kwargs):
        raise _http_status_error()

    monkeypatch.setattr(notify, "send_template", failing)
    failure_seen = []

    failed = deliver_template_message(
        failure_id,
        phone=phone,
        params=TEMPLATE_PARAMS,
        template_name=TEMPLATE_NAME,
        on_finalized=lambda session, row: failure_seen.append(
            (row.delivery_status, row.delivery_attempts)
        ),
    )

    assert failed.delivery_status == DeliveryStatus.FAILED
    assert failure_seen == [(DeliveryStatus.FAILED, 1)]


@pytest.mark.parametrize(
    "status", [DeliveryStatus.SENT, DeliveryStatus.SENDING, DeliveryStatus.UNKNOWN]
)
def test_template_on_finalized_early_noop(monkeypatch, status):
    actor_id, conversation_id, phone = _seed(phone="+56913000801")
    message_id = _pending_message(
        conversation_id,
        actor_id,
        text=TEMPLATE_CONTENT,
        payload={
            "template": {
                "event": CONFIRMATION_EVENT,
                "name": TEMPLATE_NAME,
                "language": "es",
                "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            }
        },
        delivery_status=status,
        delivery_attempts=2,
    )
    calls = []
    monkeypatch.setattr(
        notify, "send_template", lambda *a, **k: calls.append((a, k))
    )
    seen = []

    result = deliver_template_message(
        message_id,
        phone=phone,
        params=TEMPLATE_PARAMS,
        template_name=TEMPLATE_NAME,
        on_finalized=lambda session, row: seen.append(
            (row.delivery_status, row.delivery_attempts)
        ),
    )

    assert result.delivery_status == status
    assert result.delivery_attempts == 2
    assert seen == [(status, 2)]
    assert calls == []
