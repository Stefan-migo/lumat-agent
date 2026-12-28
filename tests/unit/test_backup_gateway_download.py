"""T3 HTTP download, ticket, rotation, rate-limit and audit contracts (S3/S7/S8/S10/S13)."""

from __future__ import annotations

import asyncio
import gzip
import json
import time
from pathlib import Path

import httpx
import pyrage
import pytest
from fastapi.testclient import TestClient

from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.state import StateStore

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeAudit,
    FakeClock,
    authorize,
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


def _setup(tmp_path, *, key=True, backups=1, payload=None, corrupt=False):
    settings = make_settings(tmp_path)
    provision_state(settings, passphrase=PASS)
    identity, recipient = identity_and_recipient()
    if key:
        register_key(settings, recipient)
    entries = []
    payloads = {}
    for index in range(backups):
        name = FILENAME if index == 0 else f"lumat-20261127T03000{index + 1}Z.sql.gz"
        data = payload if (payload is not None and index == 0) else f"-- synthetic dump {index}\nSELECT {index};\n".encode()
        payloads[name] = data
        entry = make_backup_file(settings.backups_dir, name, data)
        if corrupt and index == 0:
            raw = b"not a gzip stream"
            (settings.backups_dir / name).write_bytes(raw)
            import hashlib

            entry["size_bytes"] = len(raw)
            entry["sha256"] = hashlib.sha256(raw).hexdigest()
        entries.append(entry)
    write_manifest(
        settings.backups_dir,
        entries,
        last_attempt=ok_attempt(entries[0]["filename"], entries[0]["created_at"]),
        last_restore_test=ok_restore(entries[0]["filename"]),
    )
    clock = FakeClock(ts("2026-11-27T04:00:00Z"))
    audit = FakeAudit()
    app = make_app(settings, clock, audit)
    client = TestClient(app)
    return {
        "settings": settings,
        "identity": identity,
        "recipient": recipient,
        "entries": entries,
        "payloads": payloads,
        "clock": clock,
        "audit": audit,
        "app": app,
        "client": client,
    }


def _assert_no_leaks(text: str, ctx: dict) -> None:
    assert PASS not in text
    assert str(ctx["settings"].state_dir) not in text
    assert str(ctx["settings"].backups_dir) not in text
    assert str(ctx["identity"]) not in text
    assert "/var/lib/docker" not in text


def _ticket_from(response: httpx.Response) -> str:
    header = response.headers["set-cookie"]
    marker = "lumat_backup_download="
    start = header.index(marker) + len(marker)
    return header[start:].split(";", 1)[0]


