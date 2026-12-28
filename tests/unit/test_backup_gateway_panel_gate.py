"""Gateway-level fail-closed panel authorization gate contracts (S17)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.backup_gateway.access import (
    PanelAccessDenied,
    PanelAccessUnavailable,
    PanelIdentity,
)

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeAudit,
    FakeClock,
    identity_and_recipient,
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


class _TogglePanelAccess:
    def __init__(self) -> None:
        self.mode = "allow"
        self.calls = 0

    async def verify(self, cookies, *, expected_username: str) -> PanelIdentity:
        self.calls += 1
        if self.mode == "denied":
            raise PanelAccessDenied("panel_denied")
        if self.mode == "unavailable":
            raise PanelAccessUnavailable("unreachable")
        return PanelIdentity(username=expected_username, user_id=1)


def _app(tmp_path: Path, access=None):
    settings = make_settings(tmp_path)
    provision_state(settings, passphrase=PASS)
    identity, recipient = identity_and_recipient()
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
    if access is None:
        app = make_app(settings, clock, audit)
    else:
        from app.backup_gateway.app import create_app

        app = create_app(
            settings,
            clock=clock,
            audit_transport=audit.transport(),
            panel_access_client=access,
        )
    return settings, identity, app, audit, clock


def _ticket_from(response) -> str:
    header = response.headers["set-cookie"]
    marker = "lumat_backup_download="
    start = header.index(marker) + len(marker)
    return header[start:].split(";", 1)[0]


def test_panel_authorization_is_checked_before_session_and_on_every_request(
    tmp_path: Path,
):
    access = _TogglePanelAccess()
    settings, _identity, app, audit, _clock = _app(tmp_path, access)
    client = TestClient(app)

    access.mode = "denied"
    denied = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert denied.status_code == 401
    assert "lumat_backup_session" not in denied.headers.get("set-cookie", "")
    assert any(
        e["action"] == "backup.session_failed"
        and e["after"] == {"result": "panel_access_denied"}
        for e in audit.events
    )

    access.mode = "unavailable"
    unavailable = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "panel authorization unavailable"}
    assert "lumat_backup_session" not in unavailable.headers.get("set-cookie", "")
    assert any(
        e["after"] == {"result": "panel_access_unavailable"} for e in audit.events
    )

    access.mode = "allow"
    login = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert login.status_code == 204
    session_cookie = client.cookies.get("lumat_backup_session")

    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)

    headers = {
        "Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    }
    calls_before = access.calls
    assert client.get("/panel/api/backups/status").status_code == 200
    assert client.get("/panel/api/backups/status").status_code == 200
    assert access.calls > calls_before

    # Every protected operation rechecks panel authorization.
    access.mode = "denied"
    assert client.get("/panel/api/backups/status").status_code == 401
    assert client.post(
        "/panel/api/backups/key",
        json={
            "passphrase": PASS,
            "public_key": _identity.to_public().__str__(),
            "confirm_custody": True,
            "rotate": True,
        },
    ).status_code == 401
    assert client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    ).status_code == 401
    denied_download = client.get(
        f"/panel/api/backups/{FILENAME}/download", headers=headers
    )
    assert denied_download.status_code == 401
    assert denied_download.content != b"age-encryption.org/v1"
    assert any(e["after"] == {"result": "panel_access_denied"} for e in audit.events)

    # Panel denial revokes the pending ticket: after access returns, it is gone (401),
    # not a binding mismatch (403).
    access.mode = "allow"
    replay = client.get(f"/panel/api/backups/{FILENAME}/download", headers=headers)
    assert replay.status_code == 401
    assert replay.json() == {"detail": "download authorization required"}

    # API unavailability fails closed without metadata or bytes.
    access.mode = "unavailable"
    status_unavailable = client.get("/panel/api/backups/status")
    assert status_unavailable.status_code == 503
    assert status_unavailable.json() == {"detail": "panel authorization unavailable"}
    assert "backups" not in status_unavailable.json()
    fresh = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert fresh.status_code == 503
    assert "set-cookie" not in fresh.headers
    rendered = json.dumps(audit.events)
    assert PASS not in rendered
    assert ticket not in rendered
    assert session_cookie not in rendered
    assert str(settings.state_dir) not in rendered
