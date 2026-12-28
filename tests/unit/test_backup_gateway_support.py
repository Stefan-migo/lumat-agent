"""Shared fixtures/helpers for the T3 backup gateway tests.

Synthetic backups and identities only. Nothing here touches a real database,
Docker daemon, production volume or network (httpx.MockTransport stands in for
the internal audit sink).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pyrage
from pyrage import x25519

from app.backup_gateway.config import GatewaySettings
from app.backup_gateway.state import StateStore

__test__ = False

REPO_ROOT = Path(__file__).resolve().parents[2]
FILENAME = "lumat-20261127T030001Z.sql.gz"


class FakeClock:
    def __init__(self, start: float | None = None) -> None:
        self.now = start if start is not None else ts("2026-11-27T04:00:00Z")

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def ts(value: str) -> float:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    ).timestamp()


def iso(value: float) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_settings(tmp_path: Path, **overrides: object) -> GatewaySettings:
    state_dir = tmp_path / "state"
    backups_dir = tmp_path / "backups"
    state_dir.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)
    values: dict[str, object] = {
        "state_dir": state_dir,
        "backups_dir": backups_dir,
        "audit_url": "http://audit.internal/panel/api/internal/audit",
        "audit_token": "audit-test-token",
        "panel_access_url": "http://api.internal/panel/api/internal/backup-access",
        "cookie_secure": False,
        "bcrypt_rounds": 4,
    }
    values.update(overrides)
    return GatewaySettings(**values)  # type: ignore[arg-type]


def provision_state(
    settings: GatewaySettings,
    *,
    username: str = "owner",
    passphrase: str = "gateway-passphrase-123",
) -> None:
    store = StateStore(settings.state_dir)
    if not store.exists():
        store.provision(
            username,
            passphrase,
            bcrypt_rounds=settings.bcrypt_rounds,
        )


def register_key(
    settings: GatewaySettings,
    recipient: str,
    *,
    rotate: bool = False,
    now: float | None = None,
) -> dict:
    from app.backup_gateway.keys import fingerprint_for

    store = StateStore(settings.state_dir)
    return store.register_key(
        recipient,
        fingerprint_for(recipient),
        rotate=rotate,
        now_iso=iso(now if now is not None else ts("2026-11-27T03:30:00Z")),
    )


def identity_and_recipient():
    identity = x25519.Identity.generate()
    return identity, str(identity.to_public())


def decrypt_bytes(ciphertext: bytes, identity) -> bytes:
    return pyrage.decrypt(ciphertext, [identity])


def make_backup_file(
    backups_dir: Path,
    name: str = FILENAME,
    payload: bytes = b"-- synthetic dump\nSELECT 42;\n",
) -> dict:
    raw = gzip.compress(payload)
    path = backups_dir / name
    path.write_bytes(raw)
    return {
        "filename": name,
        "created_at": iso(ts("2026-11-27T03:00:01Z")),
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "status": "ok",
    }


def write_manifest(
    backups_dir: Path,
    backups: list[dict],
    *,
    config: dict | None = None,
    last_attempt: dict | None = None,
    last_restore_test: dict | None = None,
) -> Path:
    manifest = {
        "schema": 1,
        "config": config
        if config is not None
        else {
            "backup_schedule": "0 3 * * *",
            "backup_timezone": "UTC",
            "restore_schedule": "0 4 * * 1",
            "restore_timezone": "UTC",
            "retention_days": 14,
        },
        "backups": backups,
        "last_attempt": last_attempt,
        "last_restore_test": last_restore_test,
    }
    path = backups_dir / "backups-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def ok_attempt(name: str = FILENAME, at: str = "2026-11-27T03:00:01Z") -> dict:
    return {
        "at": at,
        "status": "ok",
        "filename": name,
        "stage": "complete",
        "error": None,
    }


def failed_attempt(error: str = "pg_dump failed at /var/lib/docker/volumes/lumat_backups/_data/x") -> dict:
    return {
        "at": "2026-11-27T03:00:01Z",
        "status": "failed",
        "filename": None,
        "stage": "dump",
        "error": error,
    }


def ok_restore(name: str = FILENAME, at: str = "2026-11-27T03:10:00Z") -> dict:
    return {
        "at": at,
        "status": "ok",
        "backup_filename": name,
        "scope": ["customers", "messages"],
        "error": None,
    }


class FakeAudit:
    """httpx.MockTransport sink that records calls and can fail on demand."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.fail = False
        self.fail_actions: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content.decode("utf-8"))
        event["_headers"] = dict(request.headers)
        if self.fail or event.get("action") in self.fail_actions:
            return httpx.Response(503, json={"detail": "audit unavailable"})
        self.events.append(event)
        return httpx.Response(200, json={"ok": True})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    @property
    def actions(self) -> list[str]:
        return [e["action"] for e in self.events]


class FakePanelAccess:
    """Default panel-owner verifier for pre-S17 unit tests."""

    def __init__(self) -> None:
        self.mode = "allow"
        self.calls = 0

    async def verify(self, cookies, *, expected_username: str):
        from app.backup_gateway.access import (
            PanelAccessDenied,
            PanelAccessUnavailable,
            PanelIdentity,
        )

        self.calls += 1
        if self.mode == "denied":
            raise PanelAccessDenied("panel_denied")
        if self.mode == "unavailable":
            raise PanelAccessUnavailable("unavailable")
        return PanelIdentity(username=expected_username, user_id=1)


def make_app(settings: GatewaySettings, clock: FakeClock, audit: FakeAudit, panel_access=None):
    from app.backup_gateway.app import create_app

    return create_app(
        settings,
        clock=clock,
        audit_transport=audit.transport(),
        panel_access_client=panel_access or FakePanelAccess(),
    )


def login(client, passphrase: str = "gateway-passphrase-123") -> None:
    response = client.post("/panel/api/backups/session", json={"passphrase": passphrase})
    assert response.status_code == 204, response.text


def authorize(client, backup_id: str = FILENAME, passphrase: str = "gateway-passphrase-123"):
    return client.post(
        f"/panel/api/backups/{backup_id}/authorize",
        json={"passphrase": passphrase},
    )


def age_stream(ciphertext: bytes, identity) -> bytes:
    out = io.BytesIO()
    pyrage.decrypt_io(io.BytesIO(ciphertext), out, [identity])
    return out.getvalue()
