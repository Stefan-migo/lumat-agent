"""DB-backed gateway + main API panel authorization lifecycle (S17)."""

from __future__ import annotations

import secrets
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx
import psycopg
import pyrage
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from _testdb import admin_database_url
from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.state import StateStore
from app.db import SessionLocal
from app.main import app as main_app, create_app as create_main_app
from app.models import AuditLog, User
from app.panel.provision_backup_owner import provision_backup_owner
from app.services.users import hash_password

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeAudit,
    FakeClock,
    identity_and_recipient,
    make_backup_file,
    make_settings,
    ok_attempt,
    ok_restore,
    provision_state,
    register_key,
    ts,
    write_manifest,
)

TOKEN = "gateway-panel-access-token"
PASS = f"gateway-passphrase-{secrets.token_hex(6)}"
OWNER_PASS = f"owner-pass-{secrets.token_hex(4)}"
ADMIN_PASS = f"admin-pass-{secrets.token_hex(4)}"
NEW_OWNER_PASS = f"owner-new-pass-{secrets.token_hex(4)}"
ACCESS_URL = "http://api.internal/panel/api/internal/backup-access"


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE audit_log, panel_sessions, users RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)


def _make_owner(username: str, password: str = OWNER_PASS) -> int:
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role="admin",
            active=True,
            backup_owner=True,
        )
        session.add(user)
        session.flush()
        user_id = user.id
        session.commit()
        return user_id


def _make_admin(username: str, password: str = ADMIN_PASS) -> int:
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role="admin",
            active=True,
        )
        session.add(user)
        session.flush()
        user_id = user.id
        session.commit()
        return user_id


def _panel_login(username: str, password: str = OWNER_PASS) -> TestClient:
    client = TestClient(create_main_app())
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    return client


def _panel_cookie_header(client: TestClient) -> str:
    parts = []
    for name in ("session", "lumat_remember"):
        value = client.cookies.get(name)
        if value:
            parts.append(f"{name}={value}")
    return "; ".join(parts)


def _setup_gateway(tmp_path: Path, *, owner: str = "owner", register: bool = True):
    settings = make_settings(
        tmp_path,
        audit_token=TOKEN,
        panel_access_url=ACCESS_URL,
    )
    provision_state(settings, username=owner, passphrase=PASS)
    identity, recipient = identity_and_recipient()
    if register:
        register_key(settings, recipient)
    entry = make_backup_file(settings.backups_dir)
    write_manifest(
        settings.backups_dir,
        [entry],
        last_attempt=ok_attempt(),
        last_restore_test=ok_restore(),
    )
    clock = FakeClock(ts("2026-11-27T04:00:00Z"))
    audit = FakeAudit()
    from app.backup_gateway.app import create_app

    gateway = create_app(
        settings,
        clock=clock,
        audit_transport=audit.transport(),
        panel_access_transport=httpx.ASGITransport(app=main_app),
    )
    return settings, identity, recipient, gateway, audit, clock


def _cookie_value(response: httpx.Response, name: str) -> str:
    header = response.headers["set-cookie"]
    marker = f"{name}="
    start = header.index(marker) + len(marker)
    return header[start:].split(";", 1)[0]


async def _gateway_open(
    gateway, panel_cookies: str, passphrase: str = PASS
) -> str:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="https://gateway.test"
    ) as client:
        response = await client.post(
            "/panel/api/backups/session",
            json={"passphrase": passphrase},
            headers={"Cookie": panel_cookies},
        )
        assert response.status_code == 204, response.text
        return _cookie_value(response, "lumat_backup_session")


async def _gateway_request(
    gateway, method: str, path: str, cookie: str, **kwargs
) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="https://gateway.test"
    ) as client:
        return await client.request(
            method, path, headers={"Cookie": cookie}, **kwargs
        )


