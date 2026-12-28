"""Persistent download limits across gateway restarts and processes (S21B)."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Clock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _limiter(
    clock: _Clock, state_dir: Path, *, max_concurrent: int = 1
) -> DownloadLimiter:
    return DownloadLimiter(
        clock,
        max_per_hour=5,
        window_seconds=3600,
        max_concurrent=max_concurrent,
        state_dir=state_dir,
    )


def test_restart_and_second_limiter_instance_share_hourly_quota(tmp_path: Path):
    clock = _Clock()
    limits_dir = tmp_path / "limits"
    first = _limiter(clock, limits_dir)
    for _ in range(5):
        first.record_authorization("owner")

    restarted = _limiter(clock, limits_dir)
    with pytest.raises(RateLimitExceeded):
        restarted.record_authorization("owner")

    clock.advance(3601)
    restarted.record_authorization("owner")
    second = _limiter(clock, limits_dir)
    for _ in range(4):
        second.record_authorization("owner")
    with pytest.raises(RateLimitExceeded):
        second.record_authorization("owner")

    # Undo persists across instances as well.
    stamp = _limiter(clock, limits_dir).record_authorization("other")
    assert stamp == clock.now
    third = _limiter(clock, limits_dir)
    third.undo_authorization("other", stamp)
    fourth = _limiter(clock, limits_dir)
    fourth.record_authorization("other")


def test_second_limiter_instance_shares_concurrency_slot_without_stealing_release(
    tmp_path: Path,
):
    clock = _Clock()
    limits_dir = tmp_path / "limits"
    first = _limiter(clock, limits_dir)
    second = _limiter(clock, limits_dir)

    assert first.try_acquire_slot("owner") is True
    assert second.try_acquire_slot("owner") is False
    # Releasing from the instance that did not acquire must not free the holder.
    second.release_slot("owner")
    assert second.try_acquire_slot("owner") is False
    first.release_slot("owner")
    assert second.try_acquire_slot("owner") is True
    second.release_slot("owner")
    assert first.try_acquire_slot("owner") is True
    first.release_slot("owner")


def test_persistent_concurrency_slot_exactly_one_thread_wins(tmp_path: Path):
    clock = _Clock()
    limiter = _limiter(clock, tmp_path / "limits")
    barrier = threading.Barrier(12)
    results: list[bool] = []
    lock = threading.Lock()

    def attempt() -> None:
        barrier.wait(timeout=5)
        got = limiter.try_acquire_slot("owner")
        with lock:
            results.append(got)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(lambda _: attempt(), range(12)))
    assert sum(results) == 1
    limiter.release_slot("owner")
    assert limiter.try_acquire_slot("owner") is True
    limiter.release_slot("owner")


def test_concurrency_slot_auto_releases_when_holder_process_crashes(tmp_path: Path):
    limits_dir = tmp_path / "limits"
    code = (
        "import os, sys\n"
        "from app.backup_gateway.tickets import DownloadLimiter\n"
        "limiter = DownloadLimiter(lambda: 1.0, state_dir=sys.argv[1])\n"
        "assert limiter.try_acquire_slot('owner') is True\n"
        "print('locked', flush=True)\n"
        "os._exit(0)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code, str(limits_dir)],
        cwd=REPO_ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert "locked" in completed.stdout
    parent = _limiter(_Clock(), limits_dir)
    assert parent.try_acquire_slot("owner") is True
    parent.release_slot("owner")


def test_limiter_without_state_dir_stays_in_memory(tmp_path: Path):
    clock = _Clock()
    first = DownloadLimiter(
        clock, max_per_hour=1, window_seconds=3600, max_concurrent=1
    )
    second = DownloadLimiter(
        clock, max_per_hour=1, window_seconds=3600, max_concurrent=1
    )
    first.record_authorization("owner")
    second.record_authorization("owner")
    assert first.try_acquire_slot("owner") is True
    assert second.try_acquire_slot("owner") is True
    # No limiter state directory is created by in-memory mode.
    assert list(tmp_path.iterdir()) == []


def test_clear_all_removes_persisted_quotas_for_all_owners(tmp_path: Path):
    clock = _Clock()
    limits_dir = tmp_path / "limits"
    limiter = _limiter(clock, limits_dir)
    for _ in range(5):
        limiter.record_authorization("old-owner")
    with pytest.raises(RateLimitExceeded):
        limiter.record_authorization("old-owner")

    limiter.clear_all()
    restarted = _limiter(clock, limits_dir)
    assert restarted.record_authorization("old-owner") == clock.now


def test_limiter_maps_lock_and_state_dir_failures_to_rate_limit_exceeded(
    tmp_path: Path, monkeypatch
):
    state_dir = tmp_path / "state"
    limiter = DownloadLimiter(lambda: 0.0, state_dir=state_dir)

    def failing_open(path, flags, *args, **kwargs):
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr("app.backup_gateway.tickets.os.open", failing_open)
    with pytest.raises(RateLimitExceeded):
        limiter.record_authorization("owner")
    with pytest.raises(RateLimitExceeded):
        limiter.clear_all()
    with pytest.raises(RateLimitExceeded):
        limiter.undo_authorization("owner", 0.0)
    monkeypatch.undo()

    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    unusable = DownloadLimiter(lambda: 0.0, state_dir=blocker)
    with pytest.raises(RateLimitExceeded):
        unusable.record_authorization("owner")
    with pytest.raises(RateLimitExceeded):
        unusable.try_acquire_slot("owner")


def test_persistent_limiter_honors_max_concurrent_above_one(tmp_path: Path):
    clock = _Clock()
    limits_dir = tmp_path / "limits"
    first = _limiter(clock, limits_dir, max_concurrent=2)
    second = _limiter(clock, limits_dir, max_concurrent=2)
    third = _limiter(clock, limits_dir, max_concurrent=2)

    assert first.try_acquire_slot("owner") is True
    assert second.try_acquire_slot("owner") is True
    assert first.try_acquire_slot("owner") is False
    assert third.try_acquire_slot("owner") is False

    first.release_slot("owner")
    assert third.try_acquire_slot("owner") is True
    second.release_slot("owner")
    third.release_slot("owner")
    assert first.try_acquire_slot("owner") is True
    first.release_slot("owner")
