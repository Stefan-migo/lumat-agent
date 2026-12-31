"""F3 U9 — explicit archived-customer operation catalog (S3/P-03, D-1)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models import CustomerState
from app.services import customers


def test_archived_operation_catalog_matches_the_approved_policy():
    assert customers.ARCHIVED_BLOCKED_OPERATIONS == frozenset({
        "create_case",
        "reopen_case",
        "book_appointment",
        "reschedule_appointment",
        "send_operator_message",
        "send_operator_reply",
        "send_operator_template",
        "retry_message",
        "merge_as_survivor",
        "commercial_automation",
        "commercial_notification",
    })
    assert customers.ARCHIVED_ALLOWED_OPERATIONS == frozenset({
        "read_customer",
        "read_history",
        "notes",
        "equipment",
        "consent",
        "memory",
        "set_customer_state",
        "conversation_state",
        "unarchive_customer",
    })
    assert customers.ARCHIVED_BLOCKED_OPERATIONS.isdisjoint(
        customers.ARCHIVED_ALLOWED_OPERATIONS
    )


@pytest.mark.parametrize(
    "operation",
    [
        "create_case",
        "reopen_case",
        "book_appointment",
        "reschedule_appointment",
        "send_operator_message",
        "send_operator_reply",
        "send_operator_template",
        "retry_message",
        "merge_as_survivor",
        "commercial_automation",
        "commercial_notification",
    ],
)
def test_catalog_blocked_operations_are_flagged(operation):
    assert operation in customers.ARCHIVED_BLOCKED_OPERATIONS
    assert operation not in customers.ARCHIVED_ALLOWED_OPERATIONS


def test_archived_guard_error_keeps_the_shared_customer_archived_contract():
    error = customers.CustomerArchivedError(
        customer_id=12,
        state=CustomerState.FINALIZADO,
        operation="reschedule_appointment",
        archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert error.code == "customer_archived"
    assert error.customer_id == 12
    assert error.state is CustomerState.FINALIZADO
    assert error.operation == "reschedule_appointment"
    assert "unarchive" in str(error)
