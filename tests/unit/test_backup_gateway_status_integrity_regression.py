"""Regression: missing/corrupt/checksum-mismatched manifest backups are never healthy."""

from __future__ import annotations

import gzip
import hashlib
from pathlib import Path

from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.manifest import BackupStore

from unit.test_backup_gateway_support import (
    FILENAME,
    identity_and_recipient,
    ok_attempt,
    ok_restore,
    ts,
    write_manifest,
)


def _key():
    _, recipient = identity_and_recipient()
    return {
        "configured": True,
        "public_key": recipient,
        "fingerprint": fingerprint_for(recipient),
        "registered_at": "2026-11-27T03:30:00Z",
        "version": 1,
    }


def _status(directory: Path):
    return BackupStore(directory).status_payload(
        _key(), now=ts("2026-11-27T04:00:00Z")
    )


def test_missing_manifest_file_is_not_healthy(tmp_path: Path):
    backups = tmp_path / "b"
    backups.mkdir()
    entry = {
        "filename": FILENAME,
        "created_at": "2026-11-27T03:00:00Z",
        "size_bytes": 10,
        "sha256": "a" * 64,
        "status": "ok",
    }
    write_manifest(
        backups,
        [entry],
        last_attempt=ok_attempt(FILENAME, entry["created_at"]),
        last_restore_test=ok_restore(FILENAME),
    )
    payload = _status(backups)
    assert payload["system_state"] != "healthy"
    assert payload["system_state"] == "unavailable"
    assert payload["storage"]["available_backups"] == 0
    assert payload["backups"][0]["integrity"] == "invalid"
    assert payload["backups"][0]["download_available"] is False


def test_corrupt_and_checksum_mismatch_are_not_healthy_or_gzip_verified(tmp_path: Path):
    cases = [
        (b"not gzip", hashlib.sha256(b"not gzip").hexdigest()),
        (gzip.compress(b"SELECT 1;\n"), "b" * 64),
    ]
    for index, (raw, sha) in enumerate(cases):
        backups = tmp_path / f"b{index}"
        backups.mkdir()
        (backups / FILENAME).write_bytes(raw)
        entry = {
            "filename": FILENAME,
            "created_at": "2026-11-27T03:00:00Z",
            "size_bytes": len(raw),
            "sha256": sha,
            "status": "ok",
        }
        write_manifest(
            backups,
            [entry],
            last_attempt=ok_attempt(FILENAME, entry["created_at"]),
            last_restore_test=ok_restore(FILENAME),
        )
        payload = _status(backups)
        assert payload["system_state"] == "unavailable"
        assert payload["storage"]["available_backups"] == 0
        assert payload["backups"][0]["integrity"] == "invalid"
        assert payload["backups"][0]["download_available"] is False
