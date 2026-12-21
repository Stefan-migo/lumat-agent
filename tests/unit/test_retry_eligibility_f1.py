"""Unit coverage for F1 U1: centralized retry eligibility domain evaluator."""

from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace

import pytest

from app.models import (
    ConversationState,
    Customer,
    DeliveryStatus,
    MessageDirection,
    MessageType,
)
from app.services import conversations

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
OPEN_INBOUND = NOW - timedelta(hours=1)
PHONE = "+56911112222"

EXPECTED_CODES = {
    "message_outcome_unknown",
    "message_in_progress",
    "message_not_failed",
    "template_requires_template_flow",
    "customer_merged",
    "customer_archived",
    "conversation_closed",
    "conversation_not_human",
    "reply_window_expired",
    "original_recipient_unknown",
    "recipient_changed",
    "media_not_supported",
    "media_unavailable",
    "request_id_reused",
    "expected_status_mismatch",
    "retry_outcome_unavailable",
    "delivery_failed",
}


def _message(
    *,
    direction=MessageDirection.OUTBOUND,
    delivery_status=DeliveryStatus.FAILED,
    msg_type=MessageType.TEXT,
    payload=None,
    recipient_phone=PHONE,
    stored_path=None,
):
    return SimpleNamespace(
        direction=direction,
        delivery_status=delivery_status,
        msg_type=msg_type,
        payload=payload,
        recipient_phone=recipient_phone,
        stored_path=stored_path,
    )


def _conversation(*, state=ConversationState.HUMAN, wa_phone=PHONE, id=1, customer_id=7):
    return SimpleNamespace(state=state, wa_phone=wa_phone, id=id, customer_id=customer_id)


def _customer(*, archived_at=None, merged_into_customer_id=None, id=7):
    return SimpleNamespace(
        archived_at=archived_at,
        merged_into_customer_id=merged_into_customer_id,
        id=id,
    )


def _evaluate(
    *,
    message=None,
    conversation=None,
    customer=None,
    latest_inbound_at=OPEN_INBOUND,
    consumer="panel",
    media_available=None,
    now=NOW,
):
    return conversations.retry_eligibility(
        message or _message(),
        conversation or _conversation(),
        customer=customer or _customer(),
        latest_inbound_at=latest_inbound_at,
        now=now,
        consumer=consumer,
        media_available=media_available,
    )


def _assert_rejection(result, code):
    assert result.eligible is False
    assert result.code == code
    assert result.detail == conversations.RETRY_REASON_DETAILS[code]
    assert result.next_step == conversations.RETRY_REASON_NEXT_STEP[code]
    assert PHONE not in result.detail


def _assert_eligible(result):
    assert result.eligible is True
    assert result.code is None
    assert result.detail is None
    assert result.next_step is None


def test_reason_constants_cover_every_design_code():
    assert set(conversations.RETRY_REASON_DETAILS) == EXPECTED_CODES
    assert set(conversations.RETRY_REASON_NEXT_STEP) == EXPECTED_CODES
    assert set(conversations.RETRY_REASON_HTTP_STATUS) == EXPECTED_CODES
    for code in EXPECTED_CODES:
        assert conversations.retry_http_status(code) == conversations.RETRY_REASON_HTTP_STATUS[code]


def test_reason_details_match_approved_contract_and_expose_no_phone():
    assert conversations.RETRY_REASON_DETAILS == {
        "message_outcome_unknown": (
            "No pudimos confirmar si el mensaje fue entregado. "
            "Revisá su estado antes de volver a enviarlo."
        ),
        "message_in_progress": (
            "El mensaje se está enviando. Esperá a que termine antes de reintentarlo."
        ),
        "message_not_failed": "Solo se pueden reintentar mensajes con entrega fallida.",
        "template_requires_template_flow": (
            "Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas."
        ),
        "customer_merged": (
            "El cliente fue fusionado con otro registro. Iniciá un nuevo envío verificado."
        ),
        "customer_archived": (
            "El cliente está archivado. Desarchivalo antes de reintentar el envío."
        ),
        "conversation_closed": (
            "La conversación está cerrada. Reactivá la atención desde el flujo "
            "correspondiente antes de reintentar."
        ),
        "conversation_not_human": "Tomá el control de la conversación para reintentar.",
        "reply_window_expired": (
            "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada "
            "para volver a contactar al cliente."
        ),
        "original_recipient_unknown": (
            "No podemos verificar el destinatario del mensaje anterior. "
            "Iniciá un nuevo envío verificado."
        ),
        "recipient_changed": (
            "El destinatario cambió desde el intento anterior. Iniciá un nuevo envío verificado."
        ),
        "media_not_supported": "El asistente solo puede reintentar mensajes de texto.",
        "media_unavailable": (
            "El archivo original ya no está disponible. "
            "Adjuntalo nuevamente para enviar el mensaje."
        ),
        "request_id_reused": "El identificador de solicitud ya se usó para otra operación.",
        "expected_status_mismatch": "El estado esperado del mensaje no coincide.",
        "retry_outcome_unavailable": (
            "No pudimos recuperar el resultado del reintento anterior. "
            "Revisá el estado del mensaje."
        ),
        "delivery_failed": "No pudimos entregar el mensaje.",
    }
    for detail in conversations.RETRY_REASON_DETAILS.values():
        assert PHONE not in detail
        assert "+" not in detail
        assert re.search(r"\d{7,}", detail) is None


