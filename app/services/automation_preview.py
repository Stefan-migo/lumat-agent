"""Read-only preview of the sends an installation would enqueue if activated now.

`preview_pending` answers the panel's "what would be sent if I activated this
now" question without writing anything: no domain events, no automation
executions, no notification operations and no audit rows.

Occurrences come from the same read-only generator the real cycle uses
(`app.services.time_triggers.due_occurrences`), and the outcome classification
reuses the real recipient and cooldown resolution (`app.services.automation`),
so the preview never re-implements the window, dedupe or policy rules.

Only time-driven recipes (`offset` / `schedule`) produce due occurrences; an
event-driven recipe reacts to events instead, so its preview is an empty list
with `trigger_kind="event"`.

Eligibility floor mirrors the floor the real cycle would apply at `now`:

* enabled installation -> `last_activation(installation)`, exactly the floor the
  next `evaluate_time_triggers` cycle applies, so the preview equals the next
  cycle's due set;
* inactive installation -> `now`, the `activated_at` that `set_enabled(True)`
  stamps at this instant (S4/S14: activating never recovers due occurrences
  older than the activation). Nothing historical is promised, and when the
  installation is actually enabled at (or after) the previewed instant the real
  cycle enqueues the same set.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AutomationInstallation, AutomationRule, DomainEvent
from app.services.automation import cooldown_blocks, resolve_recipients
from app.services.recipes import (
    RECIPIENT_SOURCE_GLOBAL,
    active_channels,
    get_recipe,
    recipient_source_and_category,
    uses_multichannel_configuration,
)
from app.services.time_triggers import due_occurrences, last_activation


def preview_floor(installation: AutomationInstallation, now: datetime) -> datetime:
    """The eligibility floor the next cycle would apply at `now`."""
    if installation.enabled and installation.removed_at is None:
        return last_activation(installation)
    return now


def _outcome(
    session: Session,
    *,
    rule: AutomationRule | None,
    recipe,
    occurrence,
    recipient: str | None,
    now: datetime,
    missing_reason: str = "missing_recipient",
) -> tuple[str, str | None]:
    """Classify one due occurrence exactly as the real path would treat it."""
    if not recipient:
        return "skip", missing_reason
    already_emitted = session.scalar(
        select(DomainEvent.id).where(DomainEvent.dedupe_key == occurrence.dedupe_key).limit(1)
    )
    if already_emitted is not None:
        # publish_event is a no-op for a taken dedupe key: any delivery belongs
        # to the event that already exists.
        return "skip", "already_emitted"
    if rule is not None and cooldown_blocks(
        session,
        rule=rule,
        recipe=recipe,
        entity_type=occurrence.entity_type,
        entity_id=occurrence.entity_id,
        payload=occurrence.payload,
        now=now,
    ):
        return "skip", "cooldown"
    return "enqueue", None


def preview_pending(
    session: Session,
    installation: AutomationInstallation,
    now: datetime | None = None,
) -> dict:
    """Return what WOULD be enqueued for `installation` if enabled at this instant.

    Strictly read-only: only SELECTs, no flush, no add, no audit.
    """
    moment = now or datetime.now(timezone.utc)
    floor = preview_floor(installation, moment)
    recipe = get_recipe(installation.recipe_id)
    rule = session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation.id)
    )
    items: list[dict] = []
    parameters = installation.parameters or {}
    source, category = recipient_source_and_category(parameters)
    inherited_category = (
        category if recipe is not None and recipe.recipient_target == "admin" and source == RECIPIENT_SOURCE_GLOBAL else None
    )
    missing_reason = "inherited_category_empty" if inherited_category else "missing_recipient"
    if recipe is not None:
        channels = active_channels(
            installation.parameters or {},
            fallback_channel=rule.channel if rule is not None else None,
        )
        if not channels:
            channels = [rule.channel if rule is not None else None]
        for occurrence in due_occurrences(session, installation, recipe, moment, floor=floor):
            payload = occurrence.payload or {}
            for channel in channels:
                recipients = resolve_recipients(
                    session,
                    recipient_target=recipe.recipient_target,
                    channel=channel,
                    payload=payload,
                    parameters=installation.parameters,
                    record_missing=False,
                )
                if recipe.trigger_kind == "schedule" and payload.get("recipient"):
                    # Scheduled summaries already yield one recipient-scoped
                    # occurrence per destination (S22); only keep it while the
                    # recipient is still configured for this channel.
                    pinned = payload["recipient"]
                    recipients = [pinned] if pinned in recipients else []
                for recipient in (recipients or [None]):
                    outcome, reason = _outcome(
                        session,
                        rule=rule,
                        recipe=recipe,
                        occurrence=occurrence,
                        recipient=recipient,
                        now=moment,
                        missing_reason=missing_reason,
                    )
                    item = {
                        "event_type": recipe.event_type,
                        "entity_type": occurrence.entity_type,
                        "entity_id": occurrence.entity_id,
                        "dedupe_key": occurrence.dedupe_key,
                        "recipient": recipient,
                        "customer_id": payload.get("customer_id"),
                        "appointment_id": payload.get("appointment_id"),
                        "due_at": occurrence.due_at.isoformat() if occurrence.due_at else None,
                        "outcome": outcome,
                        "reason": reason,
                    }
                    if uses_multichannel_configuration(installation.parameters or {}):
                        item["channel"] = channel
                    items.append(item)
    enqueue = sum(1 for item in items if item["outcome"] == "enqueue")
    return {
        "installation_id": installation.id,
        "recipe_id": installation.recipe_id,
        "trigger_kind": recipe.trigger_kind if recipe is not None else None,
        "enabled": installation.enabled,
        "generated_at": moment.isoformat(),
        "eligibility_floor": floor.isoformat(),
        "items": items,
        "summary": {"total": len(items), "enqueue": enqueue, "skip": len(items) - enqueue},
    }
