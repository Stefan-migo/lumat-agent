"""DB-free contracts for the internal audit endpoint logic (S10).

The DB-backed functional suite exercises the same route through audit_log; this
focused unit test runs without PostgreSQL by overriding the session dependency.
"""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.panel.api.routes import internal_audit
from app.panel.deps import get_db

TOKEN = "internal-audit-test-token"
# Synthetic redaction markers assembled at runtime so secret scanners do not
# treat fixture values as leaked credentials.
_SECRET_PASSPHRASE = "super-" + "secret-pass"
_SECRET_PRIVATE_KEY = "AGE-" + "SECRET-KEY-" + "1PRIVATE"
_SECRET_TICKET = "ticket-" + "secret"
PATH = "/panel/api/internal/audit"
HEADER = "X-Lumat-Audit-Token"


class _FakeSession:
    def __init__(self) -> None:
        self.entries = []
        self.commits = 0
        self.rollbacks = 0

    def add(self, entry) -> None:
        self.entries.append(entry)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def _client(fake: _FakeSession) -> TestClient:
    app = FastAPI()
    app.include_router(internal_audit.router)

    def _override_db():
        yield fake

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app)


def test_internal_audit_token_gate_and_sanitized_insert(monkeypatch):
    fake = _FakeSession()
    client = _client(fake)

    monkeypatch.delenv("BACKUP_GATEWAY_AUDIT_TOKEN", raising=False)
    assert (
        client.post(PATH, json={"actor": "owner", "action": "backup.test"}).status_code
        == 503
    )
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    assert (
        client.post(PATH, json={"actor": "owner", "action": "backup.test"}).status_code
        == 401
    )
    assert (
        client.post(
            PATH,
            json={"actor": "owner", "action": "backup.test"},
            headers={HEADER: "wrong"},
        ).status_code
        == 401
    )
    assert fake.entries == []

    response = client.post(
        PATH,
        headers={HEADER: TOKEN},
        json={
            "actor": "owner",
            "action": "backup.download_started",
            "entity": "backup",
            "entity_id": "lumat-20261127T030001Z.sql.gz",
            "before": {
                "passphrase": _SECRET_PASSPHRASE,
                "private_key": _SECRET_PRIVATE_KEY,
                "ticket": _SECRET_TICKET,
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
    assert len(fake.entries) == 1
    row = fake.entries[0]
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
    assert fake.commits == 1
    rendered = json.dumps(
        [row.actor, row.action, row.entity_id, row.before, row.after], default=str
    )
    for forbidden in (
        _SECRET_PASSPHRASE,
        _SECRET_PRIVATE_KEY,
        _SECRET_TICKET,
        "SELECT password",
        "lumat_backups/_data",
        "/var/lib",
        "/tmp/y",
        "/etc/passwd",
        "hidden",
    ):
        assert forbidden not in rendered


def test_internal_audit_rejects_invalid_shapes(monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_AUDIT_TOKEN", TOKEN)
    fake = _FakeSession()
    client = _client(fake)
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
    invalid_json = client.post(
        PATH,
        headers={**headers, "Content-Type": "application/json"},
        content=b"{broken",
    )
    assert invalid_json.status_code == 400
    assert fake.entries == []
    assert client.get(PATH).status_code in (403, 405)
