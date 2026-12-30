"""Integration tests — contextual notification contexts lifecycle (F1-E1 S2).

Covers the frozen policy snapshot at the first send attempt (claim), activation
on verifiable provider acceptance, per-responsibility expiry with half-open
bounds, non-retroactivity of configuration changes, persistent invalidation,
terminal failure handling and the stable inbound receipt instant.

The feature flag (`contextual_engine.enabled`) defaults to off: with the flag
off no snapshot or context is written and the existing delivery path is
unchanged.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import delete, event, select, update

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Conversation,
    Customer,
    DomainEvent,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationAttempt,
    NotificationContext,
    NotificationOperation,
    TechnicianVisitState,
    User,
    UserRole,
)
from app.services import (
    automation_installations,
    cases,
    contextual_contexts,
    customers,
    notifications,
    scheduling,
    settings as settings_service,
    visit_state,
    vigencias,
)
from app.services.vigencias import VigenciaStatus


def _enable_flag() -> None:
    with SessionLocal() as session:
        settings_service.set_setting(
            session,
            settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY,
            True,
            actor="test",
        )
        session.commit()


def _make_visit(
    session,
    *,
    starts_delta: timedelta = timedelta(hours=24),
    starts_at: datetime | None = None,
    duration_minutes: int = 60,
    status: AppointmentStatus = AppointmentStatus.BOOKED,
    phone_e164: str = "+56910001000",
    technician_username: str = "ctx-tech",
):
    customer = Customer(phone_e164=phone_e164)
    session.add(customer)
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(
        conversation_id=conversation.id,
        customer_id=customer.id,
        service="calefont",
        status="abierto",
    )
    session.add(case)
    technician = User(
        username=technician_username,
        password_hash="x",
        role=UserRole.TECNICO,
        active=True,
    )
    session.add(technician)
    session.flush()
    starts = starts_at or (datetime.now(timezone.utc) + starts_delta)
    ends = starts + timedelta(minutes=duration_minutes)
    appointment = Appointment(
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_start=starts.replace(tzinfo=None),
        timezone="UTC",
        starts_at=starts,
        ends_at=ends,
        duration_minutes=duration_minutes,
        status=status,
    )
    session.add(appointment)
    session.flush()
    return customer, conversation, case, technician, appointment


def _install_recipe(session, recipe_id: str) -> tuple[AutomationInstallation, AutomationRule]:
    installation = automation_installations.install(
        session, recipe_id, {"channel": "whatsapp"}, actor="tester"
    )
    installation.enabled = True
    installation.activated_at = datetime.now(timezone.utc) - timedelta(days=1)
    rule = session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation.id)
    )
    rule.enabled = True
    session.flush()
    return installation, rule


def _recipe_operation(
    session,
    *,
    recipe_id: str,
    event_type: str,
    appointment: Appointment | None = None,
    customer: Customer | None = None,
    key: str,
):
    installation, rule = _install_recipe(session, recipe_id)
    source_entity = "appointment" if appointment is not None else "customer"
    source_id = appointment.id if appointment is not None else customer.id
    event = DomainEvent(
        event_type=event_type,
        entity_type=source_entity,
        entity_id=str(source_id),
        payload={},
        dedupe_key=f"ctx-test:{event_type}:{source_id}:{key}",
    )
    session.add(event)
    session.flush()
    operation = notifications.create_operation(
        session,
        recipient="+56910001000",
        channel="whatsapp",
        content="renderable",
        source_entity=source_entity,
        source_id=str(source_id),
        idempotency_key=f"ctx-test:op:{key}",
        event_id=event.id,
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    session.add(
        AutomationExecution(
            rule_id=rule.id,
            event_id=event.id,
            execution_key=f"ctx-test:exec:{key}",
            outcome="enqueued",
            reason="matched",
            operation_id=operation.id,
        )
    )
    session.flush()
    return operation


def _visit_operation(session, appointment: Appointment, state: TechnicianVisitState, key: str):
    return notifications.create_operation(
        session,
        recipient="+56910001000",
        channel="whatsapp",
        content=f"visit_state:{state.value}",
        source_entity="appointment",
        source_id=str(appointment.id),
        idempotency_key=f"ctx-test:visit:{appointment.id}:{state.value}:{key}",
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )


def _process_without_template(session, operation_id: int, *, now: datetime, deliver) -> bool:
    original = notifications._operation_template_event
    notifications._operation_template_event = lambda _s, _o: None
    try:
        return notifications.process_operation(
            session, operation_id, now=now, deliver=deliver
        )
    finally:
        notifications._operation_template_event = original


def _contexts(operation_id: int):
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(NotificationContext)
                .where(NotificationContext.operation_id == operation_id)
                .order_by(NotificationContext.id)
            )
        )


def test_flag_off_default_keeps_delivery_unchanged_and_writes_no_context(migrated_db):
    with SessionLocal() as session:
        # Flag is absent/off by default.
        assert not settings_service.get_setting(
            session, settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY, default=False
        )
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "off")
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            op_id,
            now=t0 + timedelta(minutes=1),
            deliver=lambda _r, _c: "wamid.off",
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.status == "sent"
        assert operation.policy_snapshot is None
        assert session.scalars(select(NotificationContext)).all() == []


def test_first_claim_freezes_snapshot_and_activates_on_acceptance(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        vigencias.set_vigencia(session, "en_route", 5, actor="test")
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "first")
        session.commit()
        op_id, customer_id = operation.id, customer.id

    seen = {}
    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        def deliver(_recipient, _content):
            session.flush()
            ctx = session.scalar(
                select(NotificationContext).where(NotificationContext.operation_id == op_id and NotificationContext.vigencia_id == "en_route")
            )
            op = session.get(NotificationOperation, op_id)
            seen["state_during_delivery"] = ctx.state
            seen["snapshot"] = op.policy_snapshot
            seen["attempts"] = op.attempts
            return "wamid.first"

        assert notifications.process_operation(
            session, op_id, now=accepted_at, deliver=deliver
        )
        session.commit()

    assert seen["state_during_delivery"] == "pending_activation"
    snapshot = seen["snapshot"]
    assert snapshot["schema_version"] == 1
    assert snapshot["catalog_revision"]
    assert snapshot["snapshot_at"]
    assert [entry["vigencia_id"] for entry in snapshot["entries"]] == ["en_route"]
    entry = snapshot["entries"][0]
    assert entry["value"] == 5
    assert entry["unit"] == "hours"
    assert entry["origin"] == "custom"
    assert entry["anchor"] == "transition"
    assert entry["settings_key"] == "vigencias.en_route"

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.customer_id == customer_id
        assert ctx.vigencia_id == "en_route"
        assert ctx.state == "active"
        assert ctx.activated_at == accepted_at
        assert ctx.anchor_at == t0
        assert ctx.expires_at == t0 + timedelta(hours=5)
        assert contextual_contexts.effective_status(ctx, accepted_at) == "active"


def test_confirmation_expiry_is_capped_by_starts_at(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=6)
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_confirmation",
            event_type="appointment.booked",
            appointment=appointment,
            key="cap",
        )
        session.commit()
        op_id, starts_at = operation.id, appointment.starts_at

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert notifications.process_operation(
                session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.cap"
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        assert ctx.cap_at == starts_at
        # 24h default would exceed starts_at (6h ahead): the absolute cap wins.
        assert ctx.expires_at == starts_at


def test_retry_preserves_snapshot_and_config_change_is_not_retroactive(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "retry")
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        notifications.process_operation(
            session,
            op_id,
            now=t0 + timedelta(seconds=1),
            deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("provider down")),
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.status == "retryable"
        snapshot_before = operation.policy_snapshot
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert ctx.activated_at is None and ctx.expires_at is None
        vigencias.set_vigencia(session, "en_route", 6, actor="test")
        operation.next_attempt_at = t0
        session.commit()

    accepted_at = t0 + timedelta(seconds=30)
    with SessionLocal() as session:
        assert notifications.process_operation(
            session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.retry"
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.policy_snapshot == snapshot_before
        assert operation.policy_snapshot["entries"][0]["value"] == 3
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        assert ctx.expires_at == t0 + timedelta(hours=3)


def test_late_acceptance_does_not_extend_event_anchored_expiry(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=5)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "late")
        operation.next_attempt_at = t0
        session.commit()
        op_id = operation.id

    accepted_at = t0 + timedelta(hours=4)  # past t0 + 3h
    with SessionLocal() as session:
        assert notifications.process_operation(
            session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.late"
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.activated_at == accepted_at
        assert ctx.expires_at == t0 + timedelta(hours=3)
        assert ctx.state == "expired"
        assert contextual_contexts.effective_status(ctx, accepted_at) == "expired"
        assert not contextual_contexts.is_temporally_admissible(ctx, accepted_at)


def test_acceptance_anchored_expiry_and_half_open_boundaries(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=72), status=AppointmentStatus.CANCELLED
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_cancellation",
            event_type="appointment.cancelled",
            appointment=appointment,
            key="boundary",
        )
        session.commit()
        op_id = operation.id

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert notifications.process_operation(
                session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.boundary"
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        assert ctx.expires_at == accepted_at + timedelta(hours=48)
        assert contextual_contexts.is_temporally_admissible(ctx, ctx.activated_at)
        assert contextual_contexts.is_temporally_admissible(
            ctx, ctx.expires_at - timedelta(seconds=1)
        )
        assert not contextual_contexts.is_temporally_admissible(ctx, ctx.expires_at)
        assert not contextual_contexts.is_temporally_admissible(
            ctx, ctx.activated_at - timedelta(seconds=1)
        )
        assert ctx.state == "active"  # derived expiry does not require a job


def test_persistent_invalidation_on_reschedule_even_if_schedule_returns(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=24)
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_confirmation",
            event_type="appointment.booked",
            appointment=appointment,
            key="reschedule",
        )
        starts_at = appointment.starts_at
        scheduling.add_availability(
            session,
            technician_id=appointment.technician_id,
            starts_at=starts_at - timedelta(hours=2),
            ends_at=starts_at + timedelta(hours=4),
        )
        session.commit()
        op_id = operation.id

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            notifications.process_operation(
                session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.resch"
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment))
        original_start = appointment.starts_at
        moved = original_start + timedelta(hours=1)
        scheduling.reschedule(
            session,
            appointment,
            local_date=moved.date(),
            local_time=moved.time().replace(tzinfo=None),
            timezone_name="UTC",
            duration_minutes=appointment.duration_minutes,
            technician_id=appointment.technician_id,
            actor="oper",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        reason = contextual_contexts.evaluate_and_persist_invalidation(
            session, ctx, now=datetime.now(timezone.utc)
        )
        assert reason is not None and "rescheduled" in reason
        assert ctx.state == "invalidated"
        assert ctx.invalidated_at is not None
        session.commit()

    # Rescheduling the visit back to the original time must not revive the context.
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment))
        scheduling.reschedule(
            session,
            appointment,
            local_date=original_start.date(),
            local_time=original_start.time().replace(tzinfo=None),
            timezone_name="UTC",
            duration_minutes=appointment.duration_minutes,
            technician_id=appointment.technician_id,
            actor="oper",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        reason = contextual_contexts.evaluate_and_persist_invalidation(
            session, ctx, now=datetime.now(timezone.utc)
        )
        assert reason is not None
        assert ctx.state == "invalidated"


def test_persistent_invalidation_on_archive_even_after_unarchive(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        customer, _conv, _case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.CANCELLED
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_cancellation",
            event_type="appointment.cancelled",
            appointment=appointment,
            key="archive",
        )
        session.commit()
        op_id, customer_id = operation.id, customer.id

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            notifications.process_operation(
                session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.arch"
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        customers.archive_customer(session, customer, actor="oper")
        session.commit()
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        customers.unarchive_customer(session, customer, actor="oper")
        session.commit()

    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.archived_at is None  # current state looks valid again
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        reason = contextual_contexts.evaluate_and_persist_invalidation(
            session, ctx, now=datetime.now(timezone.utc)
        )
        assert reason == "customer_archived"
        assert ctx.state == "invalidated"
        session.commit()


def test_arrived_invalidates_en_route_immediately_and_persistently(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=10)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        en_route_op = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "arr-en")
        session.commit()
        en_id = en_route_op.id

    accepted_at = t0 + timedelta(minutes=2)
    with SessionLocal() as session:
        notifications.process_operation(
            session, en_id, now=accepted_at, deliver=lambda _r, _c: "wamid.en"
        )
        session.commit()

    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment))
        visit_state.mark(
            session, appointment, state=TechnicianVisitState.ARRIVED, actor="ctx-tech", now=t0 + timedelta(minutes=3)
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == en_id)
        )
        assert contextual_contexts.evaluate_and_persist_invalidation(session, ctx) == "state_superseded"
        assert ctx.state == "invalidated"
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == en_id)
        )
        assert contextual_contexts.evaluate_and_persist_invalidation(session, ctx) == "state_superseded"
        assert ctx.state == "invalidated"


def test_reopened_case_invalidates_review_context(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        _customer, conv, case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.COMPLETED
        )
        review_op = _recipe_operation(
            session,
            recipe_id="appointment_review_request",
            event_type="appointment.review_due",
            appointment=appointment,
            key="review-reopen",
        )
        session.commit()
        review_id, case_id = review_op.id, case.id

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            notifications.process_operation(
                session, review_id, now=accepted_at, deliver=lambda _r, _c: "wamid.review"
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        session.add(
            AuditLog(
                actor="oper",
                action="case.updated",
                entity="case",
                entity_id=str(case_id),
                before={"status": "cerrado"},
                after={"status": "abierto", "reopen": True},
            )
        )
        session.flush()
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == review_id)
        )
        assert contextual_contexts.evaluate_and_persist_invalidation(session, ctx) == "case_reopened"
        assert ctx.state == "invalidated"


def test_permanent_failure_cancels_pending_context_but_unknown_outcome_does_not(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        failed_op = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "fail")
        failed_op.max_attempts = 1
        unknown_op = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "unknown")
        session.commit()
        fail_id, unknown_id = failed_op.id, unknown_op.id

    with SessionLocal() as session:
        notifications.process_operation(
            session,
            fail_id,
            now=t0 + timedelta(seconds=5),
            deliver=lambda _r, _c: (_ for _ in ()).throw(ValueError("provider rejected")),
        )
        session.commit()
    with SessionLocal() as session:
        op = session.get(NotificationOperation, fail_id)
        assert op.status == "permanently_failed"
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == fail_id)
        )
        assert ctx.state == "cancelled"

    with SessionLocal() as session:
        notifications.process_operation(
            session,
            unknown_id,
            now=t0 + timedelta(seconds=5),
            deliver=lambda _r, _c: (_ for _ in ()).throw(httpx.ConnectError("timeout")),
        )
        session.commit()
    with SessionLocal() as session:
        op = session.get(NotificationOperation, unknown_id)
        assert op.status == "permanently_failed"
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == unknown_id)
        )
        assert ctx.state == "pending_activation"


def test_review_context_detects_case_reopen_before_creation_anchored_to_completed_history(migrated_db):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.COMPLETED
        )
        # appointment.created_at is later than the reopen; the reviewed service
        # instant is the latest completed AppointmentHistory row.
        appointment.created_at = now - timedelta(minutes=5)
        session.add(
            AppointmentHistory(
                appointment_id=appointment.id,
                actor="ctx-tech",
                action="completed",
                from_status=AppointmentStatus.BOOKED,
                to_status=AppointmentStatus.COMPLETED,
                created_at=now - timedelta(hours=3),
            )
        )
        session.add(
            AuditLog(
                actor="oper",
                action="case.updated",
                entity="case",
                entity_id=str(case.id),
                before={"status": "cerrado"},
                after={"status": "abierto", "reopen": True},
                created_at=now - timedelta(hours=1),
            )
        )
        # Returning the case to a closed state later must not clear the reopen.
        session.add(
            AuditLog(
                actor="oper",
                action="case.updated",
                entity="case",
                entity_id=str(case.id),
                before={"status": "abierto"},
                after={"status": "cerrado"},
                created_at=now - timedelta(minutes=30),
            )
        )
        case.status = "cerrado"
        operation = _recipe_operation(
            session,
            recipe_id="appointment_review_request",
            event_type="appointment.review_due",
            appointment=appointment,
            key="review-pre-completed-history",
        )
        operation.next_attempt_at = now - timedelta(seconds=1)
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        assert _process_without_template(
            session,
            op_id,
            now=now,
            deliver=lambda _r, _c: "wamid.review.pre.history",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "invalidated"
        assert ctx.invalidation_reason == "case_reopened"
        assert ctx.invalidated_at is not None
        assert contextual_contexts.evaluate_and_persist_invalidation(session, ctx) == "case_reopened"


def test_review_context_detects_case_reopen_before_creation_anchored_to_appointment(migrated_db):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.COMPLETED
        )
        appointment.created_at = now - timedelta(hours=2)
        session.add(
            AuditLog(
                actor="oper",
                action="case.updated",
                entity="case",
                entity_id=str(case.id),
                before={"status": "cerrado"},
                after={"status": "abierto"},
                created_at=now - timedelta(hours=1),
            )
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_review_request",
            event_type="appointment.review_due",
            appointment=appointment,
            key="review-pre-created",
        )
        operation.next_attempt_at = now - timedelta(seconds=1)
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        assert _process_without_template(
            session,
            op_id,
            now=now,
            deliver=lambda _r, _c: "wamid.review.pre.created",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "invalidated"
        assert ctx.invalidation_reason == "case_reopened"


@pytest.mark.parametrize(
    ("action", "to_status"),
    (
        ("cancelled", AppointmentStatus.CANCELLED),
        ("rescheduled", AppointmentStatus.BOOKED),
        ("no_show", AppointmentStatus.NO_SHOW),
    ),
)
def test_review_context_invalidates_on_appointment_history_after_creation(
    migrated_db, action, to_status
):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.COMPLETED
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_review_request",
            event_type="appointment.review_due",
            appointment=appointment,
            key=f"review-history-{action}",
        )
        operation.next_attempt_at = now - timedelta(seconds=1)
        session.commit()
        op_id, appointment_id = operation.id, appointment.id

    with SessionLocal() as session:
        assert _process_without_template(
            session,
            op_id,
            now=now,
            deliver=lambda _r, _c: f"wamid.review.history.{action}",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        session.add(
            AppointmentHistory(
                appointment_id=appointment_id,
                actor="oper",
                action=action,
                from_status=AppointmentStatus.COMPLETED,
                to_status=to_status,
                created_at=ctx.created_at + timedelta(seconds=1),
            )
        )
        session.flush()
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.COMPLETED
        reason = contextual_contexts.evaluate_and_persist_invalidation(session, ctx)
        assert reason == f"appointment_{action}"
        assert ctx.state == "invalidated"
        assert ctx.invalidation_reason == f"appointment_{action}"


@pytest.mark.parametrize(
    ("action", "to_status"),
    (
        ("cancelled", AppointmentStatus.CANCELLED),
        ("rescheduled", AppointmentStatus.BOOKED),
        ("completed", AppointmentStatus.COMPLETED),
        ("no_show", AppointmentStatus.NO_SHOW),
    ),
)
def test_cancellation_context_invalidates_on_history_since_creation(
    migrated_db, action, to_status
):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.CANCELLED
        )
        # The original cancellation precedes context creation and is excluded.
        session.add(
            AppointmentHistory(
                appointment_id=appointment.id,
                actor="oper",
                action="cancelled",
                from_status=AppointmentStatus.BOOKED,
                to_status=AppointmentStatus.CANCELLED,
                created_at=now - timedelta(hours=1),
            )
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_cancellation",
            event_type="appointment.cancelled",
            appointment=appointment,
            key=f"cancel-history-{action}",
        )
        operation.next_attempt_at = now - timedelta(seconds=1)
        session.commit()
        op_id, appointment_id = operation.id, appointment.id

    with SessionLocal() as session:
        assert _process_without_template(
            session,
            op_id,
            now=now,
            deliver=lambda _r, _c: f"wamid.cancel.history.{action}",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        session.add(
            AppointmentHistory(
                appointment_id=appointment_id,
                actor="oper",
                action=action,
                from_status=AppointmentStatus.CANCELLED,
                to_status=to_status,
                created_at=ctx.created_at + timedelta(seconds=1),
            )
        )
        session.flush()
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.CANCELLED
        reason = contextual_contexts.evaluate_and_persist_invalidation(session, ctx)
        assert reason == f"appointment_{action}"
        assert ctx.state == "invalidated"


def test_cancellation_context_invalidates_on_cancel_reschedule_cancel_sequence(migrated_db):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, status=AppointmentStatus.CANCELLED
        )
        session.add(
            AppointmentHistory(
                appointment_id=appointment.id,
                actor="oper",
                action="cancelled",
                from_status=AppointmentStatus.BOOKED,
                to_status=AppointmentStatus.CANCELLED,
                created_at=now - timedelta(hours=1),
            )
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_cancellation",
            event_type="appointment.cancelled",
            appointment=appointment,
            key="cancel-reschedule-cancel",
        )
        operation.next_attempt_at = now - timedelta(seconds=1)
        session.commit()
        op_id, appointment_id = operation.id, appointment.id

    with SessionLocal() as session:
        assert _process_without_template(
            session,
            op_id,
            now=now,
            deliver=lambda _r, _c: "wamid.cancel.sequence",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        base = ctx.created_at
        session.add_all(
            [
                AppointmentHistory(
                    appointment_id=appointment_id,
                    actor="oper",
                    action="rescheduled",
                    from_status=AppointmentStatus.BOOKED,
                    to_status=AppointmentStatus.BOOKED,
                    created_at=base + timedelta(seconds=1),
                ),
                AppointmentHistory(
                    appointment_id=appointment_id,
                    actor="oper",
                    action="cancelled",
                    from_status=AppointmentStatus.BOOKED,
                    to_status=AppointmentStatus.CANCELLED,
                    created_at=base + timedelta(seconds=2),
                ),
            ]
        )
        session.flush()
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.CANCELLED
        reason = contextual_contexts.evaluate_and_persist_invalidation(session, ctx)
        assert reason == "appointment_rescheduled"
        assert ctx.state == "invalidated"


def test_live_booking_context_invalidates_on_history_even_when_current_status_is_valid(migrated_db):
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session, appointment, TechnicianVisitState.EN_ROUTE, "live-history"
        )
        operation.next_attempt_at = t0
        session.commit()
        op_id, appointment_id = operation.id, appointment.id

    accepted_at = t0 + timedelta(minutes=1)
    with SessionLocal() as session:
        notifications.process_operation(
            session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.live.history"
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "active"
        session.add(
            AppointmentHistory(
                appointment_id=appointment_id,
                actor="oper",
                action="rescheduled",
                from_status=AppointmentStatus.BOOKED,
                to_status=AppointmentStatus.BOOKED,
                created_at=ctx.created_at + timedelta(seconds=1),
            )
        )
        session.flush()
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.technician_state is TechnicianVisitState.EN_ROUTE
        reason = contextual_contexts.evaluate_and_persist_invalidation(session, ctx)
        assert reason == "appointment_rescheduled"
        assert ctx.state == "invalidated"


@pytest.mark.parametrize("terminal_status", ("cancelled", "permanently_failed"))
def test_unresolved_unknown_attempt_keeps_pending_context_regardless_of_error_text(
    migrated_db, terminal_status
):
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session,
            appointment,
            TechnicianVisitState.EN_ROUTE,
            f"unknown-{terminal_status}",
        )
        operation.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
        session.add(
            NotificationAttempt(
                operation_id=operation.id,
                attempt_number=1,
                status="unknown",
            )
        )
        operation.status = terminal_status
        # Misleading local error text deliberately omits "Unknown delivery outcome".
        operation.error = "local cancellation with provider state unclear"
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert (
            contextual_contexts.cancel_pending_contexts_for_operation(
                session, op_id, reason="local cancel"
            )
            == 0
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert ctx.invalidated_at is None
        assert ctx.invalidation_reason is None
        assert contextual_contexts.compute_invalidation_reason(session, ctx, operation=operation) is None


def test_in_flight_sending_attempt_keeps_pending_context(migrated_db):
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session, appointment, TechnicianVisitState.EN_ROUTE, "sending-in-flight"
        )
        operation.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
        session.add(
            NotificationAttempt(
                operation_id=operation.id,
                attempt_number=1,
                status="sending",
            )
        )
        operation.status = "cancelled"
        operation.error = "locally cancelled while provider call in flight"
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert (
            contextual_contexts.cancel_pending_contexts_for_operation(
                session, op_id, reason="local cancel"
            )
            == 0
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert ctx.invalidated_at is None
        assert ctx.invalidation_reason is None
        assert contextual_contexts.compute_invalidation_reason(session, ctx, operation=operation) is None


def test_definitive_failed_attempt_wins_over_unknown_outcome_error_text(migrated_db):
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session, appointment, TechnicianVisitState.EN_ROUTE, "failed-misleading"
        )
        operation.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
        session.add(
            NotificationAttempt(
                operation_id=operation.id,
                attempt_number=1,
                status="failed",
                error="Unknown delivery outcome",
            )
        )
        operation.status = "permanently_failed"
        operation.error = "Unknown delivery outcome; manual review required"
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        reason = contextual_contexts.evaluate_and_persist_invalidation(
            session, ctx, operation=operation
        )
        assert reason == "notification_not_delivered"
        assert ctx.state == "cancelled"
        assert ctx.invalidation_reason == "notification_not_delivered"
        assert ctx.invalidated_at is not None


def test_reconciled_verified_acceptance_activates_valid_and_invalidates_functional(migrated_db):
    _enable_flag()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    t0 = now
    arrival_at = now + timedelta(minutes=20)
    with SessionLocal() as session:
        _c1, _cv1, _ca1, tech1, valid_appointment = _make_visit(
            session,
            starts_at=t0 + timedelta(minutes=30),
            phone_e164="+56910001001",
        )
        visit_state.mark(
            session,
            valid_appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=tech1.username,
            now=t0,
        )
        valid_op = _visit_operation(
            session, valid_appointment, TechnicianVisitState.EN_ROUTE, "reconcile-valid"
        )
        valid_op.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, valid_op, t0)
        session.add(
            NotificationAttempt(operation_id=valid_op.id, attempt_number=1, status="unknown")
        )
        valid_op.status = "permanently_failed"
        valid_op.error = "local cancellation with provider state unclear"

        _c2, _cv2, _ca2, tech2, invalid_appointment = _make_visit(
            session,
            starts_at=t0 + timedelta(minutes=30),
            phone_e164="+56910001002",
            technician_username="ctx-tech-2",
        )
        visit_state.mark(
            session,
            invalid_appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=tech2.username,
            now=t0,
        )
        invalid_op = _visit_operation(
            session, invalid_appointment, TechnicianVisitState.EN_ROUTE, "reconcile-invalid"
        )
        invalid_op.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, invalid_op, t0)
        session.add(
            NotificationAttempt(operation_id=invalid_op.id, attempt_number=1, status="unknown")
        )
        invalid_op.status = "permanently_failed"
        invalid_op.error = "local cancellation with provider state unclear"
        session.commit()
        valid_id, invalid_id = valid_op.id, invalid_op.id
        invalid_appointment_id = invalid_appointment.id

    with SessionLocal() as session:
        invalid_appointment = session.get(Appointment, invalid_appointment_id)
        visit_state.mark(
            session,
            invalid_appointment,
            state=TechnicianVisitState.ARRIVED,
            actor="ctx-tech",
            now=arrival_at,
        )
        session.commit()

    accepted_at = arrival_at + timedelta(seconds=2)
    with SessionLocal() as session:
        valid_op = session.get(NotificationOperation, valid_id)
        invalid_op = session.get(NotificationOperation, invalid_id)
        for operation_id in (valid_id, invalid_id):
            operation = session.get(NotificationOperation, operation_id)
            operation.status = "sent"
            for attempt in session.scalars(
                select(NotificationAttempt).where(
                    NotificationAttempt.operation_id == operation_id
                )
            ):
                attempt.status = "sent"
        session.flush()
        contextual_contexts.activate_contexts_for_operation(
            session, valid_op, accepted_at=accepted_at
        )
        contextual_contexts.activate_contexts_for_operation(
            session, invalid_op, accepted_at=accepted_at
        )
        session.commit()

    with SessionLocal() as session:
        valid_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == valid_id)
        )
        invalid_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == invalid_id)
        )
        assert valid_ctx.state == "active"
        assert valid_ctx.activated_at == accepted_at
        assert valid_ctx.expires_at == t0 + timedelta(hours=3)
        assert invalid_ctx.state == "invalidated"
        assert invalid_ctx.invalidation_reason == "state_superseded"
        assert invalid_ctx.invalidated_at is not None
        for operation_id in (valid_id, invalid_id):
            operation = session.get(NotificationOperation, operation_id)
            assert operation.attempts == 1
            attempts = session.scalars(
                select(NotificationAttempt).where(
                    NotificationAttempt.operation_id == operation_id
                )
            ).all()
            assert len(attempts) == 1


def test_cancel_pending_is_atomic_under_concurrent_claim_race(migrated_db):
    _enable_flag()
    from app.db import engine

    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=24)
        )
        installation, rule = _install_recipe(session, "appointment_confirmation")
        operation_ids = {}
        for key, status in (
            ("raced", "pending"),
            ("retryable", "retryable"),
            ("sending", "sending"),
        ):
            domain_event = DomainEvent(
                event_type="appointment.booked",
                entity_type="appointment",
                entity_id=str(appointment.id),
                payload={},
                dedupe_key=f"ctx-atomic:evt:{key}",
            )
            session.add(domain_event)
            session.flush()
            operation = notifications.create_operation(
                session,
                recipient="+56910001000",
                channel="whatsapp",
                content="renderable",
                source_entity="appointment",
                source_id=str(appointment.id),
                idempotency_key=f"ctx-atomic:op:{key}",
                event_id=domain_event.id,
                next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                status=status,
            )
            session.add(
                AutomationExecution(
                    rule_id=rule.id,
                    event_id=domain_event.id,
                    execution_key=f"ctx-atomic:exec:{key}",
                    outcome="enqueued",
                    reason="matched",
                    operation_id=operation.id,
                )
            )
            session.flush()
            operation.attempts = 1
            contextual_contexts.snapshot_policy_for_claim(
                session, operation, datetime.now(timezone.utc)
            )
            if status == "sending":
                session.add(
                    NotificationAttempt(
                        operation_id=operation.id,
                        attempt_number=1,
                        status="sending",
                    )
                )
            operation_ids[key] = operation.id
        session.commit()
        raced_id = operation_ids["raced"]
        retryable_id = operation_ids["retryable"]
        sending_id = operation_ids["sending"]
        installation_id = installation.id

    fired = {"value": False}

    def race_claim(_conn, _cursor, statement, _parameters, _context, _executemany):
        if fired["value"]:
            return
        if not statement.lstrip().upper().startswith("UPDATE NOTIFICATION_OPERATIONS"):
            return
        fired["value"] = True
        with SessionLocal() as other:
            other.execute(
                update(NotificationOperation)
                .where(NotificationOperation.id == raced_id)
                .values(status="sending")
            )
            other.commit()

    event.listen(engine, "before_cursor_execute", race_claim)
    try:
        with SessionLocal() as session:
            installation = session.get(AutomationInstallation, installation_id)
            counts = automation_installations.cancel_pending(session, installation)
            session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", race_claim)

    assert fired["value"] is True
    assert counts == {"cancelled": 1, "in_flight": 2}
    with SessionLocal() as session:
        raced = session.get(NotificationOperation, raced_id)
        retryable = session.get(NotificationOperation, retryable_id)
        sending = session.get(NotificationOperation, sending_id)
        assert raced.status == "sending"
        assert retryable.status == "cancelled"
        assert retryable.error == "Automation deactivated before sending"
        assert sending.status == "sending"
        raced_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == raced_id)
        )
        retryable_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == retryable_id)
        )
        sending_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == sending_id)
        )
        assert raced_ctx.state == "pending_activation"
        assert raced_ctx.invalidated_at is None
        assert sending_ctx.state == "pending_activation"
        assert sending_ctx.invalidated_at is None
        assert retryable_ctx.state == "cancelled"
        assert retryable_ctx.invalidation_reason == "Automation deactivated before sending"


def test_retry_after_flag_enabled_does_not_create_retrospective_snapshot(migrated_db):
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session, appointment, TechnicianVisitState.EN_ROUTE, "retro-snapshot"
        )
        operation.next_attempt_at = t0
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            op_id,
            now=t0 + timedelta(seconds=1),
            deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("provider down")),
        ) is False
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.status == "retryable"
        assert operation.attempts == 1
        assert operation.policy_snapshot is None
        assert session.scalars(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        ).all() == []
        operation.next_attempt_at = t0
        session.commit()

    _enable_flag()
    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            op_id,
            now=t0 + timedelta(seconds=2),
            deliver=lambda _r, _c: "wamid.retro",
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.status == "sent"
        assert operation.attempts == 2
        assert operation.policy_snapshot is None
        assert session.scalars(select(NotificationContext)).all() == []


def test_inbound_receipt_instant_is_stored_and_duplicates_keep_the_original(migrated_db):
    from app.webhook.ingest import NormalizedMessage, persist_message

    normalized = NormalizedMessage(
        wamid="wamid.inbound.receipt",
        phone_e164="+56910001000",
        msg_type=MessageType.TEXT,
        text="hola",
        media_url=None,
        caption=None,
        payload={"id": "wamid.inbound.receipt", "type": "text", "text": {"body": "hola"}},
    )
    with SessionLocal() as session:
        persist_message(session, normalized)
        session.commit()
        message = session.scalar(select(Message).where(Message.wamid == normalized.wamid))
        first_received_at = message.received_at
        assert first_received_at is not None
        assert message.direction is MessageDirection.INBOUND
        assert message.status is MessageStatus.RECEIVED

    with SessionLocal() as session:
        # Duplicate delivery is a no-op and never overwrites received_at.
        persist_message(session, normalized)
        session.commit()
        messages = session.scalars(
            select(Message).where(Message.wamid == normalized.wamid)
        ).all()
        assert len(messages) == 1
        assert messages[0].received_at == first_received_at


def test_unmapped_operation_creates_no_context_even_with_flag_enabled(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        operation = notifications.create_operation(
            session,
            recipient="+56910001000",
            channel="push",
            content="internal",
            source_entity="internal",
            source_id="1",
            idempotency_key="ctx-test:unmapped",
            next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        assert notifications.process_operation(
            session, op_id, now=datetime.now(timezone.utc), deliver=lambda _r, _c: "ok"
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.policy_snapshot is None
        assert session.scalars(select(NotificationContext)).all() == []


def test_concurrent_claims_deliver_once_and_freeze_one_snapshot(migrated_db):
    import threading

    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "concurrent")
        session.commit()
        op_id = operation.id

    started = threading.Event()
    release = threading.Event()
    outcomes: list[bool] = []

    def worker():
        with SessionLocal() as thread_session:
            def deliver(_recipient, _content):
                started.set()
                assert release.wait(timeout=10)
                return "wamid.concurrent"

            outcomes.append(
                notifications.process_operation(
                    thread_session,
                    op_id,
                    now=datetime.now(timezone.utc),
                    deliver=deliver,
                    yield_transaction=True,
                )
            )

    thread = threading.Thread(target=worker)
    thread.start()
    assert started.wait(timeout=10)
    # The first claim committed and is in provider I/O; a second worker must not
    # claim or deliver the same operation.
    with SessionLocal() as session:
        second = notifications.process_operation(
            session,
            op_id,
            now=datetime.now(timezone.utc),
            deliver=lambda _r, _c: "wamid.duplicate",
            yield_transaction=True,
        )
        assert second is False
    release.set()
    thread.join(timeout=20)
    assert outcomes == [True]

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.attempts == 1
        contexts = session.scalars(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        ).all()
        assert len(contexts) == 1
        assert contexts[0].state == "active"
        assert operation.policy_snapshot["entries"][0]["value"] == 3


def test_config_change_during_in_flight_delivery_does_not_alter_frozen_policy(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "inflight")
        session.commit()
        op_id = operation.id

    def deliver(_recipient, _content):
        with SessionLocal() as other:
            vigencias.set_vigencia(other, "en_route", 9, actor="admin")
            other.commit()
        return "wamid.inflight"

    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            op_id,
            now=datetime.now(timezone.utc),
            deliver=deliver,
        )
        session.commit()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        assert operation.policy_snapshot["entries"][0]["value"] == 3
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.expires_at == t0 + timedelta(hours=3)


def test_deactivation_cancels_pending_contexts_and_preserves_active_ones(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=24)
        )
        installation, rule = _install_recipe(session, "appointment_confirmation")

        def make_op(key: str):
            event = DomainEvent(
                event_type="appointment.booked",
                entity_type="appointment",
                entity_id=str(appointment.id),
                payload={},
                dedupe_key=f"ctx-deact:evt:{key}",
            )
            session.add(event)
            session.flush()
            op = notifications.create_operation(
                session,
                recipient="+56910001000",
                channel="whatsapp",
                content="renderizable",
                source_entity="appointment",
                source_id=str(appointment.id),
                idempotency_key=f"ctx-deact:op:{key}",
                event_id=event.id,
                next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            session.add(
                AutomationExecution(
                    rule_id=rule.id,
                    event_id=event.id,
                    execution_key=f"ctx-deact:exec:{key}",
                    outcome="enqueued",
                    reason="matched",
                    operation_id=op.id,
                )
            )
            session.flush()
            return op

        active_op = make_op("active")
        pending_op = make_op("pending")
        session.commit()
        active_id, pending_id, installation_id = active_op.id, pending_op.id, installation.id

    accepted_at = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert notifications.process_operation(
                session, active_id, now=accepted_at, deliver=lambda _r, _c: "wamid.active"
            )
            assert not notifications.process_operation(
                session,
                pending_id,
                now=accepted_at,
                deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("down")),
            )
        finally:
            notifications._operation_template_event = original
        session.commit()

    with SessionLocal() as session:
        pending_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == pending_id)
        )
        assert pending_ctx.state == "pending_activation"
        installation = session.get(AutomationInstallation, installation_id)
        automation_installations.set_enabled(session, installation, False, actor="adm")
        session.commit()

    with SessionLocal() as session:
        pending_op = session.get(NotificationOperation, pending_id)
        assert pending_op.status == "cancelled"
        pending_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == pending_id)
        )
        assert pending_ctx.state == "cancelled"
        active_ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == active_id)
        )
        assert active_ctx.state == "active"
        assert contextual_contexts.effective_status(active_ctx, accepted_at) == "active"
        # Re-enabling the installation never revives the cancelled context or
        # alters the already-accepted one.
        installation = session.get(AutomationInstallation, installation_id)
        automation_installations.set_enabled(session, installation, True, actor="adm")
        session.commit()
        assert pending_ctx.state == "cancelled"
        assert active_ctx.state == "active"


def test_contextual_expiry_is_independent_from_other_clocks_and_settings(migrated_db):
    _enable_flag()
    with SessionLocal() as session:
        t0 = datetime.now(timezone.utc).replace(microsecond=0)
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(session, appointment, state=TechnicianVisitState.EN_ROUTE, actor=technician.username, now=t0)
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE, "clocks")
        session.commit()
        op_id = operation.id

    accepted_at = t0 + timedelta(minutes=1)
    with SessionLocal() as session:
        notifications.process_operation(
            session, op_id, now=accepted_at, deliver=lambda _r, _c: "wamid.clocks"
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.expires_at == t0 + timedelta(hours=3)
        # Changing other vigencias, the business timezone or unrelated settings
        # never recalculates an existing contextual expiry.
        vigencias.set_vigencia(session, "appointment_confirmation", 1, actor="test")
        settings_service.set_setting(session, "hours.timezone", "America/Santiago", actor="test")
        session.commit()
        session.refresh(ctx)
        assert ctx.expires_at == t0 + timedelta(hours=3)
        assert contextual_contexts.effective_status(ctx, accepted_at + timedelta(hours=2, minutes=58)) == "active"
        # Window end is still anchored to the en_route transition (t0+3h), not acceptance.
        assert ctx.expires_at < accepted_at + timedelta(hours=3, minutes=1)


def test_activation_with_missing_event_anchor_fails_closed(migrated_db):
    """An event-anchored context without its stored anchor must not silently
    anchor its expiry to the acceptance instant."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, technician, appointment = _make_visit(
            session, starts_at=t0 + timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session, appointment, TechnicianVisitState.EN_ROUTE, "missing-anchor"
        )
        session.commit()
        op_id = operation.id

    with SessionLocal() as session:
        notifications.process_operation(
            session,
            op_id,
            now=t0 + timedelta(seconds=5),
            deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("down")),
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "pending_activation"
        assert ctx.anchor_at == t0
        ctx.anchor_at = None
        operation = session.get(NotificationOperation, op_id)
        operation.next_attempt_at = t0
        session.commit()

    accepted_at = t0 + timedelta(seconds=30)
    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            op_id,
            now=accepted_at,
            deliver=lambda _r, _c: "wamid.missing.anchor",
        )
        session.commit()

    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx.state == "cancelled"
        assert ctx.invalidation_reason == "anchor_missing"
        assert ctx.invalidated_at == accepted_at
        assert ctx.activated_at is None
        assert ctx.expires_at is None


