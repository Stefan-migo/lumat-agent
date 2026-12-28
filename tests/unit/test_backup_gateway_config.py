"""Gateway environment configuration: blank directories and numeric ranges."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.backup_gateway.config import ConfigError, GatewaySettings


def test_from_env_treats_blank_directory_variables_as_default(monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_STATE_DIR", "")
    monkeypatch.setenv("BACKUP_GATEWAY_BACKUPS_DIR", "   ")
    settings = GatewaySettings.from_env()
    assert settings.state_dir == Path("/state")
    assert settings.backups_dir == Path("/backups")


def test_from_env_reads_explicit_directories_and_numbers(monkeypatch):
    monkeypatch.setenv("BACKUP_GATEWAY_STATE_DIR", "/var/lib/lumat-state")
    monkeypatch.setenv("BACKUP_GATEWAY_BACKUPS_DIR", "/var/lib/lumat-backups")
    monkeypatch.setenv("BACKUP_GATEWAY_DOWNLOADS_PER_HOUR", "7")
    monkeypatch.setenv("BACKUP_GATEWAY_BCRYPT_ROUNDS", "10")
    settings = GatewaySettings.from_env()
    assert settings.state_dir == Path("/var/lib/lumat-state")
    assert settings.backups_dir == Path("/var/lib/lumat-backups")
    assert settings.downloads_per_hour == 7
    assert settings.bcrypt_rounds == 10


def test_from_env_keeps_defaults_for_unset_and_blank_numbers(monkeypatch):
    monkeypatch.delenv("BACKUP_GATEWAY_DOWNLOADS_PER_HOUR", raising=False)
    monkeypatch.setenv("BACKUP_GATEWAY_STALE_AFTER_SECONDS", "  ")
    settings = GatewaySettings.from_env()
    assert settings.downloads_per_hour == 5
    assert settings.stale_after_seconds == 93600


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BACKUP_GATEWAY_SESSION_TTL_SECONDS", "0"),
        ("BACKUP_GATEWAY_TICKET_TTL_SECONDS", "-5"),
        ("BACKUP_GATEWAY_DOWNLOADS_PER_HOUR", "0"),
        ("BACKUP_GATEWAY_DOWNLOAD_WINDOW_SECONDS", "0"),
        ("BACKUP_GATEWAY_MAX_FAILED_ATTEMPTS", "0"),
        ("BACKUP_GATEWAY_FAILED_LOCK_SECONDS", "-1"),
        ("BACKUP_GATEWAY_STALE_AFTER_SECONDS", "0"),
        ("BACKUP_GATEWAY_BCRYPT_ROUNDS", "3"),
        ("BACKUP_GATEWAY_BCRYPT_ROUNDS", "32"),
        ("BACKUP_GATEWAY_DOWNLOADS_PER_HOUR", "five"),
        ("BACKUP_GATEWAY_SESSION_TTL_SECONDS", "9.5"),
    ],
)
def test_from_env_rejects_malformed_and_out_of_range_numbers(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as exc:
        GatewaySettings.from_env()
    assert name in str(exc.value)
