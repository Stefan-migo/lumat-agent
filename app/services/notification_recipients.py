"""Global notification recipient store (Initiative 1 T1; S1, S2, S3, S5, S19).

Recipients are explicit admin configuration rows keyed by category, channel and
normalized value. Nothing is seeded or imported from the legacy `notify.owner_*`
settings, and no implicit fallback address is ever materialized. Every mutation
writes an append-only audit row with safe fields (category, channel, name,
normalized value) and the acting admin.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.models import NotificationRecipient
from app.services import recipient_contacts
from app.services.audit import record_audit

CATEGORY_EMERGENCIES = "emergencies"
CATEGORY_EMERGENCY_REMINDERS = "emergency_reminders"
CATEGORY_COSTS = "costs"
CATEGORY_OPERATIONAL = "operational"
CATEGORY_ORDER: tuple[str, ...] = (
    CATEGORY_EMERGENCIES,
    CATEGORY_EMERGENCY_REMINDERS,
    CATEGORY_COSTS,
    CATEGORY_OPERATIONAL,
)
CATEGORY_LABELS: dict[str, str] = {
    CATEGORY_EMERGENCIES: "Emergencias",
    CATEGORY_EMERGENCY_REMINDERS: "Recordatorios y escalamiento de emergencias",
    CATEGORY_COSTS: "Alertas de costos",
    CATEGORY_OPERATIONAL: "Alertas operativas",
}
CHANNELS: tuple[str, ...] = ("whatsapp", "email")
RECIPIENT_FIELDS: tuple[str, ...] = ("category", "name", "channel", "value")

AUDIT_ENTITY = "notification_recipient"
ACTION_CREATED = "notification_recipient.created"
ACTION_UPDATED = "notification_recipient.updated"
ACTION_DELETED = "notification_recipient.deleted"


class NotificationRecipientError(ValueError):
    """Base error for notification recipient operations."""


class NotificationRecipientValidationError(NotificationRecipientError):
    """Typed validation error mapped to HTTP 422 by the panel API."""

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        code: str = "invalid_recipient",
    ) -> None:
        super().__init__(message)
        self.field = field
        self.code = code


class NotificationRecipientDuplicate(NotificationRecipientValidationError):
    """Raised when the normalized (category, channel, value) already exists."""

    def __init__(self, message: str, *, field: str | None = "value") -> None:
        super().__init__(message, field=field, code="duplicate_recipient")


class NotificationRecipientNotFound(LookupError):
    """Raised when a recipient id does not exist."""


def validate_recipient_fields(
    category: Any, name: Any, channel: Any, value: Any
) -> dict[str, str]:
    """Validate one recipient and return its normalized field dict."""
    if not isinstance(category, str) or category not in CATEGORY_LABELS:
        raise NotificationRecipientValidationError(
            f"category must be one of {list(CATEGORY_ORDER)}",
            field="category",
            code="invalid_category",
        )
    if not isinstance(name, str) or not name.strip():
        raise NotificationRecipientValidationError(
            "name must be a non-empty string",
            field="name",
            code="invalid_name",
        )
    if not isinstance(channel, str) or channel not in CHANNELS:
        raise NotificationRecipientValidationError(
            f"channel must be one of {list(CHANNELS)}",
            field="channel",
            code="invalid_channel",
        )
    try:
        normalized_value = recipient_contacts.normalize_contact(channel, value)
    except ValueError as error:
        raise NotificationRecipientValidationError(
            str(error),
            field="value",
            code="invalid_value",
        ) from error
    return {
        "category": category,
        "name": name.strip(),
        "channel": channel,
        "value": normalized_value,
    }


def recipient_snapshot(recipient: NotificationRecipient) -> dict[str, Any]:
    """Safe public projection of a recipient row."""
    return {
        "id": recipient.id,
        "category": recipient.category,
        "name": recipient.name,
        "channel": recipient.channel,
        "value": recipient.value,
        "created_by": recipient.created_by,
        "updated_by": recipient.updated_by,
        "created_at": recipient.created_at.isoformat() if recipient.created_at else None,
        "updated_at": recipient.updated_at.isoformat() if recipient.updated_at else None,
    }


def _audit_snapshot(recipient: NotificationRecipient) -> dict[str, str]:
    return {
        "category": recipient.category,
        "channel": recipient.channel,
        "name": recipient.name,
        "value": recipient.value,
    }


def _duplicate_error(normalized: Mapping[str, str]) -> NotificationRecipientDuplicate:
    return NotificationRecipientDuplicate(
        "duplicate recipient for "
        f"{normalized['category']} {normalized['channel']}: {normalized['value']}"
    )


def list_by_category(session: Session) -> list[dict[str, Any]]:
    """List every category in fixed order, flagging empty ones as missing."""
    rows = list(
        session.scalars(
            select(NotificationRecipient).order_by(NotificationRecipient.id)
        ).all()
    )
    grouped: dict[str, list[NotificationRecipient]] = {key: [] for key in CATEGORY_ORDER}
    for row in rows:
        if row.category in grouped:
            grouped[row.category].append(row)
    return [
        {
            "category": category,
            "label": CATEGORY_LABELS[category],
            "missing": not grouped[category],
            "recipients": [recipient_snapshot(row) for row in grouped[category]],
        }
        for category in CATEGORY_ORDER
    ]


def get_recipient(session: Session, recipient_id: int) -> NotificationRecipient | None:
    return session.get(NotificationRecipient, recipient_id)


def create_recipient(
    session: Session,
    *,
    category: Any,
    name: Any,
    channel: Any,
    value: Any,
    actor: str,
) -> NotificationRecipient:
    return create_recipients(
        session,
        [
            {
                "category": category,
                "name": name,
                "channel": channel,
                "value": value,
            }
        ],
        actor=actor,
    )[0]


def create_recipients(
    session: Session,
    entries: Sequence[Any],
    *,
    actor: str,
) -> list[NotificationRecipient]:
    """Validate and create a batch atomically (duplicates inside payload rejected)."""
    if (
        isinstance(entries, (str, bytes))
        or not isinstance(entries, Sequence)
        or not entries
    ):
        raise NotificationRecipientValidationError(
            "recipients must be a non-empty list",
            field="recipients",
            code="invalid_recipients",
        )

    normalized_entries: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise NotificationRecipientValidationError(
                f"recipients[{index}] must be an object",
                field="recipients",
                code="invalid_recipients",
            )
        unknown = sorted(set(entry) - set(RECIPIENT_FIELDS))
        if unknown:
            raise NotificationRecipientValidationError(
                f"recipients[{index}] has unknown fields: {', '.join(unknown)}",
                field="recipients",
                code="invalid_recipients",
            )
        normalized = validate_recipient_fields(
            entry.get("category"),
            entry.get("name"),
            entry.get("channel"),
            entry.get("value"),
        )
        key = (normalized["category"], normalized["channel"], normalized["value"])
        if key in seen:
            raise _duplicate_error(normalized)
        seen.add(key)
        normalized_entries.append(normalized)

    existing = session.scalar(
        select(NotificationRecipient).where(
            tuple_(
                NotificationRecipient.category,
                NotificationRecipient.channel,
                NotificationRecipient.value,
            ).in_(list(seen))
        )
    )
    if existing is not None:
        raise _duplicate_error(
            {
                "category": existing.category,
                "channel": existing.channel,
                "value": existing.value,
            }
        )

    created: list[NotificationRecipient] = []
    for normalized in normalized_entries:
        recipient = NotificationRecipient(
            **normalized,
            created_by=actor,
            updated_by=actor,
        )
        session.add(recipient)
        session.flush()
        record_audit(
            session,
            actor=actor,
            action=ACTION_CREATED,
            entity=AUDIT_ENTITY,
            entity_id=str(recipient.id),
            after=_audit_snapshot(recipient),
        )
        created.append(recipient)
    return created


def update_recipient(
    session: Session,
    recipient_id: int,
    changes: Mapping[str, Any],
    *,
    actor: str,
) -> NotificationRecipient:
    recipient = session.get(NotificationRecipient, recipient_id)
    if recipient is None:
        raise NotificationRecipientNotFound("notification recipient not found")
    if not isinstance(changes, Mapping):
        raise NotificationRecipientValidationError(
            "recipient update must be an object",
            field=None,
            code="invalid_payload",
        )
    unknown = sorted(set(changes) - set(RECIPIENT_FIELDS))
    if unknown:
        raise NotificationRecipientValidationError(
            f"unknown fields: {', '.join(unknown)}",
            field="recipients",
            code="invalid_payload",
        )
    if not changes:
        raise NotificationRecipientValidationError(
            "at least one field is required",
            field=None,
            code="invalid_payload",
        )
    normalized = validate_recipient_fields(
        changes.get("category", recipient.category),
        changes.get("name", recipient.name),
        changes.get("channel", recipient.channel),
        changes.get("value", recipient.value),
    )
    duplicate = session.scalar(
        select(NotificationRecipient).where(
            tuple_(
                NotificationRecipient.category,
                NotificationRecipient.channel,
                NotificationRecipient.value,
            )
            == (
                normalized["category"],
                normalized["channel"],
                normalized["value"],
            ),
            NotificationRecipient.id != recipient.id,
        )
    )
    if duplicate is not None:
        raise _duplicate_error(normalized)

    before = _audit_snapshot(recipient)
    recipient.category = normalized["category"]
    recipient.name = normalized["name"]
    recipient.channel = normalized["channel"]
    recipient.value = normalized["value"]
    recipient.updated_by = actor
    session.flush()
    record_audit(
        session,
        actor=actor,
        action=ACTION_UPDATED,
        entity=AUDIT_ENTITY,
        entity_id=str(recipient.id),
        before=before,
        after=_audit_snapshot(recipient),
    )
    return recipient


def delete_recipient(
    session: Session,
    recipient_id: int,
    *,
    actor: str,
) -> NotificationRecipient:
    recipient = session.get(NotificationRecipient, recipient_id)
    if recipient is None:
        raise NotificationRecipientNotFound("notification recipient not found")
    before = _audit_snapshot(recipient)
    session.delete(recipient)
    session.flush()
    record_audit(
        session,
        actor=actor,
        action=ACTION_DELETED,
        entity=AUDIT_ENTITY,
        entity_id=str(recipient_id),
        before=before,
    )
    return recipient
