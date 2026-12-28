"""Internal append-only audit sink for the backup gateway (S10).

Authentication is a shared internal token from the environment only
(constant-time compare, no panel session). The endpoint is mounted in the main
API and must be reachable only from the internal network; nginx hides it.
"""

from __future__ import annotations

import hmac
import os
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import User
from app.panel.deps import REMEMBER_COOKIE, get_db
from app.services import panel_sessions
from app.services.audit import record_audit
from app.services.users import is_locked

TOKEN_ENV = "BACKUP_GATEWAY_AUDIT_TOKEN"
TOKEN_HEADER = "X-Lumat-Audit-Token"
MAX_TEXT_LENGTH = 240
ABS_PATH_RE = re.compile(r"(?<!\w)/[^\s\"'<>]+")
FORBIDDEN_KEY_PARTS = (
    "pass",
    "secret",
    "private",
    "ticket",
    "token",
    "password",
    "credential",
    "content",
    "path",
)

router = APIRouter(prefix="/panel/api/internal", tags=["internal"])


def _backup_access_denied(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code, detail)


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = ABS_PATH_RE.sub("[path]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH]
    return text or None


def _is_forbidden_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in FORBIDDEN_KEY_PARTS)


def _sanitize_fields(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if _is_forbidden_key(key):
                continue
            cleaned[str(key)] = _sanitize_fields(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_fields(item) for item in value]
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return _clean_text(value)


def _require_token(request: Request) -> None:
    expected = os.environ.get(TOKEN_ENV, "")
    if not expected.strip():
        raise HTTPException(503, "audit endpoint not configured")
    provided = request.headers.get(TOKEN_HEADER, "")
    if not provided or not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(401, "unauthorized")


async def _require_token_and_json(request: Request) -> Any:
    """Token gate first, then parse the JSON body.

    Keeping only body parsing on the event loop lets the synchronous handler
    below run in FastAPI's thread pool with its synchronous SQLAlchemy session.
    """
    _require_token(request)
    try:
        return await request.json()
    except Exception as exc:
        raise HTTPException(400, "invalid request") from exc


@router.post("/audit", include_in_schema=False)
def internal_audit(
    payload: Any = Depends(_require_token_and_json),
    session: Session = Depends(get_db),
) -> dict[str, bool]:
    if not isinstance(payload, dict):
        raise HTTPException(400, "invalid request")

    actor = payload.get("actor")
    action = payload.get("action")
    entity = payload.get("entity", "backup")
    if not isinstance(actor, str) or not actor.strip():
        raise HTTPException(400, "invalid request")
    if not isinstance(action, str) or not action.strip():
        raise HTTPException(400, "invalid request")
    if entity != "backup":
        raise HTTPException(400, "invalid audit entity")

    raw_before = payload.get("before")
    raw_after = payload.get("after")
    if raw_before is not None and not isinstance(raw_before, dict):
        raise HTTPException(400, "invalid request")
    if raw_after is not None and not isinstance(raw_after, dict):
        raise HTTPException(400, "invalid request")

    entity_id = payload.get("entity_id")
    if entity_id is not None and not isinstance(entity_id, str):
        raise HTTPException(400, "invalid request")
    safe_entity_id = _clean_text(entity_id) if entity_id is not None else None
    if safe_entity_id is not None and len(safe_entity_id) > 128:
        safe_entity_id = safe_entity_id[:128]

    try:
        record_audit(
            session,
            actor=_clean_text(actor) or "unknown",
            action=_clean_text(action) or "unknown",
            entity="backup",
            entity_id=safe_entity_id,
            before=_sanitize_fields(raw_before) if raw_before is not None else None,
            after=_sanitize_fields(raw_after) if raw_after is not None else None,
        )
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise HTTPException(503, "audit unavailable") from exc
    return {"ok": True}


@router.api_route("/backup-access", methods=["GET", "POST"], include_in_schema=False)
def internal_backup_access(
    request: Request,
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    """Verify the current panel backup owner for the isolated gateway (S17).

    Reads the signed panel session and honors a presented remember token
    without rotating it. Denials never include user metadata.
    """
    _require_token(request)
    user_id = request.session.get("user_id")
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise _backup_access_denied(401, "unauthorized")
    browser_row = panel_sessions.resolve_browser_session(
        session, request.session.get("panel_browser_session")
    )
    browser_valid = browser_row is not None and browser_row.user_id == user_id
    remember_hash = request.session.get("panel_remember_hash")
    if remember_hash is not None:
        remember_row = panel_sessions.resolve_hash(session, remember_hash)
        if remember_row is None or remember_row.user_id != user_id:
            raise _backup_access_denied(401, "unauthorized")
    raw_remember = request.cookies.get(REMEMBER_COOKIE)
    record = panel_sessions.resolve(session, raw_remember) if raw_remember else None
    if raw_remember and (record is None or record.user_id != user_id):
        raise _backup_access_denied(401, "unauthorized")
    if (
        record is not None
        and remember_hash is not None
        and record.token_hash != remember_hash
    ):
        raise _backup_access_denied(401, "unauthorized")
    # A missing/expired browser-session row must still fall back to a valid
    # remembered login; deny only when neither credential is valid.
    if not browser_valid and record is None:
        raise _backup_access_denied(401, "unauthorized")
    user = session.get(User, user_id)
    if user is None or not user.active or is_locked(user):
        raise _backup_access_denied(401, "unauthorized")
    if not user.backup_owner:
        raise _backup_access_denied(403, "backup owner required")
    return {"username": user.username, "user_id": user.id}
