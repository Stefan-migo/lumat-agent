"""Read-only manifest and backup listing for the gateway (never exposes paths)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import stat
import threading
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.backup_gateway.storage import (
    BackupNotFound,
    BackupUnavailable,
    UnsafeBackup,
    is_valid_backup_filename,
    open_backup_file,
)

MANIFEST_NAME = "backups-manifest.json"
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ABS_PATH_RE = re.compile(r"(?<!\w)/[^\s\"'<>]+")
MAX_TEXT_LENGTH = 240
CONFIG_KEYS = {
    "backup_schedule",
    "backup_timezone",
    "restore_schedule",
    "restore_timezone",
    "retention_days",
}
BACKUP_KEYS = {"filename", "created_at", "size_bytes", "sha256", "status"}
ATTEMPT_KEYS = {"at", "status", "filename", "stage", "error"}
RESTORE_KEYS = {"at", "status", "backup_filename", "scope", "error"}


class ManifestInvalid(Exception):
    """Manifest is unreadable or fails the strict schema contract."""


class StorageUnavailable(Exception):
    """Backups directory is absent or unreadable."""


def _safe_text(value: Any, default: str | None = None) -> str | None:
    if value is None:
        return default
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = ABS_PATH_RE.sub("[path]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH]
    return text or default


def _parse_iso_z(value: Any) -> datetime | None:
    if not isinstance(value, str) or not ISO_Z_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _iso_from_filename(filename: str, fallback_mtime: float) -> str:
    try:
        stamp = datetime.strptime(filename[6:22], "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc
        )
        return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return _iso_from_epoch(fallback_mtime)


def _validate_config(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict) or set(config) != CONFIG_KEYS:
        raise ManifestInvalid("invalid manifest config")
    for key in (
        "backup_schedule",
        "backup_timezone",
        "restore_schedule",
        "restore_timezone",
    ):
        if not isinstance(config[key], str) or not config[key].strip():
            raise ManifestInvalid("invalid manifest config")
    retention = config["retention_days"]
    if isinstance(retention, bool) or not isinstance(retention, int) or retention < 1:
        raise ManifestInvalid("invalid manifest config")
    return config


def _validate_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict) or set(entry) != BACKUP_KEYS:
        raise ManifestInvalid("invalid manifest backup entry fields")
    if not is_valid_backup_filename(entry["filename"]):
        raise ManifestInvalid("invalid manifest backup filename")
    if _parse_iso_z(entry["created_at"]) is None:
        raise ManifestInvalid("invalid manifest created_at")
    size = entry["size_bytes"]
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ManifestInvalid("invalid manifest size_bytes")
    if not isinstance(entry["sha256"], str) or not SHA256_RE.fullmatch(
        entry["sha256"]
    ):
        raise ManifestInvalid("invalid manifest sha256")
    if entry["status"] != "ok":
        raise ManifestInvalid("invalid manifest backup status")
    return entry


def _validate_last_attempt(attempt: Any) -> None:
    if attempt is None:
        return
    if not isinstance(attempt, dict) or set(attempt) != ATTEMPT_KEYS:
        raise ManifestInvalid("invalid manifest last_attempt")
    if _parse_iso_z(attempt["at"]) is None:
        raise ManifestInvalid("invalid manifest last_attempt timestamp")
    if attempt["status"] not in ("ok", "failed"):
        raise ManifestInvalid("invalid manifest last_attempt status")
    filename = attempt["filename"]
    if filename is not None and not is_valid_backup_filename(filename):
        raise ManifestInvalid("invalid manifest last_attempt filename")
    if attempt["status"] == "ok" and filename is None:
        raise ManifestInvalid("manifest ok attempt missing filename")
    if not isinstance(attempt["stage"], str) or not attempt["stage"]:
        raise ManifestInvalid("invalid manifest last_attempt stage")
    if attempt["error"] is not None and not isinstance(attempt["error"], str):
        raise ManifestInvalid("invalid manifest last_attempt error")


def _validate_last_restore(restore: Any) -> None:
    if restore is None:
        return
    if not isinstance(restore, dict) or set(restore) != RESTORE_KEYS:
        raise ManifestInvalid("invalid manifest last_restore_test")
    if _parse_iso_z(restore["at"]) is None:
        raise ManifestInvalid("invalid manifest last_restore_test timestamp")
    if restore["status"] not in ("ok", "failed"):
        raise ManifestInvalid("invalid manifest last_restore_test status")
    filename = restore["backup_filename"]
    if filename is not None and not is_valid_backup_filename(filename):
        raise ManifestInvalid("invalid manifest last_restore_test filename")
    if restore["status"] == "ok" and filename is None:
        raise ManifestInvalid("manifest restore ok missing filename")
    scope = restore["scope"]
    if (
        not isinstance(scope, list)
        or not scope
        or any(not isinstance(item, str) or not item for item in scope)
    ):
        raise ManifestInvalid("invalid manifest last_restore_test scope")
    if restore["error"] is not None and not isinstance(restore["error"], str):
        raise ManifestInvalid("invalid manifest last_restore_test error")


def _validate_manifest(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != {
        "schema",
        "config",
        "backups",
        "last_attempt",
        "last_restore_test",
    }:
        raise ManifestInvalid("invalid manifest fields")
    if data["schema"] != 1:
        raise ManifestInvalid("unsupported manifest schema")
    _validate_config(data["config"])
    if not isinstance(data["backups"], list):
        raise ManifestInvalid("invalid manifest backups")
    for entry in data["backups"]:
        _validate_entry(entry)
    _validate_last_attempt(data["last_attempt"])
    _validate_last_restore(data["last_restore_test"])
    return data


def _load_manifest(backups_dir: Path) -> dict[str, Any] | None:
    path = backups_dir / MANIFEST_NAME
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ManifestInvalid("manifest unavailable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ManifestInvalid("unsafe manifest")
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ManifestInvalid("invalid manifest") from exc
    return _validate_manifest(data)


def _parse_field(field: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty cron field")
        step = 1
        if "/" in part:
            base, step_text = part.split("/", 1)
            step = int(step_text)
            if step < 1:
                raise ValueError("invalid cron step")
        else:
            base = part
        if base == "*":
            start, end = low, high
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(base)
        if start < low or end > high or start > end:
            raise ValueError("cron range out of bounds")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError("empty cron set")
    return values


def _next_cron_run(schedule: str, tz_name: str, now: float) -> str | None:
    try:
        parts = schedule.split()
        if len(parts) != 5:
            return None
        minutes = _parse_field(parts[0], 0, 59)
        hours = _parse_field(parts[1], 0, 23)
        days = _parse_field(parts[2], 1, 31)
        months = _parse_field(parts[3], 1, 12)
        raw_dows = _parse_field(parts[4], 0, 7)
        dows = {item % 7 for item in raw_dows}
        tz = timezone.utc if tz_name.upper() in ("UTC", "ETC/UTC") else ZoneInfo(tz_name)
    except Exception:
        return None
    now_dt = datetime.fromtimestamp(now, tz=timezone.utc).astimezone(tz)
    start_date = now_dt.date()
    dom_restricted = parts[2].strip() != "*"
    dow_restricted = parts[4].strip() != "*"
    for offset in range(0, 800):
        day = start_date + timedelta(days=offset)
        if day.month not in months:
            continue
        dom_ok = day.day in days
        dow_ok = (day.weekday() + 1) % 7 in dows  # cron Sunday=0
        if dom_restricted and dow_restricted:
            day_ok = dom_ok or dow_ok
        else:
            day_ok = dom_ok and dow_ok
        if not day_ok:
            continue
        for hour in sorted(hours):
            for minute in sorted(minutes):
                candidate = datetime(
                    day.year, day.month, day.day, hour, minute, tzinfo=tz
                )
                if candidate.timestamp() > now:
                    return datetime.fromtimestamp(
                        candidate.timestamp(), tz=timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


class BackupStore:
    def __init__(self, backups_dir: Path, *, stale_after_seconds: int = 93600) -> None:
        self.backups_dir = Path(backups_dir)
        self.stale_after_seconds = stale_after_seconds
        self._cache: dict[tuple[int, int, int, int, int, int, str], dict[str, Any]] = {}
        self._cache_lock = threading.Lock()

    def _inspect_file(self, filename: str, info: os.stat_result) -> dict[str, Any]:
        key = (
            info.st_dev,
            info.st_ino,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_size,
            stat.S_IMODE(info.st_mode),
            filename,
        )
        with self._cache_lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        result: dict[str, Any] = {"gzip_ok": False, "sha256": None, "error": None}
        try:
            handle, _ = open_backup_file(self.backups_dir, filename)
            digest = hashlib.sha256()
            try:
                while True:
                    chunk = handle.read(64 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            finally:
                handle.close()
            result["sha256"] = digest.hexdigest()
        except UnsafeBackup:
            result["error"] = "unsafe_file"
        except BackupNotFound:
            result["error"] = "missing"
        except BackupUnavailable:
            result["error"] = "unavailable"
        except OSError:
            result["error"] = "unsafe_file"
        if result["error"] is None:
            try:
                handle, _ = open_backup_file(self.backups_dir, filename)
                try:
                    with gzip.GzipFile(fileobj=handle, mode="rb") as gz:
                        while gz.read(64 * 1024):
                            pass
                    result["gzip_ok"] = True
                finally:
                    handle.close()
            except (UnsafeBackup, BackupNotFound):
                result["gzip_ok"] = False
                result["error"] = "unsafe_file"
            except BackupUnavailable:
                result["gzip_ok"] = False
                result["error"] = "unavailable"
            except (OSError, EOFError, ValueError, zlib.error):
                result["gzip_ok"] = False
        if result["error"] is not None or not result["gzip_ok"]:
            # Never cache a failed inspection: a transient open/read error would
            # otherwise poison the cache for this file identity until restart.
            return result
        with self._cache_lock:
            if len(self._cache) > 512:
                self._cache.clear()
            self._cache[key] = result
        return result

    def _scan_actual(self) -> dict[str, os.stat_result]:
        try:
            dir_info = self.backups_dir.stat()
        except OSError as exc:
            raise StorageUnavailable("backups directory unavailable") from exc
        if not stat.S_ISDIR(dir_info.st_mode):
            raise StorageUnavailable("backups directory unavailable")
        actual: dict[str, os.stat_result] = {}
        try:
            with os.scandir(self.backups_dir) as entries:
                for entry in entries:
                    if not is_valid_backup_filename(entry.name):
                        continue
                    if entry.is_symlink():
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    actual[entry.name] = info
        except OSError as exc:
            raise StorageUnavailable("backups directory unavailable") from exc
        return actual

    def _collect(
        self, key_configured: bool
    ) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (state, context, public_records, internal_rows)."""
        try:
            actual = self._scan_actual()
        except StorageUnavailable:
            empty_records: list[dict[str, Any]] = []
            return (
                "unavailable",
                {
                    "manifest": None,
                    "manifest_invalid": True,
                    "storage_ok": False,
                    "last_attempt": None,
                    "last_success": None,
                    "restore_test": None,
                    "restore_ok_name": None,
                },
                empty_records,
                [],
            )
        manifest: dict[str, Any] | None = None
        manifest_invalid = False
        try:
            manifest = _load_manifest(self.backups_dir)
        except ManifestInvalid:
            manifest_invalid = True
            manifest = None
        manifest_entries: dict[str, dict[str, Any]] = {}
        if manifest is not None:
            manifest_entries = {entry["filename"]: entry for entry in manifest["backups"]}
        restore_test = None
        restore_ok_name = None
        if (
            manifest is not None
            and manifest["last_restore_test"] is not None
            and manifest["last_restore_test"]["status"] == "ok"
        ):
            restore = manifest["last_restore_test"]
            restore_ok_name = restore["backup_filename"]
            restore_test = {
                "last_success_at": restore["at"],
                "backup_filename": restore["backup_filename"],
                "scope": [
                    _safe_text(item, "unknown") for item in restore["scope"]
                ],
            }

        public_records: list[dict[str, Any]] = []
        internal_rows: list[dict[str, Any]] = []
        manifest_file_problem = False

        def add_record(
            *,
            filename: str,
            created_at: str,
            size_bytes: int,
            integrity: str,
            file_ok: bool,
            reason: str | None,
            info: os.stat_result | None,
        ) -> None:
            restore_verified = bool(restore_ok_name == filename)
            if not file_ok:
                download_available = False
                blocked_reason = reason or "unavailable"
            elif not key_configured:
                download_available = False
                blocked_reason = "key_not_configured"
            else:
                download_available = True
                blocked_reason = None
            record = {
                "id": filename,
                "filename": filename,
                "created_at": created_at,
                "size_bytes": size_bytes,
                "format": "pg_dump+gzip",
                "integrity": integrity,
                "restore_verified": restore_verified,
                "download_available": download_available,
                "blocked_reason": blocked_reason,
            }
            public_records.append(record)
            internal_rows.append(
                {
                    **record,
                    "_file_ok": file_ok,
                    "_reason": blocked_reason,
                    "_info": info,
                }
            )

        for filename, entry in manifest_entries.items():
            info = actual.get(filename)
            if info is None:
                try:
                    lstat = os.lstat(self.backups_dir / filename)
                except OSError:
                    lstat = None
                manifest_file_problem = True
                if lstat is not None and stat.S_ISLNK(lstat.st_mode):
                    continue
                add_record(
                    filename=filename,
                    created_at=entry["created_at"],
                    size_bytes=entry["size_bytes"],
                    integrity="invalid",
                    file_ok=False,
                    reason="missing",
                    info=None,
                )
                continue
            size = info.st_size
            if size != entry["size_bytes"]:
                manifest_file_problem = True
                add_record(
                    filename=filename,
                    created_at=entry["created_at"],
                    size_bytes=size,
                    integrity="invalid",
                    file_ok=False,
                    reason="size_mismatch",
                    info=info,
                )
                continue
            inspected = self._inspect_file(filename, info)
            if not inspected["gzip_ok"]:
                manifest_file_problem = True
                reason = inspected["error"] if inspected["error"] in ("unsafe_file", "missing", "unavailable") else "invalid_gzip"
                add_record(
                    filename=filename,
                    created_at=entry["created_at"],
                    size_bytes=size,
                    integrity="invalid",
                    file_ok=False,
                    reason=reason,
                    info=info,
                )
                continue
            if inspected["sha256"] != entry["sha256"]:
                manifest_file_problem = True
                add_record(
                    filename=filename,
                    created_at=entry["created_at"],
                    size_bytes=size,
                    integrity="invalid",
                    file_ok=False,
                    reason="checksum_mismatch",
                    info=info,
                )
                continue
            add_record(
                filename=filename,
                created_at=entry["created_at"],
                size_bytes=size,
                integrity="verified",
                file_ok=True,
                reason=None,
                info=info,
            )

        for filename, info in sorted(actual.items()):
            if filename in manifest_entries:
                continue
            inspected = self._inspect_file(filename, info)
            created_at = _iso_from_filename(filename, info.st_mtime)
            if not inspected["gzip_ok"]:
                reason = inspected["error"] if inspected["error"] in ("unsafe_file", "missing", "unavailable") else "invalid_gzip"
                add_record(
                    filename=filename,
                    created_at=created_at,
                    size_bytes=info.st_size,
                    integrity="invalid",
                    file_ok=False,
                    reason=reason,
                    info=info,
                )
                continue
            add_record(
                filename=filename,
                created_at=created_at,
                size_bytes=info.st_size,
                integrity="historical_gzip_only",
                file_ok=True,
                reason=None,
                info=info,
            )

        public_records.sort(
            key=lambda record: (record["created_at"], record["filename"]), reverse=True
        )
        internal_rows.sort(
            key=lambda record: (record["created_at"], record["filename"]), reverse=True
        )

        last_attempt = None
        if manifest is not None and manifest["last_attempt"] is not None:
            attempt = manifest["last_attempt"]
            filename = attempt["filename"]
            if filename is not None and not is_valid_backup_filename(filename):
                filename = None
            last_attempt = {
                "at": attempt["at"],
                "status": attempt["status"],
                "filename": filename,
                "stage": _safe_text(attempt["stage"], "unknown"),
                "error": _safe_text(attempt["error"]),
            }
            if (
                last_attempt["status"] == "ok"
                and last_attempt["filename"] not in manifest_entries
            ):
                manifest_file_problem = True
        elif manifest is not None:
            # A manifest without a generation attempt cannot prove a healthy backup.
            manifest_file_problem = True
        last_success = None
        if manifest is not None and manifest["backups"]:
            latest = max(
                manifest["backups"],
                key=lambda item: (item["created_at"], item["filename"]),
            )
            last_success = {
                "at": latest["created_at"],
                "filename": latest["filename"],
                "size_bytes": latest["size_bytes"],
            }

        if not manifest_invalid and manifest is not None and last_attempt is not None:
            if last_attempt["status"] == "failed":
                state = "generation_failed"
            elif manifest_file_problem:
                state = "unavailable"
            else:
                state = "pending"
        elif manifest_invalid:
            state = "unavailable"
        elif manifest is None:
            state = "unconfigured"
        else:
            state = "unavailable" if manifest_file_problem else "pending"

        context = {
            "manifest": manifest,
            "manifest_invalid": manifest_invalid,
            "storage_ok": True,
            "last_attempt": last_attempt,
            "last_success": last_success,
            "restore_test": restore_test,
            "restore_ok_name": restore_ok_name,
        }
        return state, context, public_records, internal_rows

    def status_payload(self, key: dict[str, Any], *, now: float) -> dict[str, Any]:
        state_raw, context, records, internal = self._collect(
            key_configured=bool(key.get("configured"))
        )
        manifest = context["manifest"]
        config = manifest["config"] if manifest is not None else None
        last_success = context["last_success"]
        last_attempt = context["last_attempt"]
        age_seconds = None
        if last_success is not None:
            parsed = _parse_iso_z(last_success["at"])
            if parsed is not None:
                age_seconds = max(0, int(now - parsed.timestamp()))

        if state_raw == "pending":
            if (
                last_success is not None
                and age_seconds is not None
                and age_seconds <= self.stale_after_seconds
            ):
                system_state = "healthy"
            else:
                system_state = "stale"
        else:
            system_state = state_raw

        schedule = {
            "backup_schedule": None,
            "backup_timezone": None,
            "restore_schedule": None,
            "restore_timezone": None,
            "retention_days": None,
            "next_run_at": None,
        }
        if config is not None:
            schedule = {
                "backup_schedule": _safe_text(config["backup_schedule"]),
                "backup_timezone": _safe_text(config["backup_timezone"]),
                "restore_schedule": _safe_text(config["restore_schedule"]),
                "restore_timezone": _safe_text(config["restore_timezone"]),
                "retention_days": config["retention_days"],
                "next_run_at": _next_cron_run(
                    config["backup_schedule"], config["backup_timezone"], now
                ),
            }
        available = sum(1 for row in internal if row["_file_ok"])
        total_bytes = sum(row["size_bytes"] for row in internal if row["_file_ok"])
        generation = {
            "last_success_at": last_success["at"] if last_success else None,
            "filename": last_success["filename"] if last_success else None,
            "size_bytes": last_success["size_bytes"] if last_success else None,
            "age_seconds": age_seconds,
            "last_attempt": last_attempt,
        }
        key_copy = {
            "configured": bool(key.get("configured")),
            "public_key": key.get("public_key") if key.get("configured") else None,
            "fingerprint": key.get("fingerprint") if key.get("configured") else None,
            "registered_at": key.get("registered_at") if key.get("configured") else None,
            "version": key.get("version", 0) if key.get("configured") else 0,
        }
        return {
            "generated_at": _iso_from_epoch(now),
            "system_state": system_state,
            "generation": generation,
            "schedule": schedule,
            "restore_test": context["restore_test"],
            "storage": {
                "available_backups": available,
                "total_bytes": total_bytes,
                "retention_days": config["retention_days"] if config else None,
            },
            "key": key_copy,
            "backups": records,
        }

    def get_download(self, backup_id: str, *, key_configured: bool) -> dict[str, Any]:
        if not is_valid_backup_filename(backup_id):
            raise BackupNotFound("backup not found")
        state_raw, _context, _records, internal = self._collect(
            key_configured=key_configured
        )
        if state_raw == "unavailable" and not internal:
            # Distinguish missing directory from an invalid manifest with historical files.
            if not self.backups_dir.is_dir():
                raise BackupUnavailable("unavailable")
        found = next((row for row in internal if row["filename"] == backup_id), None)
        if found is None:
            raise BackupNotFound("backup not found")
        if not found["_file_ok"]:
            raise BackupUnavailable(found["blocked_reason"] or "unavailable")
        if not key_configured:
            raise BackupUnavailable("key_not_configured")
        return dict(found)
