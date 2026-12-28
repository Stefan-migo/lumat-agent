"""S8 regression: a restore drill before the first backup must keep historical fallback."""

from __future__ import annotations

import gzip
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "backup_manifest.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_restore_before_first_backup_keeps_historical_fallback(tmp_path):
    backup = tmp_path / "lumat-20261225T030000Z.sql.gz"
    with gzip.open(backup, "wb") as handle:
        handle.write(b"-- synthetic dump\n")

    restore = _run(
        "record-restore",
        "--dir",
        str(tmp_path),
        "--status",
        "ok",
        "--backup-filename",
        backup.name,
    )
    assert restore.returncode == 0, restore.stderr
    assert (tmp_path / "backups-manifest.json").exists()

    checked = _run("check-backup", "--dir", str(tmp_path), "--max-age", "93600")
    assert checked.returncode == 0, checked.stderr
    assert checked.stdout.strip().startswith(f"backup_age=OK ({backup.name},")
