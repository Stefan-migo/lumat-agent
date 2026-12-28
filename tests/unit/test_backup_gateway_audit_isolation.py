"""T3 gateway isolation, audit client sanitization and infra wiring contracts (S6/S8/S10)."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.backup_gateway.audit import AuditClient, AuditUnavailable, sanitize_audit_fields

from unit.test_backup_gateway_support import FILENAME

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_DIR = REPO_ROOT / "app" / "backup_gateway"
PROD_COMPOSE = REPO_ROOT / "infra" / "docker-compose.prod.yml"
DEV_COMPOSE = REPO_ROOT / "infra" / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "infra" / "Dockerfile.backup-gateway"
REQUIREMENTS = REPO_ROOT / "infra" / "backup-gateway" / "requirements.txt"
NGINX_PANEL = REPO_ROOT / "infra" / "nginx" / "panel.lumat.cl.conf"
NGINX_SNIPPETS = REPO_ROOT / "infra" / "nginx" / "snippets"

FORBIDDEN_ENV_NAMES = (
    "DATABASE_URL",
    "POSTGRES",
    "META_ACCESS_TOKEN",
    "META_PHONE_NUMBER_ID",
    "DEEPSEEK",
    "OPENAI",
    "OPENROUTER",
    "SMTP_",
    "APP_SECRET",
    "PANEL_SESSION_SECRET",
    "MEDIA_DIR",
    "VAPID",
)


def _load_compose(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").replace("!reset", "").replace("!override", "")
    return yaml.safe_load(text)


def _mount_target(mount: object) -> str:
    if isinstance(mount, str):
        parts = mount.split(":")
        return parts[1] if len(parts) >= 2 else ""
    if isinstance(mount, dict):
        return str(mount.get("target", ""))
    return ""


def _mount_text(mount: object) -> str:
    if isinstance(mount, str):
        return mount
    if isinstance(mount, dict):
        return json.dumps(mount)
    return str(mount)


def test_gateway_package_has_no_main_app_database_or_secret_imports():
    files = sorted(GATEWAY_DIR.rglob("*.py"))
    assert files, "app/backup_gateway has no modules yet"
    forbidden_modules = {
        "app.models",
        "app.db",
        "app.config",
        "sqlalchemy",
        "psycopg",
        "psycopg2",
    }
    for path in files:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not any(
                    name == bad or name.startswith(bad + ".") for bad in forbidden_modules
                ), f"{path.relative_to(REPO_ROOT)} imports forbidden module {name}"
                if name == "app" or name.startswith("app."):
                    assert name == "app.backup_gateway" or name.startswith(
                        "app.backup_gateway."
                    ), f"{path.relative_to(REPO_ROOT)} imports main app module {name}"
        for env_name in FORBIDDEN_ENV_NAMES:
            # Env lookups of main-app secrets must never appear in the sidecar.
            assert env_name not in text, (
                f"{path.relative_to(REPO_ROOT)} references forbidden env {env_name}"
            )


def test_prod_compose_gateway_is_read_only_isolated_and_unprivileged():
    compose = _load_compose(PROD_COMPOSE)
    gateway = compose["services"]["backup-gateway"]
    assert gateway["build"]["dockerfile"] == "infra/Dockerfile.backup-gateway"
    assert gateway["read_only"] is True
    assert gateway["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in gateway["security_opt"]
    assert "/tmp" in gateway["tmpfs"]
    assert not gateway.get("ports")
    assert gateway.get("networks") == ["default"]

    volumes = gateway.get("volumes", [])
    backups_mounts = [m for m in volumes if _mount_target(m) == "/backups"]
    state_mounts = [m for m in volumes if _mount_target(m) == "/state"]
    assert len(backups_mounts) == 1
    assert str(backups_mounts[0]).endswith(":ro")
    assert "backups" in str(backups_mounts[0])
    assert len(state_mounts) == 1
    assert not str(state_mounts[0]).endswith(":ro")
    assert "backup-gateway-state" in str(state_mounts[0])
    joined_volumes = " ".join(_mount_text(m) for m in volumes)
    assert "docker.sock" not in joined_volumes
    assert "media" not in joined_volumes
    assert "/backups" not in joined_volumes.replace(str(backups_mounts[0]), "")

    env = gateway.get("environment", {})
    assert env.get("BACKUP_GATEWAY_STATE_DIR") == "/state"
    assert env.get("BACKUP_GATEWAY_BACKUPS_DIR") == "/backups"
    assert env.get("BACKUP_GATEWAY_AUDIT_TOKEN") == "${BACKUP_GATEWAY_AUDIT_TOKEN:-}"
    for key in env:
        assert key.startswith("BACKUP_GATEWAY_"), f"unexpected gateway env {key}"
        for forbidden in FORBIDDEN_ENV_NAMES:
            assert forbidden not in key
    assert "backup-gateway-state" in compose["volumes"]

    # The production API must never mount the backups volume.
    api = compose["services"]["api"]
    for mount in api.get("volumes", []):
        assert "/app/backups" not in _mount_text(mount)
        assert "backups:" not in str(mount)
        assert _mount_target(mount) != "/backups"
    assert "BACKUP_GATEWAY_AUDIT_TOKEN" in api.get("environment", {})

    nginx = compose["services"]["nginx"]
    deps = nginx.get("depends_on", {})
    assert "backup-gateway" not in deps


def test_dev_compose_wires_gateway_without_exposing_or_mounting_in_api():
    compose = _load_compose(DEV_COMPOSE)
    gateway = compose["services"]["backup-gateway"]
    assert gateway["build"]["dockerfile"] == "infra/Dockerfile.backup-gateway"
    assert not gateway.get("ports")
    assert gateway["read_only"] is True
    assert gateway["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in gateway["security_opt"]
    volumes = gateway.get("volumes", [])
    assert any(_mount_target(m) == "/backups" and str(m).endswith(":ro") for m in volumes)
    assert any(
        _mount_target(m) == "/state" and not str(m).endswith(":ro") for m in volumes
    )
    env = gateway.get("environment", {})
    for key in env:
        assert key.startswith("BACKUP_GATEWAY_")
    api = compose["services"]["api"]
    for mount in api.get("volumes", []):
        assert "/app/backups" not in str(mount)
        assert not str(mount).startswith("backups:")
    assert "BACKUP_GATEWAY_AUDIT_TOKEN" in api.get("environment", {})
    assert "backup-gateway-state" in compose["volumes"]


def test_gateway_dockerfile_minimal_non_root_and_uses_maintained_age_implementation():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "infra/backup-gateway/requirements.txt" in text
    assert "COPY app/__init__.py" in text
    assert "COPY app/backup_gateway" in text
    assert "COPY app/ " not in text
    assert "COPY . " not in text
    user_lines = [
        line.split(None, 1)[1].strip()
        for line in text.splitlines()
        if line.strip().startswith("USER ")
    ]
    assert user_lines, "Dockerfile must switch to a non-root USER"
    assert all(user not in ("root", "0", "0:0") for user in user_lines)
    assert "useradd" in text or "adduser" in text
    for forbidden in FORBIDDEN_ENV_NAMES:
        assert forbidden not in text

    reqs = REQUIREMENTS.read_text(encoding="utf-8")
    assert "pyrage==1.4.0" in reqs
    assert "fastapi" in reqs and "uvicorn" in reqs and "bcrypt" in reqs and "httpx" in reqs
    for forbidden in FORBIDDEN_ENV_NAMES:
        assert forbidden not in reqs


def test_gateway_dockerfile_copies_requirements_existing_in_build_context():
    """Regression: .dockerignore excludes infra/*, so COPY infra/... broke the
    production gateway image build. The Dockerfile must copy a requirements file
    that is actually in the build context and mirrors the infra pin list."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    copy_lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith("COPY ") and "requirements.txt" in line
    ]
    assert copy_lines == [
        "COPY app/backup_gateway/requirements.txt /tmp/requirements.txt"
    ], copy_lines
    app_requirements = REPO_ROOT / "app" / "backup_gateway" / "requirements.txt"
    assert app_requirements.is_file()
    assert app_requirements.read_text(encoding="utf-8") == REQUIREMENTS.read_text(
        encoding="utf-8"
    )


def test_nginx_routes_backups_directly_to_gateway_and_hides_internal_audit():
    panel = NGINX_PANEL.read_text(encoding="utf-8")
    snippets = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(NGINX_SNIPPETS.glob("*.conf"))
    )
    combined = panel + "\n" + snippets
    assert "location ^~ /panel/api/backups/" in panel
    start = panel.index("location ^~ /panel/api/backups/")
    block = panel[start : start + 1200]
    assert "backup-gateway" in combined
    assert "backup-gateway-pass.conf" in block or "backup-gateway:8000" in block
    assert "backup-gateway:8000" in combined
    assert "proxy_buffering off" in combined
    assert "api:8000" in combined

    assert "location ^~ /panel/api/internal/" in panel
    internal_start = panel.index("location ^~ /panel/api/internal/")
    internal_block = panel[internal_start : internal_start + 180]
    assert "404" in internal_block

    for preserved in (
        "location = /panel/ws",
        "location ^~ /panel/api/",
        "location = /mcp",
        "location = /oauth/token",
        "location ^~ /panel/app/",
    ):
        assert preserved in panel, f"existing nginx route lost: {preserved}"


def test_audit_client_sanitizes_fields_and_fails_on_unavailable_sink():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True})

    client = AuditClient(
        "http://audit.internal/panel/api/internal/audit",
        "audit-test-token",
        transport=httpx.MockTransport(handler),
    )
    asyncio.run(
        client.emit(
            actor="owner",
            action="backup.test",
            entity_id=FILENAME,
            before={
                "passphrase": "secret-pass",
                "private_key": "AGE-SECRET-KEY-1...",
                "ticket": "ticket-secret",
                "content": "SELECT password FROM users",
                "path": "/var/lib/docker/volumes/lumat_backups/_data/x",
                "result": "ok",
                "fingerprint": "fp1",
                "nested": {"token": "secret", "note": "failed at /tmp/secret /var/lib/x"},
            },
            after={"error": "dump failed at /var/lib/docker/volumes/lumat_backups/_data/a.sql.gz"},
        )
    )
    assert len(captured) == 1
    request = captured[0]
    assert request.headers["X-Lumat-Audit-Token"] == "audit-test-token"
    payload = json.loads(request.content)
    assert payload["actor"] == "owner"
    assert payload["action"] == "backup.test"
    assert payload["entity"] == "backup"
    assert payload["entity_id"] == FILENAME
    rendered = json.dumps(payload)
    for forbidden in (
        "secret-pass",
        "AGE-SECRET-KEY",
        "ticket-secret",
        "SELECT password",
        "lumat_backups/_data",
        "/tmp/secret",
        "/var/lib",
    ):
        assert forbidden not in rendered
    assert payload["before"]["result"] == "ok"
    assert payload["before"]["fingerprint"] == "fp1"
    assert payload["before"]["nested"]["note"].count("[path]") == 2
    assert "/" not in payload["after"]["error"].replace("[path]", "")

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "down"})

    failing_client = AuditClient(
        "http://audit.internal/panel/api/internal/audit",
        "audit-test-token",
        transport=httpx.MockTransport(failing),
    )
    with pytest.raises(AuditUnavailable) as exc:
        asyncio.run(failing_client.emit(actor="owner", action="backup.test"))
    assert "audit-test-token" not in str(exc.value)
    assert "http://" not in str(exc.value)


def test_sanitize_audit_fields_strips_forbidden_nested_keys_and_paths():
    result = sanitize_audit_fields(
        {
            "passphrase": "p",
            "password": "p",
            "private_key": "k",
            "ticket": "t",
            "token": "t",
            "secret": "s",
            "content": "c",
            "path": "/a",
            "file_path": "/b",
            "ok": "yes",
            "items": [{"secret": "x", "value": "line1\nline2 /etc/passwd"}],
        }
    )
    assert result == {
        "ok": "yes",
        "items": [{"value": "line1 line2 [path]"}],
    }
