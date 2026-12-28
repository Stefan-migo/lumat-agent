import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from starlette.middleware.sessions import SessionMiddleware

from app.config import get_settings
from app.db import SessionLocal
from app.models import AuditLog, User
from app.panel.api.deps import require_backup_owner_json
from app.services.users import verify_password

REPO_ROOT = Path(__file__).resolve().parents[2]


def _set_backup_owner(user_id: int) -> None:
    with SessionLocal() as session:
        session.get(User, user_id).backup_owner = True
        session.commit()


def _login(client, make_user, username, password, role="admin"):
    user_id = make_user(username, password, role=role)
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 200
    return user_id


def _probe_client(client) -> TestClient:
    settings = get_settings()
    probe = FastAPI()
    probe.add_middleware(
        SessionMiddleware,
        secret_key=settings.panel_session_secret,
        session_cookie="session",
        max_age=12 * 60 * 60,
        same_site="lax",
        https_only=False,
    )

    @probe.get("/panel/api/backups/probe")
    def probe_route(current=Depends(require_backup_owner_json)):
        return {"username": current.username, "backup_owner": current.backup_owner}

    probe_client = TestClient(probe)
    token = client.cookies.get("session")
    if token:
        probe_client.cookies.set("session", token)
    return probe_client


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.panel.provision_backup_owner", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )


def test_me_exposes_backup_owner_capability_without_private_fields(client, make_user):
    unauthenticated = client.get("/panel/api/me", follow_redirects=False)
    assert unauthenticated.status_code == 401
    assert unauthenticated.json() == {"detail": "unauthorized"}

    regular_id = _login(client, make_user, "me-regular", "regular-pass", role="operador")
    body = client.get("/panel/api/me").json()
    assert body["id"] == regular_id
    assert body["role"] == "operador"
    assert body["backup_owner"] is False
    for private in ("password_hash", "locked_until", "failed_logins"):
        assert private not in body

    client.post("/panel/api/logout")
    owner_id = _login(client, make_user, "me-owner", "owner-pass", role="admin")
    _set_backup_owner(owner_id)
    body = client.get("/panel/api/me").json()
    assert body["id"] == owner_id
    assert body["role"] == "admin"
    assert body["backup_owner"] is True
    for private in ("password_hash", "locked_until", "failed_logins"):
        assert private not in body


def test_backup_owner_dependency_denies_default_allows_owner(client, make_user):
    unauthenticated_probe = _probe_client(client)
    response = unauthenticated_probe.get("/panel/api/backups/probe")
    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}

    cases = [
        ("admin", False, 403),
        ("admin", True, 200),
        ("operador", False, 403),
        ("tecnico", False, 403),
    ]
    for index, (role, is_owner, expected) in enumerate(cases):
        client.post("/panel/api/logout")
        username = f"guard-{role}-{index}"
        user_id = _login(client, make_user, username, "guard-pass", role=role)
        if is_owner:
            _set_backup_owner(user_id)
        probe = _probe_client(client)
        response = probe.get("/panel/api/backups/probe")
        assert response.status_code == expected
        if expected == 200:
            assert response.json() == {"username": username, "backup_owner": True}
        else:
            assert response.json() == {"detail": "backup owner required"}


