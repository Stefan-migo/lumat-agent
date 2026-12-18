"""Unit coverage for Slice 5 (S3): retry policy shared by the panel path and the assistant."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import ConversationState, DeliveryStatus, MessageDirection, MessageType
from app.services import conversations

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _message(
    *,
    direction=MessageDirection.OUTBOUND,
    delivery_status=DeliveryStatus.FAILED,
    msg_type=MessageType.TEXT,
):
    return SimpleNamespace(direction=direction, delivery_status=delivery_status, msg_type=msg_type)


def _conversation(*, state=ConversationState.HUMAN, id=1):
    return SimpleNamespace(state=state, id=id)


def _rejection(policy, *, message=None, conversation=None, latest_inbound_at=None):
    return conversations.retry_policy_rejection(
        policy,
        message=message or _message(),
        conversation=conversation or _conversation(),
        latest_inbound_at=latest_inbound_at,
        now=NOW,
    )


def test_assistant_retry_policy_rejects_non_human_conversation():
    detail = _rejection(
        conversations.ASSISTANT_RETRY_POLICY,
        conversation=_conversation(state=ConversationState.BOT),
        latest_inbound_at=NOW - timedelta(hours=1),
    )
    assert detail == "assistant retries require a human conversation"


def test_assistant_retry_policy_rejects_closed_or_missing_window():
    assert (
        _rejection(conversations.ASSISTANT_RETRY_POLICY, latest_inbound_at=None)
        == "customer reply window expired"
    )
    assert (
        _rejection(
            conversations.ASSISTANT_RETRY_POLICY,
            latest_inbound_at=NOW - timedelta(hours=24),
        )
        == "customer reply window expired"
    )


def test_assistant_retry_policy_rejects_media_messages():
    detail = _rejection(
        conversations.ASSISTANT_RETRY_POLICY,
        message=_message(msg_type=MessageType.IMAGE),
        latest_inbound_at=NOW - timedelta(hours=1),
    )
    assert detail == "assistant retries only support text messages"


def test_assistant_retry_policy_accepts_failed_text_inside_the_window():
    assert (
        _rejection(
            conversations.ASSISTANT_RETRY_POLICY,
            latest_inbound_at=NOW - timedelta(hours=23, minutes=59),
        )
        is None
    )


def test_assistant_retry_policy_rejects_only_failed_outbound_messages():
    assert _rejection(
        conversations.ASSISTANT_RETRY_POLICY,
        message=_message(direction=MessageDirection.INBOUND),
        latest_inbound_at=NOW - timedelta(hours=1),
    )
    assert _rejection(
        conversations.ASSISTANT_RETRY_POLICY,
        message=_message(delivery_status=DeliveryStatus.SENT),
        latest_inbound_at=NOW - timedelta(hours=1),
    )


def test_panel_retry_policy_keeps_the_current_contract():
    assert conversations.PANEL_RETRY_POLICY.name == "panel"
    assert conversations.PANEL_RETRY_POLICY.require_human_state is False
    assert conversations.PANEL_RETRY_POLICY.require_open_window is False
    assert conversations.PANEL_RETRY_POLICY.text_only is False
    # Any failed outbound message, including media, in any state, with no window.
    for msg_type in (MessageType.TEXT, MessageType.IMAGE, MessageType.AUDIO):
        for state in (ConversationState.BOT, ConversationState.HUMAN, ConversationState.CLOSED):
            assert _rejection(
                conversations.PANEL_RETRY_POLICY,
                message=_message(msg_type=msg_type),
                conversation=_conversation(state=state),
                latest_inbound_at=None,
            ) is None


@pytest.mark.parametrize(
    ("state", "latest_inbound_at", "msg_type", "direction", "delivery_status"),
    [
        (ConversationState.HUMAN, NOW - timedelta(hours=1), MessageType.TEXT, MessageDirection.OUTBOUND, DeliveryStatus.FAILED),
        (ConversationState.BOT, NOW - timedelta(hours=1), MessageType.TEXT, MessageDirection.OUTBOUND, DeliveryStatus.FAILED),
        (ConversationState.HUMAN, None, MessageType.TEXT, MessageDirection.OUTBOUND, DeliveryStatus.FAILED),
        (ConversationState.HUMAN, NOW - timedelta(hours=25), MessageType.TEXT, MessageDirection.OUTBOUND, DeliveryStatus.FAILED),
        (ConversationState.HUMAN, NOW - timedelta(hours=1), MessageType.IMAGE, MessageDirection.OUTBOUND, DeliveryStatus.FAILED),
        (ConversationState.HUMAN, NOW - timedelta(hours=1), MessageType.TEXT, MessageDirection.INBOUND, DeliveryStatus.FAILED),
        (ConversationState.HUMAN, NOW - timedelta(hours=1), MessageType.TEXT, MessageDirection.OUTBOUND, DeliveryStatus.SENT),
    ],
)
def test_assistant_retry_eligible_matches_the_shared_policy(
    state, latest_inbound_at, msg_type, direction, delivery_status
):
    message = _message(direction=direction, delivery_status=delivery_status, msg_type=msg_type)
    conversation = _conversation(state=state)
    expected = (
        _rejection(
            conversations.ASSISTANT_RETRY_POLICY,
            message=message,
            conversation=conversation,
            latest_inbound_at=latest_inbound_at,
        )
        is None
    )
    assert (
        conversations.assistant_retry_eligible(
            message=message,
            conversation=conversation,
            latest_inbound_at=latest_inbound_at,
            now=NOW,
        )
        is expected
    )


@pytest.mark.parametrize(
    ("latest_inbound_at", "expected"),
    [
        (None, "customer reply window expired"),
        (NOW - timedelta(hours=23, minutes=59), None),
        (NOW - timedelta(hours=24), "customer reply window expired"),
        (NOW + timedelta(minutes=1), None),
    ],
)
def test_reply_window_rejection_boundaries(latest_inbound_at, expected):
    assert conversations.reply_window_rejection(latest_inbound_at, now=NOW) == expected


def test_reply_window_rejection_normalizes_naive_and_offset_timestamps():
    naive_utc = (NOW - timedelta(hours=23, minutes=59)).replace(tzinfo=None)
    assert conversations.reply_window_rejection(naive_utc, now=NOW) is None
    offset = timezone(timedelta(hours=-3))
    assert (
        conversations.reply_window_rejection(
            (NOW - timedelta(hours=23, minutes=59)).astimezone(offset), now=NOW
        )
        is None
    )
    assert (
        conversations.reply_window_rejection(
            (NOW - timedelta(hours=24)).astimezone(offset), now=NOW
        )
        == "customer reply window expired"
    )


def test_reply_eligibility_detail_and_assistant_retry_policy_share_the_reply_window_rule(
    monkeypatch,
):
    conversation = _conversation(state=ConversationState.HUMAN)
    for latest_inbound_at in (
        None,
        NOW - timedelta(hours=23, minutes=59),
        NOW - timedelta(hours=24),
    ):
        inbound = (
            None
            if latest_inbound_at is None
            else SimpleNamespace(created_at=latest_inbound_at)
        )
        monkeypatch.setattr(
            conversations, "_latest_inbound", lambda *_args, inbound=inbound: inbound
        )
        expected = conversations.reply_window_rejection(latest_inbound_at, now=NOW)
        assert conversations.reply_eligibility_detail(None, conversation, now=NOW) == expected
        assert (
            _rejection(
                conversations.ASSISTANT_RETRY_POLICY,
                latest_inbound_at=latest_inbound_at,
            )
            == expected
        )