def test_authorize_and_download_stream_age_exact_headers_audit_and_single_use(tmp_path):
    ctx = _setup(tmp_path, payload=b"-- synthetic dump\nSELECT 'secret-row';\n" * 1000)
    settings, identity, client, audit = ctx["settings"], ctx["identity"], ctx["client"], ctx["audit"]
    login(client, PASS)

    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize",
        json={"passphrase": PASS},
    )
    assert authorized.status_code == 200, authorized.text
    assert authorized.json() == {
        "ok": True,
        "expires_in": 60,
        "filename": f"{FILENAME}.age",
    }
    cookie = authorized.headers["set-cookie"]
    lowered = cookie.lower()
    assert "lumat_backup_download=" in cookie
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "path=/panel/api/backups" in lowered
    assert "max-age=60" in lowered
    ticket = _ticket_from(authorized)
    assert ticket not in authorized.text
    assert ticket not in json.dumps(audit.events)
    assert authorized.json()["filename"] == f"{FILENAME}.age"

    # Download must not expose plaintext or internal paths.
    original = (settings.backups_dir / FILENAME).read_bytes()
    response = client.get(f"/panel/api/backups/{FILENAME}/download")
    assert response.status_code == 200, response.text
    headers = {k.lower(): v for k, v in response.headers.items()}
    assert headers["content-disposition"] == f'attachment; filename="{FILENAME}.age"'
    assert headers["content-type"] == "application/octet-stream"
    assert "private" in headers["cache-control"] and "no-store" in headers["cache-control"]
    assert headers["pragma"] == "no-cache"
    assert headers["x-content-type-options"] == "nosniff"
    assert ticket not in json.dumps(headers)
    assert response.content.startswith(b"age-encryption.org/v1")
    assert b"secret-row" not in response.content
    decrypted = pyrage.decrypt(response.content, [identity])
    assert decrypted == original
    assert gzip.decompress(decrypted) == ctx["payloads"][FILENAME]
    other_identity, _ = identity_and_recipient()
    with pytest.raises(pyrage.DecryptError):
        pyrage.decrypt(response.content, [other_identity])

    delete_cookie = headers.get("set-cookie", "").lower()
    assert "lumat_backup_download=" in delete_cookie
    assert "max-age=0" in delete_cookie

    # The ticket is single-use: replaying the captured cookie is rejected.
    replay = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={client.cookies.get('lumat_backup_session')}; lumat_backup_download={ticket}"},
    )
    assert replay.status_code in (401, 410)
    assert "backups" not in replay.json()

    # No persistent encrypted copy or plaintext artifact is created.
    assert sorted(p.name for p in settings.backups_dir.iterdir()) == sorted(
        ["backups-manifest.json", FILENAME]
    )
    assert (settings.backups_dir / FILENAME).read_bytes() == original

    assert "backup.download_authorized" in audit.actions
    assert audit.actions.count("backup.download_started") == 1
    assert audit.actions.count("backup.download_completed") == 1
    rendered_audit = json.dumps(audit.events)
    _assert_no_leaks(rendered_audit, ctx)
    assert ticket not in rendered_audit
    assert "secret-row" not in rendered_audit
    assert "SELECT" not in rendered_audit


def test_missing_key_wrong_passphrase_and_no_session_never_authorize(tmp_path):
    ctx = _setup(tmp_path, key=False)
    client, audit = ctx["client"], ctx["audit"]

    no_session = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS})
    assert no_session.status_code == 401

    login(client, PASS)
    no_key = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS})
    assert no_key.status_code == 409
    assert no_key.json() == {"detail": "key not configured"}
    assert "set-cookie" not in no_key.headers
    assert "backup.download_authorize_failed" in audit.actions

    # Configure a key, then wrong passphrases are rejected and audited.
    identity, recipient = identity_and_recipient()
    registered = client.post(
        "/panel/api/backups/key",
        json={"passphrase": PASS, "public_key": recipient, "confirm_custody": True},
    )
    assert registered.status_code == 200
    wrong = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": "wrong-passphrase"})
    assert wrong.status_code == 401
    assert "set-cookie" not in wrong.headers
    assert wrong.json() == {"detail": "invalid credentials"}
    assert PASS not in json.dumps(audit.events)
    _assert_no_leaks(json.dumps(audit.events), ctx)


def test_authorize_rejects_invalid_ids_traversal_temp_symlink_and_corrupt(tmp_path):
    ctx = _setup(tmp_path, corrupt=True)
    settings, client, audit = ctx["settings"], ctx["client"], ctx["audit"]
    login(client, PASS)

    for bad_id in (
        "../" + FILENAME,
        "lumat-20261127T030001Z.sql.gz.tmp",
        "lumat-20261127T030001Z.sql.gz.partial",
        "lumat-bad.sql.gz",
        "backups-manifest.json",
        "lumat-20990101T000000Z.sql.gz",
    ):
        response = client.post(
            f"/panel/api/backups/{bad_id}/authorize",
            json={"passphrase": PASS},
        )
        assert response.status_code == 404, (bad_id, response.status_code, response.text)
        assert "set-cookie" not in response.headers
        _assert_no_leaks(response.text, ctx)

    corrupt = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS})
    assert corrupt.status_code == 410
    assert corrupt.json()["detail"] == "backup unavailable: invalid_gzip"
    assert "set-cookie" not in corrupt.headers
    assert str(settings.backups_dir) not in corrupt.text

    # Symlinks are never listed or authorized, even when named like a dump.
    link_name = "lumat-20261127T030009Z.sql.gz"
    target = settings.backups_dir / FILENAME
    (settings.backups_dir / link_name).symlink_to(target)
    linked = client.post(f"/panel/api/backups/{link_name}/authorize", json={"passphrase": PASS})
    assert linked.status_code == 404
    status = client.get("/panel/api/backups/status").json()
    assert link_name not in {b["filename"] for b in status["backups"]}
    assert "backup.download_authorize_failed" in audit.actions