def test_reason_next_steps_and_http_statuses_match_approved_contract():
    assert conversations.RETRY_REASON_NEXT_STEP == {
        "message_outcome_unknown": "reconcile_delivery",
        "message_in_progress": "wait_in_progress",
        "message_not_failed": "none",
        "template_requires_template_flow": "use_approved_template",
        "customer_merged": "new_send_required",
        "customer_archived": "unarchive_customer",
        "conversation_closed": "reactivate_attention",
        "conversation_not_human": "take_control",
        "reply_window_expired": "use_approved_template",
        "original_recipient_unknown": "new_send_required",
        "recipient_changed": "new_send_required",
        "media_not_supported": "none",
        "media_unavailable": "attach_media_again",
        "request_id_reused": "none",
        "expected_status_mismatch": "none",
        "retry_outcome_unavailable": "none",
        "delivery_failed": "none",
    }
    assert conversations.RETRY_REASON_HTTP_STATUS == {
        "message_outcome_unknown": 409,
        "message_in_progress": 409,
        "message_not_failed": 409,
        "template_requires_template_flow": 422,
        "customer_merged": 409,
        "customer_archived": 409,
        "conversation_closed": 422,
        "conversation_not_human": 422,
        "reply_window_expired": 422,
        "original_recipient_unknown": 422,
        "recipient_changed": 409,
        "media_not_supported": 422,
        "media_unavailable": 422,
        "request_id_reused": 409,
        "expected_status_mismatch": 409,
        "retry_outcome_unavailable": 409,
        "delivery_failed": 502,
    }


@pytest.mark.parametrize(
    "message,conversation,consumer,media_available",
    [
        (_message(), _conversation(), "panel", None),
        (
            _message(msg_type=MessageType.IMAGE, stored_path="/tmp/evidence.png"),
            _conversation(),
            "panel",
            None,
        ),
        (_message(msg_type=MessageType.IMAGE), _conversation(), "panel", True),
        (_message(), _conversation(), "assistant", None),
    ],
)
def test_eligible_cases(message, conversation, consumer, media_available):
    _assert_eligible(
        _evaluate(
            message=message,
            conversation=conversation,
            consumer=consumer,
            media_available=media_available,
        )
    )


def test_unknown_requires_reconciliation_and_beats_every_other_rule():
    message = _message(
        delivery_status=DeliveryStatus.UNKNOWN,
        payload={"template": {"name": "recordatorio"}},
        msg_type=MessageType.IMAGE,
        recipient_phone=None,
        stored_path=None,
    )
    conversation = _conversation(state=ConversationState.CLOSED, wa_phone="+56000000000")
    customer = _customer(archived_at=NOW, merged_into_customer_id=99)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            customer=customer,
            latest_inbound_at=None,
            consumer="assistant",
            media_available=False,
        ),
        "message_outcome_unknown",
    )


@pytest.mark.parametrize(
    "status",
    [DeliveryStatus.PENDING, DeliveryStatus.SENDING],
)
def test_in_progress_beats_template_state_and_other_checks(status):
    message = _message(delivery_status=status, payload={"template": {"name": "x"}})
    conversation = _conversation(state=ConversationState.BOT)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            latest_inbound_at=None,
            media_available=False,
        ),
        "message_in_progress",
    )


@pytest.mark.parametrize("status", [DeliveryStatus.SENT, None])
def test_non_failed_beats_template_state_and_other_checks(status):
    message = _message(delivery_status=status, payload={"template": {"name": "x"}})
    conversation = _conversation(state=ConversationState.BOT)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            latest_inbound_at=None,
            media_available=False,
        ),
        "message_not_failed",
    )


