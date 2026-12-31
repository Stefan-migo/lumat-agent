"""U7 (S1/P-01) — explicit conversation transition matrix and closed error contract.

No database is touched here: the domain matrix and the dedicated closed refusal
are exercised directly.
"""

from types import SimpleNamespace

import pytest

from app.errors import ERROR_SPECS, DomainError, ErrorCode
from app.models import ConversationState
from app.services import conversations


LEGAL_EDGES = [
    (ConversationState.BOT, ConversationState.HUMAN),
    (ConversationState.BOT, ConversationState.CLOSED),
    (ConversationState.HUMAN, ConversationState.BOT),
    (ConversationState.HUMAN, ConversationState.CLOSED),
    (ConversationState.CLOSED, ConversationState.BOT),
]

NON_TRANSITIONS_OR_ILLEGAL = [
    (ConversationState.BOT, ConversationState.BOT),
    (ConversationState.HUMAN, ConversationState.HUMAN),
    (ConversationState.CLOSED, ConversationState.CLOSED),
    (ConversationState.CLOSED, ConversationState.HUMAN),
]


def test_legal_transitions_matrix_is_the_approved_matrix_including_bot_to_closed():
    assert conversations.LEGAL_TRANSITIONS == {
        ConversationState.BOT: {ConversationState.HUMAN, ConversationState.CLOSED},
        ConversationState.HUMAN: {ConversationState.BOT, ConversationState.CLOSED},
        ConversationState.CLOSED: {ConversationState.BOT},
    }


@pytest.mark.parametrize(("current", "target"), LEGAL_EDGES)
def test_assert_legal_transition_accepts_every_approved_edge(current, target):
    conversations.assert_legal_transition(SimpleNamespace(state=current), target)


@pytest.mark.parametrize(("current", "target"), NON_TRANSITIONS_OR_ILLEGAL)
def test_assert_legal_transition_rejects_same_state_and_closed_to_human_without_emergency(
    current, target
):
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^illegal conversation state transition$",
    ) as exc:
        conversations.assert_legal_transition(
            SimpleNamespace(state=current), target, cause="panel:request"
        )
    assert exc.value.status == 409


@pytest.mark.parametrize("current", list(ConversationState))
def test_emergency_strong_hit_cause_is_the_documented_exception_to_human(current):
    conversations.assert_legal_transition(
        SimpleNamespace(state=current),
        ConversationState.HUMAN,
        cause="emergency_strong_hit",
    )


def test_emergency_cause_does_not_open_other_edges():
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^illegal conversation state transition$",
    ):
        conversations.assert_legal_transition(
            SimpleNamespace(state=ConversationState.CLOSED),
            ConversationState.CLOSED,
            cause="emergency_strong_hit",
        )


def test_conversation_closed_error_is_a_409_domain_error_without_changing_the_422_catalog_entry():
    error = conversations.ConversationClosedError()

    assert isinstance(error, DomainError)
    assert error.code is ErrorCode.CONVERSATION_CLOSED
    assert error.http_status == 409
    assert error.status_code == 409
    assert str(error) == "conversation is closed"
    assert error.detail == "conversation is closed"
    # Decision 2: the retry contract keeps its 422 status; only assignment overrides 409.
    assert ERROR_SPECS[ErrorCode.CONVERSATION_CLOSED].http_status == 422
