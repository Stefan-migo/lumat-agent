"""Slice 4 unit contracts: conversation domain rules (states, transitions, assignment eligibility).

No database is touched here: the domain validators are exercised directly.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models import ConversationState, UserRole
from app.services import conversations


# ---------------------------------------------------------------------------
# S3 — canonical conversation state vocabulary, legal transitions and assignment rules
# ---------------------------------------------------------------------------


def test_conversation_state_vocabulary_and_validation_error_match_the_model_enum():
    assert conversations.CONVERSATION_STATE_VALUES == frozenset({"bot", "human", "closed"})
    assert issubclass(conversations.ConversationValidationError, ValueError)

    error = conversations.ConversationValidationError("detail")
    assert str(error) == "detail"
    assert error.detail == "detail"
    assert error.status == 422

    conflict = conversations.ConversationValidationError(
        "illegal conversation state transition", status=409
    )
    assert conflict.detail == "illegal conversation state transition"
    assert conflict.status == 409


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (ConversationState.BOT, ConversationState.BOT),
        (ConversationState.HUMAN, ConversationState.HUMAN),
        (ConversationState.CLOSED, ConversationState.CLOSED),
        ("bot", ConversationState.BOT),
        ("human", ConversationState.HUMAN),
        ("closed", ConversationState.CLOSED),
    ],
)
def test_validate_conversation_state_accepts_enum_and_canonical_strings(value, expected):
    assert conversations.validate_conversation_state(value) is expected


@pytest.mark.parametrize("value", [None, 1, True, "", "  ", "open", "HUMAN", "attended"])
def test_validate_conversation_state_rejects_noncanonical_values_naming_the_field(value):
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^state must be one of: bot, closed, human$",
    ):
        conversations.validate_conversation_state(value)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ConversationState.BOT, ConversationState.HUMAN),
        (ConversationState.HUMAN, ConversationState.BOT),
        (ConversationState.HUMAN, ConversationState.CLOSED),
        (ConversationState.CLOSED, ConversationState.BOT),
    ],
)
def test_assert_legal_transition_accepts_the_documented_edges(current, target):
    conversations.assert_legal_transition(SimpleNamespace(state=current), target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ConversationState.BOT, ConversationState.BOT),
        (ConversationState.BOT, ConversationState.CLOSED),
        (ConversationState.HUMAN, ConversationState.HUMAN),
        (ConversationState.CLOSED, ConversationState.HUMAN),
        (ConversationState.CLOSED, ConversationState.CLOSED),
    ],
)
def test_assert_legal_transition_rejects_illegal_edges_with_conflict_status(current, target):
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^illegal conversation state transition$",
    ) as exc:
        conversations.assert_legal_transition(SimpleNamespace(state=current), target)
    assert exc.value.status == 409


class _FakeSession:
    def __init__(self, *users):
        self.users = {user.id: user for user in users}

    def get(self, _model, ident):
        return self.users.get(ident)


def _user(uid, role=UserRole.OPERADOR, *, active=True, username=None):
    return SimpleNamespace(
        id=uid,
        username=username or f"user{uid}",
        role=role,
        active=active,
    )


def test_validate_assignment_accepts_none_and_an_active_operator_target():
    admin = _user(1, UserRole.ADMIN, username="admin")
    operator = _user(7, UserRole.OPERADOR, username="oper")
    session = _FakeSession(admin, operator)

    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=None, current_responsible_id=7
    ) is None
    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=7, current_responsible_id=None
    ) is operator


def test_validate_assignment_enforces_operator_self_assignment_and_clear_rules():
    operator = _user(7, UserRole.OPERADOR, username="oper")
    other = _user(8, UserRole.OPERADOR, username="other")
    session = _FakeSession(operator, other)

    assert conversations.validate_assignment(
        session, actor=operator, responsible_id=7, current_responsible_id=None
    ) is operator
    assert conversations.validate_assignment(
        session, actor=operator, responsible_id=None, current_responsible_id=None
    ) is None
    assert conversations.validate_assignment(
        session, actor=operator, responsible_id=None, current_responsible_id=7
    ) is None

    with pytest.raises(
        conversations.ConversationValidationError,
        match="^operators may assign only themselves$",
    ) as assign_exc:
        conversations.validate_assignment(
            session, actor=operator, responsible_id=8, current_responsible_id=None
        )
    assert assign_exc.value.status == 403

    with pytest.raises(
        conversations.ConversationValidationError,
        match="^operators may clear only their own assignment$",
    ) as clear_exc:
        conversations.validate_assignment(
            session, actor=operator, responsible_id=None, current_responsible_id=8
        )
    assert clear_exc.value.status == 403


@pytest.mark.parametrize("value", [True, False, 1.0, "1", Decimal("1"), [], {}])
def test_validate_assignment_rejects_non_integer_responsible_id(value):
    admin = _user(1, UserRole.ADMIN, username="admin")
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^responsible_id must be an integer or null$",
    ):
        conversations.validate_assignment(
            _FakeSession(admin), actor=admin, responsible_id=value, current_responsible_id=None
        )


@pytest.mark.parametrize("value", [0, -1])
def test_validate_assignment_rejects_non_positive_targets_as_unassignable(value):
    admin = _user(1, UserRole.ADMIN, username="admin")
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^assignment target must be an active operator$",
    ) as exc:
        conversations.validate_assignment(
            _FakeSession(admin), actor=admin, responsible_id=value, current_responsible_id=None
        )
    assert exc.value.status == 422


def test_validate_assignment_requires_an_active_operator_target():
    admin = _user(1, UserRole.ADMIN, username="admin")
    inactive_operator = _user(7, UserRole.OPERADOR, active=False)
    technician = _user(8, UserRole.TECNICO, active=True)
    other_admin = _user(9, UserRole.ADMIN, active=True)
    session = _FakeSession(admin, inactive_operator, technician, other_admin)

    # S4/U4: an active admin is now an eligible conversations destination.
    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=other_admin.id, current_responsible_id=None
    ) is other_admin

    for target_id in (inactive_operator.id, technician.id, 999999):
        with pytest.raises(
            conversations.ConversationValidationError,
            match="^assignment target must be an active operator$",
        ):
            conversations.validate_assignment(
                session, actor=admin, responsible_id=target_id, current_responsible_id=None
            )
