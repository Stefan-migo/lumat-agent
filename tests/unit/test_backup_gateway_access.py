"""Contracts for gateway panel-owner access verification and state generations."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from pyrage import x25519

from app.backup_gateway.access import (
    PanelAccessDenied,
    PanelAccessUnavailable,
    PanelAccessVerifier,
)
from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.state import StateConflict, StateStore

REPO_ROOT = Path(__file__).resolve().parents[2]
URL = "http://api.internal/panel/api/internal/backup-access"
TOKEN = "shared-internal-token"


def _verifier(handler, *, url=URL, token=TOKEN) -> PanelAccessVerifier:
    return PanelAccessVerifier(
        url,
        token,
        transport=httpx.MockTransport(handler),
        timeout=1.0,
    )


def test_panel_access_verifier_forwards_only_panel_cookies_and_returns_identity():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"username": "owner", "user_id": 7})

    verifier = _verifier(handler)

    import asyncio

    identity = asyncio.run(
        verifier.verify(
            {
                "session": "signed-panel-session",
                "lumat_remember": "remember-token",
                "lumat_backup_session": "must-not-forward",
                "lumat_backup_download": "must-not-forward-ticket",
            },
            expected_username="owner",
        )
    )
    assert identity.username == "owner"
    assert identity.user_id == 7
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert str(request.url) == URL
    assert request.headers["x-lumat-audit-token"] == TOKEN
    cookie = request.headers.get("cookie", "")
    assert "session=signed-panel-session" in cookie
    assert "lumat_remember=remember-token" in cookie
    assert "lumat_backup_session" not in cookie
    assert "lumat_backup_download" not in cookie


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {"detail": "unauthorized"}),
        (403, {"detail": "backup owner required"}),
        (200, {"username": "different-owner", "user_id": 7}),
    ],
)
def test_panel_access_verifier_denies_rejected_or_mismatched_identity(status, body):
    verifier = _verifier(lambda request: httpx.Response(status, json=body))
    import asyncio

    with pytest.raises(PanelAccessDenied):
        asyncio.run(
            verifier.verify(
                {"session": "signed-panel-session"},
                expected_username="owner",
            )
        )


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda request: httpx.Response(500, json={"detail": "boom"}),
        lambda request: httpx.Response(404, json={"detail": "missing"}),
        lambda request: httpx.Response(503, json={"detail": "unavailable"}),
        lambda request: httpx.Response(200, text="not-json"),
        lambda request: httpx.Response(200, json={"username": "owner"}),
        lambda request: httpx.Response(200, json={"username": "owner", "user_id": True}),
        lambda request: httpx.Response(200, json=["owner", 7]),
    ],
)
def test_panel_access_verifier_fails_closed_on_unavailable_or_malformed(
    response_factory,
):
    verifier = _verifier(response_factory)
    import asyncio

    with pytest.raises(PanelAccessUnavailable):
        asyncio.run(
            verifier.verify(
                {"session": "signed-panel-session"},
                expected_username="owner",
            )
        )


def test_panel_access_verifier_fails_closed_on_network_error_and_missing_config():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    import asyncio

    with pytest.raises(PanelAccessUnavailable):
        asyncio.run(
            _verifier(handler).verify(
                {"session": "signed-panel-session"},
                expected_username="owner",
            )
        )
    for url, token in ((None, TOKEN), ("", TOKEN), (URL, None), (URL, "")):
        with pytest.raises(PanelAccessUnavailable):
            asyncio.run(
                _verifier(
                    lambda request: httpx.Response(200, json={"username": "owner", "user_id": 1}),
                    url=url,
                    token=token,
                ).verify({"session": "x"}, expected_username="owner")
            )
    with pytest.raises(PanelAccessDenied):
        asyncio.run(
            _verifier(lambda request: None).verify({}, expected_username="owner")
        )


def _write_state(state_dir: Path, payload: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "gateway-state.json").write_text(json.dumps(payload), encoding="utf-8")


def test_state_parse_defaults_auth_generation_for_existing_files(tmp_path: Path):
    state_dir = tmp_path / "state"
    recipient = str(x25519.Identity.generate().to_public())
    _write_state(
        state_dir,
        {
            "schema": 1,
            "owner_username": "owner",
            "passphrase_hash": "$2b$04$abcdefghijklmnopqrstuuJ01234567890123456789012345678901",
            "public_key": recipient,
            "fingerprint": fingerprint_for(recipient),
            "key_version": 1,
            "registered_at": "2026-11-27T03:30:00Z",
            "updated_at": "2026-11-27T03:30:00Z",
        },
    )
    # A real parsed hash is needed for the structural checks only (starts with $2).
    state = StateStore(state_dir).load()
    assert state.auth_generation == 0
    assert state.key_version == 1


def _cli(state_dir: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    import os

    env = os.environ.copy()
    env["BACKUP_GATEWAY_STATE_DIR"] = str(state_dir)
    env["BACKUP_GATEWAY_BCRYPT_ROUNDS"] = "4"
    return subprocess.run(
        [sys.executable, "-m", "app.backup_gateway.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=30,
    )


def test_transfer_owner_rotates_passphrase_clears_key_and_bumps_generation(tmp_path: Path):
    state_dir = tmp_path / "state"
    store = StateStore(state_dir)
    old_pass = "gateway-passphrase-123"
    new_pass = "new-owner-passphrase-456"
    store.provision("owner", old_pass, bcrypt_rounds=4)
    recipient = str(x25519.Identity.generate().to_public())
    store.register_key(
        recipient,
        fingerprint_for(recipient),
        rotate=False,
        now_iso="2026-11-27T03:30:00Z",
    )
    before = store.load()
    assert before.auth_generation == 0
    from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded

    limits = DownloadLimiter(lambda: 10.0, max_per_hour=1, state_dir=state_dir)
    limits.record_authorization("owner")
    with pytest.raises(RateLimitExceeded):
        limits.record_authorization("owner")

    result = _cli(
        state_dir,
        "transfer-owner",
        "--username",
        "owner2",
        stdin=new_pass + "\n",
    )
    assert result.returncode == 0, result.stderr
    assert new_pass not in result.stdout + result.stderr
    state = store.load()
    assert state.owner_username == "owner2"
    assert state.passphrase_hash != before.passphrase_hash
    from app.backup_gateway.state import verify_passphrase

    assert verify_passphrase(new_pass, state.passphrase_hash)
    assert not verify_passphrase(old_pass, state.passphrase_hash)
    assert state.public_key is None
    assert state.fingerprint is None
    assert state.key_version == 0
    assert state.registered_at is None
    assert state.auth_generation == 1
    # Transfer invalidates previous download quota state.
    assert DownloadLimiter(lambda: 10.0, max_per_hour=1, state_dir=state_dir).record_authorization("owner") == 10.0

    # Invalid replacement passphrases are rejected atomically without changing state.
    snapshot = (state_dir / "gateway-state.json").read_bytes()
    for bad in ("\n", "short\n"):
        rejected = _cli(
            state_dir,
            "transfer-owner",
            "--username",
            "owner3",
            stdin=bad,
        )
        assert rejected.returncode != 0
        assert (state_dir / "gateway-state.json").read_bytes() == snapshot

    with pytest.raises(StateConflict):
        store.transfer_owner("owner3", "short", bcrypt_rounds=4)
    assert store.load().owner_username == "owner2"


def test_recover_passphrase_bumps_generation_and_keeps_key(tmp_path: Path):
    state_dir = tmp_path / "state"
    store = StateStore(state_dir)
    old_pass = "gateway-passphrase-123"
    new_pass = "gateway-passphrase-789"
    store.provision("owner", old_pass, bcrypt_rounds=4)
    recipient = str(x25519.Identity.generate().to_public())
    store.register_key(
        recipient,
        fingerprint_for(recipient),
        rotate=False,
        now_iso="2026-11-27T03:30:00Z",
    )
    result = _cli(
        state_dir,
        "recover-passphrase",
        "--username",
        "owner",
        stdin=new_pass + "\n",
    )
    assert result.returncode == 0, result.stderr
    state = store.load()
    assert state.public_key == recipient
    assert state.key_version == 1
    assert state.auth_generation == 1
    from app.backup_gateway.state import verify_passphrase

    assert verify_passphrase(new_pass, state.passphrase_hash)
    assert not verify_passphrase(old_pass, state.passphrase_hash)
