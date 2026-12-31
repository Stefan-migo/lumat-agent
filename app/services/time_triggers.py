"""Publish due occurrences for installed time-offset automation recipes.

`due_occurrences` is the single read-only rule source shared by the real
publish path (`evaluate_time_triggers`) and the panel preview
(`app.services.automation_preview`): the preview must never re-implement the
window rules.
"""

from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Appointment, AppointmentStatus, AutomationInstallation, Customer,
)
from app.services.events import publish_event
from app.services.recipes import (
    RecipeDefinition,
    active_channels,
    get_recipe,
    recipient_parameter_key,
)
from app.services.schedule_time import resolve_local_instant
from app.services.settings import get_hours_timezone

logger = logging.getLogger(__name__)

try:
    from dateutil.relativedelta import relativedelta
except ImportError:
    relativedelta = None


@dataclass(frozen=True)
class DueOccurrence:
    entity_type: str
    entity_id: str
    payload: dict
    dedupe_key: str
    due_at: datetime | None = None


def _add_months(value: datetime, months: int) -> datetime:
    """Add calendar months, clamping to the destination month's last day."""
    month_index = value.year * 12 + value.month - 1 + months
    year, month = divmod(month_index, 12)
    month += 1
    return value.replace(year=year, month=month, day=min(value.day, monthrange(year, month)[1]))


def _shift(value: datetime, *, days: int = 0, months: int = 0) -> datetime:
    if months and relativedelta is not None:
        return value + relativedelta(months=months)
    return _add_months(value, months) if months else value + timedelta(days=days)


def _recipient(customer: Customer, parameters: dict) -> str | None:
    value = customer.email if parameters.get("channel") == "email" else customer.phone_e164
    return value or None


def _customer_payload(recipient: str | None, **values) -> dict:
    """Occurrence payload, omitting an absent recipient (keeps published shape stable)."""
    payload = dict(values)
    if recipient:
        payload["recipient"] = recipient
    return payload


def last_activation(installation: AutomationInstallation) -> datetime:
    """The floor for eligibility: the last manual activation, else creation."""
    return installation.activated_at or installation.created_at


def _review_due(session: Session, installation: AutomationInstallation, recipe: RecipeDefinition, now: datetime, floor: datetime):
    parameters = recipe.validate_parameters(installation.parameters or {}, require_recipients=False)
    offset = parameters["days_after"]
    lower = _shift(floor, days=-offset)
    upper = _shift(now, days=-offset)
    rows = session.execute(
        select(Appointment, Customer)
        .join(Customer, Customer.id == Appointment.customer_id)
        .where(
            Appointment.status == AppointmentStatus.COMPLETED,
            Appointment.ends_at >= lower,
            Appointment.ends_at <= upper,
            Customer.archived_at.is_(None),
        )
    )
    for appointment, customer in rows:
        recipient = _recipient(customer, parameters)
        yield DueOccurrence(
            "appointment", str(appointment.id),
            _customer_payload(recipient, customer_id=customer.id, appointment_id=appointment.id),
            f"appointment:{appointment.id}:review",
            _shift(appointment.ends_at, days=offset),
        )


def _maintenance_due(session: Session, installation: AutomationInstallation, recipe: RecipeDefinition, now: datetime, floor: datetime):
    parameters = recipe.validate_parameters(installation.parameters or {}, require_recipients=False)
    offset = parameters["months"]
    latest = (
        select(Appointment.customer_id.label("customer_id"), func.max(Appointment.ends_at).label("ends_at"))
        .where(Appointment.status == AppointmentStatus.COMPLETED)
        .group_by(Appointment.customer_id)
        .subquery()
    )
    rows = session.execute(
        select(latest.c.customer_id, latest.c.ends_at, Customer)
        .join(Customer, Customer.id == latest.c.customer_id)
        .where(
            latest.c.ends_at >= _shift(floor, months=-offset),
            Customer.archived_at.is_(None),
        )
    )
    for customer_id, last_ends_at, customer in rows:
        due_at = _shift(last_ends_at, months=offset)
        recipient = _recipient(customer, parameters)
        if due_at <= now:
            yield DueOccurrence(
                "customer", str(customer_id),
                _customer_payload(recipient, customer_id=customer_id),
                f"customer:{customer_id}:maintenance:{last_ends_at.date().isoformat()}",
                due_at,
            )


