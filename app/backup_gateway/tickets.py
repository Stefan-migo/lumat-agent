"""Single-use download tickets, passphrase lockout and per-owner rate/concurrency limits."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator


class TicketError(Exception):
    pass


class TicketInvalid(TicketError):
    pass


class TicketExpired(TicketError):
    pass


class TicketBindingMismatch(TicketError):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class RateLimitExceeded(Exception):
    pass


@dataclass
class Ticket:
    token: str
    owner: str
    session_id: str
    backup_id: str
    key_version: int
    fingerprint: str
    expires_at: float
    auth_generation: int = 0
    panel_session_hash: str = ""


class TicketStore:
    def __init__(self, clock: Callable[[], float], ttl_seconds: int = 60) -> None:
        self._clock = clock
        self._ttl = ttl_seconds
        self._tickets: dict[str, Ticket] = {}
        self._lock = threading.Lock()

    def issue(
        self,
        *,
        owner: str,
        session_id: str,
        backup_id: str,
        key_version: int,
        fingerprint: str,
        auth_generation: int = 0,
        panel_session_hash: str = "",
    ) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        ticket = Ticket(
            token=token,
            owner=owner,
            session_id=session_id,
            backup_id=backup_id,
            key_version=key_version,
            fingerprint=fingerprint,
            expires_at=now + self._ttl,
            auth_generation=auth_generation,
            panel_session_hash=panel_session_hash,
        )
        with self._lock:
            now = self._clock()
            expired = [
                key for key, item in self._tickets.items() if item.expires_at <= now
            ]
            for key in expired:
                self._tickets.pop(key, None)
            self._tickets[token] = ticket
        return token

    def consume(
        self,
        token: str,
        *,
        owner: str,
        session_id: str,
        backup_id: str,
        key_version: int,
        fingerprint: str,
        auth_generation: int = 0,
        panel_session_hash: str = "",
    ) -> Ticket:
        with self._lock:
            if not isinstance(token, str) or not token:
                raise TicketInvalid("download authorization required")
            ticket = self._tickets.pop(token, None)
            if ticket is None:
                raise TicketInvalid("download authorization required")
            now = self._clock()
            if ticket.expires_at <= now:
                raise TicketExpired("download authorization expired")
            if ticket.key_version != key_version or ticket.fingerprint != fingerprint:
                raise TicketBindingMismatch("key_changed")
            if ticket.auth_generation != auth_generation:
                raise TicketBindingMismatch("auth_changed")
            if (
                ticket.owner != owner
                or ticket.session_id != session_id
                or ticket.backup_id != backup_id
                or ticket.panel_session_hash != panel_session_hash
            ):
                raise TicketBindingMismatch("binding")
            return ticket

    def revoke(self, token: str | None) -> bool:
        if not isinstance(token, str) or not token:
            return False
        with self._lock:
            return self._tickets.pop(token, None) is not None

    def invalidate_all(self) -> int:
        with self._lock:
            count = len(self._tickets)
            self._tickets.clear()
            return count


class AuthLimiter:
    def __init__(
        self,
        clock: Callable[[], float],
        *,
        max_failed: int = 5,
        lock_seconds: int = 900,
    ) -> None:
        self._clock = clock
        self._max_failed = max_failed
        self._lock_seconds = lock_seconds
        self._state: dict[str, dict[str, float]] = {}
        self._lock = threading.Lock()

    def _clean(self, key: str, now: float) -> dict[str, float]:
        entry = self._state.setdefault(key, {"failures": 0.0, "locked_until": 0.0})
        if entry["locked_until"] and now >= entry["locked_until"]:
            entry["failures"] = 0.0
            entry["locked_until"] = 0.0
        return entry

    def retry_after(self, key: str) -> float:
        now = self._clock()
        with self._lock:
            entry = self._clean(key, now)
            return max(0.0, entry["locked_until"] - now)

    def record_failure(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            entry = self._clean(key, now)
            entry["failures"] += 1
            if entry["failures"] >= self._max_failed:
                entry["locked_until"] = now + self._lock_seconds

    def record_success(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)


class DownloadLimiter:
    """Per-owner hourly authorization quota and single concurrent download slot.

    Without ``state_dir`` the limiter is fully in memory (used by direct unit
    tests). With ``state_dir`` timestamps persist atomically under a file lock
    and the concurrency slot is an OS advisory lock held for the download
    lifetime, so restarts/multiple processes share quota and only one wins.
    """

    def __init__(
        self,
        clock: Callable[[], float],
        *,
        max_per_hour: int = 5,
        window_seconds: int = 3600,
        max_concurrent: int = 1,
        state_dir: Path | str | None = None,
    ) -> None:
        self._clock = clock
        self._max_per_hour = max_per_hour
        self._window = window_seconds
        self._max_concurrent = max_concurrent
        self._state_dir = Path(state_dir) if state_dir is not None else None
        self._authorizations: dict[str, list[float]] = {}
        self._active: dict[str, int] = {}
        self._lock = threading.Lock()
        self._slot_fds: dict[tuple[str, int], int] = {}

    # --- persistent state helpers -----------------------------------------
    def _ensure_state_dir(self) -> Path:
        assert self._state_dir is not None
        self._state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self._state_dir, 0o700)
        except OSError:
            pass
        return self._state_dir

    def _limits_lock_path(self) -> Path:
        return self._ensure_state_dir() / "download-limits.lock"

    def _slot_lock_path(self, owner: str, index: int = 0) -> Path:
        digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return self._ensure_state_dir() / f"download-slot-{digest}-{index}.lock"

    @contextmanager
    def _limits_file_lock(self) -> Iterator[None]:
        try:
            lock_path = self._limits_lock_path()
            fd = os.open(
                lock_path,
                os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0),
                0o600,
            )
        except OSError as exc:
            raise RateLimitExceeded("download limiter unavailable") from exc
        try:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                raise RateLimitExceeded("download limiter unavailable") from exc
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _load_locked(self) -> dict[str, list[float]]:
        path = self._ensure_state_dir() / "download-limits.json"
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise RateLimitExceeded("download limiter unavailable") from exc
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise RateLimitExceeded("download limiter unavailable") from exc
        if not isinstance(data, dict):
            raise RateLimitExceeded("download limiter unavailable")
        parsed: dict[str, list[float]] = {}
        for owner, values in data.items():
            if not isinstance(owner, str) or not isinstance(values, list):
                raise RateLimitExceeded("download limiter unavailable")
            clean: list[float] = []
            for item in values:
                if not isinstance(item, (int, float)) or isinstance(item, bool):
                    raise RateLimitExceeded("download limiter unavailable")
                clean.append(float(item))
            parsed[owner] = clean
        return parsed

    def _write_locked(self, data: dict[str, list[float]]) -> None:
        directory = self._ensure_state_dir()
        tmp_name: str | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".download-limits.",
                suffix=".tmp",
                dir=str(directory),
            )
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, separators=(",", ":"))
                    handle.flush()
                    os.fsync(handle.fileno())
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            os.replace(tmp_name, directory / "download-limits.json")
            tmp_name = None
            try:
                os.chmod(directory / "download-limits.json", 0o600)
            except OSError:
                pass
        except OSError as exc:
            raise RateLimitExceeded("download limiter unavailable") from exc
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    # --- in-memory helpers -------------------------------------------------
    def _prune(self, owner: str, now: float) -> list[float]:
        times = self._authorizations.setdefault(owner, [])
        cutoff = now - self._window
        times[:] = [stamp for stamp in times if stamp > cutoff]
        return times

    def _prune_values(self, values: list[float], now: float) -> list[float]:
        cutoff = now - self._window
        return [stamp for stamp in values if stamp > cutoff]

    # --- public API --------------------------------------------------------
    def record_authorization(self, owner: str) -> float:
        now = self._clock()
        if self._state_dir is None:
            with self._lock:
                times = self._prune(owner, now)
                if len(times) >= self._max_per_hour:
                    raise RateLimitExceeded("download rate limit exceeded")
                times.append(now)
                return now
        with self._lock:
            with self._limits_file_lock():
                data = self._load_locked()
                times = self._prune_values(data.get(owner, []), now)
                if len(times) >= self._max_per_hour:
                    raise RateLimitExceeded("download rate limit exceeded")
                times.append(now)
                data[owner] = times
                self._write_locked(data)
                return now

    def clear_all(self) -> None:
        """Remove every stored authorization (ownership transfer/recovery)."""
        if self._state_dir is None:
            with self._lock:
                self._authorizations.clear()
            return
        with self._lock:
            with self._limits_file_lock():
                self._write_locked({})

    def undo_authorization(self, owner: str, stamp: float) -> None:
        if self._state_dir is None:
            with self._lock:
                times = self._authorizations.get(owner)
                if not times:
                    return
                try:
                    times.remove(stamp)
                except ValueError:
                    return
                if not times:
                    self._authorizations.pop(owner, None)
            return
        with self._lock:
            with self._limits_file_lock():
                data = self._load_locked()
                times = data.get(owner)
                if not times:
                    return
                try:
                    times.remove(stamp)
                except ValueError:
                    return
                if times:
                    data[owner] = times
                else:
                    data.pop(owner, None)
                self._write_locked(data)

    def try_acquire_slot(self, owner: str) -> bool:
        if self._state_dir is None:
            with self._lock:
                active = self._active.get(owner, 0)
                if active >= self._max_concurrent:
                    return False
                self._active[owner] = active + 1
                return True
        if self._max_concurrent <= 0:
            return False
        with self._lock:
            for index in range(self._max_concurrent):
                key = (owner, index)
                if key in self._slot_fds:
                    continue
                try:
                    path = self._slot_lock_path(owner, index)
                except OSError as exc:
                    raise RateLimitExceeded("download limiter unavailable") from exc
                try:
                    fd = os.open(
                        path,
                        os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0),
                        0o600,
                    )
                except OSError:
                    return False
                try:
                    try:
                        os.fchmod(fd, 0o600)
                    except OSError:
                        pass
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    continue
                self._slot_fds[key] = fd
                return True
            return False

    def release_slot(self, owner: str) -> None:
        if self._state_dir is None:
            with self._lock:
                active = self._active.get(owner, 0)
                if active <= 1:
                    self._active.pop(owner, None)
                else:
                    self._active[owner] = active - 1
            return
        with self._lock:
            keys = sorted(key for key in self._slot_fds if key[0] == owner)
            fd = self._slot_fds.pop(keys[0]) if keys else None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