def test_common_admin_cannot_mutate_owner_account(client, make_user):
    owner_id = make_user("protected-owner", "owner-pass", role="admin")
    _set_backup_owner(owner_id)
    with SessionLocal() as session:
        owner = session.get(User, owner_id)
        owner.name = "Original Owner"
        owner.failed_logins = 3
        owner.locked_until = datetime.now(timezone.utc)
        session.commit()

    _login(client, make_user, "common-admin", "admin-pass", role="admin")

    attempts = [
        ("patch", f"/panel/api/users/{owner_id}", {"json": {"name": "Hijacked"}}),
        ("post", f"/panel/api/users/{owner_id}/toggle-active", {}),
        ("delete", f"/panel/api/users/{owner_id}", {}),
        ("post", f"/panel/api/users/{owner_id}/reset-password", {"json": {"password": "hijacked-pass"}}),
        ("post", f"/panel/api/users/{owner_id}/unlock", {}),
    ]
    for method, path, kwargs in attempts:
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json() == {"detail": "backup owner account is protected"}
        assert "user" not in response.json()

    with SessionLocal() as session:
        owner = session.get(User, owner_id)
        assert owner.name == "Original Owner"
        assert owner.active is True
        assert owner.failed_logins == 3
        assert owner.locked_until is not None
        assert verify_password("owner-pass", owner.password_hash)
        assert not verify_password("hijacked-pass", owner.password_hash)
        # Login itself is audited; the guarded mutations must add no audit entry.
        assert [row.action for row in session.scalars(select(AuditLog)) if row.action != "auth.login"] == []


def test_owner_keeps_self_service_and_admin_self_reset_stays_forbidden(client, make_user):
    owner_id = _login(client, make_user, "self-owner", "owner-pass", role="admin")
    _set_backup_owner(owner_id)

    assert client.get("/panel/api/me").json()["backup_owner"] is True
    profile = client.patch("/panel/api/me", json={"name": "Self Owner"})
    assert profile.status_code == 200
    assert profile.json()["user"]["name"] == "Self Owner"
    changed = client.post(
        "/panel/api/me/password",
        json={"current_password": "owner-pass", "new_password": "new-owner-pass"},
    )
    assert changed.status_code == 200
    with SessionLocal() as session:
        assert verify_password("new-owner-pass", session.get(User, owner_id).password_hash)

    # The guard blocks a *different* admin; the owner keeps the existing self routes.
    assert client.patch(f"/panel/api/users/{owner_id}", json={"position": "Owner"}).status_code == 200
    assert client.post(f"/panel/api/users/{owner_id}/unlock").status_code == 200
    assert client.post(f"/panel/api/users/{owner_id}/reset-password", json={"password": "hijacked-pass"}).status_code == 403
    assert client.post(f"/panel/api/users/{owner_id}/toggle-active").status_code == 403
    assert client.delete(f"/panel/api/users/{owner_id}").status_code == 403


def test_backup_owner_cannot_be_set_through_any_api_body(client, make_user):
    admin_id = _login(client, make_user, "body-admin", "admin-pass", role="admin")
    target_id = make_user("body-target", "target-pass", role="admin")

    responses = [
        client.post(
            "/panel/api/users",
            json={
                "username": "escalate-new",
                "password": "password1",
                "role": "admin",
                "backup_owner": True,
            },
        ),
        client.patch(f"/panel/api/users/{target_id}", json={"backup_owner": True}),
        client.patch("/panel/api/me", json={"backup_owner": True}),
    ]
    assert [response.status_code for response in responses] == [422, 422, 422]

    with SessionLocal() as session:
        assert session.scalar(select(User).where(User.username == "escalate-new")) is None
        assert session.get(User, target_id).backup_owner is False
        assert session.get(User, admin_id).backup_owner is False


def test_last_active_admin_guard_still_applies_to_regular_admins(client, make_user, monkeypatch):
    from app.services import users as user_service

    _login(client, make_user, "last-guard-admin", "admin-pass", role="admin")
    regular_id = make_user("last-regular-admin", "regular-pass", role="admin")
    monkeypatch.setattr(user_service, "active_admin_count", lambda _session: 1)

    response = client.delete(f"/panel/api/users/{regular_id}")
    assert response.status_code == 409
    assert response.json() == {"detail": "cannot delete the last active admin"}
    with SessionLocal() as session:
        assert session.get(User, regular_id) is not None