def test_download_revalidates_deleted_and_tampered_tickets_and_expiry(tmp_path):
    ctx = _setup(tmp_path)
    settings, client, clock = ctx["settings"], ctx["client"], ctx["clock"]
    login(client, PASS)

    # Deleted between authorize and download -> comprehensible 410.
    first = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS})
    assert first.status_code == 200
    ticket1 = _ticket_from(first)
    (settings.backups_dir / FILENAME).unlink()
    gone = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={client.cookies.get('lumat_backup_session')}; lumat_backup_download={ticket1}"},
    )
    assert gone.status_code == 410
    assert gone.json()["detail"] == "backup unavailable: missing"
    _assert_no_leaks(gone.text, ctx)

    # Restore a valid backup for expiry/tamper cases.
    make_backup_file(settings.backups_dir)
    write_manifest(
        settings.backups_dir,
        [make_backup_file(settings.backups_dir)],
        last_attempt=ok_attempt(),
        last_restore_test=ok_restore(),
    )
    second = client.post(f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS})
    assert second.status_code == 200
    ticket2 = _ticket_from(second)

    tampered = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={client.cookies.get('lumat_backup_session')}; lumat_backup_download=not-a-ticket"},
    )
    assert tampered.status_code == 401
    _assert_no_leaks(tampered.text, ctx)

    clock.advance(61)
    expired = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={client.cookies.get('lumat_backup_session')}; lumat_backup_download={ticket2}"},
    )
    assert expired.status_code == 410
    assert expired.json()["detail"] == "download authorization expired"
    assert "lumat_backup_download" not in json.dumps(expired.json())
    # No slot leak after failed downloads.
    assert ctx["app"].state.gateway.download_limiter.try_acquire_slot("owner") is True
    ctx["app"].state.gateway.download_limiter.release_slot("owner")


def test_ticket_is_bound_to_backup_id_and_key_rotation_invalidates_pending(tmp_path):
    ctx = _setup(tmp_path, backups=2)
    settings, client, clock, audit = ctx["settings"], ctx["client"], ctx["clock"], ctx["audit"]
    client2 = TestClient(ctx["app"])
    login(client2, PASS)

    first_name = ctx["entries"][0]["filename"]
    second_name = ctx["entries"][1]["filename"]
    authorized = client2.post(
        f"/panel/api/backups/{first_name}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client2.cookies.get("lumat_backup_session")
    wrong_backup = client2.get(
        f"/panel/api/backups/{second_name}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"},
    )
    assert wrong_backup.status_code == 403
    assert "backups" not in wrong_backup.json()
    # Mismatch consumed the ticket.
    consumed = client2.get(
        f"/panel/api/backups/{first_name}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"},
    )
    assert consumed.status_code == 401
    assert "backup.download_failed" in audit.actions

    # Rotation invalidates any pending authorization and future downloads use the new key.
    pending_resp = client2.post(
        f"/panel/api/backups/{first_name}/authorize", json={"passphrase": PASS}
    )
    assert pending_resp.status_code == 200
    pending_ticket = _ticket_from(pending_resp)
    new_identity, new_recipient = identity_and_recipient()
    rotated = client2.post(
        "/panel/api/backups/key",
        json={
            "passphrase": PASS,
            "public_key": new_recipient,
            "confirm_custody": True,
            "rotate": True,
        },
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["version"] == 2
    stale = client2.get(
        f"/panel/api/backups/{first_name}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={pending_ticket}"},
    )
    assert stale.status_code in (401, 409, 410)
    assert "age-encryption" not in stale.text

    fresh = client2.post(
        f"/panel/api/backups/{first_name}/authorize", json={"passphrase": PASS}
    )
    assert fresh.status_code == 200
    ticket3 = _ticket_from(fresh)
    downloaded = client2.get(
        f"/panel/api/backups/{first_name}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket3}"},
    )
    assert downloaded.status_code == 200, downloaded.text
    original = (settings.backups_dir / first_name).read_bytes()
    assert pyrage.decrypt(downloaded.content, [new_identity]) == original
    old_identity = ctx["identity"]
    with pytest.raises(pyrage.DecryptError):
        pyrage.decrypt(downloaded.content, [old_identity])
    assert any(e["action"] == "backup.key_rotated" for e in audit.events)