def _run_gateway_cli(settings, *args: str, stdin: str):
    env = os.environ.copy()
    env["BACKUP_GATEWAY_STATE_DIR"] = str(settings.state_dir)
    env["BACKUP_GATEWAY_BCRYPT_ROUNDS"] = "4"
    return subprocess.run(
        [sys.executable, "-m", "app.backup_gateway.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        timeout=30,
    )


def test_real_panel_owner_download_then_logout_revokes_session_and_pending_ticket(
    tmp_path: Path,
):
    owner_id = _make_owner("owner")
    panel = _panel_login("owner")
    settings, identity, _recipient, gateway, _audit, _clock = _setup_gateway(tmp_path)

    async def drive() -> None:
        panel_cookies = _panel_cookie_header(panel)
        session = await _gateway_open(gateway, panel_cookies)
        combined = f"{panel_cookies}; lumat_backup_session={session}"

        status = await _gateway_request(gateway, "GET", "/panel/api/backups/status", combined)
        assert status.status_code == 200, status.text

        authorized = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert authorized.status_code == 200, authorized.text
        ticket = _cookie_value(authorized, "lumat_backup_download")
        downloaded = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{combined}; lumat_backup_download={ticket}",
        )
        assert downloaded.status_code == 200, downloaded.text
        original = (settings.backups_dir / FILENAME).read_bytes()
        assert pyrage.decrypt(downloaded.content, [identity]) == original

        # Pending ticket issued before logout; logout clears/revokes panel auth.
        pending = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert pending.status_code == 200
        pending_ticket = _cookie_value(pending, "lumat_backup_download")

        stale_panel_cookies = _panel_cookie_header(panel)
        logout = panel.post("/panel/api/logout")
        assert logout.status_code == 200
        cleared = _panel_cookie_header(panel)
        assert cleared == ""

        # Even replaying the captured pre-logout cookies is denied (revoked remember token).
        denied = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{stale_panel_cookies}; lumat_backup_session={session}; "
            f"lumat_backup_download={pending_ticket}",
        )
        assert denied.status_code == 401
        assert "age-encryption" not in denied.text
        assert "backups" not in denied.json()

        # After the denial the pending ticket is revoked, not merely mismatched.
        panel2 = _panel_login("owner")
        panel2_cookies = _panel_cookie_header(panel2)
        session2 = await _gateway_open(gateway, panel2_cookies)
        replay = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{panel2_cookies}; lumat_backup_session={session2}; "
            f"lumat_backup_download={pending_ticket}",
        )
        assert replay.status_code == 401
        assert replay.json() == {"detail": "download authorization required"}
        panel2.close()

    asyncio.run(drive())
    assert owner_id > 0
    with SessionLocal() as db:
        rows = list(db.scalars(select(AuditLog).where(AuditLog.entity == "backup")))
    assert rows == [] or all(row.action.startswith("backup.") for row in rows)


def test_revoked_remember_token_and_attention_to_session_identity_denies_gateway(
    tmp_path: Path,
):
    _make_owner("revoked-owner")
    panel = _panel_login("revoked-owner")
    _settings, _identity, _recipient, gateway, _audit, _clock = _setup_gateway(
        tmp_path, owner="revoked-owner"
    )

    async def drive() -> None:
        panel_cookies = _panel_cookie_header(panel)
        session = await _gateway_open(gateway, panel_cookies)
        combined = f"{panel_cookies}; lumat_backup_session={session}"
        assert (
            await _gateway_request(gateway, "GET", "/panel/api/backups/status", combined)
        ).status_code == 200

        # Revoke all remembered sessions from another live device (keeps that device).
        second = _panel_login("revoked-owner")
        try:
            revoked_all = second.post("/panel/api/sessions/revoke-all")
            assert revoked_all.status_code == 200
        finally:
            second.close()
        revoked = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined
        )
        assert revoked.status_code == 401
        assert revoked.json() == {"detail": "unauthorized"}

        authorized = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert authorized.status_code == 401
        assert "set-cookie" not in authorized.headers

    asyncio.run(drive())
    panel.close()


