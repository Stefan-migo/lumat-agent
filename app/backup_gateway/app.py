"""FastAPI application for the standalone backup gateway sidecar."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.background import BackgroundTask

from app.backup_gateway.access import (
    PanelAccessDenied,
    PanelAccessUnavailable,
    PanelAccessVerifier,
    panel_session_cookie_hash,
)
from app.backup_gateway.audit import AuditClient, AuditUnavailable
from app.backup_gateway.config import GatewaySettings
from app.backup_gateway.crypto import AgeEncryptStream
from app.backup_gateway.keys import fingerprint_for, validate_age_recipient
from app.backup_gateway.manifest import (
    BackupNotFound,
    BackupStore,
    BackupUnavailable,
    is_valid_backup_filename,
)
from app.backup_gateway.state import (
    StateConflict,
    GatewayState,
    StateError,
    StateNotConfigured,
    StateStore,
    iso_utc,
    verify_passphrase,
)
from app.backup_gateway.storage import BackupNotFound as StorageBackupNotFound
from app.backup_gateway.storage import BackupUnavailable as StorageBackupUnavailable
from app.backup_gateway.storage import UnsafeBackup, open_backup_file
from app.backup_gateway.tickets import (
    AuthLimiter,
    DownloadLimiter,
    RateLimitExceeded,
    TicketBindingMismatch,
    TicketExpired,
    TicketInvalid,
    TicketStore,
)

logger = logging.getLogger(__name__)

PREFIX = "/panel/api/backups"
SESSION_COOKIE = "lumat_backup_session"
TICKET_COOKIE = "lumat_backup_download"
AUDIT_HEADER = "X-Lumat-Audit-Token"


@dataclass
class SessionRecord:
    session_id: str
    owner: str
    expires_at: float
    auth_generation: int = 0
    panel_session_hash: str = ""


class SessionStore:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._sessions: dict[str, SessionRecord] = {}
        self._lock = threading.Lock()

    def issue(
        self,
        owner: str,
        ttl_seconds: int,
        *,
        auth_generation: int = 0,
        panel_session_hash: str = "",
    ) -> tuple[str, SessionRecord]:
        token = secrets.token_urlsafe(32)
        record = SessionRecord(
            session_id=secrets.token_hex(16),
            owner=owner,
            expires_at=self._clock() + ttl_seconds,
            auth_generation=auth_generation,
            panel_session_hash=panel_session_hash,
        )
        with self._lock:
            self._sessions[token] = record
        return token, record

    def resolve(self, token: str | None) -> SessionRecord | None:
        if not isinstance(token, str) or not token:
            return None
        with self._lock:
            record = self._sessions.get(token)
            if record is None:
                return None
            if record.expires_at <= self._clock():
                self._sessions.pop(token, None)
                return None
            return record


@dataclass
class Gateway:
    settings: GatewaySettings
    clock: Callable[[], float]
    state_store: StateStore
    backup_store: BackupStore
    sessions: SessionStore
    tickets: TicketStore
    auth_limiter: AuthLimiter
    download_limiter: DownloadLimiter
    audit: AuditClient
    panel_access: PanelAccessVerifier
    key_change_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    state_unusable: bool = False


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionBody(_StrictBody):
    passphrase: str


class KeyBody(_StrictBody):
    passphrase: str
    public_key: str
    confirm_custody: bool = False
    rotate: bool = False


class AuthorizeBody(_StrictBody):
    passphrase: str


def _load_state(gw: Gateway) -> GatewayState:
    if gw.state_unusable:
        raise HTTPException(503, "gateway state unavailable")
    try:
        return gw.state_store.load()
    except StateNotConfigured as exc:
        raise HTTPException(503, "gateway not provisioned") from exc
    except StateError as exc:
        raise HTTPException(503, "gateway state unavailable") from exc


async def _require_panel_access(
    request: Request,
    gw: Gateway,
    state: GatewayState,
    *,
    action: str,
    entity_id: str | None = None,
) -> None:
    try:
        await gw.panel_access.verify(
            request.cookies,
            expected_username=state.owner_username,
        )
    except PanelAccessDenied as exc:
        await _emit_required(
            gw,
            actor="unknown",
            action=action,
            entity_id=entity_id,
            after={"result": "panel_access_denied"},
        )
        raise HTTPException(401, "unauthorized") from exc
    except PanelAccessUnavailable as exc:
        await _emit_required(
            gw,
            actor="unknown",
            action=action,
            entity_id=entity_id,
            after={"result": "panel_access_unavailable"},
        )
        raise HTTPException(503, "panel authorization unavailable") from exc


async def _require_session(
    request: Request,
    gw: Gateway,
    state: GatewayState,
    *,
    action: str,
    entity_id: str | None = None,
) -> SessionRecord:
    record = gw.sessions.resolve(request.cookies.get(SESSION_COOKIE))
    if record is None or record.owner != state.owner_username:
        await _emit_required(
            gw,
            actor="unknown",
            action=action,
            entity_id=entity_id,
            after={"result": "session_required"},
        )
        raise HTTPException(401, "unauthorized")
    if (
        record.auth_generation != state.auth_generation
        or record.panel_session_hash != panel_session_cookie_hash(request.cookies)
    ):
        await _emit_required(
            gw,
            actor=state.owner_username,
            action=action,
            entity_id=entity_id,
            after={"result": "session_invalid"},
        )
        raise HTTPException(401, "unauthorized")
    await _require_panel_access(
        request,
        gw,
        state,
        action=action,
        entity_id=entity_id,
    )
    return record


async def _emit_required(gw: Gateway, **kwargs: Any) -> None:
    try:
        await gw.audit.emit(**kwargs)
    except AuditUnavailable as exc:
        raise HTTPException(503, "audit unavailable") from exc


async def _emit_best_effort(gw: Gateway, **kwargs: Any) -> None:
    try:
        await gw.audit.emit(**kwargs)
    except AuditUnavailable:
        logger.warning("backup gateway audit event failed: %s", kwargs.get("action"))


def _stage_rollback_state(state_path: Any, payload: bytes) -> Any:
    tmp_path = state_path.with_name(".gateway-state.rollback.tmp")
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    return tmp_path

def _discard_staged_state(staged_path: Any) -> None:
    try:
        staged_path.unlink(missing_ok=True)
    except OSError:
        pass

async def _serialize_key_changes(request: Request) -> AsyncIterator[None]:
    async with request.app.state.gateway.key_change_lock:
        yield


def _retry_headers(wait: float) -> dict[str, str]:
    return {"Retry-After": str(max(1, math.ceil(wait)))}


async def _reauth(
    gw: Gateway,
    state: GatewayState,
    passphrase: str,
    *,
    failure_action: str,
    entity_id: str | None = None,
) -> None:
    owner = state.owner_username
    wait = gw.auth_limiter.retry_after(owner)
    if wait > 0:
        await _emit_required(
            gw,
            actor=owner,
            action=failure_action,
            entity_id=entity_id,
            after={"result": "rate_limited"},
        )
        raise HTTPException(
            429,
            "too many attempts; try again later",
            headers=_retry_headers(wait),
        )
    if not verify_passphrase(passphrase, state.passphrase_hash):
        gw.auth_limiter.record_failure(owner)
        await _emit_required(
            gw,
            actor=owner,
            action=failure_action,
            entity_id=entity_id,
            after={"result": "invalid_credentials"},
        )
        raise HTTPException(401, "invalid credentials")
    gw.auth_limiter.record_success(owner)


def _set_cookie(
    response: Response,
    gw: Gateway,
    name: str,
    value: str,
    max_age: int,
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path=PREFIX,
        httponly=True,
        samesite="strict",
        secure=gw.settings.cookie_secure,
    )


def create_app(
    settings: GatewaySettings | None = None,
    *,
    clock: Callable[[], float] = time.time,
    audit_transport: Any = None,
    audit_client: AuditClient | None = None,
    panel_access_transport: Any = None,
    panel_access_client: PanelAccessVerifier | None = None,
) -> FastAPI:
    cfg = settings or GatewaySettings.from_env()
    audit = audit_client or AuditClient(
        cfg.audit_url, cfg.audit_token, transport=audit_transport
    )
    panel_access = panel_access_client or PanelAccessVerifier(
        cfg.panel_access_url,
        cfg.audit_token,
        transport=panel_access_transport,
    )
    gateway = Gateway(
        settings=cfg,
        clock=clock,
        state_store=StateStore(cfg.state_dir),
        backup_store=BackupStore(
            cfg.backups_dir, stale_after_seconds=cfg.stale_after_seconds
        ),
        sessions=SessionStore(clock),
        tickets=TicketStore(clock, ttl_seconds=cfg.ticket_ttl_seconds),
        auth_limiter=AuthLimiter(
            clock,
            max_failed=cfg.max_failed_attempts,
            lock_seconds=cfg.failed_lock_seconds,
        ),
        download_limiter=DownloadLimiter(
            clock,
            max_per_hour=cfg.downloads_per_hour,
            window_seconds=cfg.download_window_seconds,
            max_concurrent=1,
            state_dir=cfg.state_dir,
        ),
        audit=audit,
        panel_access=panel_access,
    )
    app = FastAPI(
        title="Lumat Backup Gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.gateway = gateway

    def _serialized_state_reader(handler: Any) -> Any:
        """Serialize state readers with key changes so no request observes an
        uncommitted key registration during its mandatory result audit."""

        @functools.wraps(handler)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            async with gateway.key_change_lock:
                return await handler(*args, **kwargs)

        return wrapped

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": "invalid request"})

    @app.exception_handler(Exception)
    async def _unexpected_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("backup gateway request failed")
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(f"{PREFIX}/session", status_code=204)
    async def create_session(request: Request, payload: SessionBody) -> Response:
        state = _load_state(gateway)
        await _require_panel_access(
            request,
            gateway,
            state,
            action="backup.session_failed",
        )
        await _reauth(
            gateway,
            state,
            payload.passphrase,
            failure_action="backup.session_failed",
        )
        await _emit_required(
            gateway,
            actor=state.owner_username,
            action="backup.session_opened",
            after={"result": "ok"},
        )
        token, _record = gateway.sessions.issue(
            state.owner_username,
            gateway.settings.session_ttl_seconds,
            auth_generation=state.auth_generation,
            panel_session_hash=panel_session_cookie_hash(request.cookies),
        )
        response = Response(status_code=204)
        _set_cookie(
            response,
            gateway,
            SESSION_COOKIE,
            token,
            gateway.settings.session_ttl_seconds,
        )
        return response

    @app.get(f"{PREFIX}/status")
    @_serialized_state_reader
    async def status(request: Request, response: Response) -> dict[str, Any]:
        state = _load_state(gateway)
        await _require_session(
            request, gateway, state, action="backup.status_denied"
        )
        payload = await asyncio.to_thread(
            gateway.backup_store.status_payload,
            state.key_metadata(),
            now=gateway.clock(),
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return payload

    @app.post(f"{PREFIX}/key")
    async def set_key(
        request: Request,
        payload: KeyBody,
        _serialized: None = Depends(_serialize_key_changes),
    ) -> dict[str, Any]:
        state = _load_state(gateway)
        await _require_session(
            request, gateway, state, action="backup.key_failed"
        )
        await _reauth(
            gateway,
            state,
            payload.passphrase,
            failure_action="backup.key_failed",
        )

        async def fail_key(result: str, status: int, detail: str) -> None:
            await _emit_required(
                gateway,
                actor=state.owner_username,
                action="backup.key_failed",
                after={"result": result},
            )
            raise HTTPException(status, detail)

        if payload.confirm_custody is not True:
            await fail_key(
                "custody_not_confirmed",
                400,
                "explicit custody confirmation is required",
            )
        try:
            recipient = validate_age_recipient(payload.public_key)
        except ValueError:
            await fail_key("invalid_age_recipient", 400, "invalid age recipient")
        assert recipient is not None
        existing = state.public_key is not None
        if existing and not payload.rotate:
            await fail_key(
                "rotation_required",
                409,
                "key already configured; rotation requires confirmation",
            )
        fingerprint = fingerprint_for(recipient)
        now_iso = iso_utc(gateway.clock())
        new_version = state.key_version + 1 if existing else 1
        before = (
            {
                "key_version": state.key_version,
                "fingerprint": state.fingerprint,
            }
            if existing
            else None
        )
        await _emit_required(
            gateway,
            actor=state.owner_username,
            action="backup.key_change_requested",
            before=before,
            after={
                "key_version": new_version,
                "fingerprint": fingerprint,
                "result": "requested",
            },
        )
        state_path = gateway.state_store.path
        try:
            staged_path = _stage_rollback_state(state_path, state_path.read_bytes())
        except OSError as exc:
            raise HTTPException(503, "gateway state unavailable") from exc
        try:
            saved = gateway.state_store.register_key(
                recipient,
                fingerprint,
                rotate=payload.rotate,
                now_iso=now_iso,
                expected_owner=state.owner_username,
                expected_auth_generation=state.auth_generation,
            )
        except StateConflict as exc:
            _discard_staged_state(staged_path)
            await fail_key(
                "state_changed",
                409,
                "gateway state changed; reauthorize",
            )
        except StateError as exc:
            _discard_staged_state(staged_path)
            await _emit_best_effort(
                gateway,
                actor=state.owner_username,
                action="backup.key_failed",
                after={"result": "state_update_failed"},
            )
            raise HTTPException(503, "gateway state unavailable") from exc
        written_bytes = (
            json.dumps(saved, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            + b"\n"
        )
        try:
            await _emit_required(
                gateway,
                actor=state.owner_username,
                action="backup.key_rotated" if existing else "backup.key_registered",
                before=before,
                after={
                    "key_version": saved["key_version"],
                    "fingerprint": saved["fingerprint"],
                    "result": "ok",
                },
            )
        except BaseException:
            # Only roll back our own write: a cross-process transfer or recovery
            # may have rewritten the state concurrently, and replacing it with
            # the pre-registration snapshot would clobber post-transfer state.
            try:
                current_bytes = state_path.read_bytes()
            except OSError:
                current_bytes = None
            still_ours = (
                written_bytes is not None and current_bytes == written_bytes
            )
            restored = False
            if still_ours:
                try:
                    os.replace(staged_path, state_path)
                    restored = True
                except OSError:
                    restored = False
            if not restored:
                gateway.state_unusable = True
                logger.critical("backup gateway state rollback failed")
                if still_ours:
                    try:
                        state_path.unlink()
                    except OSError:
                        pass
            raise
        _discard_staged_state(staged_path)
        gateway.tickets.invalidate_all()
        return {
            "configured": True,
            "public_key": saved["public_key"],
            "fingerprint": saved["fingerprint"],
            "registered_at": saved["registered_at"],
            "version": saved["key_version"],
        }

    @app.post(f"{PREFIX}/{{backup_id}}/authorize")
    @_serialized_state_reader
    async def authorize(
        backup_id: str, request: Request, payload: AuthorizeBody
    ) -> Response:
        state = _load_state(gateway)
        entity_id = backup_id if is_valid_backup_filename(backup_id) else None
        session = await _require_session(
            request,
            gateway,
            state,
            action="backup.download_authorize_failed",
            entity_id=entity_id,
        )
        owner = state.owner_username
        await _emit_required(
            gateway,
            actor=owner,
            action="backup.download_requested",
            entity_id=entity_id,
            after={"result": "requested"},
        )
        await _reauth(
            gateway,
            state,
            payload.passphrase,
            failure_action="backup.download_authorize_failed",
            entity_id=entity_id,
        )

        async def fail_authorize(result: str, status: int, detail: str) -> None:
            await _emit_required(
                gateway,
                actor=owner,
                action="backup.download_authorize_failed",
                entity_id=entity_id,
                after={"result": result},
            )
            raise HTTPException(status, detail)

        if state.public_key is None or state.fingerprint is None:
            await fail_authorize("key_not_configured", 409, "key not configured")
        if not is_valid_backup_filename(backup_id):
            await fail_authorize("invalid_backup", 404, "backup not found")
        try:
            await asyncio.to_thread(
                gateway.backup_store.get_download,
                backup_id,
                key_configured=True,
            )
        except BackupNotFound as exc:
            await fail_authorize("backup_not_found", 404, "backup not found")
            raise exc
        except BackupUnavailable as exc:
            await fail_authorize(
                f"unavailable:{exc.reason}",
                410,
                f"backup unavailable: {exc.reason}",
            )
            raise exc

        try:
            stamp = gateway.download_limiter.record_authorization(owner)
        except RateLimitExceeded as exc:
            await _emit_required(
                gateway,
                actor=owner,
                action="backup.download_authorize_failed",
                entity_id=backup_id,
                after={"result": "rate_limited"},
            )
            raise HTTPException(429, "download rate limit exceeded") from exc

        try:
            await gateway.audit.emit(
                actor=owner,
                action="backup.download_authorized",
                entity_id=backup_id,
                after={
                    "key_version": state.key_version,
                    "fingerprint": state.fingerprint,
                    "result": "authorized",
                },
            )
        except AuditUnavailable as exc:
            gateway.download_limiter.undo_authorization(owner, stamp)
            raise HTTPException(503, "audit unavailable") from exc

        token = gateway.tickets.issue(
            owner=owner,
            session_id=session.session_id,
            backup_id=backup_id,
            key_version=state.key_version,
            fingerprint=state.fingerprint,
            auth_generation=state.auth_generation,
            panel_session_hash=session.panel_session_hash,
        )
        response = JSONResponse(
            {
                "ok": True,
                "expires_in": gateway.settings.ticket_ttl_seconds,
                "filename": f"{backup_id}.age",
            }
        )
        _set_cookie(
            response,
            gateway,
            TICKET_COOKIE,
            token,
            gateway.settings.ticket_ttl_seconds,
        )
        return response

    @app.get(f"{PREFIX}/{{backup_id}}/download")
    @_serialized_state_reader
    async def download(backup_id: str, request: Request) -> Response:
        state = _load_state(gateway)
        safe_entity_id = backup_id if is_valid_backup_filename(backup_id) else None
        ticket_token = request.cookies.get(TICKET_COOKIE)
        try:
            session = await _require_session(
                request,
                gateway,
                state,
                action="backup.download_failed",
                entity_id=safe_entity_id,
            )
        except HTTPException as exc:
            if ticket_token and exc.status_code in (401, 403):
                gateway.tickets.revoke(ticket_token)
            raise
        owner = state.owner_username
        slot_released = True
        stream: AgeEncryptStream | None = None

        def release_slot() -> None:
            nonlocal slot_released
            if not slot_released:
                slot_released = True
                gateway.download_limiter.release_slot(owner)

        async def close_stream() -> None:
            if stream is not None:
                try:
                    await stream.aclose()
                except Exception:
                    logger.warning("backup gateway stream close failed")

        async def close_stream_and_release() -> None:
            try:
                await close_stream()
            finally:
                release_slot()

        try:
            if state.public_key is None or state.fingerprint is None:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=safe_entity_id,
                    after={"result": "key_not_configured"},
                )
                raise HTTPException(409, "key not configured")
            if not is_valid_backup_filename(backup_id):
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    after={"result": "invalid_backup"},
                )
                raise HTTPException(404, "backup not found")

            try:
                slot_acquired = gateway.download_limiter.try_acquire_slot(owner)
            except RateLimitExceeded as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "limiter_unavailable"},
                )
                raise HTTPException(503, "download limiter unavailable") from exc
            if not slot_acquired:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "download_in_progress"},
                )
                raise HTTPException(
                    429,
                    "download already in progress",
                    headers={"Retry-After": "1"},
                )
            slot_released = False

            token = request.cookies.get(TICKET_COOKIE)
            if not token:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "authorization_required"},
                )
                raise HTTPException(401, "download authorization required")
            try:
                gateway.tickets.consume(
                    token,
                    owner=owner,
                    session_id=session.session_id,
                    backup_id=backup_id,
                    key_version=state.key_version,
                    fingerprint=state.fingerprint,
                    auth_generation=state.auth_generation,
                    panel_session_hash=session.panel_session_hash,
                )
            except TicketInvalid as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "invalid_ticket"},
                )
                raise HTTPException(401, "download authorization required") from exc
            except TicketExpired as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "expired_ticket"},
                )
                raise HTTPException(410, "download authorization expired") from exc
            except TicketBindingMismatch as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": exc.kind},
                )
                if exc.kind == "key_changed":
                    raise HTTPException(
                        409, "download key changed; authorize again"
                    ) from exc
                raise HTTPException(403, "download authorization invalid") from exc

            try:
                record = await asyncio.to_thread(
                    gateway.backup_store.get_download,
                    backup_id,
                    key_configured=True,
                )
            except BackupNotFound as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "backup_not_found"},
                )
                raise HTTPException(410, "backup unavailable: missing") from exc
            except BackupUnavailable as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": f"unavailable:{exc.reason}"},
                )
                raise HTTPException(
                    410, f"backup unavailable: {exc.reason}"
                ) from exc

            try:
                handle, info = open_backup_file(
                    gateway.settings.backups_dir, backup_id
                )
            except (StorageBackupNotFound, UnsafeBackup) as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "unavailable:missing"},
                )
                raise HTTPException(410, "backup unavailable: missing") from exc
            except StorageBackupUnavailable as exc:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "unavailable:storage"},
                )
                raise HTTPException(503, "backup unavailable") from exc
            if info.st_size != record["size_bytes"]:

                async def reject_size() -> None:
                    try:
                        handle.close()
                    except Exception:
                        pass
                    await gateway.audit.emit(
                        actor=owner,
                        action="backup.download_failed",
                        entity_id=backup_id,
                        after={"result": "unavailable:size_mismatch"},
                    )

                await reject_size()
                raise HTTPException(410, "backup unavailable: size_mismatch")

            try:
                stream = AgeEncryptStream(handle, state.public_key)
                first_chunk = await stream.start()
            except Exception as exc:
                if stream is not None:
                    await stream.aclose()
                else:
                    try:
                        handle.close()
                    except Exception:
                        pass
                await _emit_best_effort(
                    gateway,
                    actor=owner,
                    action="backup.download_failed",
                    entity_id=backup_id,
                    after={"result": "encryption_unavailable"},
                )
                raise HTTPException(503, "encryption unavailable") from exc

            try:
                await gateway.audit.emit(
                    actor=owner,
                    action="backup.download_started",
                    entity_id=backup_id,
                    after={
                        "key_version": state.key_version,
                        "fingerprint": state.fingerprint,
                        "result": "started",
                    },
                )
            except AuditUnavailable as exc:
                await stream.aclose()
                raise HTTPException(503, "audit unavailable") from exc

            cleaned = False
            cleanup_lock = asyncio.Lock()

            async def cleanup(completed: bool) -> None:
                nonlocal cleaned, stream
                async with cleanup_lock:
                    if cleaned:
                        return
                    cleaned = True
                    try:
                        if stream is not None:
                            await stream.aclose()
                    finally:
                        release_slot()
                    action = (
                        "backup.download_completed"
                        if completed
                        else "backup.download_interrupted"
                    )
                    await _emit_best_effort(
                        gateway,
                        actor=owner,
                        action=action,
                        entity_id=backup_id,
                        after={
                            "key_version": state.key_version,
                            "fingerprint": state.fingerprint,
                            "result": "completed" if completed else "interrupted",
                        },
                    )

            async def body():
                completed = False
                try:
                    yield first_chunk
                    async for chunk in stream.iter_chunks():
                        yield chunk
                    completed = True
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup(False))
                    raise
                except GeneratorExit:
                    await asyncio.shield(cleanup(False))
                    raise
                except BaseException:
                    await asyncio.shield(cleanup(False))
                    raise
                else:
                    await asyncio.shield(cleanup(True))

            headers = {
                "Content-Disposition": f'attachment; filename="{backup_id}.age"',
                "Content-Type": "application/octet-stream",
                "Cache-Control": "private, no-store",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            }
            response = StreamingResponse(
                body(),
                headers=headers,
                background=BackgroundTask(cleanup, False),
            )
            response.delete_cookie(
                TICKET_COOKIE,
                path=PREFIX,
                secure=gateway.settings.cookie_secure,
                httponly=True,
                samesite="strict",
            )
            return response
        except HTTPException:
            await close_stream_and_release()
            raise
        except AuditUnavailable as exc:
            await close_stream_and_release()
            raise HTTPException(503, "audit unavailable") from exc
        except Exception as exc:
            await close_stream_and_release()
            raise HTTPException(503, "backup download unavailable") from exc
        except BaseException:
            # Release the limiter slot synchronously so a repeated cancellation
            # cannot keep it held, then close the stream without touching the
            # limiter again: a late close must never free a newer request's slot.
            release_slot()
            await asyncio.shield(close_stream())
            raise

    return app


app = create_app()
