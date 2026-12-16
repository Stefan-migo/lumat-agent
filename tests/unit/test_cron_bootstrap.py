"""Tests for the versioned cron bootstrap script (infra/cron/install-lumat-crons.sh).

Every test puts a fake `crontab` binary first in PATH and points it at a
tmp_path store, so the real host crontab is never read or modified.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "cron" / "install-lumat-crons.sh"

DEFAULT_CONTAINER = "lumat-api-1"
DEFAULT_LOG_DIR = "/home/deploy"


def _entries(container: str = DEFAULT_CONTAINER, log_dir: str = DEFAULT_LOG_DIR) -> list[str]:
    return [
        f"*/5 * * * * /usr/bin/docker exec {container} python -m app.ops.sweep >> {log_dir}/lumat-sweep.log 2>&1",
        f"*/5 * * * * /usr/bin/docker exec {container} python -m app.ops.worker >> {log_dir}/lumat-worker.log 2>&1",
        f"*/5 * * * * /usr/bin/docker exec {container} python -m app.ops.transcribe >> {log_dir}/lumat-transcribe.log 2>&1",
    ]


FAKE_CRONTAB = """#!/usr/bin/env bash
set -euo pipefail
store="${FAKE_CRONTAB_FILE:?FAKE_CRONTAB_FILE must be set}"
case "${1:-}" in
    -l)
        if [[ -f "$store" ]]; then
            cat "$store"
            exit 0
        fi
        echo "no crontab for $(id -un)" >&2
        exit 1
        ;;
    -)
        cat > "$store"
        exit 0
        ;;
    *)
        echo "fake crontab: unsupported arguments: $*" >&2
        exit 2
        ;;
esac
"""


def _fake_crontab(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    crontab = bin_dir / "crontab"
    crontab.write_text(FAKE_CRONTAB, encoding="utf-8")
    crontab.chmod(0o755)
    store = tmp_path / "crontab.txt"
    return bin_dir, store


def _run(
    tmp_path: Path,
    *,
    args: list[str] | None = None,
    env_overrides: dict[str, str] | None = None,
    path: str | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir, store = _fake_crontab(tmp_path)
    env = os.environ.copy()
    for key in ("LUMAT_CONTAINER", "LUMAT_LOG_DIR"):
        env.pop(key, None)
    env["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"
    env["FAKE_CRONTAB_FILE"] = str(store)
    if path is not None:
        env["PATH"] = path
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [str(SCRIPT), *(args or [])],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _lines(store: Path) -> list[str]:
    return store.read_text(encoding="utf-8").splitlines()


def test_script_is_executable() -> None:
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)


def test_first_run_installs_exactly_the_three_default_entries(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    store = tmp_path / "crontab.txt"
    assert _lines(store) == _entries()
    for entry in _entries():
        assert entry in result.stdout
    assert "no changes" not in result.stdout.lower()


def test_supports_container_and_log_dir_env_overrides(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        env_overrides={
            "LUMAT_CONTAINER": "lumat-api-custom",
            "LUMAT_LOG_DIR": "/srv/lumat/logs",
        },
    )

    assert result.returncode == 0, result.stderr
    store = tmp_path / "crontab.txt"
    assert _lines(store) == _entries("lumat-api-custom", "/srv/lumat/logs")


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    first = _run(tmp_path)
    assert first.returncode == 0, first.stderr
    store = tmp_path / "crontab.txt"
    after_first = store.read_text(encoding="utf-8")

    second = _run(tmp_path)

    assert second.returncode == 0, second.stderr
    assert store.read_text(encoding="utf-8") == after_first
    assert _lines(store) == _entries()
    assert "no changes" in second.stdout.lower()


def test_preserves_existing_unrelated_entries(tmp_path: Path) -> None:
    existing = [
        "MAILTO=ops@lumat.cl",
        "0 3 * * * /opt/lumat/infra/backup.sh >> /var/log/lumat-backup.log 2>&1",
        "17 * * * * /usr/bin/true",
    ]
    store = tmp_path / "crontab.txt"
    store.write_text("\n".join(existing) + "\n", encoding="utf-8")

    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _lines(store) == [*existing, *_entries()]


def test_existing_identical_entry_is_not_duplicated(tmp_path: Path) -> None:
    existing = [
        "0 3 * * * /opt/lumat/infra/backup.sh >> /var/log/lumat-backup.log 2>&1",
        _entries()[0],
    ]
    store = tmp_path / "crontab.txt"
    store.write_text("\n".join(existing) + "\n", encoding="utf-8")

    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    lines = _lines(store)
    assert lines == [*existing, _entries()[1], _entries()[2]]
    assert lines.count(_entries()[0]) == 1


def test_fails_loudly_when_crontab_is_unavailable(tmp_path: Path) -> None:
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    store = tmp_path / "crontab.txt"
    env = os.environ.copy()
    env["FAKE_CRONTAB_FILE"] = str(store)
    env["PATH"] = str(empty_bin)

    result = subprocess.run(
        ["/bin/bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "crontab" in result.stderr.lower()
    assert not store.exists()