def test_deactivation_transfer_and_gateway_restart_enforce_persisted_state(
    tmp_path: Path,
):
    old_id = _make_owner("old-owner")
    new_id = _make_admin("new-owner")
    panel = _panel_login("old-owner")
    settings, _identity, _recipient, gateway, _audit, _clock = _setup_gateway(
        tmp_path, owner="old-owner"
    )

    async def drive() -> None:
        panel_cookies = _panel_cookie_header(panel)
        old_session = await _gateway_open(gateway, panel_cookies)
        combined = f"{panel_cookies}; lumat_backup_session={old_session}"
        assert (
            await _gateway_request(gateway, "GET", "/panel/api/backups/status", combined)
        ).status_code == 200

        # Deactivation denies new requests immediately.
        panel2 = _panel_login("old-owner")
        panel_cookies2 = _panel_cookie_header(panel2)
        old_session2 = await _gateway_open(gateway, panel_cookies2)
        combined2 = f"{panel_cookies2}; lumat_backup_session={old_session2}"
        with SessionLocal() as db:
            db.get(User, old_id).active = False
            db.commit()
        deactivated = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined2
        )
        assert deactivated.status_code == 401
        with SessionLocal() as db:
            db.get(User, old_id).active = True
            db.commit()
        panel2.close()

        pending = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert pending.status_code == 200
        pending_ticket = _cookie_value(pending, "lumat_backup_download")

        # Transfer panel owner capability: old owner loses access.
        provision_backup_owner("new-owner")
        with SessionLocal() as db:
            assert db.get(User, old_id).backup_owner is False
            assert db.get(User, new_id).backup_owner is True
        old_denied = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined
        )
        assert old_denied.status_code == 401 or old_denied.status_code == 403

        # New panel owner does not match gateway state owner -> fail closed.
        new_panel = _panel_login("new-owner", ADMIN_PASS)
        new_cookies = _panel_cookie_header(new_panel)
        mismatch = await _gateway_request(
            gateway,
            "GET",
            "/panel/api/backups/status",
            f"{new_cookies}; lumat_backup_session={old_session}",
        )
        assert mismatch.status_code in (401, 403, 503)

        # Gateway CLI transfer rotates passphrase, clears key and bumps auth generation.
        store = StateStore(settings.state_dir)
        new_pass = "transferred-gateway-pass-456"
        store.transfer_owner("new-owner", new_pass, bcrypt_rounds=4)
        state = store.load()
        assert state.owner_username == "new-owner"
        assert state.public_key is None
        assert state.fingerprint is None
        assert state.key_version == 0
        assert state.registered_at is None
        assert state.auth_generation == 1

        old_session_after_transfer = await _gateway_request(
            gateway,
            "GET",
            "/panel/api/backups/status",
            f"{new_cookies}; lumat_backup_session={old_session}",
        )
        assert old_session_after_transfer.status_code == 401

        # Restart: a fresh gateway process with the same state_dir still enforces both
        # the new passphrase and current panel authorization.
        from app.backup_gateway.app import create_app

        restarted = create_app(
            settings,
            clock=_clock,
            audit_transport=FakeAudit().transport(),
            panel_access_transport=httpx.ASGITransport(app=main_app),
        )
        wrong_old_pass = await _gateway_request(
            restarted,
            "POST",
            "/panel/api/backups/session",
            new_cookies,
            json={"passphrase": PASS},
        )
        assert wrong_old_pass.status_code == 401
        opened = await _gateway_request(
            restarted,
            "POST",
            "/panel/api/backups/session",
            new_cookies,
            json={"passphrase": new_pass},
        )
        assert opened.status_code == 204, opened.text
        new_session = _cookie_value(opened, "lumat_backup_session")
        status = await _gateway_request(
            restarted,
            "GET",
            "/panel/api/backups/status",
            f"{new_cookies}; lumat_backup_session={new_session}",
        )
        assert status.status_code == 200
        payload = status.json()
        assert payload["key"]["configured"] is False
        assert payload["backups"][0]["download_available"] is False

        # Old pending ticket cannot be used after transfer/restart.
        old_ticket = await _gateway_request(
            restarted,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{new_cookies}; lumat_backup_session={new_session}; "
            f"lumat_backup_download={pending_ticket}",
        )
        assert old_ticket.status_code in (401, 403, 409, 410)

        # Logout after restart still denies access.
        new_panel.post("/panel/api/logout")
        denied_after_logout = await _gateway_request(
            restarted,
            "GET",
            "/panel/api/backups/status",
            f"{new_cookies}; lumat_backup_session={new_session}",
        )
        assert denied_after_logout.status_code == 401
        new_panel.close()

    asyncio.run(drive())
    panel.close()


