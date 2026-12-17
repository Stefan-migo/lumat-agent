"""Meta WhatsApp template snapshot, bindings and local registry bridge (S1/S7/S8).

Two independent artefacts are kept apart on purpose:

- `meta_templates` is a re-constructible cache of what the WABA currently holds,
  read-only via the Graph API (`fetch_meta_templates` / `sync_meta_templates`).
- `notification_template_versions` is the local policy registry; an explicit
  `register_local_template` derives one approved row from an APPROVED snapshot
  entry for bindings that have a local event.

The binding catalog encodes S1 so the panel state can point every expected Meta
template at its event, setting key, consumer, positional parameters and renderer.
Errors never include the access token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import MetaTemplate, NotificationTemplateVersion
from app.services.audit import record_audit
from app.services.send import META_API_VERSION
from app.services.templates import publish

META_GRAPH_URL = "https://graph.facebook.com/{version}/{waba_id}/message_templates"
META_TEMPLATE_FIELDS = "id,name,status,language,category,components,rejected_reason"
META_TEMPLATES_TIMEOUT_SECONDS = 30.0
DEFAULT_CHANNEL = "whatsapp"
DEFAULT_LOCALE = "es"

_PLACEHOLDER = re.compile(r"\{\{(\d+)\}\}")


class MetaTemplatesError(Exception):
    """Read-only Meta template access failed (clear message, never the token)."""


class MetaTemplateNotFound(MetaTemplatesError):
    """Register-local was asked for a template name that does not exist."""


class MetaTemplateValidationError(ValueError):
    """The Meta snapshot cannot be registered locally yet."""


@dataclass(frozen=True)
class MetaTemplateBinding:
    meta_name: str
    event: str | None
    setting_key: str | None
    consumer: str | None
    parameters: tuple[str, ...]
    renderer: bool


META_TEMPLATE_CATALOG: dict[str, MetaTemplateBinding] = {
    binding.meta_name: binding
    for binding in (
        MetaTemplateBinding(
            "appointment_confirmation",
            "appointment.confirmation",
            "notify.confirmation_template_name",
            "appointment_confirmation",
            ("fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "appointment_cancellation",
            "appointment.cancellation",
            "notify.cancellation_template_name",
            "appointment_cancellation",
            ("fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "appointment_no_show",
            "appointment.no_show",
            "notify.no_show_template_name",
            "appointment_no_show",
            ("nombre", "fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "appointment_review_request",
            "appointment.review_request",
            "notify.review_request_template_name",
            "appointment_review_request",
            ("nombre", "fecha"),
            True,
        ),
        MetaTemplateBinding(
            "customer_maintenance",
            "customer.maintenance",
            "notify.maintenance_template_name",
            "customer_maintenance",
            ("nombre",),
            True,
        ),
        MetaTemplateBinding(
            "appointment_reminder_24h",
            "appointment.reminder.24h",
            "notify.reminder_template_name",
            "appointment_reminder",
            ("fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "appointment_followup",
            "appointment.followup.completed",
            "notify.followup_template_name",
            "appointment_followup",
            ("nombre", "fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "appointment_followup_no_show",
            "appointment.followup.no_show",
            "notify.followup_no_show_template_name",
            "appointment_followup_no_show",
            ("nombre", "fecha", "hora"),
            True,
        ),
        MetaTemplateBinding(
            "en_route",
            None,
            "notify.en_route_template_name",
            "visit_actions",
            ("nombre", "tecnico", "fecha", "hora"),
            False,
        ),
        MetaTemplateBinding(
            "arrived",
            None,
            "notify.arrived_template_name",
            "visit_actions",
            ("nombre", "tecnico", "fecha", "hora"),
            False,
        ),
        MetaTemplateBinding(
            "appointment_rescheduled",
            None,
            None,
            "retired",
            ("fecha", "hora"),
            False,
        ),
        MetaTemplateBinding(
            "case_new_request",
            "case.new_request",
            "notify.case_new_request_template_name",
            "case_new_request",
            ("nombre", "telefono"),
            True,
        ),
        MetaTemplateBinding(
            "emergency_alert",
            None,
            None,
            "emergency",
            ("nombre", "telefono", "ubicacion", "contexto"),
            False,
        ),
    )
}


def templates_url(waba_id: str) -> str:
    """Read-only Graph URL for the WABA's message templates."""
    return (
        f"{META_GRAPH_URL.format(version=META_API_VERSION, waba_id=waba_id)}"
        f"?fields={META_TEMPLATE_FIELDS}&limit=100"
    )


