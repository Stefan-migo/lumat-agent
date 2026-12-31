from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import CodedDomainError, ErrorCode
from app.models import User, UserRole
from app.panel.api.deps import require_admin_json, require_operator_json, require_user_json
from app.panel.api.serializers import to_admin_user_dict, to_technician_dict
from app.panel.deps import get_db
from app.services import panel_sessions, users
from app.services.audit import record_audit

router = APIRouter(tags=["panel-api-users"])


class UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str
    role: str


class PasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str


class UserProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=30)
    position: str | None = Field(default=None, max_length=120)
    active: bool | None = None

    @field_validator("active")
    @classmethod
    def _reject_null_active(cls, value: bool | None) -> bool | None:
        if value is None:
            raise ValueError("active must be a boolean")
        return value


class ToggleActiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool | None = None

    @field_validator("active")
    @classmethod
    def _reject_null_active(cls, value: bool | None) -> bool | None:
        if value is None:
            raise ValueError("active must be a boolean")
        return value


class SelfPasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str


class SelfProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=30)


def _validate_username(username: str) -> str:
    value = username.strip()
    if not value:
        raise HTTPException(status_code=422, detail="username must not be blank")
    return value


def _validate_password(password: str) -> str:
    if len(password) < 8:
        raise HTTPException(status_code=422, detail="password must be at least 8 characters")
    return password


def _get_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return user


def _guard_backup_owner(current: User, user: User) -> None:
    """A common admin must never mutate the protected backup owner account (F2 S5)."""
    if user.backup_owner and user.id != current.id:
        raise HTTPException(status_code=403, detail="backup owner account is protected")


@router.get("/users/{user_id}")
def get_user(
    user_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return {"user": to_admin_user_dict(_get_user(session, user_id))}


@router.patch("/users/{user_id}")
def update_user_profile(
    user_id: int,
    body: UserProfileBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    user = _get_user(session, user_id)
    _guard_backup_owner(current, user)
    # `active` goes through the same domain lifecycle function as toggle-active.
    if "active" in body.model_fields_set and body.active is not None:
        if user.id == current.id:
            raise HTTPException(status_code=403, detail="admins cannot toggle their own account")
        before_active = to_admin_user_dict(user)
        try:
            user = users.set_user_active(session, user, body.active)
        except users.LastActiveAdminProtected as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LookupError as exc:
            session.rollback()
            raise HTTPException(status_code=404, detail="user not found") from exc
        after_active = to_admin_user_dict(user)
        if before_active["active"] != after_active["active"]:
            record_audit(
                session,
                actor=current.username,
                action="user.toggle_active",
                entity="user",
                entity_id=str(user.id),
                before=before_active,
                after=after_active,
            )
    changes = {
        field: getattr(body, field)
        for field in body.model_fields_set
        if field != "active"
    }
    for field, value in changes.items():
        if value is not None:
            value = value.strip()
            if not value:
                raise HTTPException(status_code=400, detail="profile fields cannot be empty")
            if field == "email":
                value = value.lower()
        changes[field] = value
    before = {field: getattr(user, field) for field, value in changes.items() if getattr(user, field) != value}
    after = {field: changes[field] for field in before}
    for field, value in changes.items():
        setattr(user, field, value)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="email already exists") from exc
    safe_user = to_admin_user_dict(user)
    if before:
        record_audit(session, actor=current.username, action="user.profile_update", entity="user", entity_id=str(user.id), before=before, after=after)
    session.commit()
    return {"user": safe_user}


@router.patch("/me")
def update_own_profile(
    body: SelfProfileBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_user_json),
) -> dict:
    user = _get_user(session, current.id)
    changes = {field: getattr(body, field) for field in body.model_fields_set}
    for field, value in changes.items():
        if value is not None:
            value = value.strip()
            if not value:
                raise HTTPException(status_code=400, detail="profile fields cannot be empty")
        changes[field] = value
    before = {field: getattr(user, field) for field, value in changes.items() if getattr(user, field) != value}
    after = {field: changes[field] for field in before}
    for field, value in changes.items():
        setattr(user, field, value)
    if before:
        record_audit(
            session,
            actor=current.username,
            action="user.self_profile_update",
            entity="user",
            entity_id=str(user.id),
            before=before,
            after=after,
        )
    session.commit()
    return {"user": {"name": user.name, "phone": user.phone}}