def test_rate_limit_five_downloads_per_hour_and_concurrency_slot(tmp_path):
    ctx = _setup(tmp_path)
    app, client, clock, audit = ctx["app"], ctx["client"], ctx["clock"], ctx["audit"]
    login(client, PASS)

    for _ in range(5):
        response = client.post(
            f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
        )
        assert response.status_code == 200, response.text
    limited = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert limited.status_code == 429
    assert limited.json() == {"detail": "download rate limit exceeded"}
    assert "set-cookie" not in limited.headers
    assert "backup.download_authorize_failed" in audit.actions

    clock.advance(3601)
    login(client, PASS)
    allowed = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert allowed.status_code == 200
    ticket = _ticket_from(allowed)
    session_cookie = client.cookies.get("lumat_backup_session")

    limiter = app.state.gateway.download_limiter
    assert limiter.try_acquire_slot("owner") is True
    busy = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"},
    )
    assert busy.status_code == 429
    assert busy.json() == {"detail": "download already in progress"}
    assert "lumat_backup_download=;" not in busy.headers.get("set-cookie", "")
    limiter.release_slot("owner")

    # Ticket was not consumed by the concurrency rejection and works once free.
    ok = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"},
    )
    assert ok.status_code == 200
    assert pyrage.decrypt(ok.content, [ctx["identity"]])


def test_concurrent_downloads_same_ticket_only_one_wins(tmp_path):
    ctx = _setup(tmp_path, payload=b"-- synthetic dump\n" * 500_000)
    app, client = ctx["app"], ctx["client"]
    login(client, PASS)
    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    headers = {
        "Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    }

    async def run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://testserver"
        ) as async_client:
            return await asyncio.gather(
                async_client.get(f"/panel/api/backups/{FILENAME}/download", headers=headers),
                async_client.get(f"/panel/api/backups/{FILENAME}/download", headers=headers),
            )

    responses = asyncio.run(run())
    statuses = sorted(r.status_code for r in responses)
    assert statuses.count(200) == 1, statuses
    assert statuses[1] in (401, 410, 429)
    assert any(r.status_code == 200 and pyrage.decrypt(r.content, [ctx["identity"]]) for r in responses)

    async def replay() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://testserver"
        ) as async_client:
            return await async_client.get(
                f"/panel/api/backups/{FILENAME}/download", headers=headers
            )

    final = asyncio.run(replay())
    assert final.status_code in (401, 410)
    # Slot was released after streaming finished.
    limiter = app.state.gateway.download_limiter
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")


