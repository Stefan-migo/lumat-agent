"""Isolated T1 contracts for infra/backup.sh, restore-test.sh, monitor.sh and backup_manifest.py.

Every test uses synthetic dumps in a temporary directory and fake ``docker`` /
``curl`` executables on PATH. Nothing touches production volumes, PostgreSQL,
or the network.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_DIR = REPO_ROOT / "infra"
BACKUP_SH = INFRA_DIR / "backup.sh"
RESTORE_SH = INFRA_DIR / "restore-test.sh"
MONITOR_SH = INFRA_DIR / "monitor.sh"
MANIFEST_PY = INFRA_DIR / "backup_manifest.py"

FILENAME_RE = re.compile(r"^lumat-\d{8}T\d{6}Z\.sql\.gz$")
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

EXPECTED_CONFIG = {
    "backup_schedule": "0 3 * * *",
    "backup_timezone": "UTC",
    "restore_schedule": "0 4 * * 1",
    "restore_timezone": "UTC",
    "retention_days": 14,
}


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _fake_docker(bin_dir: Path) -> None:
    _write_executable(
        bin_dir / "docker",
        """#!/usr/bin/env bash
set -u
if [ -n "${FAKE_DOCKER_LOG:-}" ]; then
    printf '%s\\n' "$*" >> "$FAKE_DOCKER_LOG"
fi
if [ "$#" -ge 1 ] && [ "$1" = "volume" ]; then
    if [ "${2:-}" = "inspect" ] && [ "${3:-}" = "-f" ]; then
        printf '%s\\n' "$FAKE_BACKUPS_DIR"
        exit 0
    fi
    exit 0
fi
if [ "$#" -ge 1 ] && [ "$1" = "inspect" ]; then
    # Merged monitor.sh also probes the ops runtime container (Iniciativa 1 T3).
    printf '%s\\n' "running|"
    exit 0
fi
if [ "$#" -ge 1 ] && { [ "$1" = "compose" ] || [ "$1" = "exec" ]; }; then
    case "$*" in
        *"pg_dump"*)
            if [ "${FAKE_PG_DUMP_FAIL:-0}" = "1" ]; then
                printf '%s' "CREATE TABLE partial"
                exit 1
            fi
            printf '%s\\n' "-- synthetic dump"
            printf '%s\\n' "SELECT 1;"
            exit 0
            ;;
        *"SELECT count(*) FROM customers"*)
            printf '%s\\n' "${FAKE_CUSTOMERS_COUNT:-3}"
            exit 0
            ;;
        *"SELECT count(*) FROM messages"*)
            printf '%s\\n' "${FAKE_MESSAGES_COUNT:-7}"
            exit 0
            ;;
        *"ops_heartbeats"*)
            # Merged monitor.sh heartbeat check (Iniciativa 1 T3): fresh heartbeats.
            printf '%s\\n' "worker|30"
            printf '%s\\n' "sweep|30"
            exit 0
            ;;
        *"psql"*)
            cat >/dev/null
            case "$*" in
                *"-d postgres"*)
                    if [ "${FAKE_SETUP_FAIL:-0}" = "1" ]; then exit 1; fi
                    ;;
                *"-d lumat_restore_test"*)
                    if [ "${FAKE_RESTORE_PSQL_FAIL:-0}" = "1" ]; then exit 1; fi
                    ;;
            esac
            exit 0
            ;;
    esac
    exit 0
fi
exit 0
""",
    )


def _fake_curl(bin_dir: Path) -> None:
    _write_executable(
        bin_dir / "curl",
        """#!/usr/bin/env bash
if [ -n "${FAKE_CURL_LOG:-}" ]; then
    printf '%s\\n' "$*" >> "$FAKE_CURL_LOG"
fi
case "$*" in
    *"/webhook/whatsapp"*)
        printf '%s' "${FAKE_WEBHOOK_CODE:-403}"
        exit 0
        ;;
    *"smtp://"*)
        cat >/dev/null 2>&1 || true
        exit 0
        ;;
    *"/health"*)
        exit 0
        ;;