def test_is_template_message_detects_payload_template_even_for_text():
    assert conversations.is_template_message(
        _message(payload={"template": {"name": "recordatorio"}})
    ) is True
    assert conversations.is_template_message(
        _message(msg_type=MessageType.IMAGE, payload={"template": "raw"})
    ) is True
    assert conversations.is_template_message(_message(payload={"template": None})) is True
    assert conversations.is_template_message(_message(payload={"other": True})) is False
    assert conversations.is_template_message(_message(payload=None)) is False


@pytest.mark.parametrize("consumer", ["panel", "assistant"])
def test_template_payload_rejects_before_state_window_recipient_and_media(consumer):
    message = _message(
        msg_type=MessageType.TEXT,
        payload={"template": {"name": "recordatorio"}},
        recipient_phone=None,
        stored_path=None,
    )
    conversation = _conversation(state=ConversationState.CLOSED, wa_phone="+56000000000")
    customer = _customer(archived_at=NOW, merged_into_customer_id=99)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            customer=customer,
            latest_inbound_at=None,
            consumer=consumer,
            media_available=False,
        ),
        "template_requires_template_flow",
    )


def test_customer_merged_beats_archived_state_window_and_recipient():
    message = _message(recipient_phone="+56900000000", msg_type=MessageType.IMAGE)
    conversation = _conversation(state=ConversationState.CLOSED, wa_phone=PHONE)
    customer = _customer(archived_at=NOW, merged_into_customer_id=99)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            customer=customer,
            latest_inbound_at=None,
            media_available=False,
        ),
        "customer_merged",
    )


def test_customer_archived_beats_state_window_and_recipient():
    message = _message(recipient_phone="+56900000000", msg_type=MessageType.IMAGE)
    conversation = _conversation(state=ConversationState.CLOSED, wa_phone=PHONE)
    customer = _customer(archived_at=NOW)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            customer=customer,
            latest_inbound_at=None,
            media_available=False,
        ),
        "customer_archived",
    )


def test_conversation_closed_beats_window_recipient_and_media():
    message = _message(recipient_phone=None, msg_type=MessageType.IMAGE)
    conversation = _conversation(state=ConversationState.CLOSED)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            latest_inbound_at=None,
            media_available=False,
        ),
        "conversation_closed",
    )


def test_conversation_not_human_beats_window_recipient_and_media():
    message = _message(recipient_phone=None, msg_type=MessageType.IMAGE)
    conversation = _conversation(state=ConversationState.BOT)
    _assert_rejection(
        _evaluate(
            message=message,
            conversation=conversation,
            latest_inbound_at=None,
            media_available=False,
        ),
        "conversation_not_human",
    )


@pytest.mark.parametrize(
    "latest_inbound_at,now,expected_eligible",
    [
        (NOW - timedelta(hours=23, minutes=59), NOW, True),
        (NOW - timedelta(hours=24), NOW, False),
        (NOW - timedelta(hours=24, seconds=1), NOW, False),
        (None, NOW, False),
        ((NOW - timedelta(hours=1)).replace(tzinfo=None), NOW, True),
        (
            (NOW - timedelta(hours=1)).astimezone(timezone(timedelta(hours=-3))),
            NOW,
            True,
        ),
        (NOW - timedelta(hours=1), NOW.replace(tzinfo=None), True),
        (
            (NOW - timedelta(hours=24)).astimezone(timezone(timedelta(hours=-3))),
            NOW,
            False,
        ),
        (NOW + timedelta(minutes=10), NOW, True),
    ],
)
def test_reply_window_boundaries_and_timestamp_shapes(
    latest_inbound_at, now, expected_eligible
):
    result = _evaluate(latest_inbound_at=latest_inbound_at, now=now)
    if expected_eligible:
        _assert_eligible(result)
    else:
        _assert_rejection(result, "reply_window_expired")


@pytest.mark.parametrize("recipient_phone", [None, "+56900000000"])
def test_reply_window_expired_beats_recipient_and_media_checks(recipient_phone):
    message = _message(recipient_phone=recipient_phone, msg_type=MessageType.IMAGE)
    _assert_rejection(
        _evaluate(
            message=message,
            latest_inbound_at=None,
            media_available=False,
        ),
        "reply_window_expired",
    )


@pytest.mark.parametrize(
    "consumer,media_available",
    [("panel", False), ("assistant", None)],
)
def test_original_recipient_unknown_beats_media_rules(consumer, media_available):
    message = _message(
        recipient_phone=None,
        msg_type=MessageType.IMAGE,
        stored_path=None,
    )
    _assert_rejection(
        _evaluate(
            message=message,
            consumer=consumer,
            media_available=media_available,
        ),
        "original_recipient_unknown",
    )


