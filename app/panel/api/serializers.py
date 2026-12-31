"""Panel JSON API serializers (B2/T2.1+T2.2; PDW-API, D4).

ORM rows -> plain dicts at the API boundary: no SQLAlchemy objects ever
leave the JSON layer (PDW-API "no ORM leak"). Field names are the service
dict keys (snake_case, same as `customer_history` in app/services/
customers.py), and datetimes are converted to ISO-8601 strings so the
response is fully JSON-native before FastAPI even encodes it.

Each serializer mirrors what the corresponding Jinja template renders —
the SPA must show the same fields the current panel shows.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from app.models import (
    Case,
    Conversation,
    Customer,
    CustomerNote,
    CustomerEquipment,
    KbDocument,
    McpConnection,
    Memory,
    Message,
    MessageType,
    MetaTemplate,
    User,
    Appointment,
    AppointmentCalendarSync,
    NotificationTemplateVersion,
    NotificationOperation,
    PanelNotification,
    NotificationPreference,
    TechnicianVisitState,
    InternalChatMessage,
    InternalChatThread,
    AssistantAttachment,
    AutomationRule,
    Project,
    MemoryRelation,
)
from app.services.customers import CUSTOMER_STATE_TRANSITIONS
from app.services.captured_fields import normalize_captured
from app.services.location import read_pin
from app.services.automation_installations import installation_snapshot


def _iso(value) -> str | None:
    """ISO-8601 string for a tz-aware datetime, else None (PDW-API)."""
    return value.isoformat() if value is not None else None


_MISSING = object()


def to_customer_dict(
    customer: Customer, *, allowed_transitions: list[str] | None = None
) -> dict:
    """Customer row -> snake_case service dict (ficha + clients list)."""
    return {
        "id": customer.id,
        "phone_e164": customer.phone_e164,
        "name": customer.name,
        "email": customer.email,
        "comuna": customer.comuna,
        "address": customer.address,
        "direccion_lat": customer.direccion_lat,
        "direccion_lon": customer.direccion_lon,
        "state": customer.state.value,
        "allowed_transitions": (
            allowed_transitions
            if allowed_transitions is not None
            else [state.value for state in CUSTOMER_STATE_TRANSITIONS[customer.state]]
        ),
        "consent_status": customer.consent_status,
        "consent_at": _iso(customer.consent_at),
        "archived_at": _iso(customer.archived_at),
        "created_at": _iso(customer.created_at),
    }


def to_note_dict(note: CustomerNote) -> dict:
    """Internal staff note -> snake_case service dict (CR-4)."""
    return {
        "id": note.id,
        "customer_id": note.customer_id,
        "note": note.note,
        "author": note.author,
        "created_at": _iso(note.created_at),
    }


def to_equipment_dict(equipment: CustomerEquipment) -> dict:
    """Customer equipment row -> snake_case panel dict."""
    return {
        "id": equipment.id,
        "customer_id": equipment.customer_id,
        "equipment_type": equipment.equipment_type,
        "brand": equipment.brand,
        "model": equipment.model,
        "age": equipment.age,
        "details": equipment.details,
        "source_conversation_id": equipment.source_conversation_id,
        "identification_status": equipment.identification_status,
        "merged_into_id": equipment.merged_into_id,
        "merged_by": equipment.merged_by,
        "created_at": _iso(equipment.created_at),
        "updated_at": _iso(equipment.updated_at),
    }


def to_message_dict(message: Message, *, retry=None) -> dict:
    """Message row -> snake_case service dict (thread media link, PDW-TST-3).

    `retry` is the backend retry-eligibility projection for outbound messages; when
    provided its four additive fields are serialized and `recipient_phone` never is.
    """
    result = {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "author_id": message.author_id,
        "request_id": message.request_id,
        "direction": message.direction.value,
        "msg_type": message.msg_type.value,
        "text": message.text,
        "media_url": message.media_url,
        "media_available": bool(message.stored_path),
        "filename": message.filename,
        "size_bytes": message.size_bytes,
        "caption": message.caption,
        "media_download_url": (
            f"/panel/api/conversations/{message.conversation_id}/messages/{message.id}/media"
            if message.stored_path else None
        ),
        "delivery_status": message.delivery_status.value if message.delivery_status else None,
        "delivery_error": message.delivery_error,
        "delivery_attempts": message.delivery_attempts,
        "last_attempt_at": _iso(message.last_attempt_at),
        "delivered_at": _iso(message.delivered_at),
        "created_at": _iso(message.created_at),
    }
    location = read_pin(message.payload) if message.msg_type == MessageType.LOCATION else None
    if location is not None and {"latitude", "longitude"} <= location.keys():
        result["location"] = location
    if retry is not None:
        result["retry_eligible"] = retry.eligible
        result["retry_reason"] = retry.code
        result["retry_detail"] = retry.detail
        result["retry_next_step"] = retry.next_step
    return result


def to_conversation_dict(
    conversation: Conversation,
    *,
    customer: Customer | None = None,
    case: Case | None = None,
    latest_inbound_at=None,
    reply_window_open: bool = False,
    delivery_summary: dict[str, int] | None = None,
    reply_window_expires_at=_MISSING,
) -> dict:
    """Conversation row -> snake_case service dict (B3/T3.1).

    Window and delivery values are supplied by the API read model. Defaults
    are deliberately closed and empty so internal audit payloads cannot imply
    eligibility or pending work that was not observed.
    """
    delivery_summary = delivery_summary or {
        "pending": 0,
        "sending": 0,
        "sent": 0,
        "failed": 0,
        "unknown": 0,
    }
    result = {
        "id": conversation.id,
        "customer_id": conversation.customer_id,
        "wa_phone": conversation.wa_phone,
        "state": conversation.state.value,
        "responsible_id": conversation.responsible_id,
        "version": conversation.version,
        "summary": conversation.summary,
        "latest_inbound_at": _iso(latest_inbound_at),
        "reply_window_open": reply_window_open,
        "delivery_summary": delivery_summary,
        "last_message_at": _iso(conversation.last_message_at),
        "created_at": _iso(conversation.created_at),
        "closed_at": _iso(conversation.closed_at),
        "customer": to_customer_dict(customer) if customer is not None else None,
        "case": to_case_dict(case) if case is not None else None,
        "case_id": case.id if case is not None else None,
        "emergency": bool(case.emergency) if case is not None else False,
        "acknowledged_at": _iso(case.acknowledged_at) if case is not None else None,
        "case_status": case.status if case is not None else None,
        "case_priority": case.priority if case is not None else None,
        "captured_data": conversation.captured_data,
    }
    if reply_window_expires_at is not _MISSING:
        result["reply_window_expires_at"] = _iso(reply_window_expires_at)
    return result


def to_active_conversation_dict(
    conversation: Conversation, *, customer_name: str | None
) -> dict:
    """Conversation row -> the compact active-summary rail shape."""
    return {
        "id": conversation.id,
        "customer_name": customer_name,
        "state": conversation.state.value,
        "last_message_at": _iso(conversation.last_message_at),
    }


def to_case_dict(case: Case) -> dict:
    """Case row -> snake_case service dict (B3/T3.2)."""
    return {
        "id": case.id,
        "conversation_id": case.conversation_id,
        "customer_id": case.customer_id,
        "created_at": _iso(case.created_at),
        "service": case.service,
        # CLP amounts are integral and float preserves them exactly below 2**53.
        "amount": float(case.amount) if case.amount is not None else None,
        "priority": case.priority,
        "status": case.status,
        "emergency": case.emergency,
        "responsible_id": case.responsible_id,
        "summary": case.summary,
        "escalated_at": _iso(case.escalated_at),
        "closed_at": _iso(case.closed_at),
        "evaluation_started_at": _iso(case.evaluation_started_at),
        "evaluation_started_by": case.evaluation_started_by,
        "archived_at": _iso(case.archived_at),
        "acknowledged_at": _iso(case.acknowledged_at),
        "ack_by": case.ack_by,
    }


def to_user_dict(user: User) -> dict:
    """User row -> minimal {id, username} dict (D8 — embedded in cases, no /users)."""
    return {"id": user.id, "username": user.username}


def to_technician_dict(user: User) -> dict:
    """Active technician projection: minimal identity plus role/active (F3 U5).

    `to_user_dict` keeps its exact {id, username} shape; the additive role/active
    fields live on this dedicated serializer for the /technicians projection.
    """
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role.value,
        "active": user.active,
    }


def to_assignable_user_dict(user: User) -> dict:
    """User row -> assignable projection {id, username, name, role} (S4/U4).

    Distinct from `to_user_dict` so existing case/agenda consumers keep their
    exact shape. Eligibility/filtering is owned by `users.list_assignable_users`.
    """
    return {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "role": user.role.value,
    }


def to_admin_user_dict(user: User) -> dict:
    """User row -> the allow-listed shape for administrative user management."""
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role.value,
        "active": user.active,
        "email": user.email,
        "name": user.name,
        "phone": user.phone,
        "position": user.position,
        "locked_until": _iso(user.locked_until),
        "failed_logins": user.failed_logins,
    }


def to_mcp_connection_dict(
    connection: McpConnection,
    *,
    owner: User | None = None,
    project: Project | None = None,
) -> dict:
    """MCP connection -> the allow-listed admin/self shape (lumat-mcp S10, S14, S19).

    Data about a connection, never the means to use it: the row stores only credential
    hashes and they live in `mcp_credentials`, which this serializer does not reach. The
    state is derived from `revoked_at` so a client never has to infer it.
    """
    return {
        "id": connection.id,
        "client_id": connection.client_id,
        "client_name": connection.client_name,
        "project": (
            None
            if project is None
            else {"id": project.id, "slug": project.slug, "name": project.name}
        ),
        "owner": (
            None
            if owner is None
            else {"id": owner.id, "username": owner.username, "name": owner.name}
        ),
        "created_at": _iso(connection.created_at),
        "last_used_at": _iso(connection.last_used_at),
        "revoked_at": _iso(connection.revoked_at),
        "state": "revoked" if connection.revoked_at is not None else "live",
    }


def _field_state(appointment: Appointment) -> dict:
    """S5/S9 — the field visit-state axis, shared by every appointment shape.

    It is orthogonal to `status`: the office board (S9) reads it to show what the
    technician marked and when, and the technician detail (S5) to show its own
    actions. Both keys are always present, `None` when the technician has not
    touched the visit."""
    return {
        "technician_state": appointment.technician_state.value if appointment.technician_state is not None else None,
        "technician_state_at": _iso(appointment.technician_state_at),
    }


def to_appointment_dict(appointment: Appointment) -> dict:
    return {
        "id": appointment.id,
        "service": appointment.service,
        "customer_id": appointment.customer_id,
        "case_id": appointment.case_id,
        "technician_id": appointment.technician_id,
        "local_start": appointment.local_start.isoformat(),
        "timezone": appointment.timezone,
        "starts_at": _iso(appointment.starts_at),
        "ends_at": _iso(appointment.ends_at),
        "duration_minutes": appointment.duration_minutes,
        "status": appointment.status.value,
        **_field_state(appointment),
        "history": [
            {"id": h.id, "actor": h.actor, "action": h.action,
             "from_status": h.from_status.value if h.from_status else None,
             "to_status": h.to_status.value, "details": h.details,
             "created_at": _iso(h.created_at)}
            for h in appointment.history
        ],
    }


def to_appointment_detail_dict(
    appointment: Appointment, *, customer: Customer, case: Case, conversation_summary,
    conversation_captured=None,
) -> dict:
    return {
        "appointment": to_appointment_dict(appointment),
        "customer": {"id": customer.id, "name": customer.name, "address": customer.address, "comuna": customer.comuna},
        "case": {"id": case.id, "conversation_id": case.conversation_id},
        "conversation_summary": conversation_summary,
        "conversation_captured": normalize_captured(conversation_captured),
    }


def to_technician_appointment_dict(
    appointment: Appointment, *, customer: Customer, case: Case
) -> dict:
    return {
        "id": appointment.id,
        "service": appointment.service,
        "local_start": appointment.local_start.isoformat(),
        "starts_at": _iso(appointment.starts_at),
        "ends_at": _iso(appointment.ends_at),
        "timezone": appointment.timezone,
        "status": appointment.status.value,
        "emergency": case.emergency,
        "priority": case.priority,
        "customer": {
            "name": customer.name,
            "address": customer.address,
            "comuna": customer.comuna,
        },
        "case_summary": case.summary,
    }


def to_technician_appointment_detail_dict(
    appointment: Appointment,
    *,
    customer: Customer,
    case: Case,
    resend_available_at: dict[TechnicianVisitState, object] | None = None,
) -> dict:
    """Allow-listed visit detail for the technician's own appointment (S2/S3/S5/S7).

    Same page as the operator detail, narrower payload: the technician never
    receives the customer phone, the change history, the conversation summary,
    the customer email or the consent status. It does carry the field visit
    state and, per quick action, when a resend unlocks (S5/S7) — the number
    itself stays server-side.

    Window availability (S6) is derived by the caller from `starts_at`/`ends_at`;
    only the cooldown is exposed here, because it is read from the audit log and
    cannot be recomputed on the client."""
    return {
        "appointment": {
            "id": appointment.id,
            "service": appointment.service,
            "customer_id": appointment.customer_id,
            "case_id": appointment.case_id,
            "technician_id": appointment.technician_id,
            "local_start": appointment.local_start.isoformat(),
            "timezone": appointment.timezone,
            "starts_at": _iso(appointment.starts_at),
            "ends_at": _iso(appointment.ends_at),
            "duration_minutes": appointment.duration_minutes,
            "status": appointment.status.value,
            **_field_state(appointment),
        },
        "customer": {"id": customer.id, "name": customer.name, "address": customer.address, "comuna": customer.comuna},
        "case": {"id": case.id, "conversation_id": case.conversation_id},
        "quick_actions": {
            state.value: {"resend_available_at": _iso((resend_available_at or {}).get(state))}
            for state in TechnicianVisitState
        },
    }


def to_today_appointment_dict(appointment: Appointment, customer_name: str | None) -> dict:
    return {
        "id": appointment.id,
        "service": appointment.service,
        "customer_name": customer_name,
        "local_start": appointment.local_start.isoformat(),
        "starts_at": _iso(appointment.starts_at),
        "ends_at": _iso(appointment.ends_at),
    }


def to_today_conversation_dict(conversation: Conversation, customer_name: str | None, last_message_at) -> dict:
    return {
        "id": conversation.id,
        "customer_name": customer_name,
        "last_message_at": _iso(last_message_at),
        "state": conversation.state.value.upper(),
    }


def to_today_case_dict(case: Case, customer_name: str | None) -> dict:
    return {
        "id": case.id,
        "customer_id": case.customer_id,
        "conversation_id": case.conversation_id,
        "customer_name": customer_name,
        "service": case.service,
        "summary": case.summary,
        "emergency": case.emergency,
        "escalated_at": _iso(case.escalated_at),
    }


def to_pending_emergency_dict(case: Case) -> dict:
    return {
        "id": case.id,
        "summary": case.summary,
        "service": case.service,
        "escalated_at": _iso(case.escalated_at),
        "created_at": _iso(case.created_at),
    }


def to_automation_rule_dict(rule: AutomationRule) -> dict:
    return {
        "id": rule.id,
        "name": rule.name,
        "event_type": rule.event_type,
        "conditions": rule.conditions or {},
        "channel": rule.channel,
        "cooldown_seconds": rule.cooldown_seconds,
        "enabled": rule.enabled,
        "created_by": rule.created_by,
        "created_at": _iso(rule.created_at),
        "updated_at": _iso(rule.updated_at),
    }


def to_recipe_dict(recipe) -> dict:
    return {
        "recipe_id": recipe.recipe_id,
        "name": recipe.name,
        "description": recipe.description,
        "category": recipe.category,
        "trigger_kind": recipe.trigger_kind,
        "event_type": recipe.event_type,
        "channel_allowed": sorted(recipe.channel_allowed),
        "recipient_target": recipe.recipient_target,
        "content": recipe.content,
        "cooldown_seconds": recipe.cooldown_seconds,
        "parameters": [
            {"key": parameter.key, "label": parameter.label, "type": parameter.type,
             "required": parameter.required, "default": parameter.default}
            for parameter in recipe.parameters
        ] + (
            [{"key": "email_backup", "label": "Correo electrónico como respaldo",
              "type": "email_backup", "required": False, "default": False}]
            if recipe.email_backup_allowed else []
        ),
    }


def to_installation_dict(installation) -> dict:
    return installation_snapshot(installation)


def to_agenda_dict(appointment: Appointment, *, customer_name: str | None, customer_address: str | None, customer_comuna: str | None, case_name: str | None, technician_name: str | None, timezone_name: str, sync: AppointmentCalendarSync | None) -> dict:
    local_start = appointment.starts_at.astimezone(ZoneInfo(timezone_name))
    return {
        "id": appointment.id,
        "service": appointment.service,
        "customer_id": appointment.customer_id,
        "customer_name": customer_name,
        "customer_address": customer_address,
        "customer_comuna": customer_comuna,
        "case_id": appointment.case_id,
        "case_name": case_name,
        "technician_id": appointment.technician_id,
        "technician_name": technician_name,
        "local_start": local_start.isoformat(),
        "timezone": timezone_name,
        "starts_at": _iso(appointment.starts_at),
        "ends_at": _iso(appointment.ends_at),
        "status": appointment.status.value,
        **_field_state(appointment),
        "sync": {
            "status": sync.status if sync else "pending",
            "error": sync.error if sync else None,
            "retry": sync.status in {"pending", "failed"} if sync else True,
        },
    }


def to_calendar_dict(sync: AppointmentCalendarSync) -> dict:
    return {
        "id": sync.id, "appointment_id": sync.appointment_id, "provider": sync.provider,
        "uid": sync.uid, "idempotency_key": sync.idempotency_key, "status": sync.status,
        "timezone": sync.timezone, "cancelled": sync.cancelled, "error": sync.error,
        "attempts": sync.attempts, "retry": sync.status in {"failed", "pending"},
        "synced_at": _iso(sync.synced_at),
    }


def to_meta_template_dict(template: MetaTemplate) -> dict:
    return {
        "id": template.id,
        "name": template.name,
        "language": template.language,
        "category": template.category,
        "status": template.status,
        "meta_template_id": template.meta_template_id,
        "rejected_reason": template.rejected_reason,
        "header": template.header,
        "body": template.body,
        "variable_count": template.variable_count,
        "last_synced_at": _iso(template.last_synced_at),
        "created_at": _iso(template.created_at),
        "updated_at": _iso(template.updated_at),
    }


def to_template_dict(template: NotificationTemplateVersion) -> dict:
    return {
        "id": template.id, "event": template.event, "channel": template.channel,
        "locale": template.locale, "version": template.version, "content": template.content,
        "required_variables": template.required_variables, "approved": template.approved,
        "smtp_allowed": template.smtp_allowed, "created_at": _iso(template.created_at),
    }


def to_notification_dict(operation: NotificationOperation) -> dict:
    attempts = sorted(
        operation.attempts_log,
        key=lambda attempt: (attempt.attempt_number, attempt.id or 0),
    )
    return {
        "id": operation.id,
        "recipient": operation.recipient,
        "channel": operation.channel,
        "source_entity": operation.source_entity,
        "source_id": operation.source_id,
        "status": operation.status,
        "attempts": operation.attempts,
        "error": operation.error,
        "next_attempt_at": _iso(operation.next_attempt_at),
        "last_attempt_at": _iso(operation.last_attempt_at),
        "delivered_at": _iso(operation.delivered_at),
        "provider_status": operation.provider_status,
        "provider_error": operation.provider_error,
        "created_at": _iso(operation.created_at),
        "content": operation.content,
        "max_attempts": operation.max_attempts,
        "provider_status_at": _iso(operation.provider_status_at),
        "attempts_log": [
            {
                "attempt_number": attempt.attempt_number,
                "status": attempt.status,
                "error": attempt.error,
                "external_id": attempt.external_id,
                "provider_status": attempt.provider_status,
                "provider_error": attempt.provider_error,
                "provider_status_at": _iso(attempt.provider_status_at),
                "created_at": _iso(attempt.created_at),
            }
            for attempt in attempts
        ],
        "action": "retry" if operation.status in {"retryable", "failed"} else None,
    }


def to_notification_preference_dict(preference: NotificationPreference) -> dict:
    return {"event": preference.event, "enabled": preference.enabled, "updated_at": _iso(preference.updated_at)}


def to_panel_notification_dict(notification: PanelNotification) -> dict:
    operation = notification.operation if hasattr(notification, "operation") else None
    return {
        "id": notification.id, "user_id": notification.user_id, "operation_id": notification.operation_id,
        "title": notification.title, "content": notification.content, "source": notification.source,
        "event": notification.event,
        "channel": operation.channel if operation else None,
        "source_entity": operation.source_entity if operation else None,
        "source_id": operation.source_id if operation else None,
        "status": notification.status,
        "read_at": _iso(notification.read_at), "created_at": _iso(notification.created_at),
    }


def to_internal_chat_thread_dict(thread: InternalChatThread) -> dict:
    return {
        "id": thread.id, "user_id": thread.user_id, "status": thread.status,
        "proyecto": thread.proyecto,
        "assistant_state": thread.assistant_state or {},
        "current_plan": thread.current_plan,
        "active_run_id": thread.active_run_id,
        "created_at": _iso(thread.created_at), "updated_at": _iso(thread.updated_at),
    }


_THREAD_PREVIEW_LIMIT = 140


def _thread_preview(message: InternalChatMessage | None) -> str | None:
    """Bounded single-line snippet of the latest message; blank content yields None."""
    if message is None:
        return None
    # Collapse whitespace and drop the emphasis/code markers that read as noise in a
    # one-line snippet (single underscores stay: they belong to identifiers).
    content = " ".join((message.content or "").split()).replace("**", "").replace("`", "")
    if not content:
        return None
    if len(content) <= _THREAD_PREVIEW_LIMIT:
        return content
    return content[: _THREAD_PREVIEW_LIMIT - 1].rstrip() + "…"


def to_internal_chat_thread_summary_dict(
    thread: InternalChatThread, latest_message: InternalChatMessage | None = None
) -> dict:
    """Serialize the bounded navigator shape without exposing raw thread status."""
    state = thread.assistant_state or {}
    approval = state.get("approval") or {}
    return {
        "id": thread.id,
        "title": thread.title,
        "proyecto": thread.proyecto,
        "created_at": _iso(thread.created_at),
        "updated_at": _iso(thread.updated_at),
        "run_status": state.get("execution_status"),
        "approval_status": approval.get("status"),
        "preview": _thread_preview(latest_message),
    }


def to_active_chat_run_dict(thread: InternalChatThread) -> dict:
    """Serialize the compact owner-scoped active-run indicator shape."""
    live = (thread.assistant_state or {}).get("live") or {}
    return {
        "thread_id": thread.id,
        "title": thread.title,
        "proyecto": thread.proyecto,
        "agent": "orchestrator",
        "stage": live.get("stage"),
        "run_id": live.get("run_id"),
        "updated_at": _iso(thread.updated_at),
    }


def to_internal_chat_message_dict(message: InternalChatMessage) -> dict:
    return {
        "id": message.id, "thread_id": message.thread_id, "author": message.author,
        "content": message.content, "status": message.status, "error": message.error,
        "assistant_metadata": message.assistant_metadata or {},
        "created_at": _iso(message.created_at), "completed_at": _iso(message.completed_at),
    }


def to_assistant_attachment_dict(attachment: AssistantAttachment) -> dict:
    return {"id": attachment.id, "thread_id": attachment.thread_id, "filename": attachment.filename,
            "kind": attachment.kind, "content_type": attachment.content_type, "size": attachment.size,
            "created_at": _iso(attachment.created_at)}


def to_assistant_artifact_dict(artifact, revisions=None) -> dict:
    """One artifact: the current version plus the revision chain it belongs to (061)."""
    versions = revisions if revisions is not None else [artifact]
    return {"id": artifact.id, "thread_id": artifact.thread_id, "filename": artifact.filename,
            "content_type": artifact.content_type, "size": artifact.size,
            "root_id": artifact.root_id, "version": artifact.version,
            "versions": [{"version": row.version, "id": row.id, "size": row.size,
                          "created_at": _iso(row.created_at)} for row in versions],
            "created_at": _iso(artifact.created_at)}


def to_project_file_dict(row) -> dict:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "sha256": row.sha256,
        "status": row.status,
        "kb_document_id": row.kb_document_id,
        "folder_id": row.folder_id,
        "created_at": _iso(row.created_at),
    }


def to_project_folder_dict(row) -> dict:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "parent_id": row.parent_id,
        "name": row.name,
        "created_at": _iso(row.created_at),
    }


def to_doc_dict(doc: KbDocument, *, include_content: bool = False) -> dict:
    """KB document row -> snake_case dict (B4/T4.1; provider/model/cost, KB-3)."""
    payload = {
        "id": doc.id,
        "title": doc.title,
        "format": doc.format.value,
        "version": doc.version,
        "active_version": doc.active_version,
        "active": doc.active,
        "visibility": doc.visibility.value,
        "project_id": doc.project_id,
        "provider": doc.provider,
        "model": doc.model,
        "cost_meta": float(doc.cost_meta) if doc.cost_meta is not None else None,
        "created_at": _iso(doc.created_at),
    }
    if include_content:
        payload["content"] = doc.content
    return payload


def to_memory_dict(memory: Memory) -> dict:
    """Memory row -> snake_case service dict (MEM-6 panel /clients/{id}/memories).

    Shape mirrors the design "Panel API + UI" payload: id, scope, entity_id,
    tipo, titulo, contenido, topic_key, pin, status, ISO datetimes, plus
    `origin_thread_id` — the conversation the row was captured from, which is what
    lets the ficha name its source (`CONVERSACIÓN #<id>`) instead of guessing.
    """
    return {
        "id": memory.id,
        "scope": memory.scope,
        "entity_id": memory.entity_id,
        "tipo": memory.tipo.value,
        "titulo": memory.titulo,
        "contenido": memory.contenido,
        "topic_key": memory.topic_key,
        "pin": memory.pin,
        "status": memory.status.value,
        "origin_thread_id": memory.origin_thread_id,
        "created_at": _iso(memory.created_at),
        "updated_at": _iso(memory.updated_at),
    }


def to_assistant_memory_dict(memory: Memory) -> dict:
    """Allow-listed user-axis memory shape for the assistant audit API."""
    return {
        "id": memory.id,
        "titulo": memory.titulo,
        "contenido": memory.contenido,
        "tipo": memory.tipo.value,
        "topic_key": memory.topic_key,
        "created_at": _iso(memory.created_at),
        "updated_at": _iso(memory.updated_at),
        "review_after": _iso(memory.review_after),
    }


def to_memory_relation_dict(
    relation: MemoryRelation, memory_a: Memory, memory_b: Memory
) -> dict:
    """Pending relation row with both customer memories for human review."""
    return {
        "id": relation.id,
        "memory_a": to_memory_dict(memory_a),
        "memory_b": to_memory_dict(memory_b),
        "relation": relation.relation,
        "confidence": relation.confidence,
        "reason": relation.reason,
        "source": relation.source,
        "human_resolved_at": _iso(relation.human_resolved_at),
        "created_at": _iso(relation.created_at),
    }


def to_project_dict(project: Project) -> dict:
    """Project registry row -> read-only panel shape.

    A project is a name plus a folder: the stored `config` (instructions, skills and the
    inherited tool ceiling) is deliberately absent. It stays in the row because the ceiling
    is still read from there, and S11 forbids deleting it.
    """
    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "purpose": project.purpose,
        "status": project.status.value if hasattr(project.status, "value") else str(project.status),
        "created_at": _iso(project.created_at),
        "updated_at": _iso(project.updated_at),
    }
