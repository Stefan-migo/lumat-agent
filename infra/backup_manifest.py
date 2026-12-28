#!/usr/bin/env python3
"""Structured, atomic manifest for LUMAT operational backups (S2).

Stdlib-only helper used by infra/backup.sh, restore-test.sh and monitor.sh.
The manifest lives next to the dumps as ``backups-manifest.json`` and never
stores absolute paths or secrets.
"""

from __future__ import annotations

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = 1
CONFIG = {
    "backup_schedule": "0 3 * * *",
    "backup_timezone": "UTC",
    "restore_schedule": "0 4 * * 1",
    "restore_timezone": "UTC",
    "retention_days": 14,
}
SCOPE = ["customers", "messages"]
MANIFEST_NAME = "backups-manifest.json"
LOCK_NAME = ".backups-manifest.lock"
MAX_ERROR_LEN = 240

FILENAME_RE = re.compile(r"^lumat-\d{8}T\d{6}Z\.sql\.gz$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ABS_PATH_RE = re.compile(r"(?<!\w)/[^\s\"']+")


class ManifestError(Exception):
    """Safe, path-free error surfaced by the CLI."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(value: Any, default: str | None = None) -> str | None:
    if value is None:
        return default
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    text = ABS_PATH_RE.sub("[path]", text)
    text = re.sub(r"\s+", " ", text)
    if len(text) > MAX_ERROR_LEN:
        text = text[:MAX_ERROR_LEN]
    return text or default


def _valid_filename(name: Any) -> bool:
    return isinstance(name, str) and bool(FILENAME_RE.fullmatch(name))


def _default_manifest() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "config": dict(CONFIG),
        "backups": [],
        "last_attempt": None,
        "last_restore_test": None,
    }


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _validate_entry(entry: Any) -> None:
    _require(isinstance(entry, dict), "invalid manifest backup entry")
    _require(
        set(entry) == {"filename", "created_at", "size_bytes", "sha256", "status"},
        "invalid manifest backup entry fields",
    )
    _require(_valid_filename(entry["filename"]), "invalid manifest backup filename")
    _require(
        isinstance(entry["created_at"], str)
        and bool(ISO_Z_RE.fullmatch(entry["created_at"])),
        "invalid manifest created_at",
    )
    _require(
        isinstance(entry["size_bytes"], int)
        and not isinstance(entry["size_bytes"], bool)
        and entry["size_bytes"] >= 0,
        "invalid manifest size_bytes",
    )
    _require(
        isinstance(entry["sha256"], str)
        and bool(SHA256_RE.fullmatch(entry["sha256"])),
        "invalid manifest sha256",
    )
    _require(entry["status"] == "ok", "invalid manifest backup status")


def _validate_last_attempt(attempt: Any) -> None:
    if attempt is None:
        return
    _require(isinstance(attempt, dict), "invalid manifest last_attempt")
    _require(
        set(attempt) == {"at", "status", "filename", "stage", "error"},
        "invalid manifest last_attempt fields",
    )
    _require(
        isinstance(attempt["at"], str) and bool(ISO_Z_RE.fullmatch(attempt["at"])),
        "invalid manifest last_attempt timestamp",
    )
    _require(
        attempt["status"] in ("ok", "failed"),
        "invalid manifest last_attempt status",
    )
    filename = attempt["filename"]
    _require(
        filename is None or _valid_filename(filename),
        "invalid manifest last_attempt filename",
    )
    if attempt["status"] == "ok":
        _require(filename is not None, "manifest ok attempt missing filename")
    _require(
        isinstance(attempt["stage"], str) and bool(attempt["stage"]),
        "invalid manifest last_attempt stage",
    )
    _require(
        attempt["error"] is None or isinstance(attempt["error"], str),
        "invalid manifest last_attempt error",
    )


def _validate_last_restore(restore: Any) -> None:
    if restore is None:
        return
    _require(isinstance(restore, dict), "invalid manifest last_restore_test")
    _require(
        set(restore)
        == {"at", "status", "backup_filename", "scope", "error"},
        "invalid manifest last_restore_test fields",
    )
    _require(
        isinstance(restore["at"], str) and bool(ISO_Z_RE.fullmatch(restore["at"])),
        "invalid manifest last_restore_test timestamp",
    )
    _require(
        restore["status"] in ("ok", "failed"),
        "invalid manifest last_restore_test status",
    )
    backup_filename = restore["backup_filename"]
    _require(
        backup_filename is None or _valid_filename(backup_filename),
        "invalid manifest last_restore_test filename",
    )
    _require(
        restore["scope"] == SCOPE,
        "invalid manifest last_restore_test scope",
    )
    _require(
        restore["error"] is None or isinstance(restore["error"], str),
        "invalid manifest last_restore_test error",
    )


def _validate_manifest(data: Any) -> dict[str, Any]:
    _require(isinstance(data, dict), "invalid manifest")
    _require(
        set(data)
        == {"schema", "config", "backups", "last_attempt", "last_restore_test"},
        "invalid manifest fields",
    )
    _require(data["schema"] == SCHEMA, "unsupported manifest schema")
    _require(data["config"] == CONFIG, "invalid manifest config")
    _require(isinstance(data["backups"], list), "invalid manifest backups")
    for entry in data["backups"]:
        _validate_entry(entry)
    _validate_last_attempt(data["last_attempt"])
    _validate_last_restore(data["last_restore_test"])
    return data


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _default_manifest()
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ManifestError("existing manifest is invalid") from exc
    return _validate_manifest(data)


@contextmanager
def _lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / LOCK_NAME
    try:
        handle = open(lock_path, "a+", encoding="utf-8")
    except OSError as exc:
        raise ManifestError("cannot open manifest lock") from exc
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".backups-manifest.", suffix=".tmp", dir=str(path.parent)
        )
        try:
            os.chmod(tmp_name, 0o644)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError as exc:
        raise ManifestError("cannot write manifest") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _prune(directory: Path, manifest: dict[str, Any]) -> None:
    kept: list[dict[str, Any]] = []
    for entry in manifest["backups"]:
        target = directory / entry["filename"]
        try:
            if target.is_file() and not target.is_symlink():
                kept.append(entry)
        except OSError:
            continue
    manifest["backups"] = kept


def _apply_manifest_change(
    directory: Path, change: Any
) -> None:
    manifest_path = directory / MANIFEST_NAME
    with _lock(directory):
        manifest = _load_manifest(manifest_path)
        change(manifest)
        manifest["schema"] = SCHEMA
        manifest["config"] = dict(CONFIG)
        _prune(directory, manifest)
        _validate_manifest(manifest)
        _atomic_write(manifest_path, manifest)


def record_backup(
    directory: Path,
    *,
    status: str,
    filename: str | None,
    size_bytes: int | None,
    sha256: str | None,
    stage: str | None,
    error: str | None,
) -> None:
    if status == "ok":
        _require(_valid_filename(filename), "invalid backup filename")
        _require(
            isinstance(size_bytes, int)
            and not isinstance(size_bytes, bool)
            and size_bytes >= 0,
            "invalid backup size",
        )
        _require(
            isinstance(sha256, str) and bool(SHA256_RE.fullmatch(sha256)),
            "invalid backup sha256",
        )
    else:
        _require(status == "failed", "invalid backup status")
        if filename is not None:
            _require(_valid_filename(filename), "invalid backup filename")

    cleaned_stage = _clean_text(stage, "unknown")
    cleaned_error = _clean_text(error)
    if status == "ok":
        cleaned_error = None
        cleaned_stage = cleaned_stage or "complete"
    else:
        cleaned_stage = cleaned_stage or "unknown"

    def apply(manifest: dict[str, Any]) -> None:
        now = _iso_now()
        if status == "ok":
            assert filename is not None and size_bytes is not None and sha256 is not None
            entry = {
                "filename": filename,
                "created_at": now,
                "size_bytes": size_bytes,
                "sha256": sha256,
                "status": "ok",
            }
            by_name = {
                existing["filename"]: existing for existing in manifest["backups"]
            }
            by_name[filename] = entry
            manifest["backups"] = sorted(
                by_name.values(), key=lambda item: item["filename"]
            )
        manifest["last_attempt"] = {
            "at": now,
            "status": status,
            "filename": filename,
            "stage": cleaned_stage,
            "error": cleaned_error,
        }

    _apply_manifest_change(directory, apply)


def record_restore(
    directory: Path,
    *,
    status: str,
    backup_filename: str | None,
    error: str | None,
) -> None:
    _require(status in ("ok", "failed"), "invalid restore status")
    if backup_filename == "":
        backup_filename = None
    if backup_filename is not None:
        _require(_valid_filename(backup_filename), "invalid restore backup filename")
    if status == "ok":
        _require(backup_filename is not None, "restore ok missing backup filename")
        cleaned_error = None
    else:
        cleaned_error = _clean_text(error)

    def apply(manifest: dict[str, Any]) -> None:
        manifest["last_restore_test"] = {
            "at": _iso_now(),
            "status": status,
            "backup_filename": backup_filename,
            "scope": list(SCOPE),
            "error": cleaned_error,
        }

    _apply_manifest_change(directory, apply)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _gzip_valid(path: Path) -> bool:
    try:
        with gzip.open(path, "rb") as handle:
            while handle.read(64 * 1024):
                pass
    except (OSError, EOFError, ValueError, gzip.BadGzipFile):
        return False
    return True


def check_backup(directory: Path, max_age: int) -> tuple[bool, str]:
    if not directory.is_dir():
        return False, f"backup_age=FAIL(no dump in {directory})"
    files: list[Path] = []
    try:
        for item in directory.iterdir():
            if item.name.startswith("."):
                continue
            if not FILENAME_RE.fullmatch(item.name):
                continue
            if item.is_symlink() or not item.is_file():
                continue
            files.append(item)
    except OSError:
        return False, "backup_age=FAIL(unreadable backups directory)"
    if not files:
        return False, f"backup_age=FAIL(no dump in {directory})"

    manifest_path = directory / MANIFEST_NAME
    manifest_present = manifest_path.exists()
    manifest: dict[str, Any] | None = None
    if manifest_present:
        try:
            manifest = _load_manifest(manifest_path)
        except ManifestError:
            return False, "backup_age=FAIL(invalid manifest)"

    expected: Path | None = None
    if manifest is not None:
        attempt = manifest["last_attempt"]
        if attempt is not None and not isinstance(attempt, dict):
            return False, "backup_age=FAIL(invalid manifest last attempt)"
        # A restore drill can create the manifest before any backup attempt;
        # keep falling back to fresh historical dumps until a backup is recorded.
        if isinstance(attempt, dict) and attempt["status"] == "failed":
            stage = _clean_text(attempt["stage"], "unknown")
            error = _clean_text(attempt["error"], "failed")
            return (
                False,
                f"backup_age=FAIL(last attempt failed at stage={stage}: {error})",
            )
        if isinstance(attempt, dict) and attempt["status"] == "ok":
            filename = attempt["filename"]
            if not _valid_filename(filename):
                return False, "backup_age=FAIL(manifest last attempt missing filename)"
            expected = directory / filename
            if expected.is_symlink() or not expected.is_file():
                return False, f"backup_age=FAIL(manifest backup missing: {filename})"
            entry = next(
                (e for e in manifest["backups"] if e["filename"] == filename), None
            )
            if entry is None:
                return False, f"backup_age=FAIL(manifest entry missing: {filename})"
    freshness_file = expected if expected is not None else max(
        files, key=lambda p: (p.stat().st_mtime, p.name)
    )
    try:
        stat = freshness_file.stat()
    except OSError:
        return False, "backup_age=FAIL(unreadable backup)"
    if stat.st_size <= 0:
        return False, f"backup_age=FAIL({freshness_file.name} is empty)"
    entry = None
    if manifest is not None:
        entry = next(
            (e for e in manifest["backups"] if e["filename"] == freshness_file.name),
            None,
        )
    if entry is not None:
        if stat.st_size != entry["size_bytes"]:
            return False, f"backup_age=FAIL(size mismatch: {freshness_file.name})"
        try:
            actual_sha = _file_sha256(freshness_file)
        except OSError:
            return False, f"backup_age=FAIL(unreadable backup: {freshness_file.name})"
        if actual_sha != entry["sha256"]:
            return False, f"backup_age=FAIL(checksum mismatch: {freshness_file.name})"
    if not _gzip_valid(freshness_file):
        return False, f"backup_age=FAIL(invalid gzip: {freshness_file.name})"
    age = max(0, int(time.time() - stat.st_mtime))
    if age > max_age:
        return False, f"backup_age=FAIL({age}s old)"

    manifest_state = "ok" if manifest_present else "absent"
    return (
        True,
        f"backup_age=OK ({freshness_file.name}, {age}s old, manifest={manifest_state})",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LUMAT backup manifest helper")
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("record-backup", help="record a backup attempt")
    backup.add_argument("--dir", required=True)
    backup.add_argument("--status", choices=("ok", "failed"), required=True)
    backup.add_argument("--filename")
    backup.add_argument("--size", type=int)
    backup.add_argument("--sha256")
    backup.add_argument("--stage")
    backup.add_argument("--error")

    restore = sub.add_parser("record-restore", help="record a restore drill")
    restore.add_argument("--dir", required=True)
    restore.add_argument("--status", choices=("ok", "failed"), required=True)
    restore.add_argument("--backup-filename")
    restore.add_argument("--error")

    check = sub.add_parser("check-backup", help="check backup freshness/consistency")
    check.add_argument("--dir", required=True)
    check.add_argument("--max-age", type=int, default=93600)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    directory = Path(args.dir)
    try:
        if args.command == "record-backup":
            record_backup(
                directory,
                status=args.status,
                filename=args.filename,
                size_bytes=args.size,
                sha256=args.sha256,
                stage=args.stage,
                error=args.error,
            )
            return 0
        if args.command == "record-restore":
            record_restore(
                directory,
                status=args.status,
                backup_filename=args.backup_filename,
                error=args.error,
            )
            return 0
        if args.command == "check-backup":
            ok, message = check_backup(directory, args.max_age)
            print(message)
            return 0 if ok else 1
    except ManifestError as exc:
        print(f"backup_manifest: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("backup_manifest: filesystem error", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