def _scrub(text: str, token: str | None) -> str:
    if token:
        text = text.replace(token, "***")
    return text


def _component_text(components: list | None, component_type: str) -> str | None:
    for component in components or []:
        if isinstance(component, dict) and str(component.get("type", "")).upper() == component_type:
            text = component.get("text")
            return str(text) if text is not None else ""
    return None


def _parse_rejected_reason(value) -> str | None:
    if value is None:
        return None
    text = str(value)
    if text in ("", "NONE", "none"):
        return None
    return text


def _parse_templates(payload: object) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise MetaTemplatesError("Meta template sync response is missing the data list")
    templates: list[dict] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            raise MetaTemplatesError("Meta template sync returned an unexpected item")
        for key in ("id", "name", "status", "language", "category"):
            if item.get(key) in (None, ""):
                raise MetaTemplatesError(f"Meta template item is missing required field {key}")
        body = _component_text(item.get("components"), "BODY") or ""
        variable_count = len({int(number) for number in _PLACEHOLDER.findall(body)})
        templates.append(
            {
                "name": str(item["name"]),
                "language": str(item["language"]),
                "category": str(item["category"]),
                "status": str(item["status"]),
                "meta_template_id": str(item["id"]),
                "rejected_reason": _parse_rejected_reason(item.get("rejected_reason")),
                "header": _component_text(item.get("components"), "HEADER"),
                "body": body,
                "variable_count": variable_count,
            }
        )
    return templates