def test_live_gateway_session_without_valid_panel_session_is_denied_and_revokes_pending_ticket(
    tmp_path: Path,
):
    _make_owner("owner")
    panel = _panel_login("owner")
    _settings, _identity, _recipient, gateway, _audit, _clock = _setup_gateway(
        tmp_path
    )

    async def drive() -> None:
        panel_cookies = _panel_cookie_header(panel)
        session = await _gateway_open(gateway, panel_cookies)
        combined = f"{panel_cookies}; lumat_backup_session={session}"
        assert (
            await _gateway_request(
                gateway, "GET", "/panel/api/backups/status", combined
            )
        ).status_code == 200

        ticket_cookies = []
        for _ in range(2):
            authorized = await _gateway_request(
                gateway,
                "POST",
                f"/panel/api/backups/{FILENAME}/authorize",
                combined,
                json={"passphrase": PASS},
            )
            assert authorized.status_code == 200, authorized.text
            ticket_cookies.append(_cookie_value(authorized, "lumat_backup_download"))

        # Case 1: the browser has no panel cookies at all, only the still-live
        # gateway session (and the previously issued ticket).
        gateway_only = f"lumat_backup_session={session}"
        status_no_panel = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", gateway_only
        )
        assert status_no_panel.status_code == 401

        authorize_no_panel = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            gateway_only,
            json={"passphrase": PASS},
        )
        assert authorize_no_panel.status_code == 401
        assert "set-cookie" not in authorize_no_panel.headers

        download_no_panel = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{gateway_only}; lumat_backup_download={ticket_cookies[0]}",
        )
        assert download_no_panel.status_code == 401
        assert "age-encryption" not in download_no_panel.text
        assert "backups" not in download_no_panel.json()

        # Case 2 (stronger): the old device keeps its panel cookie string, but
        # every other device's panel session rows are revoked server-side.
        second = _panel_login("owner")
        try:
            revoked_all = second.post("/panel/api/sessions/revoke-all")
            assert revoked_all.status_code == 200
        finally:
            second.close()

        status_revoked = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined
        )
        assert status_revoked.status_code == 401

        authorize_revoked = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert authorize_revoked.status_code == 401
        assert "set-cookie" not in authorize_revoked.headers

        download_revoked = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{combined}; lumat_backup_download={ticket_cookies[1]}",
        )
        assert download_revoked.status_code == 401
        assert "backups" not in download_revoked.json()

        # A fresh valid panel session without a gateway session still requires
        # opening a gateway passphrase session, and the revoked tickets stay
        # rejected after re-authenticating.
        fresh_panel = _panel_login("owner")
        try:
            fresh_cookies = _panel_cookie_header(fresh_panel)
            status_no_gateway = await _gateway_request(
                gateway, "GET", "/panel/api/backups/status", fresh_cookies
            )
            assert status_no_gateway.status_code == 401

            fresh_session = await _gateway_open(gateway, fresh_cookies)
            fresh_combined = f"{fresh_cookies}; lumat_backup_session={fresh_session}"
            for ticket in ticket_cookies:
                replay = await _gateway_request(
                    gateway,
                    "GET",
                    f"/panel/api/backups/{FILENAME}/download",
                    f"{fresh_combined}; lumat_backup_download={ticket}",
                )
                assert replay.status_code == 401
                assert replay.json() == {
                    "detail": "download authorization required"
                }
        finally:
            fresh_panel.close()

    asyncio.run(drive())
    panel.close()


