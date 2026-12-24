"""Authenticated operational notification status and recovery actions."""

from datetime import datetime, timezone
from typing import Any, Literal, get_args
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import AuditLog, AutomationExecution, AutomationInstallation, AutomationRule, NotificationOperation, NotificationPreference, PanelNotification, PushSubscription, User
from app.panel.api.deps import require_admin_json, require_user_json
from app.panel.api.serializers import to_notification_dict, to_notification_preference_dict, to_panel_notification_dict
from app.panel.deps import get_db
from app.config import get_settings
from app.services.audit import record_audit
from app.services import notifications as notifications_service
from app.services import settings as settings_service
from app.services.notifications import NOTIFICATION_EVENTS, create_operation, list_panel_notifications, mark_all_notifications_read, mark_notification_read, process_operation

router = APIRouter(tags=["panel-api-notifications"])


@router.get("/push-config")
def push_config(current: User = Depends(require_user_json)) -> dict:
    return {"public_key": get_settings().vapid_public_key}

class NotificationPreferenceBody(BaseModel):
    enabled: bool


class PushSubscriptionBody(BaseModel):
    endpoint: str
    p256dh: str
    auth: str
    user_agent: str | None = None


TestNotificationChannel = Literal["whatsapp", "email"]
_TEST_NOTIFICATION_CHANNELS = get_args(TestNotificationChannel)


def _validated_test_notification_payload(value: object) -> dict[str, str]:
    """Single validation/normalization path for the test-send request body.

    Keeps the endpoint's historical 422 detail strings and their check order
    while the typed model documents the contract in OpenAPI.
    """
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="invalid request body")
    channel = value.get("channel")
    if not isinstance(channel, str) or channel not in _TEST_NOTIFICATION_CHANNELS:
        raise HTTPException(status_code=422, detail="invalid channel")
    raw_recipient = value.get("recipient")
    if not isinstance(raw_recipient, str):
        raise HTTPException(status_code=422, detail="invalid recipient")
    try:
        recipient = settings_service.normalize_test_recipient(channel, raw_recipient)
    except ValueError:
        raise HTTPException(status_code=422, detail="invalid recipient") from None
    raw_message = value.get("message")
    if not isinstance(raw_message, str):
        raise HTTPException(
            status_code=422,
            detail="message must be between 1 and 1000 characters",
        )
    message = raw_message.strip()
    if not 1 <= len(message) <= 1000:
        raise HTTPException(
            status_code=422,
            detail="message must be between 1 and 1000 characters",
        )
    return {"channel": channel, "recipient": recipient, "message": message}


class TestNotificationBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    channel: TestNotificationChannel
    recipient: str
    message: str

    @model_validator(mode="before")
    @classmethod
    def _validated(cls, value: object) -> dict[str, str]:
        return _validated_test_notification_payload(value)


class TestAuthorizedRecipientsBody(BaseModel):
    recipients: list[Any]


