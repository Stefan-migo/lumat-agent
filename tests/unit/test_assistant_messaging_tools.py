"""Unit coverage for Slice 5 (S1): messaging tool definitions, role gate and args models."""

import pytest

from app.chat.assistant.tools import registry
from app.models import UserRole


def test_messaging_tools_are_opt_in_external_io_approved_writes_for_admin_and_operator():
    for name in ("conversations.reply", "conversations.retry_message"):
        definition = registry.TOOL_REGISTRY[name]
        assert definition.tier == "opt_in"
        assert definition.external_io is True
        assert definition.read_only is False
        assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
        assert definition.justification
        allowlist = registry.ROLE_TOOL_ALLOWLIST[name]
        assert allowlist == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
        assert UserRole.TECNICO not in allowlist


@pytest.mark.parametrize(
    "extra",
    [
        {"actor": 1},
        {"actor_id": 1},
        {"role": "admin"},
        {"owner_id": 1},
        {"request_id": "x"},
        {"operation_id": "x"},
        {"recipient": "+56900000000"},
        {"phone": "+56900000000"},
        {"wa_phone": "+56900000000"},
        {"expected_version": 0},
        {"preconditions": {}},
        {"execution_context": {}},
    ],
)
def test_messaging_args_models_forbid_identity_and_context_fields(extra):
    for model, base in (
        (registry.ConversationReplyArgs, {"conversation_id": 1, "text": "hola"}),
        (registry.ConversationRetryMessageArgs, {"conversation_id": 1, "message_id": 2}),
    ):
        with pytest.raises(Exception):
            model.model_validate({**base, **extra})


def test_reply_args_require_non_blank_bounded_text():
    assert registry.ConversationReplyArgs.model_validate({"conversation_id": 1, "text": "hola"}).text == "hola"
    for text in ("", "   ", "x" * 4097):
        with pytest.raises(Exception):
            registry.ConversationReplyArgs.model_validate({"conversation_id": 1, "text": text})
    assert len(registry.ConversationReplyArgs.model_validate(
        {"conversation_id": 1, "text": "x" * 4096}
    ).text) == 4096


def test_retry_message_description_states_f1_eligibility_contract():
    description = registry.TOOL_REGISTRY["conversations.retry_message"].description
    for phrase in (
        "ordinary text message",
        "HUMAN conversation",
        "24h reply window",
        "templates are never retried here",
        "media messages are not retried",
        "original recipient must be verifiable",
        "changed or unknown recipient invalidates the retry",
        "archived customers must be unarchived explicitly",
        "merged customers require a new send",
        "unknown delivery outcome is not a confirmed failure and is never resent",
        "stale approval must be regenerated",
        "returns the recorded outcome without a second send",
    ):
        assert phrase in description


def test_reply_and_failed_messages_descriptions_reflect_f1_domain():
    reply = registry.TOOL_REGISTRY["conversations.reply"].description
    assert "archived or merged customers are refused" in reply
    failed = registry.TOOL_REGISTRY["conversations.failed_messages"].description
    for phrase in (
        "currently eligible for conversations.retry_message",
        "verifiable original recipient",
        "templates, media messages and unknown delivery outcomes are not retryable",
    ):
        assert phrase in failed
