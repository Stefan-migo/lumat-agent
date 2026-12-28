"""Functional contract for the internal audit endpoint reusing audit_log (S10)."""

from __future__ import annotations

import json

from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog

TOKEN = "internal-audit-test-token"
PATH = "/panel/api/internal/audit"
HEADER = "X-Lumat-Audit-Token"


def _rows() -> list[AuditLog]:
    with SessionLocal() as session:
        return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


def test_internal_audit_requires_configured_token_in_constant_time_gate(
    client, monkeypatch
):
    monkeypatch.delenv("BACKUP_GATEWAY_AUDIT_TOKEN", raising=False)
    payload = {"actor": "owner", "action": "backup.test"}
    response = client.post(PATH, json=payload, headers={HEADER: TOKEN})
    assert response.status_code == 503
    assert response.json() == {"detail": "audit endpoint not configured"}

    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    missing = client.post(PATH, json=payload)
    assert missing.status_code == 401
    assert missing.json() == {"detail": "unauthorized"}
    wrong = client.post(PATH, json=payload, headers={HEADER: "wrong-token"})
    assert wrong.status_code == 401
    assert wrong.json() == {"detail": "unauthorized"}
    assert client.get(PATH).status_code in (403, 405)
    assert _rows() == []


def test_internal_audit_writes_sanitized_append_only_audit_log_row(client, monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    response = client.post(
        PATH,
        headers={HEADER: TOKEN},
        json={
            "actor": "owner",
            "action": "backup.download_started",
            "entity": "backup",
            "entity_id": "lumat-20261127T030001Z.sql.gz",
            "before": {
                "passphrase": "super-secret-pass",
                "private_key": "AGE-SECRET-KEY-1PRIVATE",
                "ticket": "ticket-secret",
                "content": "SELECT password FROM users",
                "path": "/var/lib/docker/volumes/lumat_backups/_data/x",
                "result": "ok",
                "fingerprint": "abc123",
            },
            "after": {
                "error": "failed reading /var/lib/docker/volumes/x and /tmp/y",
                "key_version": 1,
                "nested": {"secret": "hidden", "note": "ok /etc/passwd"},
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}
    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.actor == "owner"
    assert row.action == "backup.download_started"
    assert row.entity == "backup"
    assert row.entity_id == "lumat-20261127T030001Z.sql.gz"
    assert row.before == {"result": "ok", "fingerprint": "abc123"}
    assert row.after == {
        "error": "failed reading [path] and [path]",
        "key_version": 1,
        "nested": {"note": "ok [path]"},
    }
    rendered = json.dumps(
        [row.actor, row.action, row.entity_id, row.before, row.after],
        default=str,
    )
    for forbidden in (
        "super-secret-pass",
        "AGE-SECRET-KEY",
        "ticket-secret",
        "SELECT password",
        "lumat_backups/_data",
        "/var/lib",
        "/tmp/y",
        "/etc/passwd",
        "hidden",
    ):
        assert forbidden not in rendered


def test_internal_audit_rejects_invalid_payload_shapes_and_arbitrary_entities(
    client, monkeypatch
):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    headers = {HEADER: TOKEN}
    for body in (
        {"actor": "owner", "action": "backup.test", "entity": "user"},
        {"actor": "", "action": "backup.test"},
        {"actor": "owner", "action": ""},
        {"actor": "owner", "action": "backup.test", "before": "not-a-dict"},
        {"actor": "owner", "action": "backup.test", "after": ["not-a-dict"]},
    ):
        response = client.post(PATH, headers=headers, json=body)
        assert response.status_code == 400, (body, response.status_code, response.text)
        assert "detail" in response.json()
    invalid_json = client.post(
        PATH,
        headers={**headers, "Content-Type": "application/json"},
        content=b"{broken",
    )
    assert invalid_json.status_code == 400
    assert _rows() == []