def test_audit_unavailable_fails_closed_before_issuing_or_streaming(tmp_path):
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
    app = make_app(settings, clock, audit)
    client = TestClient(app)

    # Login is fail-closed while audit is down.
    audit.fail = True
    failed_login = client.post("/panel/api/backups/session", json={"passphrase": PASS})
    assert failed_login.status_code == 503
    assert failed_login.json() == {"detail": "audit unavailable"}
    assert "lumat_backup_session" not in failed_login.headers.get("set-cookie", "")

    # Establish a real session while audit is healthy.
    audit.fail = False
    login(client, PASS)
    session_cookie = client.cookies.get("lumat_backup_session")

    # Key update fails closed and leaves state unchanged.
    audit.fail = True
    state_before = (settings.state_dir / "gateway-state.json").read_bytes()
    new_identity, new_recipient = identity_and_recipient()
    key_failed = client.post(
        "/panel/api/backups/key",
        json={"passphrase": PASS, "public_key": new_recipient, "confirm_custody": True, "rotate": True},
    )
    assert key_failed.status_code == 503
    assert (settings.state_dir / "gateway-state.json").read_bytes() == state_before

    # Authorize fails closed with no ticket cookie.
    authorize_failed = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorize_failed.status_code == 503
    assert "set-cookie" not in authorize_failed.headers

    # Restore audit, issue a ticket, then fail audit at download start -> no bytes.
    audit.fail = False
    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    headers = {"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"}
    audit.fail = True
    blocked_download = client.get(f"/panel/api/backups/{FILENAME}/download", headers=headers)
    assert blocked_download.status_code == 503
    assert blocked_download.content == b'{"detail":"audit unavailable"}'
    assert b"age-encryption" not in blocked_download.content
    limiter = app.state.gateway.download_limiter
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")

    # Completion audit failure cannot retract bytes already delivered; cleanup still works.
    audit.fail = False
    audit.fail_actions = {"backup.download_completed"}
    fresh = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert fresh.status_code == 200
    ticket2 = _ticket_from(fresh)
    ok = client.get(
        f"/panel/api/backups/{FILENAME}/download",
        headers={"Cookie": f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket2}"},
    )
    assert ok.status_code == 200
    assert pyrage.decrypt(ok.content, [identity])
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")
    assert "backup.download_completed" not in audit.actions
    assert "backup.download_started" in audit.actions


def test_client_disconnect_audits_interruption_and_releases_slot(tmp_path):
    ctx = _setup(tmp_path, payload=b"-- synthetic dump\n" * 600_000)
    app, client, audit = ctx["app"], ctx["client"], ctx["audit"]
    login(client, PASS)
    authorized = client.post(
        f"/panel/api/backups/{FILENAME}/authorize", json={"passphrase": PASS}
    )
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    cookie_header = (
        f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    ).encode()

    async def run() -> None:
        received: list[dict] = []

        async def receive():
            return await received_q.get()

        async def send(message: dict) -> None:
            body_events.append(message)
            if message["type"] == "http.response.body" and message.get("body"):
                await received_q.put({"type": "http.disconnect"})
                # Give the disconnect listener time to cancel the stream.
                await asyncio.sleep(0.02)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/panel/api/backups/{FILENAME}/download",
            "raw_path": f"/panel/api/backups/{FILENAME}/download".encode(),
            "query_string": b"",
            "headers": [(b"cookie", cookie_header), (b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
            "root_path": "",
        }
        received_q: asyncio.Queue = asyncio.Queue()
        await received_q.put({"type": "http.request", "body": b"", "more_body": False})
        body_events: list[dict] = []
        try:
            await asyncio.wait_for(app(scope, receive, send), timeout=5)
        except asyncio.TimeoutError:
            pytest.fail("disconnect did not cancel the streaming download")

    asyncio.run(run())
    assert "backup.download_started" in audit.actions
    assert "backup.download_interrupted" in audit.actions
    assert "backup.download_completed" not in audit.actions
    limiter = app.state.gateway.download_limiter
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")


def test_cancellation_during_download_setup_releases_slot_and_closes_stream(
    tmp_path, monkeypatch
):
    ctx = _setup(tmp_path)
    app, client = ctx["app"], ctx["client"]
    gateway = app.state.gateway
    login(client, PASS)
    authorized = authorize(client, FILENAME)
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    cookie_header = (
        f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    ).encode()

    from app.backup_gateway import app as app_module

    handles = []
    original_open = app_module.open_backup_file

    def recording_open(*args, **kwargs):
        handle, info = original_open(*args, **kwargs)
        handles.append(handle)
        return handle, info

    monkeypatch.setattr(app_module, "open_backup_file", recording_open)

    streams = []
    original_stream = app_module.AgeEncryptStream

    class RecordingStream(original_stream):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            streams.append(self)

    monkeypatch.setattr(app_module, "AgeEncryptStream", RecordingStream)

    async def run() -> None:
        started = asyncio.Event()
        original_emit = gateway.audit.emit

        async def blocking_emit(**kwargs):
            if kwargs.get("action") == "backup.download_started":
                started.set()
                await asyncio.Event().wait()
            await original_emit(**kwargs)

        monkeypatch.setattr(gateway.audit, "emit", blocking_emit)

        async def receive():
            return await received_q.get()

        async def send(message: dict) -> None:
            body_events.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/panel/api/backups/{FILENAME}/download",
            "raw_path": f"/panel/api/backups/{FILENAME}/download".encode(),
            "query_string": b"",
            "headers": [(b"cookie", cookie_header), (b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
            "root_path": "",
        }
        received_q: asyncio.Queue = asyncio.Queue()
        await received_q.put(
            {"type": "http.request", "body": b"", "more_body": False}
        )
        body_events: list[dict] = []
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), timeout=5)

        limiter = gateway.download_limiter
        assert limiter.try_acquire_slot("owner") is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

    asyncio.run(run())

    limiter = gateway.download_limiter
    reacquired = limiter.try_acquire_slot("owner")
    if reacquired:
        limiter.release_slot("owner")
    assert reacquired is True
    assert handles and handles[0].closed
    assert streams and streams[0].closed


