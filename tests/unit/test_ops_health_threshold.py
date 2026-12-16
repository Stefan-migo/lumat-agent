"""Stale threshold contract for ops health snapshots (S5)."""

from app.services import ops_health


def test_stale_threshold_defaults_to_900(monkeypatch):
    monkeypatch.delenv("LUMAT_OPS_STALE_SECONDS", raising=False)
    assert ops_health.stale_threshold_seconds() == 900


def test_stale_threshold_reads_env_and_explicit_override(monkeypatch):
    monkeypatch.setenv("LUMAT_OPS_STALE_SECONDS", "120")
    assert ops_health.stale_threshold_seconds() == 120
    assert ops_health.stale_threshold_seconds(30) == 30


def test_stale_threshold_ignores_invalid_or_non_positive_env(monkeypatch):
    monkeypatch.setenv("LUMAT_OPS_STALE_SECONDS", "not-a-number")
    assert ops_health.stale_threshold_seconds() == 900
    monkeypatch.setenv("LUMAT_OPS_STALE_SECONDS", "0")
    assert ops_health.stale_threshold_seconds() == 900
