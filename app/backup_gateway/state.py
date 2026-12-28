"""Gateway-owned state: owner username, bcrypt passphrase hash and age public key.

The state file is written atomically under an exclusive file lock with mode
0600. Plaintext passphrases and private keys never enter the file.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import bcrypt

from app.backup_gateway.keys import fingerprint_for, validate_age_recipient

STATE_FILENAME = "gateway-state.json"
LOCK_FILENAME = "gateway-state.lock"
SCHEMA = 1
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")
MIN_PASSPHRASE_LENGTH = 8
MAX_PASSPHRASE_BYTES = 72


class StateError(Exception):
    """Safe, secret-free state error."""


class StateNotConfigured(StateError):
    pass


class StateCorrupt(StateError):
    pass


class StateConflict(StateError):
    pass


def iso_utc(timestamp: float | None = None) -> str:
    value = datetime.fromtimestamp(
        timestamp if timestamp is not None else datetime.now(timezone.utc).timestamp(),
        tz=timezone.utc,
    )
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_passphrase(passphrase: str, rounds: int = 12) -> str:
    return bcrypt.hashpw(
        passphrase.encode("utf-8"), bcrypt.gensalt(rounds=rounds)
    ).decode("ascii")


def verify_passphrase(passphrase: str, hashed: str) -> bool:
    if not isinstance(passphrase, str) or not isinstance(hashed, str):
        return False
    try:
        return bcrypt.checkpw(passphrase.encode("utf-8"), hashed.encode("ascii"))
    except (ValueError, TypeError):
        return False


@dataclass
class GatewayState:
    owner_username: str
    passphrase_hash: str
    public_key: str | None
    fingerprint: str | None
    key_version: int
    registered_at: str | None
    updated_at: str
    auth_generation: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "owner_username": self.owner_username,
            "passphrase_hash": self.passphrase_hash,
            "public_key": self.public_key,
            "fingerprint": self.fingerprint,
            "key_version": self.key_version,
            "registered_at": self.registered_at,
            "updated_at": self.updated_at,
            "auth_generation": self.auth_generation,
        }

    def key_metadata(self) -> dict[str, Any]:
        configured = self.public_key is not None
        return {
            "configured": configured,
            "public_key": self.public_key if configured else None,
            "fingerprint": self.fingerprint if configured else None,
            "registered_at": self.registered_at if configured else None,
            "version": self.key_version if configured else 0,
        }


def _validate_username(username: str) -> str:
    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
        raise StateConflict("invalid owner username")
    return username


def _validate_passphrase(passphrase: str) -> str:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise StateConflict("invalid passphrase")
    if "\n" in passphrase or "\r" in passphrase:
        raise StateConflict("invalid passphrase")
    if len(passphrase.encode("utf-8")) > MAX_PASSPHRASE_BYTES:
        raise StateConflict("invalid passphrase")
    return passphrase


def _parse_state(raw: Any) -> GatewayState:
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise StateCorrupt("gateway state is corrupt")
    try:
        owner = raw["owner_username"]
        pass_hash = raw["passphrase_hash"]
        public_key = raw["public_key"]
        fingerprint = raw["fingerprint"]
        key_version = raw["key_version"]
        registered_at = raw["registered_at"]
        updated_at = raw["updated_at"]
    except KeyError as exc:
        raise StateCorrupt("gateway state is corrupt") from exc
    auth_generation = raw.get("auth_generation", 0)
    if (
        not isinstance(auth_generation, int)
        or isinstance(auth_generation, bool)
        or auth_generation < 0
    ):
        raise StateCorrupt("gateway state is corrupt")
    if not isinstance(owner, str) or not USERNAME_RE.fullmatch(owner):
        raise StateCorrupt("gateway state is corrupt")
    if not isinstance(pass_hash, str) or not pass_hash.startswith("$2"):
        raise StateCorrupt("gateway state is corrupt")
    if public_key is None:
        if fingerprint is not None or registered_at is not None:
            raise StateCorrupt("gateway state is corrupt")
    else:
        if not isinstance(public_key, str) or not isinstance(fingerprint, str):
            raise StateCorrupt("gateway state is corrupt")
        if fingerprint != fingerprint_for(public_key):
            raise StateCorrupt("gateway state is corrupt")
        if not isinstance(registered_at, str):
            raise StateCorrupt("gateway state is corrupt")
    if (
        not isinstance(key_version, int)
        or isinstance(key_version, bool)
        or key_version < 0
    ):
        raise StateCorrupt("gateway state is corrupt")
    if public_key is not None and key_version < 1:
        raise StateCorrupt("gateway state is corrupt")
    if public_key is None and key_version != 0:
        raise StateCorrupt("gateway state is corrupt")
    if not isinstance(updated_at, str):
        raise StateCorrupt("gateway state is corrupt")
    return GatewayState(
        owner_username=owner,
        passphrase_hash=pass_hash,
        public_key=public_key,
        fingerprint=fingerprint,
        key_version=key_version,
        registered_at=registered_at,
        updated_at=updated_at,
        auth_generation=auth_generation,
    )


class StateStore:
    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / STATE_FILENAME
        self.lock_path = self.state_dir / LOCK_FILENAME

    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass
        try:
            fd = os.open(
                self.lock_path,
                os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0),
                0o600,
            )
        except OSError as exc:
            raise StateError("gateway state is unavailable") from exc
        try:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _write_locked(self, state: GatewayState) -> None:
        tmp_name: str | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".gateway-state.",
                suffix=".tmp",
                dir=str(self.state_dir),
            )
            try:
                os.fchmod(fd, 0o600)
                payload = json.dumps(
                    state.to_dict(), ensure_ascii=False, separators=(",", ":")
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            os.replace(tmp_name, self.path)
            tmp_name = None
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            try:
                dir_fd = os.open(str(self.state_dir), os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except OSError as exc:
            raise StateError("gateway state is unavailable") from exc
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def load(self) -> GatewayState:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise StateNotConfigured("gateway not provisioned") from exc
        except OSError as exc:
            raise StateError("gateway state is unavailable") from exc
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise StateCorrupt("gateway state is corrupt") from exc
        return _parse_state(data)

    def check_owner_change(
        self, username: str, passphrase: str, *, match_owner: bool
    ) -> None:
        """Validate an owner or passphrase change without writing any state."""
        _validate_username(username)
        _validate_passphrase(passphrase)
        state = self.load()
        if match_owner and state.owner_username != username:
            raise StateConflict("owner does not match gateway state")

    def provision(
        self, username: str, passphrase: str, *, bcrypt_rounds: int = 12
    ) -> None:
        _validate_username(username)
        _validate_passphrase(passphrase)
        with self._lock():
            if self.path.exists():
                raise StateConflict("gateway state already exists")
            now = iso_utc()
            state = GatewayState(
                owner_username=username,
                passphrase_hash=hash_passphrase(passphrase, bcrypt_rounds),
                public_key=None,
                fingerprint=None,
                key_version=0,
                registered_at=None,
                updated_at=now,
                auth_generation=0,
            )
            self._write_locked(state)

    def transfer_owner(
        self,
        username: str,
        passphrase: str,
        *,
        bcrypt_rounds: int = 12,
    ) -> GatewayState:
        _validate_username(username)
        _validate_passphrase(passphrase)
        passphrase_hash = hash_passphrase(passphrase, bcrypt_rounds)
        with self._lock():
            state = self.load()
            state.owner_username = username
            state.passphrase_hash = passphrase_hash
            state.public_key = None
            state.fingerprint = None
            state.key_version = 0
            state.registered_at = None
            state.auth_generation += 1
            state.updated_at = iso_utc()
            self._write_locked(state)
            return state

    def recover_passphrase(
        self, username: str, passphrase: str, *, bcrypt_rounds: int = 12
    ) -> GatewayState:
        _validate_username(username)
        _validate_passphrase(passphrase)
        with self._lock():
            state = self.load()
            if state.owner_username != username:
                raise StateConflict("owner does not match gateway state")
            state.passphrase_hash = hash_passphrase(passphrase, bcrypt_rounds)
            state.auth_generation += 1
            state.updated_at = iso_utc()
            self._write_locked(state)
            return state

    def register_key(
        self,
        public_key: str,
        fingerprint: str,
        *,
        rotate: bool,
        now_iso: str,
        expected_owner: str | None = None,
        expected_auth_generation: int | None = None,
    ) -> dict[str, Any]:
        try:
            recipient = validate_age_recipient(public_key)
        except ValueError as exc:
            raise StateConflict("invalid age recipient") from exc
        if fingerprint != fingerprint_for(recipient):
            raise StateConflict("fingerprint mismatch")
        with self._lock():
            state = self.load()
            if expected_owner is not None and state.owner_username != expected_owner:
                raise StateConflict("gateway owner changed")
            if (
                expected_auth_generation is not None
                and state.auth_generation != expected_auth_generation
            ):
                raise StateConflict("gateway authorization changed")
            if state.public_key is not None and not rotate:
                raise StateConflict("key already configured")
            state.public_key = recipient
            state.fingerprint = fingerprint
            state.key_version = state.key_version + 1 if state.public_key is not None else 1
            # First registration always starts at version 1.
            if state.key_version < 1:
                state.key_version = 1
            state.registered_at = now_iso
            state.updated_at = now_iso
            self._write_locked(state)
            return state.to_dict()
