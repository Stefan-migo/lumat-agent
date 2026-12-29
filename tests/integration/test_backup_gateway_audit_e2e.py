"""Isolated integration: gateway audit client posts to the real internal audit endpoint + DB."""

from __future__ import annotations

import secrets
import asyncio
import json

import httpx
from sqlalchemy import select

from app.backup_gateway.app import create_app
from app.db import SessionLocal
from app.main import app as main_app
from app.models import AuditLog, User
from app.services.users import hash_password

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeClock,
    FakePanelAccess,
    identity_and_recipient,
    make_backup_file,
    make_settings,
    ok_attempt,
    ok_restore,
    provision_state,
    ts,
    write_manifest,
)

PASS = f"gateway-passphrase-{secrets.token_hex(6)}"
OWNER_PASS = f"owner-pass-{secrets.token_hex(4)}"
WRONG_PASS = f"wrong-pass-{secrets.token_hex(4)}"
TOKEN = "audit-test-token"


def test_gateway_audit_requests_persist_as_append_only_audit_rows(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    settings = make_settings(tmp_path, audit_token=TOKEN)
    provision_state(settings, passphrase=PASS)
    entry = make_backup_file(settings.backups_dir)
    write_manifest(
        settings.backups_dir,
        [entry],
        last_attempt=ok_attempt(),
        last_restore_test=ok_restore(),
    )
    with SessionLocal() as db:
        owner = User(
            username="owner",
            password_hash=hash_password(OWNER_PASS),
            role="admin",
            active=True,
            backup_owner=True,
        )
        db.add(owner)
        db.commit()
    clock = FakeClock(ts("2026-11-27T04:00:00Z"))
    gateway = create_app(
        settings,
        clock=clock,
        audit_transport=httpx.ASGITransport(app=main_app),
        panel_access_transport=httpx.ASGITransport(app=main_app),
    )
    identity, recipient = identity_and_recipient()

    async def drive() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main_app),
            base_url="https://api.test",
        ) as api:
            login = await api.post(
                "/panel/api/login",
                json={"username": "owner", "password": OWNER_PASS},
            )
            assert login.status_code == 200, login.text
            cookies = "".join(
                f"{name}={value}; "
                for name, value in api.cookies.items()
                if name in ("session", "lumat_remember")
            ).strip("; ")
        transport = httpx.ASGITransport(app=gateway)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway.test"
        ) as client:
            headers = {"Cookie": cookies}
            opened = await client.post(
                "/panel/api/backups/session",
                json={"passphrase": PASS},
                headers=headers,
            )
            assert opened.status_code == 204, opened.text
            set_cookie = opened.headers["set-cookie"]
            marker = "lumat_backup_session="
            start = set_cookie.index(marker) + len(marker)
            session_cookie = set_cookie[start:].split(";", 1)[0]
            headers = {"Cookie": f"{cookies}; lumat_backup_session={session_cookie}"}
            failed = await client.post(
                "/panel/api/backups/session",
                json={"passphrase": WRONG_PASS},
                headers=headers,
            )
            assert failed.status_code == 401
            registered = await client.post(
                "/panel/api/backups/key",
                json={
                    "passphrase": PASS,
                    "public_key": recipient,
                    "confirm_custody": True,
                },
                headers=headers,
            )
            assert registered.status_code == 200, registered.text
            authorized = await client.post(
                f"/panel/api/backups/{FILENAME}/authorize",
                json={"passphrase": PASS},
                headers=headers,
            )
            assert authorized.status_code == 200, authorized.text

    asyncio.run(drive())

    with SessionLocal() as session:
        all_rows = list(session.scalars(select(AuditLog).order_by(AuditLog.id)))
    rows = [row for row in all_rows if row.entity == "backup"]
    actions = [row.action for row in rows]
    assert "backup.session_opened" in actions
    assert "backup.session_failed" in actions
    assert "backup.key_registered" in actions
    assert "backup.download_authorized" in actions
    key_row = next(row for row in rows if row.action == "backup.key_registered")
    assert key_row.entity_id is None
    assert key_row.after["key_version"] == 1
    rendered = json.dumps(
        [(r.actor, r.action, r.entity_id, r.before, r.after) for r in all_rows],
        default=str,
    )
    assert PASS not in rendered
    assert "wrong-pass" not in rendered
    assert str(tmp_path) not in rendered
    assert str(identity) not in rendered
    assert recipient not in rendered
    assert "audit-test-token" not in rendered


def test_gateway_fails_closed_when_internal_audit_token_is_rejected(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", "different-server-token")
    settings = make_settings(tmp_path, audit_token=TOKEN)
    provision_state(settings, passphrase=PASS)
    gateway = create_app(
        settings,
        clock=FakeClock(ts("2026-11-27T04:00:00Z")),
        audit_transport=httpx.ASGITransport(app=main_app),
        panel_access_client=FakePanelAccess(),
    )

    async def drive():
        transport = httpx.ASGITransport(app=gateway)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway.test"
        ) as client:
            return await client.post(
                "/panel/api/backups/session", json={"passphrase": PASS}
            )

    response = asyncio.run(drive())
    assert response.status_code == 503
    assert response.json() == {"detail": "audit unavailable"}
    assert "lumat_backup_session" not in response.headers.get("set-cookie", "")
    with SessionLocal() as session:
        assert list(session.scalars(select(AuditLog))) == []
