"""Deterministic, audited rule evaluation for domain events."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AutomationExecution, AutomationInstallation, AutomationRule, DomainEvent, NotificationOperation
from app.services.audit import record_audit
from app.services.notifications import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    bounded_idempotency_key as _bounded_idempotency_key,
    create_operation,
)

ALLOWED_CHANNELS = {"whatsapp", "email"}
ALLOWED_EVENTS = {"message.received", "case.created", "case.updated", "appointment.booked", "appointment.rescheduled", "appointment.cancelled", "appointment.completed", "appointment.no_show", "appointment.reminder_due", "appointment.review_due", "customer.maintenance_due", "admin.daily_summary_due", "admin.weekly_summary_due"}
MAX_AUTHORING_COOLDOWN_SECONDS = 2_592_000


class RuleValidationError(ValueError):
    def __init__(self, field: str, detail: str):
        self.field = field
        self.detail = detail
        super().__init__(detail)


class RuleManagedByInstallation(ValueError):
    """Raised when a compiled installation rule is toggled directly."""


def validate_rule_input(data: dict) -> dict:
    """Validate the bounded authoring contract without changing evaluation policy."""
    for field in ("name", "event_type", "channel"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise RuleValidationError(field, "must be a non-empty string")
    if data["event_type"] not in ALLOWED_EVENTS:
        raise RuleValidationError("event_type", "unsupported event")
    if data["channel"] not in ALLOWED_CHANNELS:
        raise RuleValidationError("channel", "unsupported channel")
    cooldown = data.get("cooldown_seconds")
    if isinstance(cooldown, bool) or not isinstance(cooldown, int) or not 0 <= cooldown <= MAX_AUTHORING_COOLDOWN_SECONDS:
        raise RuleValidationError("cooldown_seconds", "must be an integer between 0 and 2592000")
    conditions = data.get("conditions")
    if not isinstance(conditions, dict):
        raise RuleValidationError("conditions", "must be a flat object")
    for key, value in conditions.items():
        if not isinstance(key, str) or not key.strip() or isinstance(value, (dict, list)):
            raise RuleValidationError("conditions", "must contain only scalar exact-match values")
    return {
        "name": data["name"].strip(),
        "event_type": data["event_type"],
        "conditions": conditions,
        "channel": data["channel"],
        "cooldown_seconds": cooldown,
    }


def rule_snapshot(rule: AutomationRule) -> dict:
    return {
        "id": rule.id,
        "name": rule.name,
        "event_type": rule.event_type,
        "conditions": rule.conditions or {},
        "channel": rule.channel,
        "cooldown_seconds": rule.cooldown_seconds,
        "enabled": rule.enabled,
        "created_by": rule.created_by,
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def create_rule(
    session: Session,
    data: dict,
    *,
    actor: str,
    executor_origin: bool = False,
) -> AutomationRule:
    if actor == "assistant" and not executor_origin:
        raise PermissionError("assistant rules must originate from the approved tool executor")
    values = validate_rule_input(data)
    rule = AutomationRule(**values, enabled=False, created_by=actor)
    session.add(rule)
    session.flush()
    record_audit(session, actor=actor, action="automation.rule.create", entity="automation_rule", entity_id=str(rule.id), after=rule_snapshot(rule))
    return rule


def update_rule(session: Session, rule: AutomationRule, data: dict, *, actor: str) -> AutomationRule:
    before = rule_snapshot(rule)
    values = validate_rule_input(data)
    for field, value in values.items():
        setattr(rule, field, value)
    session.flush()
    record_audit(session, actor=actor, action="automation.rule.update", entity="automation_rule", entity_id=str(rule.id), before=before, after=rule_snapshot(rule))
    return rule


def set_rule_enabled(session: Session, rule: AutomationRule, enabled: bool, *, actor: str) -> AutomationRule:
    if rule.installation_id is not None:
        raise RuleManagedByInstallation(
            "automation rule is managed by an installation; enable or disable the installation instead"
        )
    before = rule_snapshot(rule)
    rule.enabled = enabled
    session.flush()
    action = "automation.rule.enable" if enabled else "automation.rule.disable"
    record_audit(session, actor=actor, action=action, entity="automation_rule", entity_id=str(rule.id), before=before, after=rule_snapshot(rule))
    return rule


def _matches(conditions: dict, payload: dict) -> bool:
    return all(payload.get(key) == value for key, value in conditions.items())


def resolve_recipients(
    session: Session,
    *,
    recipient_target: str | None,
    channel: str | None,
    payload: dict | None,
    parameters: dict | None = None,
    record_missing: bool = True,
) -> list[str]:
    """Read-only recipient resolution shared by evaluation and the preview.

    Admin-targeted recipes resolve from their own configuration, or dynamically
    from the compatible global category declared in the catalog (S18). Global
    owner settings are never a silent fallback (S16). When ``record_missing`` is
    False (the preview path) no audit incident is written.
    """
    if recipient_target == "admin":
        from app.services.recipes import (
            RECIPIENT_SOURCE_GLOBAL,
            normalize_recipient_list,
            recipient_parameter_key,
            recipient_source_and_category,
        )

        source, category = recipient_source_and_category(parameters)
        if source == RECIPIENT_SOURCE_GLOBAL:
            if category is None or channel is None:
                return []
            if record_missing:
                from app.services.notification_recipients import (
                    resolve_recipients as resolve_global_recipients,
                )

                rows = resolve_global_recipients(session, category, channel)
            else:
                from app.services.notification_recipients import _category_rows

                rows = _category_rows(session, category, channel)

            resolved: list[str] = []
            seen: set[str] = set()
            for row in rows:
                value = row.get("value")
                if isinstance(value, str) and value not in seen:
                    seen.add(value)
                    resolved.append(value)
            return resolved
        key = recipient_parameter_key(channel)
        if key is None:
            return []
        values = (parameters or {}).get(key)
        if not isinstance(values, list):
            return []
        try:
            return normalize_recipient_list(channel, values)
        except ValueError:
            return []
    payload = payload or {}
    recipient = payload.get("recipient") or payload.get("phone") or payload.get("email")
    return [recipient] if recipient else []


def resolve_recipient(
    session: Session,
    *,
    recipient_target: str | None,
    channel: str | None,
    payload: dict | None,
    parameters: dict | None = None,
) -> str | None:
    """Backward-compatible single-recipient view used by preview callers."""
    recipients = resolve_recipients(
        session,
        recipient_target=recipient_target,
        channel=channel,
        payload=payload,
        parameters=parameters,
    )
    return recipients[0] if recipients else None


def _resolve_channel_recipients(
    session: Session,
    *,
    rule: AutomationRule,
    installation: AutomationInstallation | None,
    recipe,
    channel: str,
    payload: dict | None,
) -> list[str]:
    resolved = resolve_recipients(
        session,
        recipient_target=rule.recipient_target,
        channel=channel,
        payload=payload,
        parameters=installation.parameters if installation is not None else None,
    )
    if recipe is not None and recipe.trigger_kind == "schedule":
        # Scheduled summaries publish one occurrence per recipient (S22). If the
        # occurrence pins a recipient, keep it only while still configured for
        # this channel so a removed recipient is never contacted.
        pinned = (payload or {}).get("recipient")
        if pinned:
            return [pinned] if pinned in resolved else []
    return resolved


def _pair_keys(
    rule_id: int, event_id: int, channel: str, recipient: str, *, include_channel: bool
) -> tuple[str, str]:
    legacy_key = _bounded_idempotency_key(
        f"automation:{rule_id}:event:{event_id}:{recipient}"
    )
    if include_channel:
        channel_key = _bounded_idempotency_key(
            f"automation:{rule_id}:event:{event_id}:{channel}:{recipient}"
        )
        return channel_key, legacy_key
    return legacy_key, legacy_key


def _legacy_served_channel(session: Session, rule: AutomationRule, legacy_execution, legacy_operation) -> str | None:
    """Channel a pre-multichannel execution actually delivered on."""
    if legacy_operation is None and legacy_execution is not None and legacy_execution.operation_id is not None:
        legacy_operation = session.get(NotificationOperation, legacy_execution.operation_id)
    if legacy_operation is not None:
        return legacy_operation.channel
    if legacy_execution is not None:
        return rule.channel
    return None


def cooldown_blocks(
    session: Session,
    *,
    rule: AutomationRule,
    recipe,
    entity_type: str,
    entity_id: str,
    payload: dict | None,
    now: datetime,
    exclude_event_id: int | None = None,
) -> bool:
    """Read-only check: would the recipe/rule cooldown skip this occurrence?

    Cooldown only counts `enqueued` executions and is scoped either to the same
    source entity (default) or to the customer across visits. Shared by
    `evaluate_event` and the panel preview so both resolve it identically.
    `exclude_event_id` lets a partial fan-out resume its own missing recipients
    without the already-created sibling executions consuming the cooldown.
    """
    cooldown_scope = recipe.cooldown_scope if recipe is not None else "source_entity"
    cooldown_seconds = (
        recipe.cooldown_seconds
        if recipe is not None and cooldown_scope == "customer"
        else rule.cooldown_seconds
    )
    if not cooldown_seconds:
        return False
    window_start = now - timedelta(seconds=cooldown_seconds)
    customer_id = (payload or {}).get("customer_id")
    if cooldown_scope == "customer" and customer_id is not None:
        query = select(AutomationExecution.id).join(DomainEvent, AutomationExecution.event_id == DomainEvent.id).where(
            AutomationExecution.rule_id == rule.id,
            AutomationExecution.outcome == "enqueued",
            DomainEvent.payload["customer_id"].as_string() == str(customer_id),
            AutomationExecution.created_at > window_start,
        )
    else:
        query = select(AutomationExecution.id).join(DomainEvent, AutomationExecution.event_id == DomainEvent.id).where(
            AutomationExecution.rule_id == rule.id,
            AutomationExecution.outcome == "enqueued",
            DomainEvent.entity_type == entity_type,
            DomainEvent.entity_id == entity_id,
            AutomationExecution.created_at >= window_start,
        )
    if exclude_event_id is not None:
        query = query.where(AutomationExecution.event_id != exclude_event_id)
    return session.scalar(query.limit(1)) is not None


def evaluate_event(session: Session, event: DomainEvent) -> list[int]:
    """Evaluate every applicable rule and return ids that created/reused work."""
    from app.services.recipes import (
        RECIPIENT_SOURCE_GLOBAL,
        active_channels,
        get_recipe,
        recipient_source_and_category,
    )
    from app.services.time_triggers import last_activation

    now = datetime.now(timezone.utc)
    operation_rule_ids: list[int] = []
    rules = session.scalars(
        select(AutomationRule).where(AutomationRule.event_type == event.event_type)
    ).all()
    for rule in rules:
        installation = None
        if rule.installation_id is not None:
            # The installation lock serializes concurrent evaluations of the
            # same installation, preserving event idempotency and the cooldown
            # quota below.
            installation = session.scalar(select(AutomationInstallation).where(
                AutomationInstallation.id == rule.installation_id
            ).with_for_update())
            rule = session.scalar(select(AutomationRule).where(AutomationRule.id == rule.id))
        recipe = get_recipe(installation.recipe_id) if installation is not None else None
        base_execution_key = f"automation:{rule.id}:event:{event.id}"
        existing_base = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.execution_key == base_execution_key
            )
        )
        if existing_base is not None:
            if existing_base.operation_id is not None:
                operation_rule_ids.append(rule.id)
            continue

        # F3 U9 (S3/D-1): commercial customer automations never reach an archived
        # customer; admin/internal notices keep flowing for the team.
        archived_customer = None
        targets_customer = (
            recipe.recipient_target == "customer"
            if recipe is not None
            else rule.recipient_target != "admin"
        )
        if targets_customer:
            from app.services.customers import archived_customer_for_event

            archived_customer = archived_customer_for_event(session, event)

        if installation is not None and recipe is not None:
            channels = active_channels(
                installation.parameters or {},
                fallback_channel=rule.channel,
            )
        else:
            channels = [rule.channel] if rule.channel in ALLOWED_CHANNELS else []
        include_channel = installation is not None and recipe is not None
        pairs: list[tuple[str, str, str, str]] = []
        for channel in channels:
            for recipient in _resolve_channel_recipients(
                session,
                rule=rule,
                installation=installation,
                recipe=recipe,
                channel=channel,
                payload=event.payload,
            ):
                new_key, legacy_key = _pair_keys(
                    rule.id, event.id, channel, recipient,
                    include_channel=include_channel,
                )
                pairs.append((channel, recipient, new_key, legacy_key))

        resolution_source, recipient_category = recipient_source_and_category(
            installation.parameters if installation is not None else None
        )
        inherited_category = (
            recipient_category
            if rule.recipient_target == "admin" and resolution_source == RECIPIENT_SOURCE_GLOBAL
            else None
        )

        lookup_keys = {
            key for _, _, new_key, legacy_key in pairs for key in (new_key, legacy_key)
        }
        existing_executions: dict[str, AutomationExecution] = {}
        existing_operations: dict[str, NotificationOperation] = {}
        if lookup_keys:
            for row in session.scalars(
                select(AutomationExecution).where(
                    AutomationExecution.execution_key.in_(lookup_keys)
                )
            ).all():
                existing_executions[row.execution_key] = row
            for row in session.scalars(
                select(NotificationOperation).where(
                    NotificationOperation.idempotency_key.in_(lookup_keys)
                )
            ).all():
                existing_operations[row.idempotency_key] = row

        def _served(channel: str, new_key: str, legacy_key: str) -> bool:
            if new_key in existing_executions or new_key in existing_operations:
                return True
            if include_channel and legacy_key != new_key:
                legacy_execution = existing_executions.get(legacy_key)
                legacy_operation = existing_operations.get(legacy_key)
                if legacy_execution is not None and legacy_execution.outcome == "enqueued":
                    if _legacy_served_channel(
                        session, rule, legacy_execution, legacy_operation
                    ) == channel:
                        return True
                if legacy_operation is not None and legacy_operation.channel == channel:
                    return True
            return False

        pending_pairs = [
            pair for pair in pairs
            if not _served(pair[0], pair[2], pair[3])
        ]
        if pairs and not pending_pairs:
            has_existing_operations = any(
                key in existing_operations
                or (
                    key in existing_executions
                    and existing_executions[key].operation_id is not None
                )
                for _, _, new_key, legacy_key in pairs
                for key in (new_key, legacy_key)
            )
            if has_existing_operations:
                operation_rule_ids.append(rule.id)
            continue

        installation_skip_reason = None
        if rule.installation_id is not None:
            if installation is None or installation.removed_at is not None:
                installation_skip_reason = "removed"
            elif not installation.enabled:
                installation_skip_reason = "disabled"
            elif event.occurred_at < last_activation(installation):
                installation_skip_reason = "before_activation"
        reason = None
        operation_created = False
        if installation_skip_reason is not None:
            outcome, reason = "skipped", installation_skip_reason
            record_audit(session, actor="system", action="automation.skipped", entity="automation_rule", entity_id=str(rule.id), after={"reason": reason, "event_id": event.id})
        elif not rule.enabled:
            outcome, reason = "skipped", "disabled"
            record_audit(session, actor="system", action="automation.skipped", entity="automation_rule", entity_id=str(rule.id), after={"reason": reason, "event_id": event.id})
        elif event.event_type not in ALLOWED_EVENTS or not channels or any(
            channel not in ALLOWED_CHANNELS for channel in channels
        ):
            outcome, reason = "skipped", "policy_not_allowed"
        elif not _matches(rule.conditions or {}, event.payload or {}):
            outcome, reason = "skipped", "conditions_not_matched"
        elif archived_customer is not None:
            outcome, reason = "skipped", "customer_archived"
            record_audit(
                session,
                actor="system",
                action="automation.skipped",
                entity="automation_rule",
                entity_id=str(rule.id),
                after={
                    "reason": reason,
                    "event_id": event.id,
                    "customer_id": archived_customer.id,
                },
            )
        elif cooldown_blocks(
            session, rule=rule, recipe=recipe, entity_type=event.entity_type,
            entity_id=event.entity_id, payload=event.payload, now=now,
            exclude_event_id=event.id,
        ):
            outcome, reason = "skipped", "cooldown"
        elif not pairs:
            outcome, reason = "skipped", (
                "inherited_category_empty" if inherited_category else "missing_recipient"
            )
        else:
            payload = event.payload or {}
            content = payload.get("content") or payload.get("text") or rule.content
            delay = recipe.delay_seconds if recipe else 0
            extra = {"next_attempt_at": now + timedelta(seconds=delay)} if delay else {}
            for channel, recipient, new_key, _legacy_key in pending_pairs:
                operation = create_operation(
                    session,
                    recipient=recipient,
                    channel=channel,
                    content=content,
                    source_entity=event.entity_type,
                    source_id=event.entity_id,
                    idempotency_key=new_key,
                    event_id=event.id,
                    **extra,
                )
                session.add(AutomationExecution(
                    rule_id=rule.id,
                    event_id=event.id,
                    execution_key=new_key,
                    outcome="enqueued",
                    reason="matched",
                    operation_id=operation.id,
                ))
                record_audit(
                    session, actor="system", action="automation.evaluated",
                    entity="automation_rule", entity_id=str(rule.id),
                    after={
                        "event_id": event.id,
                        "outcome": "enqueued",
                        "reason": "matched",
                        "recipient": recipient,
                        "channel": channel,
                    },
                )
            outcome, reason = "enqueued", "matched"
            operation_created = True
        if operation_created:
            operation_rule_ids.append(rule.id)
        else:
            session.add(AutomationExecution(
                rule_id=rule.id,
                event_id=event.id,
                execution_key=base_execution_key,
                outcome=outcome,
                reason=reason,
                operation_id=None,
            ))
            audit_after = {"event_id": event.id, "outcome": outcome, "reason": reason}
            if inherited_category:
                audit_after["recipient_category"] = inherited_category
            record_audit(session, actor="system", action="automation.evaluated", entity="automation_rule", entity_id=str(rule.id), after=audit_after)
    session.flush()
    return operation_rule_ids
