"""Panel authorization lifecycle for the backup gateway internal access endpoint (S17)."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import PanelSession, User
from app.panel.provision_backup_owner import provision_backup_owner
from app.services import panel_sessions
from app.services.users import hash_password

TOKEN = "internal-backup-access-test-token"
HEADER = "X-Lumat-Audit-Token"
PATH = "/panel/api/internal/backup-access"


def _make_user(username: str, password: str = "pass-word-123", *, owner: bool = False) -> int:
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role="admin",
            active=True,
            backup_owner=owner,
        )
        session.add(user)
        session.flush()
        user_id = user.id
        session.commit()
        return user_id


def _login(client, username: str, password: str = "pass-word-123", *, remember: bool = True):
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": password, "remember": remember},
    )
    assert response.status_code == 200, response.text
    return response


def _access(client, *, method: str = "get"):
    return getattr(client, method)(
        PATH,
        headers={HEADER: TOKEN},
        follow_redirects=False,
    )


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)


def test_backup_access_token_gate_and_owner_only_payload(client, monkeypatch):
    owner_id = _make_user("owner-access", owner=True)
    _login(client, "owner-access")

    monkeypatch.delenv("BACKUP_GATEWAY_AUDIT_TOKEN", raising=False)
    unconfigured = _access(client)
    assert unconfigured.status_code == 503
    assert unconfigured.json() == {"detail": "audit endpoint not configured"}

    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    for headers in ({}, {HEADER: "wrong-token"}):
        denied = client.get(PATH, headers=headers)
        assert denied.status_code == 401
        assert denied.json() == {"detail": "unauthorized"}

    for method in ("get", "post"):
        ok = _access(client, method=method)
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"username": "owner-access", "user_id": owner_id}
        assert set(ok.json()) == {"username", "user_id"}
        assert "pass" not in ok.text.lower()
        assert "hash" not in ok.text.lower()


def test_backup_access_never_rotates_or_issues_remember_cookie(client):
    owner_id = _make_user("owner-remember", owner=True)
    login = _login(client, "owner-remember")
    original_remember = login.cookies.get("lumat_remember")
    original_session = login.cookies.get("session")
    with SessionLocal() as session:
        before = list(
            session.scalars(
                select(PanelSession).where(
                    PanelSession.user_id == owner_id,
                    PanelSession.token_hash.notlike("panel-session:%"),
                )
            )
        )
    assert len(before) == 1

    response = _access(client)
    assert response.status_code == 200
    assert "set-cookie" not in response.headers
    assert client.cookies.get("lumat_remember") == original_remember
    assert client.cookies.get("session") == original_session
    with SessionLocal() as session:
        after = list(
            session.scalars(
                select(PanelSession).where(
                    PanelSession.user_id == owner_id,
                    PanelSession.token_hash.notlike("panel-session:%"),
                )
            )
        )
    assert len(after) == 1
    assert after[0].token_hash == before[0].token_hash
    assert after[0].revoked_at is None


def test_backup_access_denies_missing_invalid_non_owner_and_deactivated_sessions(
    client, make_user
):
    assert _access(client).status_code == 401

    admin_id = _make_user("plain-admin")
    _login(client, "plain-admin")
    non_owner = _access(client)
    assert non_owner.status_code == 403
    assert non_owner.json() == {"detail": "backup owner required"}
    assert "plain-admin" not in non_owner.text
    assert str(admin_id) not in non_owner.text

    client.cookies.set("session", "tampered-panel-session")
    assert _access(client).status_code == 401

    client.post("/panel/api/logout")
    client.cookies.clear()
    owner_id = _make_user("deactivate-owner", owner=True)
    _login(client, "deactivate-owner")
    with SessionLocal() as session:
        session.get(User, owner_id).active = False
        session.commit()
    inactive = _access(client)
    assert inactive.status_code == 401
    assert "deactivate-owner" not in inactive.text
    assert str(owner_id) not in inactive.text


def test_backup_access_denies_locked_and_removed_capability_owner(client):
    owner_id = _make_user("locked-owner", owner=True)
    _login(client, "locked-owner")
    with SessionLocal() as session:
        session.get(User, owner_id).locked_until = datetime.now(timezone.utc) + timedelta(minutes=5)
        session.commit()
    locked = _access(client)
    assert locked.status_code == 401
    assert "locked-owner" not in locked.text

    with SessionLocal() as session:
        user = session.get(User, owner_id)
        user.locked_until = None
        user.backup_owner = False
        session.commit()
    removed = _access(client)
    assert removed.status_code == 403
    assert removed.json() == {"detail": "backup owner required"}


def test_backup_access_honors_revoked_and_expired_remember_tokens(client):
    owner_id = _make_user("revoked-remember-owner", owner=True)
    login = _login(client, "revoked-remember-owner")
    assert login.cookies.get("lumat_remember")
    assert login.cookies.get("session")
    with SessionLocal() as session:
        row = session.scalar(
            select(PanelSession).where(
                PanelSession.user_id == owner_id,
                PanelSession.token_hash.notlike("panel-session:%"),
            )
        )
        row.revoked_at = datetime.now(timezone.utc)
        session.commit()
    # The signed session cookie is still present, but the revoked remember token denies access.
    assert client.cookies.get("session")
    assert client.cookies.get("lumat_remember")
    revoked = _access(client)
    assert revoked.status_code == 401
    assert revoked.json() == {"detail": "unauthorized"}

    client.cookies.clear()
    _login(client, "revoked-remember-owner", remember=True)
    with SessionLocal() as session:
        row = session.scalar(
            select(PanelSession)
            .where(PanelSession.token_hash.notlike("panel-session:%"))
            .order_by(PanelSession.id.desc())
        )
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
    assert client.cookies.get("session")
    expired = _access(client)
    assert expired.status_code == 401
    assert expired.json() == {"detail": "unauthorized"}


def test_backup_access_falls_back_to_remember_after_browser_row_expiry(client):
    owner_id = _make_user("expired-browser-owner", owner=True)
    _login(client, "expired-browser-owner")
    with SessionLocal() as session:
        row = session.scalar(
            select(PanelSession).where(
                PanelSession.user_id == owner_id,
                PanelSession.token_hash.like("panel-session:%"),
            )
        )
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
    response = _access(client)
    assert response.status_code == 200
    assert response.json() == {
        "username": "expired-browser-owner",
        "user_id": owner_id,
    }


def test_backup_access_after_panel_logout_and_session_revocation(client):
    owner_id = _make_user("logout-owner", owner=True)
    _login(client, "logout-owner")
    old_session = client.cookies.get("session")
    old_remember = client.cookies.get("lumat_remember")
    assert _access(client).status_code == 200
    client.post("/panel/api/logout")
    assert client.cookies.get("session") is None
    assert client.cookies.get("lumat_remember") is None
    assert _access(client).status_code == 401

    # Replaying both old cookies after logout is rejected by the revoked remember token.
    client.cookies.set("session", old_session)
    client.cookies.set("lumat_remember", old_remember)
    replay = _access(client)
    assert replay.status_code == 401
    assert replay.json() == {"detail": "unauthorized"}
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(PanelSession).where(PanelSession.user_id == owner_id)
            )
        )
    assert rows and all(row.revoked_at is not None for row in rows)

    # A second live device revoking all other remembered sessions denies the first device.
    client.cookies.clear()
    _login(client, "logout-owner")
    first_session = client.cookies.get("session")
    first_remember = client.cookies.get("lumat_remember")
    from fastapi.testclient import TestClient
    from app.main import create_app

    second = TestClient(create_app())
    try:
        _login(second, "logout-owner")
        revoked = second.post("/panel/api/sessions/revoke-all")
        assert revoked.status_code == 200
    finally:
        second.close()
    client.cookies.clear()
    client.cookies.set("session", first_session)
    client.cookies.set("lumat_remember", first_remember)
    assert _access(client).status_code == 401


def test_backup_access_transfer_owner_removes_old_owner_access(client, make_user):
    old_id = _make_user("transfer-old", owner=True)
    new_id = _make_user("transfer-new")
    _login(client, "transfer-old")
    assert _access(client).status_code == 200

    provision_backup_owner("transfer-new")
    old_denied = _access(client)
    assert old_denied.status_code == 403
    assert old_denied.json() == {"detail": "backup owner required"}

    with SessionLocal() as session:
        assert session.get(User, old_id).backup_owner is False
        assert session.get(User, new_id).backup_owner is True

    client.post("/panel/api/logout")
    _login(client, "transfer-new")
    moved = _access(client)
    assert moved.status_code == 200
    assert moved.json() == {"username": "transfer-new", "user_id": new_id}


def test_owner_self_password_change_revokes_other_panel_sessions(client, monkeypatch):
    owner_password = secrets.token_urlsafe(12)
    new_password = secrets.token_urlsafe(12)
    owner_id = _make_user("self-password-owner", owner_password, owner=True)
    _login(client, "self-password-owner", owner_password)
    with SessionLocal() as session:
        token = panel_sessions.issue(session, owner_id, "other-device")
        session.commit()

    changed = client.post(
        "/panel/api/me/password",
        json={
            "current_password": owner_password,
            "new_password": new_password,
        },
    )
    assert changed.status_code == 200, changed.text
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(PanelSession)
                .where(PanelSession.user_id == owner_id)
                .order_by(PanelSession.id)
            )
        )
        other = session.scalar(
            select(PanelSession).where(
                PanelSession.token_hash == panel_sessions.hash_token(token)
            )
        )
    assert other is not None and other.revoked_at is not None
    assert any(row.revoked_at is None for row in rows)


def test_remember_false_logout_revokes_signed_session_and_replay_is_denied(client):
    """Regression: a remember-less login must still be server-side revocable on logout."""
    owner_id = _make_user("rememberless-owner", owner=True)
    login = _login(client, "rememberless-owner", remember=False)
    assert login.cookies.get("lumat_remember") is None
    old_session = login.cookies.get("session")
    assert _access(client).status_code == 200

    assert client.post("/panel/api/logout").status_code == 200
    client.cookies.clear()
    client.cookies.set("session", old_session)
    assert client.get("/panel/api/me").status_code == 401
    replay = _access(client)
    assert replay.status_code == 401
    assert replay.json() == {"detail": "unauthorized"}
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(PanelSession).where(
                    PanelSession.user_id == owner_id,
                    PanelSession.token_hash.like("panel-session:%"),
                )
            )
        )
    assert rows and all(row.revoked_at is not None for row in rows)


def test_revoked_remember_row_denies_session_only_replay_without_remember_cookie(client):
    """Regression: omitting lumat_remember must not bypass server-side remember revocation."""
    owner_id = _make_user("omit-remember-owner", owner=True)
    login = _login(client, "omit-remember-owner", remember=True)
    old_session = login.cookies.get("session")
    with SessionLocal() as session:
        row = session.scalar(
            select(PanelSession).where(
                PanelSession.user_id == owner_id,
                PanelSession.token_hash.notlike("panel-session:%"),
            )
        )
        row_id = row.id
    assert client.post(f"/panel/api/sessions/{row_id}/revoke").status_code == 200
    client.cookies.clear()
    client.cookies.set("session", old_session)
    assert client.get("/panel/api/me").status_code == 401
    assert _access(client).status_code == 401


def test_logout_remember_true_denies_session_only_replay_and_browser_row_recompute(client):
    from fastapi.testclient import TestClient
    from app.main import create_app

    owner_id = _make_user("logout-session-only", owner=True)
    login = _login(client, "logout-session-only")
    old_session = login.cookies.get("session")
    assert login.cookies.get("lumat_remember")
    assert client.post("/panel/api/logout").status_code == 200
    replay = TestClient(create_app())
    try:
        replay.cookies.set("session", old_session, path="/")
        assert replay.get("/panel/api/me").status_code == 401
        assert _access(replay).status_code == 401
    finally:
        replay.close()
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(PanelSession).where(PanelSession.user_id == owner_id)
            )
        )
    assert rows and all(row.revoked_at is not None for row in rows)


def test_backup_access_fails_closed_on_foreign_remember_and_revoked_browser_row(client):
    from fastapi.testclient import TestClient
    from app.main import create_app

    owner_id = _make_user("browser-row-owner", owner=True)
    _make_user("foreign-rem-user", owner=False)
    _login(client, "browser-row-owner")
    other = TestClient(create_app())
    try:
        foreign = _login(other, "foreign-rem-user").cookies.get("lumat_remember")
    finally:
        other.close()
    client.cookies.set("lumat_remember", foreign, path="/")
    me = client.get("/panel/api/me")
    assert me.status_code == 200 and me.json()["id"] == owner_id
    assert _access(client).status_code == 401
    with SessionLocal() as session:
        row = session.scalar(
            select(PanelSession).where(
                PanelSession.user_id == owner_id,
                PanelSession.token_hash.like("panel-session:%"),
            )
        )
        row.revoked_at = datetime.now(timezone.utc)
        session.commit()
    assert _access(client).status_code == 401
