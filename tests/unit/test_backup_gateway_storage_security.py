"""T3 storage, streaming encryption, ticket and limiter contracts (S3/S4/S7/S8/S13)."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import json
import os
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import pyrage

from app.backup_gateway.crypto import AgeEncryptStream, EncryptionError
from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.manifest import BackupStore
from app.backup_gateway.storage import (
    BackupNotFound,
    BackupUnavailable,
    UnsafeBackup,
    open_backup_file,
)
from app.backup_gateway.tickets import (
    AuthLimiter,
    DownloadLimiter,
    RateLimitExceeded,
    TicketBindingMismatch,
    TicketExpired,
    TicketInvalid,
    TicketStore,
)

from unit.test_backup_gateway_support import (
    FILENAME,
    FakeClock,
    failed_attempt,
    identity_and_recipient,
    iso,
    make_backup_file,
    ok_attempt,
    ok_restore,
    ts,
    write_manifest,
)


def _key_meta(recipient: str, configured: bool = True, version: int = 1) -> dict:
    return {
        "configured": configured,
        "public_key": recipient if configured else None,
        "fingerprint": fingerprint_for(recipient) if configured else None,
        "registered_at": iso(ts("2026-11-27T03:30:00Z")) if configured else None,
        "version": version if configured else 0,
    }


def _encrypt_file(source: Path, recipient: str, sink: Path) -> None:
    async def run() -> None:
        stream = AgeEncryptStream(source.open("rb"), recipient)
        try:
            first = await stream.start()
            with sink.open("wb") as out:
                out.write(first)
                async for chunk in stream.iter_chunks():
                    out.write(chunk)
        finally:
            await stream.aclose()

    asyncio.run(run())


# --- safe open --------------------------------------------------------------


def test_open_backup_file_accepts_only_strict_regular_whitelisted_files(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    handle, info = open_backup_file(backups, FILENAME)
    try:
        assert handle.read() == (backups / FILENAME).read_bytes()
        assert info.st_size == entry["size_bytes"]
    finally:
        handle.close()

    with pytest.raises(BackupNotFound):
        open_backup_file(backups, "lumat-20990101T000000Z.sql.gz")
    for invalid in (
        "../" + FILENAME,
        "sub/" + FILENAME,
        FILENAME + ".tmp",
        FILENAME + ".partial",
        ".lumat-20261127T030001Z.sql.gz.tmp",
        "backups-manifest.json",
        "",
    ):
        with pytest.raises(UnsafeBackup):
            open_backup_file(backups, invalid)

    link = backups / "lumat-20261127T030002Z.sql.gz"
    link.symlink_to(backups / FILENAME)
    with pytest.raises(UnsafeBackup):
        open_backup_file(backups, link.name)

    directory = backups / "lumat-20261127T030003Z.sql.gz"
    directory.mkdir()
    with pytest.raises(UnsafeBackup):
        open_backup_file(backups, directory.name)


def test_open_backup_file_rejects_fifo_without_blocking(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    fifo = backups / FILENAME
    os.mkfifo(fifo)
    outcome: list[BaseException] = []

    def attempt() -> None:
        try:
            open_backup_file(backups, FILENAME)
        except BaseException as exc:  # noqa: BLE001
            outcome.append(exc)
        else:
            outcome.append(AssertionError("fifo entry was accepted"))

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(2.0)
    if worker.is_alive():
        # Opening the writer side releases a reader blocked in os.open, then fail.
        with open(fifo, "w"):
            pass
        worker.join(2.0)
        pytest.fail("open_backup_file blocked on a FIFO entry")
    assert isinstance(outcome[0], UnsafeBackup)


@pytest.mark.parametrize(
    "failure", [errno.EMFILE, errno.EIO, errno.EACCES, errno.ENFILE]
)
def test_open_backup_file_maps_operational_failures_to_backup_unavailable(
    tmp_path: Path, monkeypatch, failure: int
):
    backups = tmp_path / "backups"
    backups.mkdir()
    make_backup_file(backups)
    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if str(path) == FILENAME:
            raise OSError(failure, os.strerror(failure))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr("app.backup_gateway.storage.os.open", failing_open)
    with pytest.raises(BackupUnavailable) as exc:
        open_backup_file(backups, FILENAME)
    assert exc.value.reason == "backup unavailable"


def test_open_backup_file_maps_directory_io_failures_to_backup_unavailable(
    tmp_path: Path, monkeypatch
):
    backups = tmp_path / "backups"
    backups.mkdir()

    def failing_open(path, flags, *args, **kwargs):
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr("app.backup_gateway.storage.os.open", failing_open)
    with pytest.raises(BackupUnavailable) as exc:
        open_backup_file(backups, FILENAME)
    assert exc.value.reason == "backup directory unavailable"


# --- streaming age encryption ----------------------------------------------


def test_age_stream_encrypts_real_age_format_and_external_pyrage_decrypts_exact(tmp_path: Path):
    identity, recipient = identity_and_recipient()
    payload = b"-- synthetic dump\n" + os.urandom(1024 * 1024 + 17)
    source = tmp_path / "source.sql.gz"
    source.write_bytes(payload)
    sink = tmp_path / "encrypted.age"

    _encrypt_file(source, recipient, sink)
    ciphertext = sink.read_bytes()
    assert ciphertext.startswith(b"age-encryption.org/v1")
    assert payload[:64] not in ciphertext
    assert pyrage.decrypt(ciphertext, [identity]) == payload

    # A different identity cannot decrypt it.
    other = identity_and_recipient()[0]
    with pytest.raises(pyrage.DecryptError):
        pyrage.decrypt(ciphertext, [other])


def test_age_stream_large_synthetic_file_stays_bounded_in_memory(tmp_path: Path):
    identity, recipient = identity_and_recipient()
    size = 12 * 1024 * 1024
    source = tmp_path / "large.sql.gz"
    digest = hashlib.sha256()
    with source.open("wb") as handle:
        block = bytes(range(256)) * 256  # 64 KiB deterministic
        written = 0
        counter = 0
        while written < size:
            chunk = block[: min(len(block), size - written)]
            if counter % 2:
                chunk = bytes(reversed(chunk[:1024])) * (len(chunk) // 1024)
            handle.write(chunk)
            digest.update(chunk)
            written += len(chunk)
            counter += 1
    source_hash = digest.hexdigest()
    sink = tmp_path / "large.sql.gz.age"

    tracemalloc.start()
    try:
        async def run() -> int:
            max_chunk = 0
            stream = AgeEncryptStream(source.open("rb"), recipient)
            try:
                first = await stream.start()
                max_chunk = max(max_chunk, len(first))
                with sink.open("wb") as out:
                    out.write(first)
                    async for chunk in stream.iter_chunks():
                        max_chunk = max(max_chunk, len(chunk))
                        out.write(chunk)
            finally:
                await stream.aclose()
            return max_chunk

        max_chunk = asyncio.run(run())
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert max_chunk <= 1024 * 1024
    assert peak < 4 * 1024 * 1024, f"streaming encryption buffered {peak} bytes"
    assert sink.stat().st_size > size - 4096

    out_digest = hashlib.sha256()

    class _HashWriter:
        def write(self, data: bytes) -> int:
            out_digest.update(data)
            return len(data)

        def flush(self) -> None:
            pass

    with sink.open("rb") as encrypted:
        pyrage.decrypt_io(encrypted, _HashWriter(), [identity])
    assert out_digest.hexdigest() == source_hash


def test_age_stream_close_interrupts_worker_and_closes_source(tmp_path: Path):
    _identity, recipient = identity_and_recipient()
    source = tmp_path / "big.sql.gz"
    source.write_bytes(os.urandom(6 * 1024 * 1024))

    async def run() -> None:
        handle = source.open("rb")
        stream = AgeEncryptStream(handle, recipient)
        first = await stream.start()
        assert first.startswith(b"age-encryption.org/v1")
        started = time.monotonic()
        await stream.aclose()
        assert time.monotonic() - started < 2.0
        assert stream.closed is True
        assert handle.closed is True

    asyncio.run(run())


def test_age_stream_reports_read_failure_without_leaking_path(tmp_path: Path):
    _identity, recipient = identity_and_recipient()
    source = tmp_path / "secret-dir" / "broken.sql.gz"
    source.parent.mkdir()
    source.write_bytes(b"partial")

    class _BrokenReader:
        def read(self, size: int = -1) -> bytes:
            raise OSError(f"cannot read {source}")

    async def run() -> None:
        stream = AgeEncryptStream(_BrokenReader(), recipient)
        try:
            await stream.start()
            with pytest.raises(EncryptionError) as exc:
                async for _chunk in stream.iter_chunks():
                    pass
            assert str(source) not in str(exc.value)
            assert exc.value.__cause__ is None
        finally:
            await stream.aclose()

    asyncio.run(run())


# --- manifest / status / degraded states -----------------------------------


def test_status_payload_healthy_manifest_restore_and_navigation_free(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    write_manifest(
        backups,
        [entry],
        last_attempt=ok_attempt(entry["filename"], entry["created_at"]),
        last_restore_test=ok_restore(entry["filename"]),
    )
    _identity, recipient = identity_and_recipient()
    key = _key_meta(recipient)
    store = BackupStore(backups)
    now = ts("2026-11-27T04:00:00Z")
    payload = store.status_payload(key, now=now)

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
    assert payload["generation"] == {
        "last_success_at": entry["created_at"],
        "filename": entry["filename"],
        "size_bytes": entry["size_bytes"],
        "age_seconds": 3599,
        "last_attempt": ok_attempt(entry["filename"], entry["created_at"]),
    }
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
        "backup_filename": entry["filename"],
        "scope": ["customers", "messages"],
    }
    assert payload["storage"] == {
        "available_backups": 1,
        "total_bytes": entry["size_bytes"],
        "retention_days": 14,
    }
    assert payload["key"] == key
    assert payload["backups"] == [
        {
            "id": entry["filename"],
            "filename": entry["filename"],
            "created_at": entry["created_at"],
            "size_bytes": entry["size_bytes"],
            "format": "pg_dump+gzip",
            "integrity": "verified",
            "restore_verified": True,
            "download_available": True,
            "blocked_reason": None,
        }
    ]
    rendered = json.dumps(payload)
    assert str(tmp_path) not in rendered
    assert "/var/" not in rendered


def test_status_payload_historical_without_manifest_is_explicit(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    historical = make_backup_file(backups)["filename"]
    # Temp, partial and symlink files must never appear.
    (backups / (historical + ".tmp")).write_bytes(b"tmp")
    (backups / (historical + ".partial")).write_bytes(b"partial")
    (backups / ".lumat-20261127T030002Z.sql.gz").write_bytes(b"hidden")
    (backups / "lumat-20261127T030003.sql.gz").write_bytes(b"wrong name")
    link = backups / "lumat-20261127T030004Z.sql.gz"
    link.symlink_to(backups / historical)
    corrupt_name = "lumat-20261127T030005Z.sql.gz"
    (backups / corrupt_name).write_bytes(b"not gzip at all")

    _identity, recipient = identity_and_recipient()
    payload = BackupStore(backups).status_payload(
        _key_meta(recipient), now=ts("2026-11-27T04:00:00Z")
    )
    assert payload["system_state"] == "unconfigured"
    assert payload["schedule"]["backup_schedule"] is None
    assert payload["schedule"]["next_run_at"] is None
    assert payload["restore_test"] is None
    assert {b["filename"] for b in payload["backups"]} == {historical, corrupt_name}
    by_name = {b["filename"]: b for b in payload["backups"]}
    good = by_name[historical]
    assert good["integrity"] == "historical_gzip_only"
    assert good["restore_verified"] is False
    assert good["download_available"] is True
    assert good["blocked_reason"] is None
    assert good["created_at"] == "2026-11-27T03:00:01Z"
    bad = by_name[corrupt_name]
    assert bad["integrity"] == "invalid"
    assert bad["download_available"] is False
    assert bad["blocked_reason"] == "invalid_gzip"
    assert payload["storage"]["available_backups"] == 1
    rendered = json.dumps(payload)
    assert str(tmp_path) not in rendered
    assert ".tmp" not in rendered
    assert ".partial" not in rendered


def test_status_payload_degraded_states_and_sanitized_last_attempt(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    _identity, recipient = identity_and_recipient()
    key = _key_meta(recipient)

    # failed generation -> generation_failed, path scrubbed from attempt error
    write_manifest(
        backups,
        [],
        last_attempt=failed_attempt(),
        last_restore_test={
            "at": "2026-11-27T03:10:00Z",
            "status": "failed",
            "backup_filename": None,
            "scope": ["customers", "messages"],
            "error": "restore failed at /var/lib/docker/volumes/x",
        },
    )
    failed = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert failed["system_state"] == "generation_failed"
    attempt = failed["generation"]["last_attempt"]
    assert attempt["status"] == "failed"
    assert "/var/" not in json.dumps(attempt)
    assert str(tmp_path) not in json.dumps(failed)
    # Failed restore test is never presented as a successful drill.
    assert failed["restore_test"] is None

    # stale generation
    write_manifest(
        backups,
        [entry],
        last_attempt=ok_attempt(entry["filename"], entry["created_at"]),
    )
    stale = BackupStore(backups).status_payload(
        key, now=ts("2026-11-28T05:00:02Z")
    )
    assert stale["system_state"] == "stale"
    assert stale["generation"]["age_seconds"] == 93601

    # corrupt manifest -> unavailable, never crashes and exposes no paths
    (backups / "backups-manifest.json").write_text("{broken", encoding="utf-8")
    unavailable = BackupStore(backups).status_payload(
        key, now=ts("2026-11-27T04:00:00Z")
    )
    assert unavailable["system_state"] == "unavailable"
    assert str(tmp_path) not in json.dumps(unavailable)
    assert all(b["integrity"] == "historical_gzip_only" for b in unavailable["backups"])

    # missing backups directory -> unavailable, empty storage
    missing = BackupStore(tmp_path / "does-not-exist").status_payload(
        key, now=ts("2026-11-27T04:00:00Z")
    )
    assert missing["system_state"] == "unavailable"
    assert missing["backups"] == []
    assert missing["storage"]["available_backups"] == 0
    assert missing["storage"]["total_bytes"] == 0


def test_status_payload_unconfigured_key_blocks_downloads(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    write_manifest(
        backups,
        [entry],
        last_attempt=ok_attempt(),
        last_restore_test=ok_restore(),
    )
    _identity, recipient = identity_and_recipient()
    payload = BackupStore(backups).status_payload(
        _key_meta(recipient, configured=False), now=ts("2026-11-27T04:00:00Z")
    )
    assert payload["system_state"] == "healthy"
    assert payload["key"] == {
        "configured": False,
        "public_key": None,
        "fingerprint": None,
        "registered_at": None,
        "version": 0,
    }
    assert payload["backups"][0]["integrity"] == "verified"
    assert payload["backups"][0]["download_available"] is False
    assert payload["backups"][0]["blocked_reason"] == "key_not_configured"


def test_status_payload_detects_manifest_checksum_size_and_missing_file(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    _identity, recipient = identity_and_recipient()
    key = _key_meta(recipient)

    bad_checksum = dict(entry, sha256="0" * 64)
    write_manifest(backups, [bad_checksum], last_attempt=ok_attempt())
    payload = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert payload["system_state"] == "unavailable"
    record = payload["backups"][0]
    assert record["integrity"] == "invalid"
    assert record["download_available"] is False
    assert record["blocked_reason"] == "checksum_mismatch"

    bad_size = dict(entry, size_bytes=entry["size_bytes"] + 12)
    write_manifest(backups, [bad_size], last_attempt=ok_attempt())
    payload = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert payload["system_state"] == "unavailable"
    record = payload["backups"][0]
    assert record["integrity"] == "invalid"
    assert record["download_available"] is False
    assert record["blocked_reason"] == "size_mismatch"

    (backups / entry["filename"]).unlink()
    write_manifest(backups, [entry], last_attempt=ok_attempt())
    payload = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert payload["system_state"] == "unavailable"
    record = payload["backups"][0]
    assert record["integrity"] == "invalid"
    assert record["download_available"] is False
    assert record["blocked_reason"] == "missing"
    assert payload["storage"]["available_backups"] == 0


def test_get_download_revalidates_and_rejects_tampering_or_missing(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    write_manifest(backups, [entry], last_attempt=ok_attempt())
    store = BackupStore(backups)
    found = store.get_download(entry["filename"], key_configured=True)
    assert found["filename"] == entry["filename"]

    with pytest.raises(BackupNotFound):
        store.get_download("../escape", key_configured=True)
    with pytest.raises(BackupNotFound):
        store.get_download("lumat-20990101T000000Z.sql.gz", key_configured=True)

    (backups / entry["filename"]).write_bytes(b"corrupt")
    with pytest.raises(Exception) as exc:
        store.get_download(entry["filename"], key_configured=True)
    assert str(tmp_path) not in str(exc.value)

    (backups / entry["filename"]).unlink()
    with pytest.raises(Exception):
        store.get_download(entry["filename"], key_configured=True)


# --- tickets / limiters -----------------------------------------------------


def test_ticket_store_single_use_binding_expiry_and_invalidation():
    clock = FakeClock()
    store = TicketStore(clock, ttl_seconds=60)
    kwargs = dict(
        owner="owner",
        session_id="session-1",
        backup_id=FILENAME,
        key_version=1,
        fingerprint="fp1",
    )
    token = store.issue(**kwargs)
    ticket = store.consume(token, **kwargs)
    assert ticket.backup_id == FILENAME
    with pytest.raises(TicketInvalid):
        store.consume(token, **kwargs)

    with pytest.raises(TicketInvalid):
        store.consume("never-issued", **kwargs)

    fresh = store.issue(**kwargs)
    with pytest.raises(TicketBindingMismatch) as mismatch:
        store.consume(fresh, **{**kwargs, "owner": "other"})
    assert mismatch.value.kind == "binding"
    # A mismatch consumes the ticket: no retry oracle.
    with pytest.raises(TicketInvalid):
        store.consume(fresh, **kwargs)

    key_changed = store.issue(**kwargs)
    with pytest.raises(TicketBindingMismatch) as changed:
        store.consume(key_changed, **{**kwargs, "key_version": 2})
    assert changed.value.kind == "key_changed"

    expired = store.issue(**kwargs)
    clock.advance(61)
    with pytest.raises(TicketExpired):
        store.consume(expired, **kwargs)

    pending = store.issue(**kwargs)
    store.invalidate_all()
    with pytest.raises(TicketInvalid):
        store.consume(pending, **kwargs)


def test_ticket_store_concurrent_consume_exactly_one_wins():
    clock = FakeClock()
    store = TicketStore(clock, ttl_seconds=60)
    kwargs = dict(
        owner="owner",
        session_id="session-1",
        backup_id=FILENAME,
        key_version=1,
        fingerprint="fp1",
    )
    token = store.issue(**kwargs)
    barrier = threading.Barrier(16)

    def attempt() -> bool:
        barrier.wait(timeout=5)
        try:
            store.consume(token, **kwargs)
            return True
        except TicketInvalid:
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda _: attempt(), range(16)))
    assert sum(results) == 1


def test_auth_limiter_locks_after_failures_and_unlocks_after_window():
    clock = FakeClock()
    limiter = AuthLimiter(clock, max_failed=5, lock_seconds=900)
    assert limiter.retry_after("owner") == 0
    for _ in range(5):
        limiter.record_failure("owner")
        limiter.retry_after("owner")
    assert limiter.retry_after("owner") > 0
    clock.advance(899)
    assert limiter.retry_after("owner") > 0
    clock.advance(2)
    assert limiter.retry_after("owner") == 0
    limiter.record_failure("owner")
    limiter.record_success("owner")
    assert limiter.retry_after("owner") == 0
    for _ in range(4):
        limiter.record_failure("owner")
    assert limiter.retry_after("owner") == 0
    limiter.record_failure("owner")
    assert limiter.retry_after("owner") > 0


def test_download_limiter_rate_and_single_concurrency_slot():
    clock = FakeClock()
    limiter = DownloadLimiter(
        clock, max_per_hour=5, window_seconds=3600, max_concurrent=1
    )
    stamps = [limiter.record_authorization("owner") for _ in range(5)]
    with pytest.raises(RateLimitExceeded):
        limiter.record_authorization("owner")
    limiter.undo_authorization("owner", stamps.pop())
    assert limiter.record_authorization("owner") is not None
    clock.advance(3601)
    assert limiter.record_authorization("owner") is not None

    assert limiter.try_acquire_slot("owner") is True
    assert limiter.try_acquire_slot("owner") is False
    limiter.release_slot("owner")
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")

    barrier = threading.Barrier(12)
    acquired: list[bool] = []
    lock = threading.Lock()

    def attempt() -> None:
        barrier.wait(timeout=5)
        got = limiter.try_acquire_slot("owner")
        with lock:
            acquired.append(got)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(lambda _: attempt(), range(12)))
    assert sum(acquired) == 1
    limiter.release_slot("owner")
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")


def test_status_manifest_without_attempt_or_missing_attempt_entry_is_unavailable(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    _identity, recipient = identity_and_recipient()
    key = _key_meta(recipient)

    write_manifest(backups, [entry], last_attempt=None)
    no_attempt = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert no_attempt["system_state"] == "unavailable"

    other = "lumat-20261128T030001Z.sql.gz"
    write_manifest(backups, [entry], last_attempt=ok_attempt(other))
    wrong_attempt = BackupStore(backups).status_payload(key, now=ts("2026-11-27T04:00:00Z"))
    assert wrong_attempt["system_state"] == "unavailable"
