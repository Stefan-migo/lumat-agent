"""F3 U5 (S4, S16/D-3) — technician eligibility, schedule configuration and catalog.

Unit-level pins that do not need PostgreSQL. The behavioural GET/POST/PATCH
coverage lives in tests/functional/test_api_scheduling.py and the concurrent
deactivation/role-change races in tests/integration/test_scheduling.py.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.errors import ERROR_SPECS, ErrorCategory, ErrorCode, ErrorRetryClass
from app.models import UserRole
from app.panel.api.serializers import to_technician_dict, to_user_dict
from app.services import scheduling, users


def test_technicians_domain_admits_only_the_technician_role():
    assert users.ASSIGNABLE_ROLES_BY_DOMAIN["technicians"] == frozenset({UserRole.TECNICO})


@pytest.mark.parametrize(
    ("member", "value", "status", "category"),
    [
        ("INELIGIBLE_TECHNICIAN", "INELIGIBLE_TECHNICIAN", 422, ErrorCategory.VALIDATION),
        ("TECHNICIAN_NOT_CONFIGURED", "TECHNICIAN_NOT_CONFIGURED", 422, ErrorCategory.VALIDATION),
        ("TECHNICIAN_NOT_FOUND", "TECHNICIAN_NOT_FOUND", 404, ErrorCategory.NOT_FOUND),
    ],
)
def test_new_technician_error_codes_are_catalogued(member, value, status, category):
    code = getattr(ErrorCode, member)
    assert code.name == member
    assert code.value == value
    spec = ERROR_SPECS[code]
    assert spec.http_status == status
    assert spec.category is category
    assert spec.retry_class is ErrorRetryClass.AFTER_INPUT
    assert spec.retryable is False
    assert spec.default_message


def test_technician_projection_adds_role_and_active_without_changing_to_user_dict():
    user = SimpleNamespace(id=7, username="tech", role=UserRole.TECNICO, active=True)

    assert to_user_dict(user) == {"id": 7, "username": "tech"}
    assert to_technician_dict(user) == {
        "id": 7,
        "username": "tech",
        "role": "tecnico",
        "active": True,
    }


def test_validate_interval_refuses_an_unconfigured_technician():
    class UnconfiguredSession:
        def scalar(self, statement):
            return None

    with pytest.raises(scheduling.TechnicianNotConfigured):
        scheduling._validate_interval(
            UnconfiguredSession(),
            customer_id=None,
            technician_id=1,
            starts=datetime(2026, 7, 15, 14, tzinfo=timezone.utc),
            ends=datetime(2026, 7, 15, 15, tzinfo=timezone.utc),
        )


def test_manual_exception_never_overrides_configured_unavailability():
    class ConfiguredUnavailableSession:
        def __init__(self):
            self.calls = 0

        def scalar(self, statement):
            self.calls += 1
            return 1 if self.calls == 1 else None

    with pytest.raises(scheduling.Unavailable):
        scheduling._validate_interval(
            ConfiguredUnavailableSession(),
            customer_id=None,
            technician_id=1,
            starts=datetime(2026, 7, 15, 14, tzinfo=timezone.utc),
            ends=datetime(2026, 7, 15, 15, tzinfo=timezone.utc),
            allow_unconfigured_technician=True,
        )