esac
exit 0
""",
    )


def _env(tmp_path: Path, backups: Path, **extra: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _fake_docker(bin_dir)
    _fake_curl(bin_dir)
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_BACKUPS_DIR": str(backups),
            "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
            "FAKE_CURL_LOG": str(tmp_path / "curl.log"),
            "SMTP_HOST": "smtp.test",
            "SMTP_PORT": "587",
            "SMTP_FROM": "monitor@test",
            "SMTP_TO": "ops@test",
        }
    )
    env.pop("SMTP_USER", None)
    env.pop("SMTP_PASS", None)
    env.update(extra)
    return env


def _run_script(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )


def _run_manifest(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(MANIFEST_PY), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _manifest(backups: Path) -> dict:
    return json.loads((backups / "backups-manifest.json").read_text(encoding="utf-8"))


def _backup_files(backups: Path) -> list[Path]:
    return sorted(p for p in backups.iterdir() if FILENAME_RE.match(p.name))


def _make_backup(backups: Path, name: str, payload: bytes = b"SELECT 1;\n") -> Path:
    path = backups / name
    path.write_bytes(gzip.compress(payload))
    return path


# --- backup_manifest.py contracts -------------------------------------------


def test_manifest_record_backup_success_writes_exact_schema_and_prunes_deleted(
    tmp_path: Path,
):
    backups = tmp_path / "backups"
    backups.mkdir()
    old = _make_backup(backups, "lumat-20261125T030001Z.sql.gz")
    new = _make_backup(backups, "lumat-20261126T030001Z.sql.gz")
    old.unlink()  # a manifest entry for this file must be pruned
    size = new.stat().st_size
    sha = hashlib.sha256(new.read_bytes()).hexdigest()

    result = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "ok",
        "--filename",
        new.name,
        "--size",
        size,
        "--sha256",
        sha,
    )
    assert result.returncode == 0, result.stderr

    # Seed a stale entry by rewriting, then run a second update to prove pruning.
    manifest = _manifest(backups)
    manifest["backups"].append(
        {
            "filename": old.name,
            "created_at": "2026-11-25T03:00:01Z",
            "size_bytes": 1,
            "sha256": "0" * 64,
            "status": "ok",
        }
    )
    (backups / "backups-manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    result = _run_manifest(
        "record-restore",
        "--dir",
        backups,
        "--status",
        "failed",
        "--error",
        "no backup found",
    )
    assert result.returncode == 0, result.stderr
    final = _manifest(backups)
    assert [entry["filename"] for entry in final["backups"]] == [new.name]

    assert final["schema"] == 1
    assert final["config"] == EXPECTED_CONFIG
    assert final["backups"] == [
        {
            "filename": new.name,
            "created_at": final["backups"][0]["created_at"],
            "size_bytes": size,
            "sha256": sha,
            "status": "ok",
        }
    ]
    assert ISO_Z_RE.match(final["backups"][0]["created_at"])
    assert final["last_attempt"]["status"] == "ok"
    assert final["last_attempt"]["filename"] == new.name
    assert final["last_attempt"]["error"] is None
    assert isinstance(final["last_attempt"]["stage"], str) and final["last_attempt"]["stage"]
    assert ISO_Z_RE.match(final["last_attempt"]["at"])
    assert final["last_restore_test"]["status"] == "failed"
    assert final["last_restore_test"]["backup_filename"] is None
    assert final["last_restore_test"]["scope"] == ["customers", "messages"]
    assert final["last_restore_test"]["error"] == "no backup found"
    # No temp artifacts from atomic writes.
    assert not list(backups.glob(".backups-manifest.*.tmp"))


def test_manifest_record_failure_sanitizes_paths_and_never_claims_backup(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    result = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "failed",
        "--stage",
        "dump",
        "--error",
        f"/var/lib/docker/volumes/lumat_backups/_data/{tmp_path.name}/secret failed",
    )
    assert result.returncode == 0, result.stderr
    manifest = _manifest(backups)
    attempt = manifest["last_attempt"]
    assert attempt["status"] == "failed"
    assert attempt["stage"] == "dump"
    assert attempt["filename"] is None
    assert isinstance(attempt["error"], str) and attempt["error"]
    assert "/var/" not in attempt["error"]
    assert str(tmp_path) not in (backups / "backups-manifest.json").read_text(
        encoding="utf-8"
    )
    assert manifest["backups"] == []


def test_manifest_rejects_bad_filename_and_corrupt_manifest_without_overwrite(
    tmp_path: Path,
):
    backups = tmp_path / "backups"
    backups.mkdir()
    bad = _run_manifest(
        "record-restore",
        "--dir",
        backups,
        "--status",
        "ok",
        "--backup-filename",
        "../escape.sql.gz",
    )
    assert bad.returncode != 0
    assert not (backups / "backups-manifest.json").exists()

    (backups / "backups-manifest.json").write_text("{not-json", encoding="utf-8")
    corrupt = _run_manifest(
        "record-restore",
        "--dir",
        backups,
        "--status",
        "failed",
        "--error",
        "restore failed",
    )
    assert corrupt.returncode != 0
    assert (backups / "backups-manifest.json").read_text(encoding="utf-8") == "{not-json"


def test_manifest_record_restore_success_has_scoped_no_path_payload(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    _make_backup(backups, name)
    result = _run_manifest(
        "record-restore",
        "--dir",
        backups,
        "--status",
        "ok",
        "--backup-filename",
        name,
    )
    assert result.returncode == 0, result.stderr
    manifest = _manifest(backups)
    restore = manifest["last_restore_test"]
    assert set(restore) == {
        "at",
        "status",
        "backup_filename",
        "scope",
        "error",
    }
    assert restore["status"] == "ok"
    assert restore["backup_filename"] == name
    assert restore["scope"] == ["customers", "messages"]
    assert restore["error"] is None
    assert ISO_Z_RE.match(restore["at"])
    raw = (backups / "backups-manifest.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw


# --- backup.sh contracts ----------------------------------------------------


def test_backup_script_publishes_atomically_with_manifest_checksum_and_retention(
    tmp_path: Path,
):
    backups = tmp_path / "backups"
    backups.mkdir()
    old = _make_backup(backups, "lumat-20200101T030001Z.sql.gz")
    stale = time.time() - 15 * 86400
    os.utime(old, (stale, stale))
    historical = _make_backup(backups, "lumat-20261126T030001Z.sql.gz")
    now = time.time()
    os.utime(historical, (now - 3600, now - 3600))
    env = _env(tmp_path, backups)

    result = _run_script(BACKUP_SH, env)
    assert result.returncode == 0, result.stderr

    files = _backup_files(backups)
    names = {p.name for p in files}
    assert old.name not in names, "retention must still delete dumps older than 14 days"
    assert historical.name in names, "historical files must be preserved"
    new_files = [p for p in files if p != historical]
    assert len(new_files) == 1
    new_file = new_files[0]
    # Baseline stdout contract: the published path is reported on success.
    assert f"backup OK: {new_file}" in result.stdout
    assert gzip.decompress(new_file.read_bytes()) == b"-- synthetic dump\nSELECT 1;\n"
    # No temporary or stale temp files remain.
    assert not list(backups.glob("*.tmp"))
    assert not list(backups.glob(".lumat-*"))

    manifest = _manifest(backups)
    assert manifest["schema"] == 1
    assert manifest["config"] == EXPECTED_CONFIG
    assert len(manifest["backups"]) == 1, "historical files are not falsely adopted"
    entry = manifest["backups"][0]
    assert entry["filename"] == new_file.name
    assert entry["size_bytes"] == new_file.stat().st_size
    assert entry["sha256"] == hashlib.sha256(new_file.read_bytes()).hexdigest()
    assert entry["status"] == "ok"
    assert ISO_Z_RE.match(entry["created_at"])
    attempt = manifest["last_attempt"]
    assert attempt["status"] == "ok"
    assert attempt["filename"] == new_file.name
    assert attempt["error"] is None
    assert attempt["stage"]
    assert ISO_Z_RE.match(attempt["at"])
    assert manifest["last_restore_test"] is None
    assert str(tmp_path) not in (backups / "backups-manifest.json").read_text(
        encoding="utf-8"
    )


def test_backup_script_detects_pg_dump_failure_through_pipefail_and_cleans_temp(
    tmp_path: Path,
):
    backups = tmp_path / "backups"
    backups.mkdir()
    env = _env(tmp_path, backups, FAKE_PG_DUMP_FAIL="1")

    result = _run_script(BACKUP_SH, env)
    assert result.returncode != 0
    assert "backup FAIL" in result.stderr
    assert str(tmp_path) not in result.stdout + result.stderr
    assert _backup_files(backups) == []
    assert not list(backups.glob(".lumat-*"))
    manifest = _manifest(backups)
    attempt = manifest["last_attempt"]
    assert attempt["status"] == "failed"
    assert attempt["stage"] == "dump"
    assert attempt["filename"] is None
    assert attempt["error"] and str(tmp_path) not in attempt["error"]
    assert manifest["backups"] == []


def test_backup_script_rejects_corrupt_gzip_before_publish(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_docker(bin_dir)
    _write_executable(
        bin_dir / "gzip",
        """#!/usr/bin/env bash
