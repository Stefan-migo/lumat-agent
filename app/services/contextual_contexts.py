"""Contextual notification contexts lifecycle (F1-E1 S2).

A notification context represents one functional responsibility of an outbound
notification (e.g. a visit reminder, a cancellation notice, a technician
`en_route` notice). Contexts are created with the frozen effective policy
snapshot at the operation's FIRST send attempt (claim), stay
`pending_activation` until the provider acceptance is verifiable, then become
`active` with an expiry computed per responsibility (event or acceptance
anchor, half-open window). Functional invalidations are evaluated against the
current domain state AND monotonic domain evidence (history/audit), and once a
context is invalidated it never comes back to life.

`context vigente` is not a conversational active expectation: several
notification contexts can be valid at the same time and none of them creates
or consumes a conversational expectation slot.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Customer,
    NotificationAttempt,
    NotificationContext,
    NotificationOperation,
    TechnicianVisitState,
)
from app.services import vigencias
from app.services.vigencia_catalog import (
    CATALOG_REVISION,
    VigenciaSpec,
    get_spec,
    settings_key_for,
    to_timedelta,
    validate_vigencia_value,
)

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = 1

# Recipe id -> vigencia id for the notifications that already have an approved
# contextual vigencia. Internal/admin recipes and emergency operations are not
# mapped: their presence never creates a contextual evidence row.
_RECIPE_VIGENCIAS = {
    "appointment_confirmation": "appointment_confirmation",
    "appointment_cancellation": "appointment_cancellation",
    "appointment_reminder": "appointment_reminder",
    "appointment_review_request": "appointment_review_request",
    "customer_maintenance": "customer_maintenance",
}

_VISIT_STATE_VIGENCIAS = {
    "en_route": "en_route",
    "arrived": "arrived",
}

_CLOSING_CASE_STATUSES = frozenset({"closed", "cerrado", "finalizado", "cancelado"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _recipe_id_for_operation(session: Session, operation: NotificationOperation) -> str | None:
    return session.scalar(
        select(AutomationInstallation.recipe_id)
        .join(AutomationRule, AutomationRule.installation_id == AutomationInstallation.id)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .where(AutomationExecution.operation_id == operation.id)
        .order_by(AutomationExecution.id)
        .limit(1)
    )


def mapped_vigencia_ids(session: Session, operation: NotificationOperation) -> list[str]:
    """Vigencia ids that this operation is a communication for (if any)."""
    if operation.source_entity == "case":
        # Emergency/internal case operations are excluded from D7 contexts.
        return []
    recipe_id = _recipe_id_for_operation(session, operation)
    if recipe_id is not None:
        vigencia_id = _RECIPE_VIGENCIAS.get(recipe_id)
        return [vigencia_id] if vigencia_id else []
    if operation.source_entity == "appointment" and operation.content.startswith("visit_state:"):
        state = operation.content.split(":", 1)[1]
        vigencia_id = _VISIT_STATE_VIGENCIAS.get(state)
        return [vigencia_id] if vigencia_id else []
    return []


def _original_transition_at(
    session: Session, appointment: Appointment, state: TechnicianVisitState
) -> datetime | None:
    """Effective transition instant, immune to later re-marks (resends).

    The audit log records every mark with its before/after state and the
    `technician_state_at` of that mark. The FIRST transition into `state`
    (before != state, after == state) anchors the contextual expiry; re-marks
    of the same state (resends) are ignored and never renew the window.
    """
    rows = session.scalars(
        select(AuditLog)
        .where(
            AuditLog.entity == "appointment",
            AuditLog.entity_id == str(appointment.id),
            AuditLog.action == f"appointment.{state.value}",
        )
        .order_by(AuditLog.id.asc())
    ).all()
    for row in rows:
        after = row.after or {}
        before = row.before or {}
        if after.get("technician_state") != state.value:
            continue
        if before.get("technician_state") == state.value:
            continue
        raw = after.get("technician_state_at")
        if isinstance(raw, str):
            try:
                parsed = datetime.fromisoformat(raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed
            except ValueError:
                pass
        return row.created_at
    if (
        appointment.technician_state is state
        and appointment.technician_state_at is not None
    ):
        return appointment.technician_state_at
    return None


def _subject_for_operation(
    session: Session, operation: NotificationOperation
) -> tuple[Customer | None, Appointment | None, int | None]:
    """Resolve (customer, appointment, customer_id) for a mapped operation."""
    if operation.source_entity == "appointment":
        try:
            appointment_id = int(operation.source_id)
        except (TypeError, ValueError):
            return None, None, None
        appointment = session.get(Appointment, appointment_id)
        if appointment is None:
            return None, None, None
        customer = session.get(Customer, appointment.customer_id)
        if customer is None:
            return None, appointment, appointment.customer_id
        return customer, appointment, customer.id
    if operation.source_entity == "customer":
        try:
            customer_id = int(operation.source_id)
        except (TypeError, ValueError):
            return None, None, None
        customer = session.get(Customer, customer_id)
        if customer is None:
            return None, None, customer_id
        return customer, None, customer.id
    return None, None, None


def snapshot_policy_for_claim(
    session: Session,
    operation: NotificationOperation,
    now: datetime | None = None,
) -> dict | None:
    """Create and freeze the effective policy snapshot at the first claim.

    Called right after the atomic claim of the first attempt inside the same
    transaction. When the operation already has a snapshot (retry), the
    existing snapshot is returned untouched: configuration changes never
    recalculate an already-emitted communication. With the feature flag off
    nothing is written.
    """
    if operation.policy_snapshot is not None:
        return operation.policy_snapshot
    if (operation.attempts or 0) > 1:
        # A retry without a snapshot (for example the first claim happened with
        # the feature flag off) must never freeze policy retroactively.
        return None
    moment = now or _now()
    if not vigencias.is_contextual_engine_enabled(session):
        return None
    vigencia_ids = mapped_vigencia_ids(session, operation)
    if not vigencia_ids:
        return None

    customer, appointment, customer_id = _subject_for_operation(session, operation)
    entries: list[dict] = []
    unresolved: list[dict] = []
    contexts: list[NotificationContext] = []

    for vigencia_id in vigencia_ids:
        spec = get_spec(vigencia_id)
        if spec is None:
            unresolved.append(
                {"vigencia_id": vigencia_id, "status": "unknown_definition"}
            )
            continue
        resolution = vigencias.resolve_vigencia(session, vigencia_id)
        if not resolution.usable:
            unresolved.append(
                {
                    "vigencia_id": vigencia_id,
                    "status": resolution.status.value,
                    "error": resolution.error,
                }
            )
            continue
        anchor_at = None
        cap_at = None
        if spec.id == "customer_maintenance":
            if customer is None:
                unresolved.append(
                    {"vigencia_id": vigencia_id, "status": "subject_missing"}
                )
                continue
            if customer_id is None:
                unresolved.append(
                    {"vigencia_id": vigencia_id, "status": "subject_missing"}
                )
                continue
        else:
            if appointment is None or customer is None:
                unresolved.append(
                    {"vigencia_id": vigencia_id, "status": "subject_missing"}
                )
                continue
            if spec.anchor == "ends_at":
                anchor_at = appointment.ends_at
            elif spec.anchor == "transition":
                state = TechnicianVisitState(spec.id)
                anchor_at = _original_transition_at(session, appointment, state)
            elif spec.anchor == "acceptance":
                anchor_at = None
            if spec.cap == "starts_at":
                cap_at = appointment.starts_at
            if spec.anchor in ("ends_at", "transition") and anchor_at is None:
                unresolved.append(
                    {"vigencia_id": vigencia_id, "status": "anchor_missing"}
                )
                continue
            if spec.cap == "starts_at" and cap_at is None:
                unresolved.append(
                    {"vigencia_id": vigencia_id, "status": "anchor_missing"}
                )
                continue
        entries.append(
            {
                "vigencia_id": spec.id,
                "responsibility": spec.responsibility,
                "value": resolution.value,
                "unit": spec.unit,
                "origin": "custom" if resolution.status.value == "custom" else "default",
                "anchor": spec.anchor,
                "cap": spec.cap,
                "catalog_revision": CATALOG_REVISION,
                "settings_key": settings_key_for(spec.id),
            }
        )
        contexts.append(
            NotificationContext(
                operation_id=operation.id,
                customer_id=customer_id,
                vigencia_id=spec.id,
                state="pending_activation",
                anchor_at=anchor_at,
                cap_at=cap_at,
            )
        )

    if not entries and not unresolved:
        return None

    snapshot = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "catalog_revision": CATALOG_REVISION,
        "snapshot_at": moment.isoformat(),
        "entries": entries,
        "unresolved": unresolved,
    }
    operation.policy_snapshot = snapshot
    session.flush()
    for context in contexts:
        session.add(context)
    session.flush()
    if unresolved:
        logger.warning(
            "contextual policy unresolved for operation %s: %s",
            operation.id,
            [item.get("vigencia_id") for item in unresolved],
        )
    return snapshot


def _snapshot_entries(snapshot: dict | None) -> dict[str, dict]:
    if not isinstance(snapshot, dict):
        return {}
    entries = snapshot.get("entries")
    if not isinstance(entries, list):
        return {}
    return {
        entry["vigencia_id"]: entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("vigencia_id"), str)
    }


def frozen_policy_spec(
    snapshot: dict | None,
    entry: dict | None,
    spec: VigenciaSpec | None,
) -> tuple[VigenciaSpec | None, str | None]:
    """Return the catalog spec that governs one frozen snapshot entry.

    The policy frozen at claim time is authoritative: a catalog revision
    deployed while the operation is still pending must never reinterpret it
    with the live catalog semantics. Returns ``(spec, None)`` only when the
    snapshot revision and the entry's frozen anchor, cap and unit still match
    the live catalog; otherwise it returns ``(None, reason)`` so the caller
    fails closed instead of silently recomputing a different window.
    """
    if not isinstance(snapshot, dict) or not isinstance(entry, dict) or spec is None:
        return None, "missing_snapshot_entry"
    if snapshot.get("catalog_revision") != CATALOG_REVISION:
        return None, "catalog_revision_mismatch"
    if entry.get("catalog_revision") != CATALOG_REVISION:
        return None, "catalog_revision_mismatch"
    if (
        entry.get("anchor") != spec.anchor
        or entry.get("cap") != spec.cap
        or entry.get("unit") != spec.unit
    ):
        return None, "snapshot_semantics_mismatch"
    return spec, None


def compute_expires_at(
    context: NotificationContext,
    spec,
    value: int,
    *,
    accepted_at: datetime,
    anchor_at: datetime | None = None,
    cap_at: datetime | None = None,
) -> datetime | None:
    """Compute the contextual expiry (half-open window end) for one context.

    Returns None when an event-anchored responsibility has no stored anchor:
    the caller fails closed instead of silently anchoring the window to the
    acceptance instant.
    """
    delta = to_timedelta(spec, value)
    if spec.anchor == "acceptance":
        expires = accepted_at + delta
        effective_cap = cap_at if cap_at is not None else context.cap_at
        if effective_cap is not None and effective_cap < expires:
            expires = effective_cap
        return expires
    anchor = anchor_at if anchor_at is not None else context.anchor_at
    if anchor is None:
        return None
    return anchor + delta


def activate_contexts_for_operation(
    session: Session,
    operation: NotificationOperation,
    accepted_at: datetime,
) -> list[NotificationContext]:
    """Activate pending contexts once provider acceptance is verified.

    The clock anchors to the acceptance instant (or to the stored business-event
    anchor for event-anchored responsibilities). A late acceptance never
    extends an event-anchored expiry; an empty window (expires_at <= accepted_at)
    is stored as expired and can never be admitted for actions.
    """
    if operation.policy_snapshot is None:
        return []
    entries = _snapshot_entries(operation.policy_snapshot)
    contexts = session.scalars(
        select(NotificationContext).where(
            NotificationContext.operation_id == operation.id,
            NotificationContext.state == "pending_activation",
        )
    ).all()
    activated: list[NotificationContext] = []
    for context in contexts:
        entry = entries.get(context.vigencia_id)
        spec = get_spec(context.vigencia_id)
        if entry is None or spec is None:
            context.state = "cancelled"
            context.invalidated_at = accepted_at
            context.invalidation_reason = "missing_snapshot_entry"
            activated.append(context)
            continue
        spec, mismatch = frozen_policy_spec(operation.policy_snapshot, entry, spec)
        if spec is None:
            context.state = "cancelled"
            context.invalidated_at = accepted_at
            context.invalidation_reason = mismatch or "snapshot_semantics_mismatch"
            activated.append(context)
            continue
        try:
            value = validate_vigencia_value(spec, entry.get("value"))
        except ValueError:
            context.state = "cancelled"
            context.invalidated_at = accepted_at
            context.invalidation_reason = "invalid_snapshot_value"
            activated.append(context)
            continue
        expires = compute_expires_at(
            context,
            spec,
            value,
            accepted_at=accepted_at,
        )
        if expires is None:
            context.state = "cancelled"
            context.invalidated_at = accepted_at
            context.invalidation_reason = "anchor_missing"
            activated.append(context)
            continue
        context.activated_at = accepted_at
        context.expires_at = expires
        reason = compute_invalidation_reason(session, context, operation=operation)
        if reason is not None:
            _persist_invalidation(context, reason, accepted_at)
        elif expires <= accepted_at:
            context.state = "expired"
        else:
            context.state = "active"
        activated.append(context)
    session.flush()
    return activated


def _operation_has_unresolved_attempt(session: Session, operation_id: int) -> bool:
    """Whether any attempt is still in flight or has an unknown delivery outcome."""
    return (
        session.scalar(
            select(NotificationAttempt.id)
            .where(
                NotificationAttempt.operation_id == operation_id,
                NotificationAttempt.status.in_(("sending", "unknown")),
            )
            .limit(1)
        )
        is not None
    )


_CANCEL_CONTEXT_CHUNK_SIZE = 500


def cancel_pending_contexts_for_operations(
    session: Session,
    operation_ids: list[int] | tuple[int, ...],
    *,
    reason: str,
) -> int:
    """Cancel pending contexts for a batch of never-accepted operations.

    Ids are processed in bounded chunks; unresolved attempts stay pending.
    """
    ids = list(dict.fromkeys(int(operation_id) for operation_id in operation_ids))
    if not ids:
        return 0
    moment = _now()
    reason_text = (str(reason) or "operation_cancelled")[:120]
    cancelled = 0
    for start in range(0, len(ids), _CANCEL_CONTEXT_CHUNK_SIZE):
        chunk = ids[start : start + _CANCEL_CONTEXT_CHUNK_SIZE]
        unresolved = set(
            session.scalars(
                select(NotificationAttempt.operation_id)
                .where(
                    NotificationAttempt.operation_id.in_(chunk),
                    NotificationAttempt.status.in_(("sending", "unknown")),
                )
                .distinct()
            ).all()
        )
        eligible = [op_id for op_id in chunk if op_id not in unresolved]
        if not eligible:
            continue
        contexts = session.scalars(
            select(NotificationContext).where(
                NotificationContext.operation_id.in_(eligible),
                NotificationContext.state == "pending_activation",
            )
        ).all()
        for context in contexts:
            context.state = "cancelled"
            context.invalidated_at = moment
            context.invalidation_reason = reason_text
        if contexts:
            session.flush()
            cancelled += len(contexts)
    return cancelled


def cancel_pending_contexts_for_operation(
    session: Session,
    operation_id: int,
    *,
    reason: str,
) -> int:
    """Cancel still-pending contexts of one operation that was never accepted."""
    return cancel_pending_contexts_for_operations(session, [operation_id], reason=reason)


def _persist_invalidation(
    context: NotificationContext, reason: str, moment: datetime | None = None
) -> None:
    context.state = "cancelled" if reason == "notification_not_delivered" else "invalidated"
    context.invalidated_at = moment or _now()
    context.invalidation_reason = reason[:120]


def _customer_archived_since(session: Session, context: NotificationContext) -> bool:
    customer = session.get(Customer, context.customer_id)
    if customer is not None and customer.archived_at is not None:
        return True
    return (
        session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.entity == "customer",
                AuditLog.entity_id == str(context.customer_id),
                AuditLog.action == "customer.archived",
                AuditLog.created_at >= context.created_at,
            )
            .limit(1)
        )
        is not None
    )


def _case_reopened_since(session: Session, case_id: int, since: datetime) -> bool:
    rows = session.scalars(
        select(AuditLog).where(
            AuditLog.entity == "case",
            AuditLog.entity_id == str(case_id),
            AuditLog.action == "case.updated",
            AuditLog.created_at >= since,
        )
    ).all()
    for row in rows:
        before = row.before or {}
        after = row.after or {}
        before_status = before.get("status")
        after_status = after.get("status")
        if after.get("reopen") is True:
            return True
        if (
            before_status in _CLOSING_CASE_STATUSES
            and after_status is not None
            and after_status not in _CLOSING_CASE_STATUSES
        ):
            return True
    return False


def _appointment_history_invalidations(
    session: Session,
    appointment_id: int,
    since: datetime,
    actions: tuple[str, ...] = ("cancelled", "rescheduled", "completed", "no_show"),
) -> str | None:
    statement = (
        select(AppointmentHistory.action)
        .where(
            AppointmentHistory.appointment_id == appointment_id,
            AppointmentHistory.created_at >= since,
            AppointmentHistory.action.in_(actions),
        )
        .order_by(AppointmentHistory.id.asc())
        .limit(1)
    )
    action = session.scalar(statement)
    if action is None:
        return None
    return f"appointment_{action}"


def _review_reference_instant(session: Session, appointment: Appointment) -> datetime:
    completed_at = session.scalar(
        select(AppointmentHistory.created_at)
        .where(
            AppointmentHistory.appointment_id == appointment.id,
            AppointmentHistory.action == "completed",
        )
        .order_by(
            AppointmentHistory.created_at.desc(), AppointmentHistory.id.desc()
        )
        .limit(1)
    )
    return completed_at if completed_at is not None else appointment.created_at


def compute_invalidation_reason(
    session: Session,
    context: NotificationContext,
    *,
    operation: NotificationOperation | None = None,
) -> str | None:
    """Compute the functional invalidation reason for one context, if any.

    Checks the current domain state AND monotonic history/audit evidence since
    the context was created, so a context cannot revive after an entity was
    invalidated and later returned to an apparently valid state.
    """
    if context.state == "invalidated":
        return context.invalidation_reason or "invalidated"
    if context.state == "cancelled":
        return context.invalidation_reason or "cancelled"

    op = operation if operation is not None else session.get(NotificationOperation, context.operation_id)
    if (
        context.state == "pending_activation"
        and op is not None
        and op.status in ("permanently_failed", "cancelled")
        and not _operation_has_unresolved_attempt(session, op.id)
    ):
        # An unresolved (sending/unknown) attempt keeps the context pending for
        # reconciliation, but domain invalidation below must still run.
        return "notification_not_delivered"

    spec = get_spec(context.vigencia_id)
    if spec is None:
        return "unknown_definition"

    customer = session.get(Customer, context.customer_id)
    if customer is None:
        return "customer_missing"
    if _customer_archived_since(session, context):
        return "customer_archived"

    if spec.id == "customer_maintenance":
        # Later-maintenance/equipment rules depend on general decisions D3/D5;
        # archive, missing subject and ownership checks already ran.
        return None

    if op is None or op.source_entity != "appointment":
        return "subject_missing"
    try:
        appointment_id = int(op.source_id)
    except (TypeError, ValueError):
        return "subject_missing"
    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        return "subject_missing"
    case = session.get(Case, appointment.case_id)
    if (
        appointment.customer_id != context.customer_id
        or case is None
        or case.customer_id != context.customer_id
    ):
        return "ownership_lost"

    if spec.id == "appointment_cancellation":
        if appointment.status is not AppointmentStatus.CANCELLED:
            return "appointment_not_cancelled"
        history_reason = _appointment_history_invalidations(
            session, appointment.id, context.created_at
        )
        if history_reason is not None:
            return history_reason
        return None

    if spec.id == "appointment_review_request":
        if appointment.status is not AppointmentStatus.COMPLETED:
            return "appointment_not_completed"
        reference = _review_reference_instant(session, appointment)
        if _case_reopened_since(session, appointment.case_id, reference):
            return "case_reopened"
        history_reason = _appointment_history_invalidations(
            session,
            appointment.id,
            context.created_at,
            ("cancelled", "rescheduled", "no_show"),
        )
        if history_reason is not None:
            return history_reason
        return None

    # Remaining appointment vigencias describe a live booking: terminal states
    # and any later reschedule/cancel/closure invalidate the context.
    if appointment.status is AppointmentStatus.CANCELLED:
        return "appointment_cancelled"
    if appointment.status is AppointmentStatus.COMPLETED:
        return "appointment_completed"
    if appointment.status is AppointmentStatus.NO_SHOW:
        return "appointment_no_show"
    history_reason = _appointment_history_invalidations(
        session, appointment.id, context.created_at
    )
    if history_reason is not None:
        return history_reason
    if spec.id == "en_route":
        if appointment.technician_state is TechnicianVisitState.ARRIVED:
            return "state_superseded"
        arrival = session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.entity == "appointment",
                AuditLog.entity_id == str(appointment.id),
                AuditLog.action == "appointment.arrived",
                AuditLog.created_at >= context.created_at,
            )
            .limit(1)
        )
        if arrival is not None:
            return "state_superseded"
    return None


def evaluate_and_persist_invalidation(
    session: Session,
    context: NotificationContext,
    *,
    now: datetime | None = None,
    operation: NotificationOperation | None = None,
) -> str | None:
    """Evaluate invalidation and persist it once (monotonic, never revived)."""
    existing = compute_invalidation_reason(session, context, operation=operation)
    if existing is None:
        return None
    if context.state not in ("invalidated", "cancelled"):
        _persist_invalidation(context, existing, now)
        session.flush()
    return existing


def effective_status(context: NotificationContext, now: datetime | None = None) -> str:
    """Effective lifecycle status: active windows past expires_at are expired."""
    moment = now or _now()
    if context.state == "active" and context.expires_at is not None:
        if moment >= context.expires_at:
            return "expired"
    return context.state


def is_temporally_admissible(context: NotificationContext, received_at: datetime) -> bool:
    """Half-open temporal boundary: activation <= received_at < expires_at."""
    if context.state != "active":
        return False
    if context.activated_at is None or context.expires_at is None:
        return False
    return context.activated_at <= received_at < context.expires_at