@router.get("/notification-operations")
def list_notification_operations(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db), current: User = Depends(require_admin_json)
) -> dict:
    rows = session.scalars(
        select(NotificationOperation)
        .options(selectinload(NotificationOperation.attempts_log))
        .order_by(NotificationOperation.created_at.desc(), NotificationOperation.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "operations": [to_notification_dict(row) for row in rows],
        "groups": _operation_groups(session, rows),
    }


def _fallback_primary_links(session: Session, operation_ids: list[int]) -> dict[int, int]:
    """Map fallback operation id -> primary operation id from its audit trail.

    A fallback operation is created with an audit event naming the primary
    operation that triggered it; that link is the only stored provenance and
    the operation rows intentionally do not carry a fallback column.
    """
    if not operation_ids:
        return {}
    audits = session.scalars(
        select(AuditLog).where(
            AuditLog.action.in_(
                ("notification.fallback_activated", "notification.fallback_attempt")
            ),
            AuditLog.entity == "notification_operation",
            AuditLog.entity_id.in_([str(operation_id) for operation_id in operation_ids]),
        )
    ).all()
    links: dict[int, int] = {}
    for audit in audits:
        payload = audit.after or {}
        raw_primary = payload.get(
            "primary_operation_id"
            if audit.action == "notification.fallback_activated"
            else "from_operation_id"
        )
        try:
            fallback_id = int(audit.entity_id)
            primary_id = int(raw_primary)
        except (TypeError, ValueError):
            continue
        links[fallback_id] = primary_id
    return links


def _is_failed_operation(item: NotificationOperation) -> bool:
    """A provider rejection is a failure even when the operation was accepted."""
    return item.status in {"failed", "permanently_failed"} or item.provider_status == "failed"


def _is_delivered_operation(item: NotificationOperation) -> bool:
    return item.status == "sent" and not _is_failed_operation(item)


def _operation_groups(session: Session, rows) -> list[dict]:
    """Grouped per-event delivery state for operations sharing a domain event.

    Kept beside the unchanged operation serializer so the operation contract is
    not widened; the panel maps each operation to its group by operation id.
    The grouping accounts for the provider delivery axis (a `sent` operation
    whose `provider_status` later became `failed` is a failure, not a
    delivery) and for fallback operations linked to their failed primary.
    """
    by_event: dict[int, list[NotificationOperation]] = {}
    for row in rows:
        if row.event_id is None:
            continue
        by_event.setdefault(row.event_id, []).append(row)
    all_ids = [item.id for items in by_event.values() for item in items]
    fallback_links = _fallback_primary_links(session, all_ids)
    groups: list[dict] = []
    for event_id, items in by_event.items():
        if len(items) <= 1:
            continue
        items_by_id = {item.id: item for item in items}
        delivered_items = [item for item in items if _is_delivered_operation(item)]
        failed_items = [item for item in items if _is_failed_operation(item)]
        recovered_by_primary: dict[int, NotificationOperation] = {}
        for fallback_id, primary_id in fallback_links.items():
            fallback = items_by_id.get(fallback_id)
            primary = items_by_id.get(primary_id)
            if (
                fallback is not None
                and primary is not None
                and _is_delivered_operation(fallback)
            ):
                recovered_by_primary.setdefault(primary_id, fallback)
        sent = len(delivered_items)
        failed = len(failed_items)
        recovered = sum(1 for item in failed_items if item.id in recovered_by_primary)
        if sent > 0 and failed > 0:
            status = "partial"
        elif failed > 0:
            status = "failed"
        elif sent == len(items):
            status = "complete"
        else:
            status = "in_progress"
        failures = []
        for item in failed_items:
            recovery = recovered_by_primary.get(item.id)
            failures.append(
                {
                    "operation_id": item.id,
                    "channel": item.channel,
                    "recipient": item.recipient,
                    "status": item.status,
                    "provider_status": item.provider_status,
                    "error": item.error or item.provider_error,
                    "recovered": recovery is not None,
                    "recovery": (
                        {
                            "operation_id": recovery.id,
                            "channel": recovery.channel,
                            "recipient": recovery.recipient,
                        }
                        if recovery is not None
                        else None
                    ),
                }
            )
        groups.append(
            {
                "event_id": event_id,
                "operation_ids": [item.id for item in items],
                "status": status,
                "total": len(items),
                "sent": sent,
                "failed": failed,
                "recovered": recovered,
                "failures": failures,
            }
        )
    return groups

@router.get("/notifications")
def list_notifications(unread: bool | None = None, status: str | None = None, source: str | None = None, session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    return {"notifications": [to_panel_notification_dict(row) for row in list_panel_notifications(session, user_id=current.id, unread=unread, status=status, source=source)]}

@router.get("/notifications/preferences")
def list_notification_preferences(session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    stored = {
        row.event: row
        for row in session.scalars(select(NotificationPreference).where(NotificationPreference.user_id == current.id)).all()
    }
    return {"preferences": [
        {"event": event, "enabled": stored[event].enabled, "updated_at": to_notification_preference_dict(stored[event])["updated_at"]}
        if event in stored else {"event": event, "enabled": True, "updated_at": None}
        for event in NOTIFICATION_EVENTS
    ]}


@router.put("/notifications/preferences/{event}")
def save_notification_preference(event: str, body: NotificationPreferenceBody, session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    if event not in NOTIFICATION_EVENTS:
        raise HTTPException(status_code=422, detail="unknown notification event")
    row = session.scalar(select(NotificationPreference).where(
        NotificationPreference.user_id == current.id,
        NotificationPreference.event == event,
    ))
    if row is None:
        row = NotificationPreference(user_id=current.id, event=event, enabled=body.enabled)
        session.add(row)
    else:
        row.enabled = body.enabled
    session.flush()
    result = to_notification_preference_dict(row)
    session.commit()
    return {"preference": result}


@router.post("/notifications/{notification_id}/read")
def read_notification(notification_id: int, session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    try:
        row = mark_notification_read(session, notification_id, user_id=current.id)
    except PermissionError:
        raise HTTPException(status_code=404, detail="notification not found")
    return {"notification": to_panel_notification_dict(row)}

@router.post("/notifications/read-all")
def read_all_notifications(session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    count = mark_all_notifications_read(session, user_id=current.id)
    session.commit()
    return {"ok": True, "read": count}

@router.post("/push-subscription")
def save_push_subscription(body: PushSubscriptionBody, session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    row = session.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if row is None:
        session.add(PushSubscription(user_id=current.id, **body.model_dump()))
    elif row.user_id != current.id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "push_subscription_owned_by_another_user",
                "message": "push endpoint is already registered to another user",
            },
        )
    else:
        row.p256dh, row.auth, row.user_agent, row.active = body.p256dh, body.auth, body.user_agent, True
    session.commit()
    return {"ok": True}

@router.delete("/push-subscription")
def delete_push_subscription(endpoint: str, session: Session = Depends(get_db), current: User = Depends(require_user_json)) -> dict:
    row = session.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint, PushSubscription.user_id == current.id))
    if row is not None:
        row.active = False
        session.commit()
    return {"ok": True}


@router.get("/notification-operations/authorized-recipients")
def list_authorized_test_recipients(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return {"recipients": settings_service.get_test_authorized_recipients(session)}


@router.put("/notification-operations/authorized-recipients")
def save_authorized_test_recipients(
    body: TestAuthorizedRecipientsBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    try:
        recipients = settings_service.validate_test_authorized_recipients(body.recipients)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    settings_service.set_setting(
        session,
        settings_service.TEST_AUTHORIZED_RECIPIENTS_KEY,
        recipients,
        updated_by=current.id,
        actor=current.username,
    )
    session.commit()
    return {"recipients": recipients}


@router.post("/notification-operations/test")
def send_test_notification(
    body: TestNotificationBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    block_reason = settings_service.test_send_block_reason(session, body.channel, body.recipient)
    if block_reason is not None:
        raise HTTPException(status_code=422, detail=block_reason)
    now = datetime.now(timezone.utc)
    operation = create_operation(
        session,
        recipient=body.recipient,
        channel=body.channel,
        content=body.message,
        source_entity=notifications_service.TEST_SEND_SOURCE_ENTITY,
        source_id=notifications_service.TEST_SEND_SOURCE_ENTITY,
        idempotency_key=f"test-send:{uuid4().hex}",
        status="pending",
        next_attempt_at=now,
    )
    record_audit(
        session,
        actor=current.username,
        action="notification.test_send_requested",
        entity="notification_operation",
        entity_id=str(operation.id),
        after={"channel": body.channel, "recipient": body.recipient},
    )
    process_operation(session, operation.id, now=now)
    session.commit()
    session.refresh(operation)
    return {"ok": True, "operation": to_notification_dict(operation)}


@router.post("/notification-operations/{operation_id}/retry")
def retry_notification_operation(
    operation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)
) -> dict:
    installation_id = session.scalar(
        select(AutomationInstallation.id).join(AutomationRule, AutomationRule.installation_id == AutomationInstallation.id)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .where(AutomationExecution.operation_id == operation_id).order_by(AutomationExecution.id).limit(1)
    )
    installation = session.scalar(select(AutomationInstallation).where(AutomationInstallation.id == installation_id).with_for_update()) if installation_id else None
    operation = session.scalar(select(NotificationOperation).where(NotificationOperation.id == operation_id).with_for_update())
    if operation is None:
        raise HTTPException(status_code=404, detail="notification operation not found")
    if operation.status not in {"retryable", "failed"} or (installation is not None and (installation.removed_at is not None or not installation.enabled)):
        raise HTTPException(status_code=409, detail={"code": "notification_not_retryable", "message": "notification is not retryable"})
    if operation.source_entity == notifications_service.TEST_SEND_SOURCE_ENTITY:
        block_reason = settings_service.test_send_block_reason(
            session, operation.channel, operation.recipient
        )
        if block_reason is not None:
            raise HTTPException(
                status_code=409,
                detail={"code": "notification_not_retryable", "message": block_reason},
            )
    operation.status = "pending"
    operation.next_attempt_at = datetime.now(timezone.utc)
    record_audit(session, actor=current.username, action="notification.retry_requested", entity="notification_operation", entity_id=str(operation.id))
    session.commit()
    return {"ok": True, "operation": to_notification_dict(operation)}