def test_single_owner_partial_unique_index_rejects_second_owner(client, make_user):
    first_id = make_user("index-owner-one", "password1", role="admin")
    second_id = make_user("index-owner-two", "password1", role="admin")
    with SessionLocal() as session:
        session.get(User, first_id).backup_owner = True
        session.commit()

    with SessionLocal() as session:
        session.get(User, second_id).backup_owner = True
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    with SessionLocal() as session:
        assert session.get(User, first_id).backup_owner is True
        assert session.get(User, second_id).backup_owner is False
        assert session.scalar(select(func.count()).select_from(User).where(User.backup_owner.is_(True))) == 1


def test_cli_provisions_owner_transfers_and_audits(client, make_user):
    first_id = make_user("cli-owner-one", "password1", role="admin")
    second_id = make_user("cli-owner-two", "password1", role="admin")

    first = _run_cli("cli-owner-one")
    assert first.returncode == 0, first.stderr
    assert "cli-owner-one" in first.stdout
    with SessionLocal() as session:
        assert session.get(User, first_id).backup_owner is True
        assert session.get(User, second_id).backup_owner is False
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "owner.provisioned").order_by(AuditLog.id)
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "system"
        assert audit.entity == "user"
        assert audit.entity_id == str(first_id)
        assert audit.before == {"previous_owner": None}
        assert audit.after == {"new_owner": "cli-owner-one"}
        assert "backup_owner" not in audit.before and "backup_owner" not in audit.after
        assert "password" not in str(audit.before).lower() and "password" not in str(audit.after).lower()

    transfer = _run_cli("cli-owner-two")
    assert transfer.returncode == 0, transfer.stderr
    with SessionLocal() as session:
        assert session.get(User, first_id).backup_owner is False
        assert session.get(User, second_id).backup_owner is True
        assert session.scalar(select(func.count()).select_from(User).where(User.backup_owner.is_(True))) == 1
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "owner.provisioned").order_by(AuditLog.id)
        ).all()
        assert len(audits) == 2
        assert audits[1].actor == "system"
        assert audits[1].entity == "user"
        assert audits[1].entity_id == str(second_id)
        assert audits[1].before == {"previous_owner": "cli-owner-one"}
        assert audits[1].after == {"new_owner": "cli-owner-two"}
        assert "backup_owner" not in audits[1].before and "backup_owner" not in audits[1].after


def test_cli_requires_username_argument(client):
    result = _run_cli()
    assert result.returncode != 0
    assert "usage" in result.stderr.lower()
    with SessionLocal() as session:
        assert session.scalars(select(AuditLog)).all() == []


@pytest.mark.parametrize(
    "case,message",
    [
        ("missing", "not found"),
        ("operador", "admin"),
        ("inactive", "inactive"),
    ],
)
def test_cli_rejects_missing_non_admin_and_inactive(client, make_user, case, message):
    if case == "operador":
        make_user("cli-operador", "password1", role="operador")
        username = "cli-operador"
    elif case == "inactive":
        admin_id = make_user("cli-inactive", "password1", role="admin")
        with SessionLocal() as session:
            session.get(User, admin_id).active = False
            session.commit()
        username = "cli-inactive"
    else:
        username = "cli-missing"

    result = _run_cli(username)
    assert result.returncode != 0
    assert message in result.stderr.lower()
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(User).where(User.backup_owner.is_(True))) == 0
        assert session.scalar(select(AuditLog).where(AuditLog.action == "owner.provisioned")) is None


def test_cli_rejected_attempt_preserves_existing_owner(client, make_user):
    owner_id = make_user("cli-current-owner", "password1", role="admin")
    make_user("cli-rejected-operador", "password1", role="operador")
    assert _run_cli("cli-current-owner").returncode == 0

    result = _run_cli("cli-rejected-operador")
    assert result.returncode != 0
    with SessionLocal() as session:
        assert session.get(User, owner_id).backup_owner is True
        assert session.scalar(select(func.count()).select_from(User).where(User.backup_owner.is_(True))) == 1
        audits = session.scalars(select(AuditLog).where(AuditLog.action == "owner.provisioned")).all()
        assert len(audits) == 1
