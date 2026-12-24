"""Global notification recipient store (Initiative 1 T1; S1, S2, S3, S5, S19).

Recipients are explicit admin configuration rows keyed by category, channel and
normalized value. Nothing is seeded or imported from the legacy `notify.owner_*`
settings, and no implicit fallback address is ever materialized. Every mutation
writes an append-only audit row with safe fields (category, channel, name,
normalized value) and the acting admin.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select, text, tuple_
from sqlalchemy.orm import Session

from app.models import AuditLog, NotificationRecipient
from app.services import recipient_contacts
from app.services.audit import record_audit
from app.services.settings import (
    DEFAULT_OWNER_EMAIL,
    DEFAULT_OWNER_WHATSAPP,
    get_setting,
    set_setting,
)

logger = logging.getLogger(__name__)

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

# T10 (S4/S6/S18): emergency reminders inherit the emergencies category, but
# each channel inherits independently. Explicit opt-out lives in the existing
# settings KV store so a panel toggle can disable inheritance per channel
# without adding a schema migration or treating other-channel rows as opt-out.
INHERITANCE_PARENTS: dict[str, str] = {
    CATEGORY_EMERGENCY_REMINDERS: CATEGORY_EMERGENCIES,
}
INHERITANCE_SETTING_KEY = "notification_recipients.inheritance"
# Serializes concurrent per-channel inheritance updates so one admin toggle
# cannot silently overwrite another channel's explicit decision.
INHERITANCE_LOCK_KEY = 832732

AUDIT_ENTITY = "notification_recipient"
ACTION_CREATED = "notification_recipient.created"
ACTION_UPDATED = "notification_recipient.updated"
ACTION_DELETED = "notification_recipient.deleted"
ACTION_MISSING = "notification_recipients.missing"
MISSING_AUDIT_WINDOW_MINUTES = 15
MONITOR_SNAPSHOT_FORMAT_VERSION = 1
LEGACY_SETTING_KEYS: dict[str, str] = {
    "email": "notify.owner_email",
    "whatsapp": "notify.owner_whatsapp",
}
LEGACY_DEFAULTS: dict[str, str] = {
    "email": DEFAULT_OWNER_EMAIL,
    "whatsapp": DEFAULT_OWNER_WHATSAPP,
}
# S5/S19: only categories that existed before the global recipient store have
# a legacy destination to transition from. Operational alerts are new in S17
# and never inherit notify.owner_*.
LEGACY_FALLBACK_CATEGORIES: frozenset[str] = frozenset(
    {CATEGORY_EMERGENCIES, CATEGORY_EMERGENCY_REMINDERS, CATEGORY_COSTS}
)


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


def _stored_inheritance(session: Session) -> dict[str, dict[str, bool]]:
    raw = get_setting(session, INHERITANCE_SETTING_KEY, default={})
    state: dict[str, dict[str, bool]] = {}
    for category in INHERITANCE_PARENTS:
        category_raw = raw.get(category) if isinstance(raw, Mapping) else None
        channels: dict[str, bool] = {}
        for channel in CHANNELS:
            value = (
                category_raw.get(channel)
                if isinstance(category_raw, Mapping)
                else None
            )
            channels[channel] = value if isinstance(value, bool) else True
        state[category] = channels
    return state


def get_inheritance_state(session: Session, category: str) -> dict[str, bool]:
    if category not in INHERITANCE_PARENTS:
        raise NotificationRecipientValidationError(
            f"category must be one of {list(INHERITANCE_PARENTS)}",
            field="category",
            code="invalid_category",
        )
    return _stored_inheritance(session)[category]


def inheritance_enabled(session: Session, category: str, channel: str) -> bool:
    if category not in INHERITANCE_PARENTS or channel not in CHANNELS:
        return True
    return _stored_inheritance(session)[category][channel]


def set_inheritance_enabled(
    session: Session,
    *,
    category: Any,
    channel: Any,
    enabled: Any,
    actor: str,
) -> dict[str, bool]:
    """Persist one explicit per-channel inheritance decision and audit it."""
    if not isinstance(category, str) or category not in INHERITANCE_PARENTS:
        raise NotificationRecipientValidationError(
            f"category must be one of {list(INHERITANCE_PARENTS)}",
            field="category",
            code="invalid_category",
        )
    if not isinstance(channel, str) or channel not in CHANNELS:
        raise NotificationRecipientValidationError(
            f"channel must be one of {list(CHANNELS)}",
            field="channel",
            code="invalid_channel",
        )
    if not isinstance(enabled, bool):
        raise NotificationRecipientValidationError(
            "enabled must be a boolean",
            field="enabled",
            code="invalid_payload",
        )
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": INHERITANCE_LOCK_KEY}
    )
    state = _stored_inheritance(session)
    state[category][channel] = enabled
    set_setting(session, INHERITANCE_SETTING_KEY, state, actor=actor)
    session.flush()
    return state[category]


def list_by_category(session: Session) -> list[dict[str, Any]]:
    """List every category with its effective per-channel configuration."""
    rows = list(
        session.scalars(
            select(NotificationRecipient).order_by(NotificationRecipient.id)
        ).all()
    )
    grouped: dict[str, list[NotificationRecipient]] = {key: [] for key in CATEGORY_ORDER}
    for row in rows:
        if row.category in grouped:
            grouped[row.category].append(row)
    listed: list[dict[str, Any]] = []
    for category in CATEGORY_ORDER:
        effective: dict[str, dict[str, Any]] = {}
        for channel in CHANNELS:
            resolved_rows, source = _resolve_channel_rows(session, category, channel)
            effective[channel] = {
                "channel": channel,
                "configured": bool(resolved_rows),
                "missing": not resolved_rows,
                "source": source,
                "recipients": resolved_rows,
            }
        inheritance: dict[str, Any] | None = None
        if category in INHERITANCE_PARENTS:
            parent = INHERITANCE_PARENTS[category]
            inheritance = {
                "category": parent,
                "label": CATEGORY_LABELS[parent],
                "channels": get_inheritance_state(session, category),
            }
        listed.append(
            {
                "category": category,
                "label": CATEGORY_LABELS[category],
                # Historical flag kept as own-category presence; effective per
                # channel availability is reported under `effective`.
                "missing": not grouped[category],
                "recipients": [recipient_snapshot(row) for row in grouped[category]],
                "effective": effective,
                "inheritance": inheritance,
            }
        )
    return listed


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
    write_monitor_snapshot(session)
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
    write_monitor_snapshot(session)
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
    write_monitor_snapshot(session)
    return recipient


# ---------------------------------------------------------------------------
# T2 — resolution, legacy transition, missing audit and monitor snapshot.
# ---------------------------------------------------------------------------


def normalize_legacy_destination(channel: str, value: Any) -> str | None:
    """Return the normalized legacy destination or None when unusable.

    S19: the shipped default (``emergencias@lumat.cl`` / empty WhatsApp) is
    never a destination, and invalid or empty values are rejected silently.
    """
    if channel not in LEGACY_SETTING_KEYS:
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        normalized = recipient_contacts.normalize_contact(channel, value)
    except ValueError:
        return None
    default = LEGACY_DEFAULTS.get(channel, "")
    if default:
        try:
            normalized_default = recipient_contacts.normalize_contact(channel, default)
        except ValueError:
            normalized_default = default
        if normalized == normalized_default:
            return None
    elif normalized == default:
        return None
    return normalized


def _category_rows(
    session: Session, category: str, channel: str | None
) -> list[dict[str, str]]:
    statement = select(NotificationRecipient).where(
        NotificationRecipient.category == category
    )
    if channel is not None:
        statement = statement.where(NotificationRecipient.channel == channel)
    rows = session.scalars(statement.order_by(NotificationRecipient.id)).all()
    resolved: list[dict[str, str]] = []
    for row in rows:
        try:
            normalized = recipient_contacts.normalize_contact(row.channel, row.value)
        except ValueError:
            logger.warning(
                "ignoring invalid stored notification recipient %s (%s)",
                row.id,
                row.channel,
            )
            continue
        resolved.append(
            {
                "category": row.category,
                "name": row.name,
                "channel": row.channel,
                "value": normalized,
            }
        )
    return resolved


def _legacy_rows(
    session: Session, category: str, channel: str | None
) -> list[dict[str, str]]:
    channels = (channel,) if channel is not None else CHANNELS
    resolved: list[dict[str, str]] = []
    for current_channel in channels:
        raw = get_setting(
            session,
            LEGACY_SETTING_KEYS[current_channel],
            default=LEGACY_DEFAULTS[current_channel],
        )
        normalized = normalize_legacy_destination(current_channel, raw)
        if normalized is None:
            continue
        resolved.append(
            {
                "category": category,
                "name": "Legacy owner",
                "channel": current_channel,
                "value": normalized,
            }
        )
    return resolved


def _record_missing_category(
    session: Session, category: str, channel: str | None
) -> None:
    """Audit one missing-category incident per category and 15-minute window."""
    window_start = datetime.now(timezone.utc) - timedelta(
        minutes=MISSING_AUDIT_WINDOW_MINUTES
    )
    existing = session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == ACTION_MISSING,
            AuditLog.entity == AUDIT_ENTITY,
            AuditLog.entity_id == category,
            AuditLog.created_at >= window_start,
        )
        .limit(1)
    )
    if existing is not None:
        return
    record_audit(
        session,
        actor="system",
        action=ACTION_MISSING,
        entity=AUDIT_ENTITY,
        entity_id=category,
        after={"category": category, "channel": channel},
    )
    session.flush()


def _resolve_channel_rows(
    session: Session, category: str, channel: str
) -> tuple[list[dict[str, str]], str]:
    """Resolve one category/channel independently and report its source."""
    own = _category_rows(session, category, channel)
    if own:
        return own, "own"
    if category in INHERITANCE_PARENTS:
        # T10: explicit opt-out wins and blocks every fallback for this channel.
        if not inheritance_enabled(session, category, channel):
            return [], "none"
        inherited = _category_rows(session, INHERITANCE_PARENTS[category], channel)
        if inherited:
            return inherited, "inherited"
    if category in LEGACY_FALLBACK_CATEGORIES:
        legacy = _legacy_rows(session, category, channel)
        if legacy:
            return legacy, "legacy"
    return [], "none"


def resolve_recipients(
    session: Session, category: str, channel: str | None = None
) -> list[dict[str, str]]:
    """Resolve the normalized recipients of one global category.

    Resolution is per channel (T10): explicit rows of the category for that
    channel; for emergency reminders, the emergencies category for the same
    channel unless inheritance was explicitly deactivated (S4); for legacy
    categories, only an explicitly configured, valid, non-default legacy
    destination (S19). When a channel resolves empty, an audit incident is
    recorded (deduped per category/window) and an empty list is returned — never
    an exception (S6).
    """
    if category not in CATEGORY_LABELS:
        raise ValueError(f"unknown notification recipient category: {category}")
    if channel is not None and channel not in CHANNELS:
        raise ValueError(f"unsupported notification channel: {channel}")

    channels = [channel] if channel is not None else list(CHANNELS)
    resolved: list[dict[str, str]] = []
    for current_channel in channels:
        rows, _source = _resolve_channel_rows(session, category, current_channel)
        if rows:
            resolved.extend(rows)
        else:
            _record_missing_category(session, category, current_channel)
    return resolved


def format_monitor_snapshot(
    recipients: Sequence[Mapping[str, str]],
    *,
    generated_at: datetime | None = None,
) -> str:
    """Render the flat, jq-free monitor snapshot (S16).

    The header carries a format version and UTC generation timestamp. Each
    recipient is one tab-separated ``channel<TAB>value`` line. The external
    monitor sends SMTP only, so only ``email`` entries are usable by it.
    """
    generated = (generated_at or datetime.now(timezone.utc)).astimezone(
        timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        f"# lumat-ops-recipients format_version: {MONITOR_SNAPSHOT_FORMAT_VERSION}",
        f"# generated_at: {generated}",
        "# note: the external monitor sends SMTP only; email entries are usable",
    ]
    for recipient in recipients:
        lines.append(f"{recipient['channel']}\t{recipient['value']}")
    return "\n".join(lines) + "\n"


def _snapshot_path() -> str:
    try:
        from app.config import get_settings

        return (get_settings().ops_recipients_snapshot_path or "").strip()
    except Exception:
        return ""


def write_monitor_snapshot(session: Session) -> bool:
    """Atomically write the operational-category snapshot (S16).

    Disabled when OPS_RECIPIENTS_SNAPSHOT_PATH is empty. Writes via a temp file
    in the target directory plus os.replace so the monitor never reads a
    partial file. Returns True when a snapshot was written.
    """
    raw_path = _snapshot_path()
    if not raw_path:
        return False
    recipients = _category_rows(session, CATEGORY_OPERATIONAL, None)
    recipients.sort(key=lambda item: (item["channel"], item["value"]))
    content = format_monitor_snapshot(recipients)
    target = Path(raw_path)
    temp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
        temp_name = None
    except OSError:
        logger.warning("monitor recipient snapshot write failed", exc_info=True)
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        return False
    return True
