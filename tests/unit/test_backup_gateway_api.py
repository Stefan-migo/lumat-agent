"""T3 HTTP contracts: session, status and key governance (S4/S6/S7/S8/S10/S13)."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import stat

import httpx
import pytest
from fastapi.testclient import TestClient
from pyrage import x25519

from app.backup_gateway.audit import AuditUnavailable
from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.state import StateStore

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeAudit,
    FakeClock,
    identity_and_recipient,
    login,
    make_app,
    make_backup_file,
    make_settings,
    ok_attempt,
    ok_restore,
    provision_state,
    register_key,
    ts,
    write_manifest,
)

PASS = "gateway-passphrase-123"


def _setup(tmp_path, *, key_identity=None, backups=True, manifest=True):
    settings = make_settings(tmp_path)
    provision_state(settings, passphrase=PASS)
    identity, recipient = key_identity or identity_and_recipient()
    if key_identity is not None:
        register_key(settings, recipient)
    clock = FakeClock(ts("2026-11-27T04:00:00Z"))
    audit = FakeAudit()
    if backups:
        entry = make_backup_file(settings.backups_dir)
        if manifest:
            write_manifest(
                settings.backups_dir,
                [entry],
                last_attempt=ok_attempt(entry["filename"], entry["created_at"]),
                last_restore_test=ok_restore(entry["filename"]),
            )
    app = make_app(settings, clock, audit)
    client = TestClient(app)
    return settings, identity, recipient, clock, audit, app, client


def _assert_no_paths(text: str, settings) -> None:
    assert str(settings.state_dir) not in text
    assert str(settings.backups_dir) not in text
    assert str(settings.state_dir.parent) not in text
    assert "/var/lib/docker" not in text


def test_session_cookie_flags_audit_lockout_and_expiry(tmp_path):
    settings, _identity, _recipient, clock, audit, _app, client = _setup(tmp_path)
    assert client.get("/panel/api/backups/status").status_code == 401
    assert client.get("/panel/api/backups/status").json() == {"detail": "unauthorized"}
    assert [event["action"] for event in audit.events] == [
        "backup.status_denied",
        "backup.status_denied",
    ]
    assert all(
        event["after"] == {"result": "session_required"} for event in audit.events
    )

    for _ in range(5):
        response = client.post(
            "/panel/api/backups/session", json={"passphrase": "wrong-passphrase"}
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "invalid credentials"}
        assert "wrong-passphrase" not in response.text
        assert "lumat_backup_session" not in response.headers.get("set-cookie", "")

    # Even the correct passphrase is refused while the owner is locked out.
    locked = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert locked.status_code == 429
    assert "set-cookie" not in locked.headers
    assert all("wrong-passphrase" not in json.dumps(e) for e in audit.events)
    assert all(PASS not in json.dumps(e) for e in audit.events)
    assert "backup.session_failed" in audit.actions

    clock.advance(901)
    ok = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert ok.status_code == 204, ok.text
    cookie = ok.headers["set-cookie"]
    lowered = cookie.lower()
    assert "lumat_backup_session=" in cookie
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "path=/panel/api/backups" in lowered
    assert "max-age=900" in lowered
    assert PASS not in ok.text and PASS not in cookie
    assert "backup.session_opened" in audit.actions
    _assert_no_paths(json.dumps(audit.events), settings)

    # Session works but expires after 900 s; a tampered cookie is rejected.
    assert client.get("/panel/api/backups/status").status_code == 200
    client.cookies.set("lumat_backup_session", "tampered")
    assert client.get("/panel/api/backups/status").status_code == 401
    login(client, PASS)
    clock.advance(901)
    expired = client.get("/panel/api/backups/status")
    assert expired.status_code == 401
    assert expired.json() == {"detail": "unauthorized"}
    assert "backups" not in expired.json()


def test_validation_errors_do_not_echo_passphrase_or_secret_input(tmp_path):
    _settings, _identity, _recipient, _clock, _audit, _app, client = _setup(tmp_path)
    for payload in (
        {},
        {"passphrase": ["very-secret-passphrase"]},
        {"passphrase": {"nested": "very-secret-passphrase"}},
        {"passphrase": "ok", "unexpected": "very-secret-passphrase"},
    ):
        response = client.post("/panel/api/backups/session", json=payload)
        assert response.status_code == 422
        assert response.json() == {"detail": "invalid request"}
        assert "very-secret-passphrase" not in response.text


def test_status_returns_full_safe_shape_from_manifest_and_state(tmp_path):
    identity, recipient = identity_and_recipient()
    settings, _identity, _recipient, _clock, _audit, _app, client = _setup(
        tmp_path, key_identity=(identity, recipient)
    )
    login(client, PASS)
    response = client.get("/panel/api/backups/status")
    assert response.status_code == 200, response.text
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("x-content-type-options") == "nosniff"
    payload = response.json()

    assert set(payload) == {
        "generated_at",
        "system_state",
        "generation",
        "schedule",
        "restore_test",
        "storage",
        "key",
        "backups",
    }
    assert payload["generated_at"] == "2026-11-27T04:00:00Z"
    assert payload["system_state"] == "healthy"
    entry = json.loads(
        (settings.backups_dir / "backups-manifest.json").read_text(encoding="utf-8")
    )["backups"][0]
    assert payload["generation"]["last_success_at"] == entry["created_at"]
    assert payload["generation"]["filename"] == entry["filename"]
    assert payload["generation"]["size_bytes"] == entry["size_bytes"]
    assert payload["generation"]["age_seconds"] == 3599
    assert payload["generation"]["last_attempt"]["status"] == "ok"
    assert payload["schedule"] == {
        "backup_schedule": "0 3 * * *",
        "backup_timezone": "UTC",
        "restore_schedule": "0 4 * * 1",
        "restore_timezone": "UTC",
        "retention_days": 14,
        "next_run_at": "2026-11-28T03:00:00Z",
    }
    assert payload["restore_test"] == {
        "last_success_at": "2026-11-27T03:10:00Z",
        "backup_filename": FILENAME,
        "scope": ["customers", "messages"],
    }
    assert payload["storage"] == {
        "available_backups": 1,
        "total_bytes": entry["size_bytes"],
        "retention_days": 14,
    }
    assert payload["key"] == {
        "configured": True,
        "public_key": recipient,
        "fingerprint": fingerprint_for(recipient),
        "registered_at": "2026-11-27T03:30:00Z",
        "version": 1,
    }
    assert payload["backups"] == [
        {
            "id": FILENAME,
            "filename": FILENAME,
            "created_at": entry["created_at"],
            "size_bytes": entry["size_bytes"],
            "format": "pg_dump+gzip",
            "integrity": "verified",
            "restore_verified": True,
            "download_available": True,
            "blocked_reason": None,
        }
    ]
    raw = response.text
    _assert_no_paths(raw, settings)
    state = json.loads((settings.state_dir / "gateway-state.json").read_text(encoding="utf-8"))
    assert state["passphrase_hash"] not in raw
    assert PASS not in raw


def test_status_degrades_safely_without_key_or_manifest(tmp_path):
    settings, _identity, _recipient, clock, _audit, _app, client = _setup(
        tmp_path, manifest=False
    )
    login(client, PASS)
    response = client.get("/panel/api/backups/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["system_state"] == "unconfigured"
    assert payload["schedule"]["backup_schedule"] is None
    assert payload["key"]["configured"] is False
    assert payload["key"]["public_key"] is None
    assert payload["key"]["version"] == 0
    assert payload["backups"][0]["integrity"] == "historical_gzip_only"
    assert payload["backups"][0]["download_available"] is False
    assert payload["backups"][0]["blocked_reason"] == "key_not_configured"
    assert payload["restore_test"] is None
    _assert_no_paths(response.text, settings)

    # Once a real manifest exists, age beyond the threshold reports stale.
    entry = make_backup_file(settings.backups_dir)
    write_manifest(
        settings.backups_dir,
        [entry],
        last_attempt=ok_attempt(entry["filename"], entry["created_at"]),
        last_restore_test=ok_restore(entry["filename"]),
    )
    clock.advance(30 * 3600)
    login(client, PASS)
    stale = client.get("/panel/api/backups/status").json()
    assert stale["system_state"] == "stale"


def test_key_registration_rotation_and_substitution_denied_and_audited(tmp_path):
    settings, _identity, _recipient, clock, audit, _app, client = _setup(
        tmp_path, backups=True, manifest=True
    )
    key_state = json.loads(
        (settings.state_dir / "gateway-state.json").read_text(encoding="utf-8")
    )

    # No session: denied without state mutation.
    unauth = client.post(
        "/panel/api/backups/key",
        json={
            "passphrase": PASS,
            "public_key": _recipient,
            "confirm_custody": True,
        },
    )
    assert unauth.status_code == 401
    assert json.loads(
        (settings.state_dir / "gateway-state.json").read_text(encoding="utf-8")
    ) == key_state

    login(client, PASS)
    identity1, recipient1 = identity_and_recipient()
    identity2, recipient2 = identity_and_recipient()
    private1 = str(identity1)
    private2 = str(identity2)

    def state_now() -> dict:
        return json.loads(
            (settings.state_dir / "gateway-state.json").read_text(encoding="utf-8")
        )

    def post_key(**overrides):
        body = {
            "passphrase": PASS,
            "public_key": recipient1,
            "confirm_custody": True,
        }
        body.update(overrides)
        return client.post("/panel/api/backups/key", json=body)

    # Invalid recipient, missing custody confirmation and wrong passphrase all fail closed.
    invalid = post_key(public_key="age1invalidchecksum")
    assert invalid.status_code == 400
    assert "invalid age recipient" in invalid.text
    assert state_now()["public_key"] is None

    no_custody = post_key(confirm_custody=False)
    assert no_custody.status_code == 400
    assert state_now()["public_key"] is None

    wrong_pass = post_key(passphrase="not-the-passphrase", public_key=recipient2)
    assert wrong_pass.status_code == 401
    assert state_now()["public_key"] is None

    before_events = len(audit.events)
    initial = post_key()
    assert initial.status_code == 200, initial.text
    metadata = initial.json()
    assert metadata == {
        "configured": True,
        "public_key": recipient1,
        "fingerprint": fingerprint_for(recipient1),
        "registered_at": "2026-11-27T04:00:00Z",
        "version": 1,
    }
    assert private1 not in initial.text
    assert PASS not in initial.text
    state = state_now()
    assert state["public_key"] == recipient1
    assert state["fingerprint"] == fingerprint_for(recipient1)
    assert state["key_version"] == 1
    assert state["registered_at"] == "2026-11-27T04:00:00Z"
    assert stat.S_IMODE((settings.state_dir / "gateway-state.json").stat().st_mode) == 0o600
    assert PASS not in json.dumps(state)
    assert private1 not in json.dumps(state)
    new_events = audit.events[before_events:]
    assert any(e["action"] == "backup.key_registered" for e in new_events)
    assert all(private1 not in json.dumps(e) and PASS not in json.dumps(e) for e in audit.events)
    _assert_no_paths(json.dumps(audit.events), settings)

    # Replacing an existing key requires explicit rotation.
    no_rotate = post_key(public_key=recipient2)
    assert no_rotate.status_code == 409
    assert state_now()["public_key"] == recipient1
    assert state_now()["key_version"] == 1

    clock.advance(120)
    rotated = post_key(public_key=recipient2, rotate=True)
    assert rotated.status_code == 200, rotated.text
    metadata2 = rotated.json()
    assert metadata2 == {
        "configured": True,
        "public_key": recipient2,
        "fingerprint": fingerprint_for(recipient2),
        "registered_at": "2026-11-27T04:02:00Z",
        "version": 2,
    }
    state2 = state_now()
    assert state2["public_key"] == recipient2
    assert state2["key_version"] == 2
    assert private2 not in json.dumps(state2)
    assert not list(settings.state_dir.glob("*.tmp"))
    assert any(e["action"] == "backup.key_rotated" for e in audit.events)
    assert any(e["action"] == "backup.key_failed" for e in audit.events)

    # A stolen session alone cannot substitute the key without the passphrase.
    substitution = post_key(
        passphrase="attacker-passphrase", public_key=recipient1, rotate=True
    )
    assert substitution.status_code == 401
    assert state_now() == state2
    status = client.get("/panel/api/backups/status")
    assert status.json()["key"]["version"] == 2
    assert status.json()["key"]["public_key"] == recipient2


def test_no_passphrase_private_key_or_ticket_material_in_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    identity, recipient = identity_and_recipient()
    settings, _identity, _recipient, _clock, _audit, _app, client = _setup(
        tmp_path, key_identity=(identity, recipient)
    )
    wrong = client.post(
        "/panel/api/backups/session", json={"passphrase": "wrong-secret-passphrase"}
    )
    assert wrong.status_code == 401
    login(client, PASS)
    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = authorized.headers["set-cookie"].split("lumat_backup_download=", 1)[1].split(";", 1)[0]
    assert client.get(f"/panel/api/backups/{FILENAME}/download").status_code == 200
    secret_identity = str(identity)
    for value in (
        PASS,
        "wrong-secret-passphrase",
        ticket,
        secret_identity,
        str(settings.state_dir),
        str(settings.backups_dir),
    ):
        assert value not in caplog.text


def test_key_registration_fails_closed_before_commit_when_result_audit_fails(
    tmp_path,
):
    settings, _identity, _recipient, _clock, audit, _app, client = _setup(
        tmp_path, backups=False, manifest=False
    )
    login(client, PASS)
    _identity2, recipient = identity_and_recipient()
    audit.fail_actions.add("backup.key_registered")

    response = client.post(
        "/panel/api/backups/key",
        json={"passphrase": PASS, "public_key": recipient, "confirm_custody": True},
    )
    assert response.status_code == 503
    saved = json.loads(
        (settings.state_dir / "gateway-state.json").read_text(encoding="utf-8")
    )
    assert saved["public_key"] is None
    assert saved["key_version"] == 0
    assert "backup.key_registered" not in audit.actions

    audit.fail_actions.clear()
    retry = client.post(
        "/panel/api/backups/key",
        json={"passphrase": PASS, "public_key": recipient, "confirm_custody": True},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["public_key"] == recipient
    assert "backup.key_registered" in audit.actions


def test_download_slot_released_when_stream_close_raises(tmp_path, monkeypatch):
    from app.backup_gateway import app as gateway_app

    identity, recipient = identity_and_recipient()
    settings, _identity, _recipient, _clock, _audit, app, client = _setup(
        tmp_path, key_identity=(identity, recipient)
    )
    login(client, PASS)
    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize",
        json={"passphrase": PASS},
    )
    assert authorized.status_code == 200, authorized.text

    class _BrokenStream:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def start(self):
            raise RuntimeError("stream boom")

        async def aclose(self) -> None:
            raise RuntimeError("close boom")

    monkeypatch.setattr(gateway_app, "AgeEncryptStream", _BrokenStream)
    response = client.get(f"/panel/api/backups/{FILENAME}/download")
    assert response.status_code == 503
    limiter = app.state.gateway.download_limiter
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")


def test_download_maps_storage_and_limiter_io_failures_to_503(tmp_path, monkeypatch):
    from app.backup_gateway import app as gateway_app
    from app.backup_gateway.storage import BackupUnavailable as StorageBackupUnavailable
    from app.backup_gateway.tickets import RateLimitExceeded

    identity, recipient = identity_and_recipient()
    settings, _identity, _recipient, _clock, audit, _app, client = _setup(
        tmp_path, key_identity=(identity, recipient)
    )
    login(client, PASS)

    def authorize() -> None:
        response = client.post(
            f"/panel/api/backups/{FILENAME}/authorize",
            json={"passphrase": PASS},
        )
        assert response.status_code == 200, response.text

    def failing_slot(*_args, **_kwargs):
        raise RateLimitExceeded("download limiter unavailable")

    monkeypatch.setattr(
        gateway_app.DownloadLimiter, "try_acquire_slot", failing_slot
    )
    authorize()
    limited = client.get(f"/panel/api/backups/{FILENAME}/download")
    assert limited.status_code == 503
    assert limited.json() == {"detail": "download limiter unavailable"}
    _assert_no_paths(limited.text, settings)
    monkeypatch.undo()

    def failing_open(*_args, **_kwargs):
        raise StorageBackupUnavailable("backup unavailable")

    monkeypatch.setattr(gateway_app, "open_backup_file", failing_open)
    authorize()
    unavailable = client.get(f"/panel/api/backups/{FILENAME}/download")
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "backup unavailable"}
    _assert_no_paths(unavailable.text, settings)
    assert any(
        event.get("after", {}).get("result") == "unavailable:storage"
        for event in audit.events
    )
    assert any(
        event.get("after", {}).get("result") == "limiter_unavailable"
        for event in audit.events
    )


class _ScriptedAudit:
    def __init__(self, action="", *, fail=False):
        self.action, self.fail = action, fail
        self.actions, self.afters = [], []
        self.started, self.release = asyncio.Event(), asyncio.Event()

    async def emit(self, *, action, after=None, **_kwargs):
        if action == self.action:
            self.action = ""
            self.started.set()
            await self.release.wait()
            if self.fail:
                raise AuditUnavailable("audit unavailable")
        self.actions.append(action)
        self.afters.append((action, after))

def _async_client(settings, audit):
    from app.backup_gateway.app import create_app
    from unit.test_backup_gateway_support import FakePanelAccess

    app = create_app(
        settings,
        clock=FakeClock(ts("2026-11-27T04:00:00Z")),
        audit_client=audit,
        panel_access_client=FakePanelAccess(),
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway.test"
    )

async def _async_login(client):
    opened = await client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert opened.status_code == 204

def _key_body(recipient, **extra):
    return {"passphrase": PASS, "public_key": recipient, "confirm_custody": True, **extra}

def _state(settings):
    path = settings.state_dir / "gateway-state.json"
    return json.loads(path.read_text(encoding="utf-8"))

def test_key_cancellation_during_result_audit_rolls_back(tmp_path):
    async def run():
        settings = make_settings(tmp_path)
        provision_state(settings, passphrase=PASS)
        _, recipient = identity_and_recipient()
        audit = _ScriptedAudit("backup.key_registered")
        async with _async_client(settings, audit) as client:
            await _async_login(client)
            task = asyncio.create_task(
                client.post("/panel/api/backups/key", json=_key_body(recipient))
            )
            await asyncio.wait_for(audit.started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        state = _state(settings)
        assert state["public_key"] is None and state["key_version"] == 0
        assert "backup.key_registered" not in audit.actions
        assert not list(settings.state_dir.glob("*.tmp"))
    asyncio.run(run())

def test_concurrent_key_rotations_serialize_and_keep_newer(tmp_path):
    async def run():
        settings = make_settings(tmp_path)
        provision_state(settings, passphrase=PASS)
        register_key(settings, identity_and_recipient()[1])
        _, r2 = identity_and_recipient()
        _, r3 = identity_and_recipient()
        audit = _ScriptedAudit("backup.key_rotated", fail=True)
        async with _async_client(settings, audit) as client:
            await _async_login(client)
            first = asyncio.create_task(
                client.post("/panel/api/backups/key", json=_key_body(r2, rotate=True))
            )
            await asyncio.wait_for(audit.started.wait(), 5)
            second = asyncio.create_task(
                client.post("/panel/api/backups/key", json=_key_body(r3, rotate=True))
            )
            await asyncio.sleep(0.05)
            assert not second.done()
            audit.release.set()
            first_response, second_response = await asyncio.gather(first, second)
        assert first_response.status_code == 503 and second_response.status_code == 200
        state = _state(settings)
        assert state["public_key"] == r3 and state["key_version"] == 2
        rotated = [a["fingerprint"] for n, a in audit.afters if n == "backup.key_rotated"]
        assert rotated == [fingerprint_for(r3)]
    asyncio.run(run())

def test_key_rollback_paths_fail_closed(tmp_path, monkeypatch):
    from app.backup_gateway import app as gateway_app

    recipient = identity_and_recipient()[1]
    settings, _i, _r, _c, audit, _a, client = _setup(
        tmp_path / "stage", backups=False, manifest=False
    )
    login(client, PASS)

    def no_space(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(gateway_app, "_stage_rollback_state", no_space)
    response = client.post("/panel/api/backups/key", json=_key_body(recipient))
    assert response.status_code == 503
    state = _state(settings)
    assert state["public_key"] is None and state["key_version"] == 0
    assert "backup.key_registered" not in audit.actions
    monkeypatch.undo()

    settings, _i, _r, _c, audit, app, client = _setup(
        tmp_path / "rollback", backups=False, manifest=False
    )
    login(client, PASS)
    real_replace = os.replace

    def failing_rollback_replace(src, dst):
        if str(src).endswith(".rollback.tmp"):
            raise OSError(errno.EROFS, "Read-only file system")
        return real_replace(src, dst)

    monkeypatch.setattr(gateway_app.os, "replace", failing_rollback_replace)
    audit.fail_actions.add("backup.key_registered")
    response = client.post("/panel/api/backups/key", json=_key_body(recipient))
    assert response.status_code == 503
    assert not (settings.state_dir / "gateway-state.json").exists()
    staged = settings.state_dir / ".gateway-state.rollback.tmp"
    assert json.loads(staged.read_text(encoding="utf-8"))["public_key"] is None
    assert "backup.key_registered" not in audit.actions
    assert app.state.gateway.state_unusable is True
    assert client.get("/panel/api/backups/status").status_code == 503
