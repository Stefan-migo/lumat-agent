"""F3 U3 — shared impact model contracts (P-05).

The impact query is a shared, read-only domain service. These unit tests pin the
contracted shape, the entity catalog and the fact that the predicates reuse the
canonical domain definitions (open case + simulated filter) instead of keeping a
second copy.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.errors import ErrorCode, error_from_exception
from app.models import Appointment, AppointmentStatus, Case, Conversation, ConversationState
from app.services import impact
from app.services.cases import case_is_open_expr, not_simulated_expr


def _compiled(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_impact_shape_is_the_exact_contracted_set_of_counts():
    assert impact.IMPACT_FIELDS == (
        "open_cases",
        "future_visits",
        "active_conversations",
        "pending_commitments",
        "pending_notifications",
        "pending_automations",
    )
    assert impact.empty_impact() == {
        "open_cases": 0,
        "future_visits": 0,
        "active_conversations": 0,
        "pending_commitments": 0,
        "pending_notifications": 0,
        "pending_automations": 0,
    }


def test_impact_entities_are_customer_user_and_conversation_only():
    assert impact.IMPACT_ENTITIES == ("customer", "user", "conversation")
    for entity in impact.IMPACT_ENTITIES:
        assert impact.validate_impact_entity(entity) == entity

    for invalid in ("project", "Customer", "", " customers", None, 1):
        with pytest.raises(impact.InvalidImpactEntity) as excinfo:
            impact.validate_impact_entity(invalid)
        exc = excinfo.value
        assert str(exc) == "entity must be one of: customer, user, conversation"
        assert exc.status_code == 422
        assert exc.code is ErrorCode.INVALID_PAYLOAD
        assert error_from_exception(exc) == {
            "code": "INVALID_PAYLOAD",
            "message": "invalid payload",
            "category": "validation",
            "retryable": False,
            "retry_class": "after_input",
        }


def test_not_found_error_is_a_404_domain_error_with_catalog_payload():
    exc = impact.ImpactEntityNotFound("customer not found")
    assert exc.status_code == 404
    assert exc.code is ErrorCode.NOT_FOUND
    assert str(exc) == "customer not found"
    assert error_from_exception(exc) == {
        "code": "NOT_FOUND",
        "message": "not found",
        "category": "not_found",
        "retryable": False,
        "retry_class": "after_input",
    }


def test_open_case_and_simulated_predicates_reuse_the_canonical_domain_rules():
    ours = _compiled(select(Case.id).where(*impact.open_case_conditions()))
    canonical = _compiled(select(Case.id).where(case_is_open_expr(), not_simulated_expr(Case)))
    assert ours == canonical

    conversation_sql = _compiled(
        select(Conversation.id).where(*impact.active_conversation_conditions())
    )
    canonical_conversation = _compiled(
        select(Conversation.id).where(
            Conversation.state != ConversationState.CLOSED,
            not_simulated_expr(Conversation),
        )
    )
    assert conversation_sql == canonical_conversation


def test_future_visit_conditions_are_booked_and_not_before_now():
    now = datetime(2030, 5, 1, 12, 0, tzinfo=timezone.utc)
    ours = _compiled(select(Appointment.id).where(*impact.future_visit_conditions(now)))
    canonical = _compiled(
        select(Appointment.id).where(
            Appointment.status == AppointmentStatus.BOOKED,
            Appointment.starts_at >= now,
        )
    )
    assert ours == canonical


def test_pending_definitions_match_the_domain_vocabulary():
    assert impact.PENDING_COMMITMENT_STATUS == "pendiente"
    assert impact.PENDING_NOTIFICATION_STATUSES == ("pending", "retryable")
    assert impact.PENDING_AUTOMATION_STATUS == "pending"


def test_impact_entrypoints_are_available_for_adapters():
    for name in (
        "impact_for",
        "impact_for_customer",
        "impact_for_user",
        "impact_for_conversation",
    ):
        assert callable(getattr(impact, name))