def test_cancellation_during_stream_start_releases_slot_and_closes_stream_and_handle(
    tmp_path, monkeypatch
):
    ctx = _setup(tmp_path)
    app, client = ctx["app"], ctx["client"]
    gateway = app.state.gateway
    login(client, PASS)
    authorized = authorize(client, FILENAME)
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    cookie_header = (
        f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    ).encode()

    from app.backup_gateway import app as app_module

    handles = []
    original_open = app_module.open_backup_file

    def recording_open(*args, **kwargs):
        handle, info = original_open(*args, **kwargs)
        handles.append(handle)
        return handle, info

    monkeypatch.setattr(app_module, "open_backup_file", recording_open)

    streams = []
    original_stream = app_module.AgeEncryptStream

    async def run() -> None:
        started = asyncio.Event()

        class BlockingStartStream(original_stream):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                streams.append(self)

            async def start(self):
                started.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(app_module, "AgeEncryptStream", BlockingStartStream)

        async def receive():
            return await received_q.get()

        async def send(message: dict) -> None:
            body_events.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/panel/api/backups/{FILENAME}/download",
            "raw_path": f"/panel/api/backups/{FILENAME}/download".encode(),
            "query_string": b"",
            "headers": [(b"cookie", cookie_header), (b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
            "root_path": "",
        }
        received_q: asyncio.Queue = asyncio.Queue()
        await received_q.put(
            {"type": "http.request", "body": b"", "more_body": False}
        )
        body_events: list[dict] = []
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), timeout=5)

        limiter = gateway.download_limiter
        assert limiter.try_acquire_slot("owner") is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

    asyncio.run(run())

    limiter = gateway.download_limiter
    reacquired = limiter.try_acquire_slot("owner")
    if reacquired:
        limiter.release_slot("owner")
    assert reacquired is True
    assert handles and handles[0].closed
    assert streams and streams[0].closed