def test_recipient_changed_beats_assistant_media_not_supported():
    message = _message(recipient_phone="+56900000000", msg_type=MessageType.IMAGE)
    _assert_rejection(
        _evaluate(
            message=message,
            consumer="assistant",
            media_available=False,
        ),
        "recipient_changed",
    )


def test_recipient_changed_beats_panel_media_unavailable():
    message = _message(
        recipient_phone="+56900000000",
        msg_type=MessageType.IMAGE,
        stored_path=None,
    )
    _assert_rejection(
        _evaluate(
            message=message,
            consumer="panel",
            media_available=False,
        ),
        "recipient_changed",
    )


def test_assistant_media_not_supported_beats_media_unavailable():
    message = _message(msg_type=MessageType.IMAGE, stored_path=None)
    _assert_rejection(
        _evaluate(
            message=message,
            consumer="assistant",
            media_available=False,
        ),
        "media_not_supported",
    )


@pytest.mark.parametrize(
    "message,media_available",
    [
        (_message(msg_type=MessageType.IMAGE, stored_path=None), None),
        (_message(msg_type=MessageType.AUDIO, stored_path="/tmp/audio.ogg"), False),
        (_message(msg_type=MessageType.DOCUMENT, stored_path=""), None),
    ],
)
def test_panel_media_unavailable(message, media_available):
    _assert_rejection(
        _evaluate(message=message, media_available=media_available),
        "media_unavailable",
    )


def test_explicit_media_availability_overrides_missing_stored_path():
    _assert_eligible(
        _evaluate(
            message=_message(msg_type=MessageType.IMAGE, stored_path=None),
            media_available=True,
        )
    )


def test_media_rules_do_not_apply_to_text_or_bypass_template_rule():
    _assert_eligible(
        _evaluate(
            message=_message(msg_type=MessageType.TEXT),
            consumer="panel",
            media_available=False,
        )
    )
    _assert_eligible(
        _evaluate(
            message=_message(msg_type=MessageType.TEXT),
            consumer="assistant",
            media_available=False,
        )
    )
    template = _message(
        msg_type=MessageType.IMAGE,
        payload={"template": {"name": "x"}},
        stored_path=None,
    )
    _assert_rejection(
        _evaluate(message=template, media_available=False),
        "template_requires_template_flow",
    )


def test_invalid_consumer_raises_value_error():
    with pytest.raises(ValueError):
        _evaluate(consumer="webhook")


def test_reply_window_rejection_keeps_canonical_detail_and_boundary():
    assert (
        conversations.reply_window_rejection(NOW - timedelta(hours=23, minutes=59), now=NOW)
        is None
    )
    assert (
        conversations.reply_window_rejection(NOW - timedelta(hours=24), now=NOW)
        == "customer reply window expired"
    )
    assert (
        conversations.reply_window_rejection(None, now=NOW)
        == "customer reply window expired"
    )


class _FakeSession:
    def __init__(self, *, customer, inbound_at):
        self.customer = customer
        self.inbound_at = inbound_at

    def get(self, model, key):
        assert model is Customer
        return self.customer

    def scalar(self, statement):
        if self.inbound_at is None:
            return None
        return SimpleNamespace(created_at=self.inbound_at)


def test_retry_eligibility_for_message_checks_real_media_file_availability(tmp_path):
    media = tmp_path / "evidence.png"
    media.write_bytes(b"png")
    conversation = _conversation()
    session = _FakeSession(customer=_customer(), inbound_at=OPEN_INBOUND)

    present = _message(msg_type=MessageType.IMAGE, stored_path=str(media))
    _assert_eligible(
        conversations.retry_eligibility_for_message(
            session, present, conversation, now=NOW
        )
    )

    directory = tmp_path / "folder"
    directory.mkdir()
    for missing_path in (tmp_path / "missing.png", directory):
        absent = _message(
            msg_type=MessageType.IMAGE,
            stored_path=str(missing_path),
        )
        _assert_rejection(
            conversations.retry_eligibility_for_message(
                session, absent, conversation, now=NOW
            ),
            "media_unavailable",
        )

    assistant_media = conversations.retry_eligibility_for_message(
        session,
        present,
        conversation,
        consumer="assistant",
        now=NOW,
    )
    _assert_rejection(assistant_media, "media_not_supported")