cat >/dev/null
if [ "${1:-}" = "-t" ]; then
    exit 1
fi
printf '%s' "not-a-gzip-stream"
exit 0
""",
    )
    env = _env(tmp_path, backups)

    result = _run_script(BACKUP_SH, env)
    assert result.returncode != 0
    assert _backup_files(backups) == []
    assert not list(backups.glob(".lumat-*"))
    manifest = _manifest(backups)
    assert manifest["last_attempt"]["status"] == "failed"
    assert manifest["last_attempt"]["stage"] == "validate"
    assert manifest["backups"] == []


# --- restore-test.sh contracts ---------------------------------------------


def test_restore_test_records_successful_drill_without_paths(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name, b"SELECT 42;\n")
    os.utime(backup, (time.time() - 60, time.time() - 60))
    env = _env(tmp_path, backups)

    result = _run_script(RESTORE_SH, env)
    assert result.returncode == 0, result.stderr
    assert (
        f"restore OK (lumat_restore_test, dump {name}, customers=3 messages=7)"
        in result.stdout
    )
    assert str(tmp_path) not in result.stdout + result.stderr

    docker_log = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "DROP DATABASE IF EXISTS lumat_restore_test" in docker_log
    assert "CREATE DATABASE lumat_restore_test" in docker_log
    assert "SELECT count(*) FROM customers" in docker_log
    assert "SELECT count(*) FROM messages" in docker_log

    restore = _manifest(backups)["last_restore_test"]
    assert restore["status"] == "ok"
    assert restore["backup_filename"] == name
    assert restore["scope"] == ["customers", "messages"]
    assert restore["error"] is None
    assert ISO_Z_RE.match(restore["at"])
    assert str(tmp_path) not in (backups / "backups-manifest.json").read_text(
        encoding="utf-8"
    )


def test_restore_test_records_failure_when_no_backup_exists(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    env = _env(tmp_path, backups)

    result = _run_script(RESTORE_SH, env)
    assert result.returncode != 0
    assert f"restore FAIL: no backup found in {backups}" in result.stderr
    restore = _manifest(backups)["last_restore_test"]
    assert restore["status"] == "failed"
    assert restore["backup_filename"] is None
    assert restore["scope"] == ["customers", "messages"]
    # The manifest redacts paths; stdout keeps the directory context.
    assert restore["error"] == "no backup found in [path]"


def test_restore_test_records_failure_when_restore_psql_fails(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    _make_backup(backups, name)
    env = _env(tmp_path, backups, FAKE_RESTORE_PSQL_FAIL="1")

    result = _run_script(RESTORE_SH, env)
    assert result.returncode != 0
    restore = _manifest(backups)["last_restore_test"]
    assert restore["status"] == "failed"
    assert restore["backup_filename"] == name
    assert restore["scope"] == ["customers", "messages"]
    assert restore["error"] == "restore failed"


# --- monitor.sh contracts ---------------------------------------------------


def test_monitor_succeeds_with_historical_backup_and_no_manifest(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261126T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 3600, now - 3600))
    env = _env(tmp_path, backups)

    result = _run_script(MONITOR_SH, env)
    assert result.returncode == 0, result.stderr
    assert "health=OK" in result.stdout
    assert "webhook_probe=OK (unsigned POST rejected 403)" in result.stdout
    assert f"backup_age=OK ({name}" in result.stdout
    assert "manifest=absent" in result.stdout
    assert str(tmp_path) not in result.stdout + result.stderr


def test_monitor_accepts_manifest_consistent_fresh_backup(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 300, now - 300))
    sha = hashlib.sha256(backup.read_bytes()).hexdigest()
    recorded = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "ok",
        "--filename",
        name,
        "--size",
        backup.stat().st_size,
        "--sha256",
        sha,
    )
    assert recorded.returncode == 0, recorded.stderr
    env = _env(tmp_path, backups)

    result = _run_script(MONITOR_SH, env)
    assert result.returncode == 0, result.stderr
    assert f"backup_age=OK ({name}" in result.stdout
    assert "manifest=ok" in result.stdout
    # Both merged monitor semantics are exercised: the F2 backup check and the
    # Iniciativa 1 T3 ops container/heartbeat checks.
    assert "ops_container=OK (running)" in result.stdout
    assert "worker_heartbeat=OK (30s old)" in result.stdout
    assert "sweep_heartbeat=OK (30s old)" in result.stdout


def test_monitor_never_reports_healthy_after_failed_last_attempt(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261126T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 3600, now - 3600))
    # A fresh historical dump exists, but the latest generation attempt failed.
    failed = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "failed",
        "--stage",
        "dump",
        "--error",
        "pg_dump or gzip failed",
    )
    assert failed.returncode == 0, failed.stderr
    env = _env(tmp_path, backups)

    result = _run_script(MONITOR_SH, env)
    assert result.returncode != 0
    assert "backup_age=FAIL" in result.stderr
    assert "last attempt failed" in result.stderr
    assert "ALERT:" in result.stderr
    assert "smtp://" in (tmp_path / "curl.log").read_text(encoding="utf-8")


def test_monitor_ignores_atomic_temp_files_and_fails_on_stale_backup(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    temp = backups / ".lumat-20261127T030001Z.sql.gz.tmp"
    temp.write_bytes(b"partial")
    env = _env(tmp_path, backups)

    no_dump = _run_script(MONITOR_SH, env)
    assert no_dump.returncode != 0
    assert "backup_age=FAIL" in no_dump.stderr

    name = "lumat-20261125T030001Z.sql.gz"
    stale = _make_backup(backups, name)
    old = time.time() - 30 * 3600
    os.utime(stale, (old, old))
    stale_run = _run_script(MONITOR_SH, env)
    assert stale_run.returncode != 0
    assert "backup_age=FAIL" in stale_run.stderr
    assert "s old" in stale_run.stderr


# --- isolated-environment overrides (backward-compatible defaults) --------


def test_backup_script_env_overrides_isolate_dir_and_container(tmp_path: Path):
    isolated = tmp_path / "isolated-backups"
    unused = tmp_path / "unused-volume-dir"
    env = _env(
        tmp_path,
        unused,
        LUMAT_BACKUPS_DIR=str(isolated),
        LUMAT_DB_CONTAINER="isolated-db",
    )

    result = _run_script(BACKUP_SH, env)
    assert result.returncode == 0, result.stderr

    files = _backup_files(isolated)
    assert f"backup OK: {files[0]}" in result.stdout
    assert len(files) == 1
    assert gzip.decompress(files[0].read_bytes()) == b"-- synthetic dump\nSELECT 1;\n"
    manifest = _manifest(isolated)
    assert manifest["last_attempt"]["status"] == "ok"
    assert manifest["backups"][0]["filename"] == files[0].name

    docker_log = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "exec -i isolated-db pg_dump -U lumat -d lumat" in docker_log
    assert "volume" not in docker_log
    assert "compose" not in docker_log
    assert not unused.exists()


def test_backup_script_env_override_compose_project(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    env = _env(tmp_path, backups, LUMAT_COMPOSE_PROJECT="lumat-f2-isolated")

    result = _run_script(BACKUP_SH, env)
    assert result.returncode == 0, result.stderr
    docker_log = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "compose --project-name lumat-f2-isolated " in docker_log
    assert "compose --project-name lumat " not in docker_log


def test_restore_test_env_overrides_isolate_dir_and_container(tmp_path: Path):
    backups = tmp_path / "isolated-backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name, b"SELECT 42;\n")
    os.utime(backup, (time.time() - 60, time.time() - 60))
    unused = tmp_path / "unused-volume-dir"
    env = _env(
        tmp_path,
        unused,
        LUMAT_BACKUPS_DIR=str(backups),
        LUMAT_DB_CONTAINER="isolated-db",
    )

    result = _run_script(RESTORE_SH, env)
    assert result.returncode == 0, result.stderr
    assert (
        f"restore OK (lumat_restore_test, dump {name}, customers=3 messages=7)"
        in result.stdout
    )
    manifest = _manifest(backups)
    assert manifest["last_restore_test"]["status"] == "ok"
    assert manifest["last_restore_test"]["backup_filename"] == name

    docker_log = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "exec -i isolated-db psql -U lumat -d postgres" in docker_log
    assert "exec -i isolated-db psql -U lumat -d lumat_restore_test" in docker_log
    assert "volume" not in docker_log
    assert "compose" not in docker_log
    assert not unused.exists()


def test_monitor_env_overrides_isolate_dir_and_urls(tmp_path: Path):
    backups = tmp_path / "isolated-backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 60, now - 60))
    env = _env(
        tmp_path,
        tmp_path / "unused-volume-dir",
        LUMAT_BACKUPS_DIR=str(backups),
        LUMAT_MONITOR_HEALTH_URL="http://127.0.0.1:9/health",
        LUMAT_MONITOR_WEBHOOK_URL="http://127.0.0.1:9/webhook/whatsapp",
    )

    result = _run_script(MONITOR_SH, env)
    assert result.returncode == 0, result.stderr
    assert f"backup_age=OK ({name}" in result.stdout
    curl_log = (tmp_path / "curl.log").read_text(encoding="utf-8")
    assert "http://127.0.0.1:9/health" in curl_log
    assert "http://127.0.0.1:9/webhook/whatsapp" in curl_log
    assert "agente.lumat.cl" not in curl_log
    # The merged monitor always performs the Iniciativa 1 T3 ops container and
    # heartbeat checks; LUMAT_BACKUPS_DIR must avoid only the docker volume path.
    docker_log = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "volume" not in docker_log


def test_monitor_fails_on_manifest_file_mismatch_and_missing_backup(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 60, now - 60))
    sha = hashlib.sha256(backup.read_bytes()).hexdigest()
    recorded = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "ok",
        "--filename",
        name,
        "--size",
        backup.stat().st_size,
        "--sha256",
        sha,
    )
    assert recorded.returncode == 0, recorded.stderr
    # Change the file behind the manifest's back: size no longer matches.
    backup.write_bytes(backup.read_bytes() + b"extra")
    os.utime(backup, (now - 60, now - 60))
    env = _env(tmp_path, backups)

    mismatch = _run_script(MONITOR_SH, env)
    assert mismatch.returncode != 0
    assert "backup_age=FAIL" in mismatch.stderr
    assert "size mismatch" in mismatch.stderr

    backup.unlink()
    missing = _run_script(MONITOR_SH, env)
    assert missing.returncode != 0
    assert "backup_age=FAIL" in missing.stderr


def test_monitor_fails_on_checksum_mismatch_with_same_size(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 60, now - 60))
    raw = bytearray(backup.read_bytes())
    sha = hashlib.sha256(raw).hexdigest()
    recorded = _run_manifest(
        "record-backup",
        "--dir",
        backups,
        "--status",
        "ok",
        "--filename",
        name,
        "--size",
        len(raw),
        "--sha256",
        sha,
    )
    assert recorded.returncode == 0, recorded.stderr
    # Same size, different bytes: checksum must catch what the size check misses.
    raw[-1] ^= 0xFF
    backup.write_bytes(bytes(raw))
    os.utime(backup, (now - 60, now - 60))
    env = _env(tmp_path, backups)

    result = _run_script(MONITOR_SH, env)
    assert result.returncode != 0
    assert "backup_age=FAIL" in result.stderr
    assert "checksum mismatch" in result.stderr


def test_monitor_rejects_corrupt_historical_backup_without_manifest(tmp_path: Path):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = backups / name
    backup.write_bytes(b"not a gzip stream")
    now = time.time()
    os.utime(backup, (now - 60, now - 60))
    env = _env(tmp_path, backups)

    result = _run_script(MONITOR_SH, env)
    assert result.returncode != 0
    assert "backup_age=FAIL" in result.stderr
    assert "invalid gzip" in result.stderr


def test_monitor_accepts_historical_backup_after_restore_without_attempt(
    tmp_path: Path,
):
    backups = tmp_path / "backups"
    backups.mkdir()
    name = "lumat-20261127T030001Z.sql.gz"
    backup = _make_backup(backups, name)
    now = time.time()
    os.utime(backup, (now - 60, now - 60))
    recorded = _run_manifest(
        "record-restore",
        "--dir",
        backups,
        "--status",
        "ok",
        "--backup-filename",
        name,
    )
    assert recorded.returncode == 0, recorded.stderr
    env = _env(tmp_path, backups)
    result = _run_script(MONITOR_SH, env)
    assert result.returncode == 0, result.stderr
    assert "backup_age=OK" in result.stdout