def test_deactivation_batch_cancels_pending_contexts_in_bounded_statements(migrated_db):
    from sqlalchemy import event

    from app.db import engine

    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        _customer, _conv, _case, _tech, appointment = _make_visit(
            session, starts_delta=timedelta(hours=24)
        )
        installation, rule = _install_recipe(session, "appointment_confirmation")
        operations = []
        for index in range(6):
            event_row = DomainEvent(
                event_type="appointment.booked",
                entity_type="appointment",
                entity_id=str(appointment.id),
                payload={},
                dedupe_key=f"ctx-batch:evt:{index}",
            )
            session.add(event_row)
            session.flush()
            operation = notifications.create_operation(
                session,
                recipient="+56910001000",
                channel="whatsapp",
                content="renderizable",
                source_entity="appointment",
                source_id=str(appointment.id),
                idempotency_key=f"ctx-batch:op:{index}",
                event_id=event_row.id,
                next_attempt_at=t0 - timedelta(seconds=1),
            )
            session.add(
                AutomationExecution(
                    rule_id=rule.id,
                    event_id=event_row.id,
                    execution_key=f"ctx-batch:exec:{index}",
                    outcome="enqueued",
                    reason="matched",
                    operation_id=operation.id,
                )
            )
            session.flush()
            operation.attempts = 1
            contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
            operations.append(operation)
        unresolved_op = operations[0]
        unresolved_op.status = "retryable"
        session.add(
            NotificationAttempt(
                operation_id=unresolved_op.id,
                attempt_number=1,
                status="unknown",
            )
        )
        session.commit()
        installation_id = installation.id
        unresolved_op_id = unresolved_op.id
        normal_op_ids = [operation.id for operation in operations[1:]]

    statements: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if (
            "notification_contexts" in statement
            or "notification_attempts" in statement
        ):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        with SessionLocal() as session:
            installation = session.get(AutomationInstallation, installation_id)
            automation_installations.set_enabled(
                session, installation, False, actor="adm"
            )
            session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)

    assert len(statements) <= 4
    with SessionLocal() as session:
        for operation_id in normal_op_ids:
            assert session.get(NotificationOperation, operation_id).status == "cancelled"
            ctx = session.scalar(
                select(NotificationContext).where(
                    NotificationContext.operation_id == operation_id
                )
            )
            assert ctx.state == "cancelled"
            assert ctx.invalidation_reason == "Automation deactivated before sending"
        unresolved_ctx = session.scalar(
            select(NotificationContext).where(
                NotificationContext.operation_id == unresolved_op_id
            )
        )
        assert unresolved_ctx.state == "pending_activation"
        assert unresolved_ctx.invalidated_at is None
        assert session.get(NotificationOperation, unresolved_op_id).status == "cancelled"