def fetch_meta_templates() -> list[dict]:
    """Read the WABA's templates (read-only GET, 30 s timeout, Bearer token)."""
    settings = get_settings()
    waba_id = settings.meta_waba_id
    token = settings.meta_templates_access_token
    if not waba_id or not token:
        raise MetaTemplatesError(
            "META_WABA_ID and META_TEMPLATES_ACCESS_TOKEN are required to read Meta templates"
        )
    try:
        response = httpx.get(
            templates_url(waba_id),
            headers={"Authorization": f"Bearer {token}"},
            timeout=META_TEMPLATES_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        detail = _scrub(
            f"Meta template sync failed with HTTP {exc.response.status_code}: "
            f"{exc.response.text[:500]}",
            token,
        )
        raise MetaTemplatesError(detail) from exc
    except httpx.HTTPError as exc:
        raise MetaTemplatesError(_scrub(f"Meta template sync failed: {exc}", token)) from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise MetaTemplatesError("Meta template sync returned invalid JSON") from exc
    return _parse_templates(payload)


def sync_meta_templates(session: Session, *, actor: str = "system") -> list[MetaTemplate]:
    """Upsert the fetched snapshot, delete absent rows, and audit the batch."""
    fetched = fetch_meta_templates()
    synced_at = datetime.now(timezone.utc)
    existing = {row.name: row for row in session.scalars(select(MetaTemplate)).all()}
    fetched_names: set[str] = set()
    created = updated = 0
    for item in fetched:
        name = item["name"]
        fetched_names.add(name)
        row = existing.get(name)
        if row is None:
            row = MetaTemplate(name=name)
            session.add(row)
            created += 1
        else:
            updated += 1
        row.language = item["language"]
        row.category = item["category"]
        row.status = item["status"]
        row.meta_template_id = item["meta_template_id"]
        row.rejected_reason = item["rejected_reason"]
        row.header = item["header"]
        row.body = item["body"]
        row.variable_count = item["variable_count"]
        row.last_synced_at = synced_at
    deleted = 0
    for name, row in existing.items():
        if name not in fetched_names:
            session.delete(row)
            deleted += 1
    session.flush()
    record_audit(
        session,
        actor=actor,
        action="meta_templates.synced",
        entity="meta_template",
        after={
            "created": created,
            "updated": updated,
            "deleted": deleted,
            "total": len(fetched_names),
            "synced_at": synced_at.isoformat(),
        },
    )
    session.flush()
    return list(session.scalars(select(MetaTemplate).order_by(MetaTemplate.name)).all())


def registry_status(session: Session, event: str | None) -> dict:
    """Latest local WhatsApp/es NotificationTemplateVersion for one event."""
    if not event:
        return {"present": False, "approved": False, "version": None, "id": None}
    row = session.scalar(
        select(NotificationTemplateVersion)
        .where(
            NotificationTemplateVersion.event == event,
            NotificationTemplateVersion.channel == DEFAULT_CHANNEL,
            NotificationTemplateVersion.locale == DEFAULT_LOCALE,
        )
        .order_by(
            NotificationTemplateVersion.version.desc(),
            NotificationTemplateVersion.id.desc(),
        )
        .limit(1)
    )
    if row is None:
        return {"present": False, "approved": False, "version": None, "id": None}
    return {
        "present": True,
        "approved": bool(row.approved),
        "version": row.version,
        "id": row.id,
    }


def _empty_snapshot(name: str) -> dict:
    return {
        "id": None,
        "name": name,
        "language": None,
        "category": None,
        "status": None,
        "meta_template_id": None,
        "rejected_reason": None,
        "header": None,
        "body": None,
        "variable_count": None,
        "last_synced_at": None,
        "created_at": None,
        "updated_at": None,
    }


def templates_state(session: Session) -> dict:
    """Merged view of catalog bindings, snapshot rows and local registry status."""
    from app.panel.api.serializers import to_meta_template_dict

    rows = list(session.scalars(select(MetaTemplate).order_by(MetaTemplate.name)).all())
    row_by_name = {row.name: row for row in rows}
    entries: list[dict] = []
    for binding in META_TEMPLATE_CATALOG.values():
        row = row_by_name.get(binding.meta_name)
        snapshot = to_meta_template_dict(row) if row is not None else _empty_snapshot(binding.meta_name)
        entries.append(
            {
                **snapshot,
                "missing": row is None,
                "extra": False,
                "event": binding.event,
                "setting_key": binding.setting_key,
                "consumer": binding.consumer,
                "parameters": list(binding.parameters),
                "renderer": binding.renderer,
                "registry": registry_status(session, binding.event),
            }
        )
    for row in rows:
        if row.name in META_TEMPLATE_CATALOG:
            continue
        entries.append(
            {
                **to_meta_template_dict(row),
                "missing": False,
                "extra": True,
                "event": None,
                "setting_key": None,
                "consumer": None,
                "parameters": [],
                "renderer": False,
                "registry": registry_status(session, None),
            }
        )
    last_synced = max(
        (row.last_synced_at for row in rows if row.last_synced_at is not None),
        default=None,
    )
    return {
        "templates": entries,
        "last_synced_at": last_synced.isoformat() if last_synced is not None else None,
    }


def _render_local_content(row: MetaTemplate, binding: MetaTemplateBinding) -> str:
    body = row.body or ""
    indices = [int(number) for number in _PLACEHOLDER.findall(body)]
    expected = list(range(1, len(binding.parameters) + 1))
    if sorted(set(indices)) != expected:
        raise MetaTemplateValidationError(
            f"meta template {binding.meta_name} placeholders {sorted(set(indices))} "
            f"do not match parameters {list(binding.parameters)}"
        )
    names = {str(index): parameter for index, parameter in enumerate(binding.parameters, start=1)}
    return _PLACEHOLDER.sub(lambda match: "{" + names[match.group(1)] + "}", body)


def register_local_template(
    session: Session, meta_name: str, created_by: str
) -> NotificationTemplateVersion:
    """Publish (idempotently) the local registry row for an APPROVED snapshot entry."""
    row = session.scalar(select(MetaTemplate).where(MetaTemplate.name == meta_name))
    binding = META_TEMPLATE_CATALOG.get(meta_name)
    if binding is None:
        if row is None:
            raise MetaTemplateNotFound(f"unknown meta template: {meta_name}")
        raise MetaTemplateValidationError(f"meta template {meta_name} has no local registry binding")
    if binding.event is None:
        raise MetaTemplateValidationError(f"meta template {meta_name} has no local registry event")
    if row is None:
        raise MetaTemplateValidationError(
            f"meta template {meta_name} is missing from the Meta snapshot; sync first"
        )
    if row.status != "APPROVED":
        raise MetaTemplateValidationError(
            f"meta template {meta_name} is not APPROVED in Meta (status: {row.status})"
        )
    latest = session.scalar(
        select(NotificationTemplateVersion)
        .where(
            NotificationTemplateVersion.event == binding.event,
            NotificationTemplateVersion.channel == DEFAULT_CHANNEL,
            NotificationTemplateVersion.locale == DEFAULT_LOCALE,
        )
        .order_by(
            NotificationTemplateVersion.version.desc(),
            NotificationTemplateVersion.id.desc(),
        )
        .limit(1)
    )
    if latest is not None and latest.approved:
        return latest
    content = _render_local_content(row, binding)
    return publish(
        session,
        event=binding.event,
        channel=DEFAULT_CHANNEL,
        locale=DEFAULT_LOCALE,
        content=content,
        required_variables=list(binding.parameters),
        approved=True,
        actor=created_by,
        smtp_allowed=True,
    )