def test_repeated_cancellation_during_cleanup_still_releases_slot_first(
    tmp_path, monkeypatch
):
    ctx = _setup(tmp_path)
    app, client = ctx["app"], ctx["client"]
    gateway = app.state.gateway
    login(client, PASS)
    authorized = authorize(client, FILENAME)
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    cookie_header = (
        f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    ).encode()

    from app.backup_gateway import app as app_module

    handles = []
    original_open = app_module.open_backup_file

    def recording_open(*args, **kwargs):
        handle, info = original_open(*args, **kwargs)
        handles.append(handle)
        return handle, info

    monkeypatch.setattr(app_module, "open_backup_file", recording_open)

    streams = []
    original_stream = app_module.AgeEncryptStream

    async def run() -> None:
        started = asyncio.Event()
        close_started = asyncio.Event()
        allow_close = asyncio.Event()

        class SlowCloseStream(original_stream):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                streams.append(self)

            async def start(self):
                started.set()
                await asyncio.Event().wait()

            async def aclose(self):
                if self.closed:
                    return
                close_started.set()
                await allow_close.wait()
                await super().aclose()

        monkeypatch.setattr(app_module, "AgeEncryptStream", SlowCloseStream)

        async def receive():
            return await received_q.get()

        async def send(message: dict) -> None:
            body_events.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/panel/api/backups/{FILENAME}/download",
            "raw_path": f"/panel/api/backups/{FILENAME}/download".encode(),
            "query_string": b"",
            "headers": [(b"cookie", cookie_header), (b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
            "root_path": "",
        }
        received_q: asyncio.Queue = asyncio.Queue()
        await received_q.put(
            {"type": "http.request", "body": b"", "more_body": False}
        )
        body_events: list[dict] = []

        limiter = gateway.download_limiter
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), timeout=5)
        assert limiter.try_acquire_slot("owner") is False

        task.cancel()
        await asyncio.wait_for(close_started.wait(), timeout=5)
        # Cancel again while the shielded cleanup is awaiting stream close.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

        # Slot must already be free even though close is still in flight.
        reacquired = limiter.try_acquire_slot("owner")
        if reacquired:
            limiter.release_slot("owner")
        allow_close.set()
        for _ in range(200):
            if handles and handles[0].closed and streams and streams[0].closed:
                break
            await asyncio.sleep(0.01)
        assert reacquired is True

    asyncio.run(run())

    assert handles and handles[0].closed
    assert streams and streams[0].closed
    limiter = gateway.download_limiter
    reacquired = limiter.try_acquire_slot("owner")
    if reacquired:
        limiter.release_slot("owner")
    assert reacquired is True


def test_late_cancelled_cleanup_does_not_release_newer_request_slot(
    tmp_path, monkeypatch
):
    ctx = _setup(tmp_path)
    app, client = ctx["app"], ctx["client"]
    gateway = app.state.gateway
    login(client, PASS)
    authorized = authorize(client, FILENAME)
    assert authorized.status_code == 200
    ticket = _ticket_from(authorized)
    session_cookie = client.cookies.get("lumat_backup_session")
    cookie_header = (
        f"lumat_backup_session={session_cookie}; lumat_backup_download={ticket}"
    ).encode()

    from app.backup_gateway import app as app_module

    streams = []
    original_stream = app_module.AgeEncryptStream

    async def run() -> None:
        started = asyncio.Event()
        close_started = asyncio.Event()
        allow_close = asyncio.Event()

        class SlowCloseStream(original_stream):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                streams.append(self)

            async def start(self):
                started.set()
                await asyncio.Event().wait()

            async def aclose(self):
                if self.closed:
                    return
                close_started.set()
                await allow_close.wait()
                await super().aclose()

        monkeypatch.setattr(app_module, "AgeEncryptStream", SlowCloseStream)

        async def receive():
            return await received_q.get()

        async def send(message: dict) -> None:
            body_events.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/panel/api/backups/{FILENAME}/download",
            "raw_path": f"/panel/api/backups/{FILENAME}/download".encode(),
            "query_string": b"",
            "headers": [(b"cookie", cookie_header), (b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
            "root_path": "",
        }
        received_q: asyncio.Queue = asyncio.Queue()
        await received_q.put(
            {"type": "http.request", "body": b"", "more_body": False}
        )
        body_events: list[dict] = []

        limiter = gateway.download_limiter
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), timeout=5)
        assert limiter.try_acquire_slot("owner") is False

        task.cancel()
        await asyncio.wait_for(close_started.wait(), timeout=5)
        # Interrupt the shielded await so the task ends while cleanup continues.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # A newer request acquires the slot released by the cancelled one.
        assert limiter.try_acquire_slot("owner") is True
        # Let the old cancelled cleanup finish while the new owner holds the slot.
        allow_close.set()
        for _ in range(200):
            if streams and streams[0].closed:
                break
            await asyncio.sleep(0.01)
        # The old cleanup must not have released the newer request's slot.
        assert limiter.try_acquire_slot("owner") is False
        limiter.release_slot("owner")
        assert limiter.try_acquire_slot("owner") is True
        limiter.release_slot("owner")

    asyncio.run(run())
    assert streams and streams[0].closed