def test_cancel_pending_contexts_batch_handles_large_operation_lists(migrated_db):
    """A large backlog must not expand past the PostgreSQL parameter ceiling."""
    with SessionLocal() as session:
        result = contextual_contexts.cancel_pending_contexts_for_operations(
            session, list(range(1, 66001)), reason="bulk deactivation"
        )
        session.commit()
    assert result == 0


def _pending_operation_for_activation(session, *, t0: datetime, key: str, phone: str):
    _customer, _conv, _case, technician, appointment = _make_visit(
        session,
        starts_at=t0 + timedelta(minutes=30),
        phone_e164=phone,
        technician_username=f"ctx-tech-{key}",
    )
    visit_state.mark(
        session,
        appointment,
        state=TechnicianVisitState.EN_ROUTE,
        actor=technician.username,
        now=t0,
    )
    operation = _visit_operation(
        session, appointment, TechnicianVisitState.EN_ROUTE, key
    )
    operation.attempts = 1
    contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
    return operation


@pytest.mark.parametrize("level", ["snapshot", "entry"])
def test_activation_fails_closed_on_catalog_revision_mismatch(migrated_db, level):
    """A policy frozen under another catalog revision must never be reinterpreted."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        operation = _pending_operation_for_activation(
            session, t0=t0, key=f"revision-{level}", phone="+56910001021"
        )
        snapshot = dict(operation.policy_snapshot)
        if level == "snapshot":
            snapshot["catalog_revision"] = "vigencias.v0"
        else:
            entries = [dict(entry) for entry in snapshot["entries"]]
            entries[0]["catalog_revision"] = "vigencias.v0"
            snapshot["entries"] = entries
        operation.policy_snapshot = snapshot
        session.commit()
        op_id = operation.id

    accepted_at = t0 + timedelta(minutes=5)
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        contextual_contexts.activate_contexts_for_operation(
            session, operation, accepted_at=accepted_at
        )
        session.commit()

    ctx = _contexts(op_id)[0]
    assert ctx.state == "cancelled"
    assert ctx.invalidation_reason == "catalog_revision_mismatch"
    assert ctx.activated_at is None
    assert ctx.expires_at is None
    assert ctx.invalidated_at == accepted_at


def test_activation_fails_closed_when_snapshot_semantics_disagree_with_catalog(migrated_db):
    """Frozen anchor, cap and unit must match the catalog that governs activation."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        operation = _pending_operation_for_activation(
            session, t0=t0, key="semantics", phone="+56910001022"
        )
        snapshot = dict(operation.policy_snapshot)
        entries = [dict(entry) for entry in snapshot["entries"]]
        entries[0]["anchor"] = "acceptance"
        snapshot["entries"] = entries
        operation.policy_snapshot = snapshot
        session.commit()
        op_id = operation.id

    accepted_at = t0 + timedelta(minutes=5)
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, op_id)
        contextual_contexts.activate_contexts_for_operation(
            session, operation, accepted_at=accepted_at
        )
        session.commit()

    ctx = _contexts(op_id)[0]
    assert ctx.state == "cancelled"
    assert ctx.invalidation_reason == "snapshot_semantics_mismatch"
    assert ctx.activated_at is None
    assert ctx.expires_at is None
