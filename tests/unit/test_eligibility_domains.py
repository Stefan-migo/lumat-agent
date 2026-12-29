"""F3 U4 (S4) eligibility domain contracts — DB-free unit tests.

Pins the approved eligibility catalog (conversations: active ADMIN + OPERADOR;
cases: active ADMIN + OPERADOR + TECNICO; technicians: active TECNICO), the actor-permission boundary
(destination eligibility never widens actor permissions), the new
INELIGIBLE_RESPONSIBLE catalog code and the assignable serializers.
"""

from types import SimpleNamespace

import pytest

from app.errors import (
    ERROR_SPECS,
    ErrorCategory,
    ErrorCode,
    ErrorRetryClass,
)
from app.models import UserRole
from app.panel.api import serializers
from app.services import cases, conversations, users


class _FakeSession:
    def __init__(self, *rows):
        self.rows = {row.id: row for row in rows}

    def get(self, _model, ident):
        return self.rows.get(ident)


def _user(uid, role=UserRole.OPERADOR, *, active=True, username=None, name=None):
    return SimpleNamespace(
        id=uid,
        username=username or f"user{uid}",
        name=name,
        role=role,
        active=active,
    )


def test_assignable_roles_by_domain_matches_s4():
    assert users.ASSIGNABLE_ROLES_BY_DOMAIN == {
        "conversations": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
        "cases": frozenset({UserRole.ADMIN, UserRole.OPERADOR, UserRole.TECNICO}),
        "technicians": frozenset({UserRole.TECNICO}),
    }


def test_ineligible_responsible_error_code_is_catalogued_as_422_validation():
    assert ErrorCode.INELIGIBLE_RESPONSIBLE.value == "INELIGIBLE_RESPONSIBLE"
    spec = ERROR_SPECS[ErrorCode.INELIGIBLE_RESPONSIBLE]
    assert spec.http_status == 422
    assert spec.category is ErrorCategory.VALIDATION
    assert spec.retry_class is ErrorRetryClass.AFTER_INPUT
    assert spec.default_message == "ineligible responsible"


def test_conversation_eligibility_admits_active_admins_and_operators_only():
    admin = _user(1, UserRole.ADMIN, username="admin")
    other_admin = _user(2, UserRole.ADMIN, username="other_admin")
    operator = _user(3, UserRole.OPERADOR, username="oper")
    inactive_admin = _user(4, UserRole.ADMIN, active=False, username="off_admin")
    inactive_operator = _user(5, UserRole.OPERADOR, active=False, username="off_oper")
    technician = _user(6, UserRole.TECNICO, username="tech")
    session = _FakeSession(
        admin, other_admin, operator, inactive_admin, inactive_operator, technician
    )

    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=other_admin.id, actor=admin
    ) is other_admin
    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=operator.id, actor=admin
    ) is operator
    for ineligible in (
        inactive_admin.id,
        inactive_operator.id,
        technician.id,
        999999,
    ):
        assert users.eligible_responsible_user(
            session, domain="conversations", user_id=ineligible, actor=admin
        ) is None

    # Missing actor fails closed for conversations.
    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=other_admin.id, actor=None
    ) is None

    # A non-admin actor may only reach themself.
    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=operator.id, actor=operator
    ) is operator
    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=other_admin.id, actor=operator
    ) is None
    assert users.eligible_responsible_user(
        session, domain="conversations", user_id=admin.id, actor=operator
    ) is None


def test_validate_assignment_allows_admin_destination_and_keeps_operator_self_rule():
    admin = _user(1, UserRole.ADMIN, username="admin")
    other_admin = _user(2, UserRole.ADMIN, username="other_admin")
    operator = _user(3, UserRole.OPERADOR, username="oper")
    other_operator = _user(4, UserRole.OPERADOR, username="other_oper")
    session = _FakeSession(admin, other_admin, operator, other_operator)

    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=other_admin.id, current_responsible_id=None
    ) is other_admin
    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=operator.id, current_responsible_id=None
    ) is operator
    assert conversations.validate_assignment(
        session, actor=admin, responsible_id=None, current_responsible_id=operator.id
    ) is None

    # The operator's own permissions are not widened by the admin destination.
    with pytest.raises(
        conversations.ConversationValidationError,
        match="^operators may assign only themselves$",
    ) as assign_exc:
        conversations.validate_assignment(
            session, actor=operator, responsible_id=other_admin.id,
            current_responsible_id=None,
        )
    assert assign_exc.value.status == 403

    with pytest.raises(
        conversations.ConversationValidationError,
        match="^operators may clear only their own assignment$",
    ) as clear_exc:
        conversations.validate_assignment(
            session, actor=operator, responsible_id=None,
            current_responsible_id=other_operator.id,
        )
    assert clear_exc.value.status == 403


def test_validate_assignment_marks_ineligible_targets_with_catalog_code():
    admin = _user(1, UserRole.ADMIN, username="admin")
    inactive_admin = _user(2, UserRole.ADMIN, active=False, username="off_admin")
    inactive_operator = _user(3, UserRole.OPERADOR, active=False, username="off_oper")
    technician = _user(4, UserRole.TECNICO, username="tech")
    session = _FakeSession(admin, inactive_admin, inactive_operator, technician)

    for target in (
        inactive_admin.id,
        inactive_operator.id,
        technician.id,
        999999,
    ):
        with pytest.raises(
            conversations.ConversationValidationError,
            match="^assignment target must be an active operator$",
        ) as exc:
            conversations.validate_assignment(
                session, actor=admin, responsible_id=target,
                current_responsible_id=None,
            )
        assert exc.value.status == 422
        assert exc.value.code == ErrorCode.INELIGIBLE_RESPONSIBLE


def test_validate_case_responsible_marks_refusals_with_ineligible_responsible_code():
    active_technician = _user(5, UserRole.TECNICO, username="tech")
    inactive_technician = _user(6, UserRole.TECNICO, active=False, username="off_tech")
    session = _FakeSession(active_technician, inactive_technician)

    assert cases.validate_case_responsible(session, 5) == 5
    for value in (True, False, "5", 0, -1, inactive_technician.id, 999999):
        with pytest.raises(cases.CaseValidationError) as exc:
            cases.validate_case_responsible(session, value)
        assert exc.value.code == ErrorCode.INELIGIBLE_RESPONSIBLE


def test_panel_user_serializers_stay_distinct():
    user = _user(7, UserRole.ADMIN, username="boss", name="Boss")
    assert serializers.to_user_dict(user) == {"id": 7, "username": "boss"}
    assert serializers.to_assignable_user_dict(user) == {
        "id": 7,
        "username": "boss",
        "name": "Boss",
        "role": "admin",
    }
    nameless = _user(8, UserRole.OPERADOR, username="oper", name=None)
    assert serializers.to_assignable_user_dict(nameless) == {
        "id": 8,
        "username": "oper",
        "name": None,
        "role": "operador",
    }