@router.post("/me/password")
def change_own_password(
    request: Request,
    body: SelfPasswordBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_user_json),
) -> dict:
    user = _get_user(session, current.id)
    if not users.verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=401, detail="password change failed")
    password = _validate_password(body.new_password)
    user.password_hash = users.hash_password(password)
    users.reset_login_state(session, user)
    if user.backup_owner:
        keep_ids: set[int] = set()
        current_record = getattr(request.state, "panel_session_record", None)
        if current_record is not None:
            keep_ids.add(current_record.id)
        remember_row = panel_sessions.resolve_hash(
            session, request.session.get("panel_remember_hash")
        )
        if remember_row is not None:
            keep_ids.add(remember_row.id)
        browser_row = panel_sessions.resolve_browser_session(
            session, request.session.get("panel_browser_session")
        )
        if browser_row is not None:
            keep_ids.add(browser_row.id)
        panel_sessions.revoke_all(session, user.id, keep_ids=keep_ids)
    record_audit(session, actor=current.username, action="user.change_password", entity="user", entity_id=str(user.id), before={"password": "[redacted]"}, after={"password": "[redacted]"})
    session.commit()
    return {"ok": True}


@router.post("/users/{user_id}/unlock")
def unlock_user(
    user_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    user = _get_user(session, user_id)
    _guard_backup_owner(current, user)
    before = {"locked_until": user.locked_until.isoformat() if user.locked_until else None, "failed_logins": user.failed_logins}
    users.reset_login_state(session, user)
    safe_user = to_admin_user_dict(user)
    record_audit(session, actor=current.username, action="user.unlock", entity="user", entity_id=str(user.id), before=before, after={"locked_until": None, "failed_logins": 0})
    session.commit()
    return {"user": safe_user}


@router.get("/users")
def list_users(
    session: Session = Depends(get_db), current: User = Depends(require_admin_json)
) -> dict:
    return {"users": [to_admin_user_dict(user) for user in users.list_users(session)]}


@router.get("/technicians")
def list_technicians(
    session: Session = Depends(get_db), current: User = Depends(require_operator_json)
) -> dict:
    technicians = users.list_assignable_users(
        session, domain="technicians", actor=current, limit=None
    )
    return {"technicians": [to_technician_dict(user) for user in technicians]}


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    username = _validate_username(body.username)
    password = _validate_password(body.password)
    if body.role not in {"admin", "operador", "tecnico"}:
        raise HTTPException(status_code=422, detail="role is invalid")
    try:
        user = users.create_user(session, username, password, body.role)
    except ValueError:
        raise HTTPException(status_code=409, detail="username already exists")
    safe_user = to_admin_user_dict(user)
    record_audit(
        session,
        actor=current.username,
        action="user.create",
        entity="user",
        entity_id=str(user.id),
        after=safe_user,
    )
    session.commit()
    return {"user": safe_user}


@router.post("/users/{user_id}/toggle-active")
def toggle_active(
    user_id: int,
    body: ToggleActiveBody | None = None,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    user = _get_user(session, user_id)
    _guard_backup_owner(current, user)
    if user.id == current.id:
        raise HTTPException(status_code=403, detail="admins cannot toggle their own account")
    before = to_admin_user_dict(user)
    requested = None if body is None else body.active
    try:
        user = users.set_user_active(session, user, requested)
    except users.LastActiveAdminProtected as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail="user not found") from exc
    safe_user = to_admin_user_dict(user)
    record_audit(
        session,
        actor=current.username,
        action="user.toggle_active",
        entity="user",
        entity_id=str(user.id),
        before=before,
        after=safe_user,
    )
    session.commit()
    return {"user": safe_user}


@router.delete("/users/{user_id}")
def delete_user_route(
    user_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    user = _get_user(session, user_id)
    _guard_backup_owner(current, user)
    if user.id == current.id:
        raise HTTPException(status_code=403, detail="admins cannot delete their own account")
    before = to_admin_user_dict(user)
    record_audit(
        session,
        actor=current.username,
        action="user.delete",
        entity="user",
        entity_id=str(user.id),
        before=before,
    )
    try:
        users.delete_user(session, user)
        session.commit()
    except users.LastActiveAdminProtected as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except users.UserDeleteBlocked as exc:
        session.rollback()
        raise CodedDomainError(
            ErrorCode.USER_DELETE_BLOCKED,
            str(exc),
            details={"references": exc.references},
        ) from exc
    except LookupError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail="user not found") from exc
    except IntegrityError as exc:
        session.rollback()
        raise CodedDomainError(
            ErrorCode.USER_DELETE_BLOCKED,
            "user is referenced by other records; deactivate instead",
            details={"references": []},
        ) from exc
    return {"ok": True}


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    body: PasswordBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    user = _get_user(session, user_id)
    _guard_backup_owner(current, user)
    if user.id == current.id:
        raise HTTPException(status_code=403, detail="admins cannot reset their own password")
    password = _validate_password(body.password)
    users.reset_password(session, user, password)
    safe_user = to_admin_user_dict(user)
    record_audit(
        session,
        actor=current.username,
        action="user.reset_password",
        entity="user",
        entity_id=str(user.id),
        after=safe_user,
    )
    session.commit()
    return {"user": safe_user}