def test_new_owner_registers_own_credentials_and_public_key_after_transfer(
    tmp_path: Path,
):
    old_id = _make_owner("old-owner")
    new_id = _make_admin("new-owner")
    old_panel = _panel_login("old-owner")
    settings, _identity, old_recipient, gateway, _audit, _clock = _setup_gateway(
        tmp_path, owner="old-owner"
    )

    async def drive() -> None:
        old_cookies = _panel_cookie_header(old_panel)
        old_session = await _gateway_open(gateway, old_cookies)
        old_combined = f"{old_cookies}; lumat_backup_session={old_session}"
        pending = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            old_combined,
            json={"passphrase": PASS},
        )
        assert pending.status_code == 200, pending.text
        old_ticket = _cookie_value(pending, "lumat_backup_download")

        provision_backup_owner("new-owner")
        new_pass = "new-owner-gateway-pass-456"
        store = StateStore(settings.state_dir)
        store.transfer_owner("new-owner", new_pass, bcrypt_rounds=4)
        state = store.load()
        assert state.owner_username == "new-owner"
        assert state.public_key is None
        assert state.fingerprint is None
        assert state.key_version == 0
        assert state.auth_generation == 1
        with SessionLocal() as db:
            assert db.get(User, old_id).backup_owner is False
            assert db.get(User, new_id).backup_owner is True

        new_panel = _panel_login("new-owner", ADMIN_PASS)
        try:
            new_cookies = _panel_cookie_header(new_panel)
            new_session = await _gateway_open(gateway, new_cookies, new_pass)
            new_combined = f"{new_cookies}; lumat_backup_session={new_session}"

            status = await _gateway_request(
                gateway, "GET", "/panel/api/backups/status", new_combined
            )
            assert status.status_code == 200, status.text
            payload = status.json()
            assert payload["key"]["configured"] is False
            assert payload["key"]["fingerprint"] is None
            assert payload["key"]["version"] == 0
            assert payload["backups"][0]["download_available"] is False

            new_identity, new_recipient = identity_and_recipient()
            no_custody = await _gateway_request(
                gateway,
                "POST",
                "/panel/api/backups/key",
                new_combined,
                json={
                    "passphrase": new_pass,
                    "public_key": new_recipient,
                    "confirm_custody": False,
                },
            )
            assert no_custody.status_code == 400
            assert str(new_identity) not in no_custody.text

            registered = await _gateway_request(
                gateway,
                "POST",
                "/panel/api/backups/key",
                new_combined,
                json={
                    "passphrase": new_pass,
                    "public_key": new_recipient,
                    "confirm_custody": True,
                },
            )
            assert registered.status_code == 200, registered.text
            metadata = registered.json()
            assert metadata["configured"] is True
            assert metadata["public_key"] == new_recipient
            assert metadata["fingerprint"] == fingerprint_for(new_recipient)
            assert metadata["version"] == 1
            assert str(new_identity) not in registered.text
            assert new_pass not in registered.text
            state_after = store.load()
            assert state_after.public_key == new_recipient
            assert state_after.fingerprint == fingerprint_for(new_recipient)
            assert state_after.key_version == 1

            # The old owner's pending ticket is invalidated by the transfer /
            # new key registration and remains rejected on replay.
            old_ticket_attempt = await _gateway_request(
                gateway,
                "GET",
                f"/panel/api/backups/{FILENAME}/download",
                f"{new_combined}; lumat_backup_download={old_ticket}",
            )
            assert old_ticket_attempt.status_code == 401
            assert old_ticket_attempt.json() == {
                "detail": "download authorization required"
            }
            old_ticket_replay = await _gateway_request(
                gateway,
                "GET",
                f"/panel/api/backups/{FILENAME}/download",
                f"{new_combined}; lumat_backup_download={old_ticket}",
            )
            assert old_ticket_replay.status_code == 401
            assert old_ticket_replay.json() == {
                "detail": "download authorization required"
            }

            # The previous owner cannot open a session or substitute the key.
            old_after = _panel_login("old-owner")
            try:
                old_after_cookies = _panel_cookie_header(old_after)
                old_reauth = await _gateway_request(
                    gateway,
                    "POST",
                    "/panel/api/backups/session",
                    old_after_cookies,
                    json={"passphrase": PASS},
                )
                assert old_reauth.status_code == 401
                assert "set-cookie" not in old_reauth.headers

                old_substitute = await _gateway_request(
                    gateway,
                    "POST",
                    "/panel/api/backups/key",
                    f"{old_after_cookies}; lumat_backup_session={new_session}",
                    json={
                        "passphrase": new_pass,
                        "public_key": old_recipient,
                        "confirm_custody": True,
                        "rotate": True,
                    },
                )
                assert old_substitute.status_code == 401
                state_final = store.load()
                assert state_final.public_key == new_recipient
                assert state_final.key_version == 1
            finally:
                old_after.close()

            old_stale_status = await _gateway_request(
                gateway, "GET", "/panel/api/backups/status", old_combined
            )
            assert old_stale_status.status_code == 401
        finally:
            new_panel.close()

    asyncio.run(drive())
    old_panel.close()


