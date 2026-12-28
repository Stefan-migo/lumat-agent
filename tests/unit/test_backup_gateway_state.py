"""T3 state/CLI/key validation contracts (S4/S6/S13)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import bcrypt
import pytest
from pyrage import x25519

from app.backup_gateway.keys import fingerprint_for, validate_age_recipient
from app.backup_gateway.state import (
    StateConflict,
    StateNotConfigured,
    StateStore,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PASSPHRASE = "gateway-passphrase-123"
NEW_PASSPHRASE = "gateway-passphrase-456"


def _run_cli(state_dir: Path, *args: str, stdin: str = "", rounds: str = "4"):
    env = os.environ.copy()
    env["BACKUP_GATEWAY_STATE_DIR"] = str(state_dir)
    env["BACKUP_GATEWAY_BCRYPT_ROUNDS"] = rounds
    return subprocess.run(
        [sys.executable, "-m", "app.backup_gateway.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=30,
    )


def _read_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "gateway-state.json").read_text(encoding="utf-8"))


def test_cli_provision_hashes_passphrase_atomically_and_never_logs_or_stores_plaintext(
    tmp_path: Path,
):
    state_dir = tmp_path / "state"
    result = _run_cli(state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n")
    assert result.returncode == 0, result.stderr
    assert PASSPHRASE not in result.stdout + result.stderr

    state_path = state_dir / "gateway-state.json"
    assert state_path.exists()
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    raw = state_path.read_text(encoding="utf-8")
    assert PASSPHRASE not in raw
    state = json.loads(raw)
    assert state["schema"] == 1
    assert state["owner_username"] == "owner"
    assert state["passphrase_hash"] != PASSPHRASE
    assert bcrypt.checkpw(PASSPHRASE.encode(), state["passphrase_hash"].encode())
    assert state["public_key"] is None
    assert state["fingerprint"] is None
    assert state["key_version"] == 0
    assert state["registered_at"] is None
    assert "private" not in raw.lower()
    assert not list(state_dir.glob("*.tmp"))
    assert not list(state_dir.glob(".gateway-state.*"))

    # Re-provisioning must not silently overwrite the owner's passphrase.
    again = _run_cli(state_dir, "provision", "--username", "other", stdin=NEW_PASSPHRASE + "\n")
    assert again.returncode != 0
    assert NEW_PASSPHRASE not in again.stdout + again.stderr
    assert _read_state(state_dir) == state


def test_cli_refuses_empty_or_short_passphrase_without_writing_state(tmp_path: Path):
    state_dir = tmp_path / "state"
    for value in ("\n", "short\n"):
        result = _run_cli(state_dir, "provision", "--username", "owner", stdin=value)
        assert result.returncode != 0
        assert not (state_dir / "gateway-state.json").exists()
        if value.strip():
            assert value.strip() not in result.stdout + result.stderr


def test_cli_transfer_owner_rotates_passphrase_clears_key_and_bumps_generation(tmp_path: Path):
    state_dir = tmp_path / "state"
    assert _run_cli(state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n").returncode == 0
    recipient = str(x25519.Identity.generate().to_public())
    store = StateStore(state_dir)
    store.register_key(
        recipient,
        fingerprint_for(recipient),
        rotate=False,
        now_iso="2026-11-27T03:30:00Z",
    )
    before = _read_state(state_dir)
    assert before.get("auth_generation", 0) == 0

    result = _run_cli(
        state_dir,
        "transfer-owner",
        "--username",
        "owner2",
        stdin=NEW_PASSPHRASE + "\n",
    )
    assert result.returncode == 0, result.stderr
    assert NEW_PASSPHRASE not in result.stdout + result.stderr
    after = _read_state(state_dir)
    assert after["owner_username"] == "owner2"
    assert after["passphrase_hash"] != before["passphrase_hash"]
    assert bcrypt.checkpw(NEW_PASSPHRASE.encode(), after["passphrase_hash"].encode())
    assert not bcrypt.checkpw(PASSPHRASE.encode(), after["passphrase_hash"].encode())
    assert after["public_key"] is None
    assert after["fingerprint"] is None
    assert after["key_version"] == 0
    assert after["registered_at"] is None
    assert after["auth_generation"] == 1
    assert stat.S_IMODE((state_dir / "gateway-state.json").stat().st_mode) == 0o600


def test_cli_recover_passphrase_rotates_hash_without_touching_key(tmp_path: Path):
    state_dir = tmp_path / "state"
    assert _run_cli(state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n").returncode == 0
    recipient = str(x25519.Identity.generate().to_public())
    StateStore(state_dir).register_key(
        recipient,
        fingerprint_for(recipient),
        rotate=False,
        now_iso="2026-11-27T03:30:00Z",
    )
    result = _run_cli(
        state_dir,
        "recover-passphrase",
        "--username",
        "owner",
        stdin=NEW_PASSPHRASE + "\n",
    )
    assert result.returncode == 0, result.stderr
    assert NEW_PASSPHRASE not in result.stdout + result.stderr
    state = _read_state(state_dir)
    assert NEW_PASSPHRASE not in json.dumps(state)
    assert bcrypt.checkpw(NEW_PASSPHRASE.encode(), state["passphrase_hash"].encode())
    assert not bcrypt.checkpw(PASSPHRASE.encode(), state["passphrase_hash"].encode())
    assert state["public_key"] == recipient
    assert state["key_version"] == 1
    assert state["auth_generation"] == 1

    wrong_owner = _run_cli(
        state_dir,
        "recover-passphrase",
        "--username",
        "someone-else",
        stdin="another-passphrase-789\n",
    )
    assert wrong_owner.returncode != 0
    assert "another-passphrase-789" not in wrong_owner.stdout + wrong_owner.stderr
    assert _read_state(state_dir) == state


def test_state_store_rejects_corrupt_state_and_missing_state(tmp_path: Path):
    state_dir = tmp_path / "state"
    store = StateStore(state_dir)
    with pytest.raises(StateNotConfigured):
        store.load()
    state_dir.mkdir()
    (state_dir / "gateway-state.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(Exception):
        store.load()


def test_register_key_requires_rotation_once_configured_and_increments_version(tmp_path: Path):
    state_dir = tmp_path / "state"
    store = StateStore(state_dir)
    store.provision("owner", PASSPHRASE, bcrypt_rounds=4)
    first = str(x25519.Identity.generate().to_public())
    second = str(x25519.Identity.generate().to_public())
    state1 = store.register_key(
        first, fingerprint_for(first), rotate=False, now_iso="2026-11-27T03:30:00Z"
    )
    assert state1["key_version"] == 1
    assert state1["registered_at"] == "2026-11-27T03:30:00Z"
    with pytest.raises(StateConflict):
        store.register_key(
            second, fingerprint_for(second), rotate=False, now_iso="2026-11-27T03:31:00Z"
        )
    state2 = store.register_key(
        second, fingerprint_for(second), rotate=True, now_iso="2026-11-27T03:31:00Z"
    )
    assert state2["key_version"] == 2
    assert state2["public_key"] == second
    assert state2["fingerprint"] == fingerprint_for(second)
    assert state2["registered_at"] == "2026-11-27T03:31:00Z"
    saved = store.load()
    assert saved.public_key == second
    assert saved.key_version == 2


def test_age_recipient_validation_accepts_real_identity_and_rejects_invalid():
    identity = x25519.Identity.generate()
    recipient = str(identity.to_public())
    assert validate_age_recipient(recipient) == recipient
    assert fingerprint_for(recipient) == hashlib.sha256(recipient.encode()).hexdigest()

    tampered = recipient[:-1] + ("q" if recipient[-1] != "q" else "p")
    invalid = [
        "",
        "age1",
        recipient.upper(),
        "AGE1" + recipient[4:].upper(),
        tampered,
        recipient + "x",
        " " + recipient,
        recipient + "\n",
        "../" + recipient,
        "age1invalidchecksum",
        "x25519" + recipient[4:],
        None,
        123,
    ]
    for value in invalid:
        with pytest.raises(ValueError):
            validate_age_recipient(value)


def test_cli_rejects_explicit_empty_state_dir_instead_of_falling_back(
    tmp_path: Path,
):
    state_dir = tmp_path / "state"
    for args in (
        ("status", "--state-dir", ""),
        ("--state-dir", "", "status"),
    ):
        result = _run_cli(state_dir, *args)
        assert result.returncode != 0
        assert "state directory" in result.stderr.lower()
    assert not (state_dir / "gateway-state.json").exists()


def test_cli_recover_passphrase_clears_persisted_download_quotas(tmp_path: Path):
    from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded

    state_dir = tmp_path / "state"
    assert (
        _run_cli(
            state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n"
        ).returncode
        == 0
    )
    exhausted = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    exhausted.record_authorization("owner")
    with pytest.raises(RateLimitExceeded):
        exhausted.record_authorization("owner")

    result = _run_cli(
        state_dir,
        "recover-passphrase",
        "--username",
        "owner",
        stdin=NEW_PASSPHRASE + "\n",
    )
    assert result.returncode == 0, result.stderr

    recovered = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    assert recovered.record_authorization("owner") == 0.0


def test_cli_quota_cleanup_failure_after_commit_warns_without_failing(
    tmp_path: Path, monkeypatch, capsys
):
    import io

    from app.backup_gateway import cli
    from app.backup_gateway.state import verify_passphrase
    from app.backup_gateway.tickets import RateLimitExceeded

    state_dir = tmp_path / "state"
    assert (
        _run_cli(
            state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n"
        ).returncode
        == 0
    )

    class _FailingLimiter:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def clear_all(self) -> None:
            raise RateLimitExceeded("download limiter unavailable")

    monkeypatch.setenv("BACKUP_GATEWAY_BCRYPT_ROUNDS", "4")
    monkeypatch.setattr(cli, "DownloadLimiter", _FailingLimiter)
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSPHRASE + "\n"))

    code = cli.main(
        ["transfer-owner", "--username", "new-owner", "--state-dir", str(state_dir)]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "download limits could not be cleared" in captured.err
    transferred = _read_state(state_dir)
    assert transferred["owner_username"] == "new-owner"
    assert verify_passphrase(NEW_PASSPHRASE, transferred["passphrase_hash"])
    assert transferred["auth_generation"] == 1


def test_cli_state_write_failure_keeps_persisted_download_quotas(
    tmp_path: Path, monkeypatch
):
    import io

    from app.backup_gateway import cli
    from app.backup_gateway.state import StateError
    from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded

    state_dir = tmp_path / "state"
    assert (
        _run_cli(
            state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n"
        ).returncode
        == 0
    )
    before = _read_state(state_dir)
    limiter = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    limiter.record_authorization("owner")

    def failing_write(self, _state) -> None:
        raise StateError("gateway state is unavailable")

    monkeypatch.setenv("BACKUP_GATEWAY_BCRYPT_ROUNDS", "4")
    monkeypatch.setattr(
        "app.backup_gateway.state.StateStore._write_locked", failing_write
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSPHRASE + "\n"))

    assert (
        cli.main(
            [
                "transfer-owner",
                "--username",
                "new-owner",
                "--state-dir",
                str(state_dir),
            ]
        )
        == 1
    )
    assert _read_state(state_dir) == before
    exhausted = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    with pytest.raises(RateLimitExceeded):
        exhausted.record_authorization("owner")


def test_cli_rejected_owner_change_keeps_persisted_download_quotas(tmp_path: Path):
    from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded

    state_dir = tmp_path / "state"
    assert (
        _run_cli(
            state_dir, "provision", "--username", "owner", stdin=PASSPHRASE + "\n"
        ).returncode
        == 0
    )
    limiter = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    limiter.record_authorization("owner")

    wrong_owner = _run_cli(
        state_dir,
        "recover-passphrase",
        "--username",
        "other",
        stdin=NEW_PASSPHRASE + "\n",
    )
    assert wrong_owner.returncode == 1
    weak_passphrase = _run_cli(
        state_dir,
        "transfer-owner",
        "--username",
        "other",
        stdin="short\n",
    )
    assert weak_passphrase.returncode == 1

    exhausted = DownloadLimiter(lambda: 0.0, max_per_hour=1, state_dir=state_dir)
    with pytest.raises(RateLimitExceeded):
        exhausted.record_authorization("owner")


def test_state_store_rejects_passphrase_over_bcrypt_72_byte_bound(tmp_path: Path):
    from app.backup_gateway.state import verify_passphrase

    store = StateStore(tmp_path / "state")
    at_bound = "a" * 72
    store.provision("owner", at_bound, bcrypt_rounds=4)
    state = store.load()
    assert verify_passphrase(at_bound, state.passphrase_hash) is True
    assert verify_passphrase("a" * 72 + "b", state.passphrase_hash) is False

    with pytest.raises(StateConflict):
        store.transfer_owner("owner", "a" * 73, bcrypt_rounds=4)
    with pytest.raises(StateConflict):
        store.recover_passphrase("owner", "\u00f1" * 37, bcrypt_rounds=4)
    with pytest.raises(StateConflict):
        StateStore(tmp_path / "other").provision("owner", "a" * 73, bcrypt_rounds=4)
    assert not (tmp_path / "other" / "gateway-state.json").exists()
