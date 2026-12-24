"""Admin-only panel JSON API for global notification recipients (Initiative 1 T1).

Thin wrappers over `app.services.notification_recipients`: all validation,
normalization, duplicate detection and audit live in the service. Role
enforcement uses `require_admin_json` (unauthenticated 401, non-admin 403), like
the settings routes. No recipient is ever created implicitly.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User
from app.panel.api.deps import require_admin_json
from app.panel.deps import get_db
from app.services import notification_recipients as service

router = APIRouter(tags=["panel-api-notification-recipients"])


class RecipientFieldsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Any = None
    name: Any = None
    channel: Any = None
    value: Any = None


class RecipientCreateBody(RecipientFieldsBody):
    # Optional bulk form: {"recipients": [...]} (atomic; duplicates rejected).
    recipients: Any = None


class RecipientUpdateBody(RecipientFieldsBody):
    pass


class RecipientInheritanceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Any = None
    channel: Any = None
    enabled: Any = None


def _validation(error: service.NotificationRecipientValidationError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "code": error.code,
            "field": error.field,
            "message": str(error),
        },
    )


def _duplicate_from_integrity(error: IntegrityError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "code": "duplicate_recipient",
            "field": "value",
            "message": "recipient already exists",
        },
    )


@router.get("/notification-recipients")
def list_notification_recipients(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return {"categories": service.list_by_category(session)}


@router.post("/notification-recipients", status_code=status.HTTP_201_CREATED)
def create_notification_recipients(
    body: RecipientCreateBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    provided = body.model_dump(exclude_unset=True)
    if "recipients" in provided:
        if set(provided) != {"recipients"}:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_payload",
                    "field": "recipients",
                    "message": "recipients cannot be combined with single recipient fields",
                },
            )
        entries = provided["recipients"]
        if not isinstance(entries, list):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_recipients",
                    "field": "recipients",
                    "message": "recipients must be a non-empty list",
                },
            )
        try:
            created = service.create_recipients(
                session, entries, actor=current.username
            )
            session.commit()
        except service.NotificationRecipientValidationError as error:
            session.rollback()
            raise _validation(error) from error
        except IntegrityError as error:
            session.rollback()
            raise _duplicate_from_integrity(error) from error
        return {
            "recipients": [service.recipient_snapshot(item) for item in created]
        }

    try:
        created = service.create_recipient(
            session,
            category=body.category,
            name=body.name,
            channel=body.channel,
            value=body.value,
            actor=current.username,
        )
        session.commit()
    except service.NotificationRecipientValidationError as error:
        session.rollback()
        raise _validation(error) from error
    except IntegrityError as error:
        session.rollback()
        raise _duplicate_from_integrity(error) from error
    return {"recipient": service.recipient_snapshot(created)}


@router.put("/notification-recipients/inheritance")
def update_notification_recipient_inheritance(
    body: RecipientInheritanceBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    try:
        channels = service.set_inheritance_enabled(
            session,
            category=body.category,
            channel=body.channel,
            enabled=body.enabled,
            actor=current.username,
        )
        session.commit()
    except service.NotificationRecipientValidationError as error:
        session.rollback()
        raise _validation(error) from error
    return {"ok": True, "category": body.category, "channels": channels}


def _update(
    recipient_id: int,
    body: RecipientUpdateBody,
    session: Session,
    current: User,
) -> dict:
    changes = {
        field: getattr(body, field)
        for field in service.RECIPIENT_FIELDS
        if field in body.model_fields_set
    }
    try:
        updated = service.update_recipient(
            session, recipient_id, changes, actor=current.username
        )
        session.commit()
    except service.NotificationRecipientNotFound as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except service.NotificationRecipientValidationError as error:
        session.rollback()
        raise _validation(error) from error
    except IntegrityError as error:
        session.rollback()
        raise _duplicate_from_integrity(error) from error
    return {"recipient": service.recipient_snapshot(updated)}


@router.put("/notification-recipients/{recipient_id}")
def update_notification_recipient_put(
    recipient_id: int,
    body: RecipientUpdateBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return _update(recipient_id, body, session, current)


@router.patch("/notification-recipients/{recipient_id}")
def update_notification_recipient_patch(
    recipient_id: int,
    body: RecipientUpdateBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return _update(recipient_id, body, session, current)


@router.delete("/notification-recipients/{recipient_id}")
def delete_notification_recipient(
    recipient_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    try:
        service.delete_recipient(session, recipient_id, actor=current.username)
        session.commit()
    except service.NotificationRecipientNotFound as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"ok": True}