def test_owner_password_change_revokes_other_devices_gateway_and_pending_ticket(
    tmp_path: Path,
):
    _make_owner("owner")
    device_a = _panel_login("owner")
    device_b = _panel_login("owner")
    settings, identity, _recipient, gateway, _audit, _clock = _setup_gateway(tmp_path)

    async def drive() -> None:
        cookies_a = _panel_cookie_header(device_a)
        cookies_b = _panel_cookie_header(device_b)
        session_a = await _gateway_open(gateway, cookies_a)
        session_b = await _gateway_open(gateway, cookies_b)
        combined_a = f"{cookies_a}; lumat_backup_session={session_a}"
        combined_b = f"{cookies_b}; lumat_backup_session={session_b}"

        pending_b = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined_b,
            json={"passphrase": PASS},
        )
        assert pending_b.status_code == 200, pending_b.text
        pending_ticket = _cookie_value(pending_b, "lumat_backup_download")

        changed = device_a.post(
            "/panel/api/me/password",
            json={
                "current_password": OWNER_PASS,
                "new_password": NEW_OWNER_PASS,
            },
        )
        assert changed.status_code == 200, changed.text

        internal_b = device_b.get(
            "/panel/api/internal/backup-access",
            headers={"X-Lumat-Audit-Token": TOKEN},
        )
        assert internal_b.status_code == 401

        status_b = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined_b
        )
        assert status_b.status_code == 401
        authorize_b = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined_b,
            json={"passphrase": PASS},
        )
        assert authorize_b.status_code == 401
        assert "set-cookie" not in authorize_b.headers
        download_b = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{combined_b}; lumat_backup_download={pending_ticket}",
        )
        assert download_b.status_code == 401
        assert "age-encryption" not in download_b.text

        # Device A (the one that changed the password) keeps working.
        status_a = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined_a
        )
        assert status_a.status_code == 200, status_a.text
        authorized_a = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined_a,
            json={"passphrase": PASS},
        )
        assert authorized_a.status_code == 200, authorized_a.text
        ticket_a = _cookie_value(authorized_a, "lumat_backup_download")
        downloaded_a = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{combined_a}; lumat_backup_download={ticket_a}",
        )
        assert downloaded_a.status_code == 200, downloaded_a.text
        assert pyrage.decrypt(downloaded_a.content, [identity]) == (
            settings.backups_dir / FILENAME
        ).read_bytes()

        # Device B's pending ticket was revoked by the denied attempt, not just
        # mismatched: a fresh login + gateway session cannot replay it.
        fresh_b = _panel_login("owner", "owner-new-pass-789")
        try:
            fresh_cookies = _panel_cookie_header(fresh_b)
            fresh_session = await _gateway_open(gateway, fresh_cookies)
            replay = await _gateway_request(
                gateway,
                "GET",
                f"/panel/api/backups/{FILENAME}/download",
                f"{fresh_cookies}; lumat_backup_session={fresh_session}; "
                f"lumat_backup_download={pending_ticket}",
            )
            assert replay.status_code == 401
            assert replay.json() == {"detail": "download authorization required"}
        finally:
            fresh_b.close()

    asyncio.run(drive())
    device_b.close()
    device_a.close()