def _reminder_due(session: Session, installation: AutomationInstallation, recipe: RecipeDefinition, now: datetime, floor: datetime):
    parameters = recipe.validate_parameters(installation.parameters or {}, require_recipients=False)
    horizon = now + timedelta(hours=24)
    rows = session.execute(
        select(Appointment, Customer)
        .join(Customer, Customer.id == Appointment.customer_id)
        .where(
            Appointment.status == AppointmentStatus.BOOKED,
            Appointment.starts_at > now,
            Appointment.starts_at <= horizon,
            Appointment.created_at <= Appointment.starts_at - timedelta(hours=24),
            Appointment.starts_at >= floor + timedelta(hours=24),
            Customer.archived_at.is_(None),
        )
    )
    for appointment, customer in rows:
        recipient = _recipient(customer, parameters)
        yield DueOccurrence(
            "appointment", str(appointment.id),
            _customer_payload(recipient, customer_id=customer.id, appointment_id=appointment.id),
            f"appointment:{appointment.id}:reminder:{appointment.starts_at.isoformat()}",
            appointment.starts_at - timedelta(hours=24),
        )


def _summary_due(session: Session, installation: AutomationInstallation, recipe: RecipeDefinition, now: datetime, floor: datetime):
    parameters = recipe.validate_parameters(installation.parameters or {}, require_recipients=False)
    period = "daily" if recipe.recipe_id == "admin_daily_summary" else "weekly"
    tz = ZoneInfo(get_hours_timezone(session))
    local_now = now.astimezone(tz)
    hour, minute = map(int, parameters["time"].split(":"))
    if period == "daily":
        due_date = local_now.date()
        base_key = f"schedule:{recipe.recipe_id}:{due_date.isoformat()}"
    else:
        iso = local_now.isocalendar()
        due_date = local_now.date() - timedelta(days=iso.weekday - parameters["weekday"])
        base_key = f"schedule:{recipe.recipe_id}:W{iso.year}-{iso.week:02d}"
    due = resolve_local_instant(due_date, time(hour, minute), tz)
    if now.astimezone(timezone.utc) < due or due < floor:
        return
    from app.ops.daily_summary import build_digest

    content = build_digest(session, period=period, now=now)
    recipients: list[str] = []
    seen_recipients: set[str] = set()
    for channel in active_channels(parameters, fallback_channel=parameters.get("channel")):
        recipient_key = recipient_parameter_key(channel)
        values = parameters.get(recipient_key) if recipient_key else None
        if not isinstance(values, list):
            continue
        for recipient in values:
            if recipient not in seen_recipients:
                seen_recipients.add(recipient)
                recipients.append(recipient)
    if not recipients:
        # Legacy incomplete admin configuration: emit one occurrence so the
        # evaluation records `missing_recipient` without inventing a recipient.
        yield DueOccurrence("summary", recipe.recipe_id, {"content": content}, base_key, due)
        return
    # S22: one summary per period AND recipient, so the period dedupe key
    # includes the destination and a fan-out recipient is never collapsed into
    # another recipient's occurrence.
    for recipient in recipients:
        yield DueOccurrence(
            "summary",
            recipe.recipe_id,
            {"content": content, "recipient": recipient},
            f"{base_key}:{recipient}",
            due,
        )


_EVALUATORS = {
    "appointment_review_request": _review_due,
    "customer_maintenance": _maintenance_due,
    "appointment_reminder": _reminder_due,
    "admin_daily_summary": _summary_due,
    "admin_weekly_summary": _summary_due,
}


def due_occurrences(
    session: Session,
    installation: AutomationInstallation,
    recipe: RecipeDefinition,
    now: datetime,
    *,
    floor: datetime | None = None,
) -> Iterator[DueOccurrence]:
    """Read-only generator of the occurrences due at `now` on or after `floor`.

    `floor` defaults to `last_activation` (the real publish path); the preview
    passes the activation instant it is simulating. Occurrences whose customer
    contact is missing are still yielded so the preview can report them; the
    publish path drops them before creating an event.
    """
    evaluator = _EVALUATORS.get(installation.recipe_id)
    if evaluator is None:
        return
    boundary = last_activation(installation) if floor is None else floor
    yield from evaluator(session, installation, recipe, now, boundary)


def evaluate_time_triggers(session: Session, now: datetime) -> int:
    """Publish due offset occurrences; publish_event owns deduplication by key."""
    count = 0
    installations = session.scalars(
        select(AutomationInstallation).where(AutomationInstallation.enabled.is_(True), AutomationInstallation.removed_at.is_(None)).with_for_update()
    )
    for installation in installations:
        try:
            recipe = get_recipe(installation.recipe_id)
            if recipe is None:
                continue
            for occurrence in due_occurrences(session, installation, recipe, now):
                if recipe.recipient_target == "customer" and not occurrence.payload.get("recipient"):
                    continue
                publish_event(
                    session, event_type=recipe.event_type, entity_type=occurrence.entity_type,
                    entity_id=occurrence.entity_id, payload=occurrence.payload,
                    dedupe_key=occurrence.dedupe_key,
                )
                count += 1
        except Exception:
            logger.exception("Failed to evaluate time-trigger installation %s", installation.id)
    return count