def test_administrative_passphrase_recovery_invalidates_gateway_session_and_ticket(
    tmp_path: Path,
):
    _make_owner("owner")
    panel = _panel_login("owner")
    settings, identity, recipient, gateway, _audit, _clock = _setup_gateway(tmp_path)
    new_pass = "recovered-gateway-pass-789"

    async def drive() -> None:
        panel_cookies = _panel_cookie_header(panel)
        session = await _gateway_open(gateway, panel_cookies)
        combined = f"{panel_cookies}; lumat_backup_session={session}"
        pending = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": PASS},
        )
        assert pending.status_code == 200, pending.text
        pending_ticket = _cookie_value(pending, "lumat_backup_download")

        recovered = _run_gateway_cli(
            settings,
            "recover-passphrase",
            "--username",
            "owner",
            stdin=new_pass + "\n",
        )
        assert recovered.returncode == 0, recovered.stderr
        assert new_pass not in recovered.stdout + recovered.stderr
        state = StateStore(settings.state_dir).load()
        assert state.public_key == recipient
        assert state.fingerprint == fingerprint_for(recipient)
        assert state.key_version == 1
        assert state.auth_generation == 1

        stale_status = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", combined
        )
        assert stale_status.status_code == 401
        stale_authorize = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            combined,
            json={"passphrase": new_pass},
        )
        assert stale_authorize.status_code == 401
        assert "set-cookie" not in stale_authorize.headers

        old_pass = await _gateway_request(
            gateway,
            "POST",
            "/panel/api/backups/session",
            panel_cookies,
            json={"passphrase": PASS},
        )
        assert old_pass.status_code == 401
        assert "set-cookie" not in old_pass.headers

        opened = await _gateway_request(
            gateway,
            "POST",
            "/panel/api/backups/session",
            panel_cookies,
            json={"passphrase": new_pass},
        )
        assert opened.status_code == 204, opened.text
        new_session = _cookie_value(opened, "lumat_backup_session")
        fresh_combined = f"{panel_cookies}; lumat_backup_session={new_session}"

        status = await _gateway_request(
            gateway, "GET", "/panel/api/backups/status", fresh_combined
        )
        assert status.status_code == 200, status.text
        status_payload = status.json()
        assert status_payload["key"]["configured"] is True
        assert status_payload["key"]["fingerprint"] == fingerprint_for(recipient)
        assert status_payload["key"]["version"] == 1
        assert status_payload["backups"][0]["download_available"] is True

        stale_ticket = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{fresh_combined}; lumat_backup_download={pending_ticket}",
        )
        assert stale_ticket.status_code == 403
        assert stale_ticket.json() == {"detail": "download authorization invalid"}
        replay = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{fresh_combined}; lumat_backup_download={pending_ticket}",
        )
        assert replay.status_code == 401
        assert replay.json() == {"detail": "download authorization required"}

        authorized = await _gateway_request(
            gateway,
            "POST",
            f"/panel/api/backups/{FILENAME}/authorize",
            fresh_combined,
            json={"passphrase": new_pass},
        )
        assert authorized.status_code == 200, authorized.text
        ticket = _cookie_value(authorized, "lumat_backup_download")
        downloaded = await _gateway_request(
            gateway,
            "GET",
            f"/panel/api/backups/{FILENAME}/download",
            f"{fresh_combined}; lumat_backup_download={ticket}",
        )
        assert downloaded.status_code == 200, downloaded.text
        assert pyrage.decrypt(downloaded.content, [identity]) == (
            settings.backups_dir / FILENAME
        ).read_bytes()

    asyncio.run(drive())
    panel.close()
