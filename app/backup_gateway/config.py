"""Gateway-only configuration read from its own environment namespace."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """The gateway environment configuration is invalid."""


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(
    name: str, default: int, *, minimum: int = 1, maximum: int | None = None
) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise ConfigError(f"{name} must be at least {minimum}")
        raise ConfigError(f"{name} must be between {minimum} and {maximum}")
    return value


def _env_dir(name: str, default: str) -> Path:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return Path(default)
    return Path(raw.strip())


@dataclass(frozen=True)
class GatewaySettings:
    state_dir: Path = Path("/state")
    backups_dir: Path = Path("/backups")
    audit_url: str | None = None
    audit_token: str | None = None
    panel_access_url: str | None = None
    cookie_secure: bool = False
    session_ttl_seconds: int = 900
    ticket_ttl_seconds: int = 60
    downloads_per_hour: int = 5
    download_window_seconds: int = 3600
    max_failed_attempts: int = 5
    failed_lock_seconds: int = 900
    stale_after_seconds: int = 93600
    bcrypt_rounds: int = 12

    def __post_init__(self) -> None:
        object.__setattr__(self, "state_dir", Path(self.state_dir))
        object.__setattr__(self, "backups_dir", Path(self.backups_dir))

    @classmethod
    def from_env(cls) -> "GatewaySettings":
        return cls(
            state_dir=_env_dir("BACKUP_GATEWAY_STATE_DIR", "/state"),
            backups_dir=_env_dir("BACKUP_GATEWAY_BACKUPS_DIR", "/backups"),
            audit_url=os.environ.get("BACKUP_GATEWAY_AUDIT_URL") or None,
            audit_token=os.environ.get("BACKUP_GATEWAY_AUDIT_TOKEN") or None,
            panel_access_url=os.environ.get("BACKUP_GATEWAY_PANEL_ACCESS_URL") or None,
            cookie_secure=_env_bool("BACKUP_GATEWAY_COOKIE_SECURE", False),
            session_ttl_seconds=_env_int("BACKUP_GATEWAY_SESSION_TTL_SECONDS", 900),
            ticket_ttl_seconds=_env_int("BACKUP_GATEWAY_TICKET_TTL_SECONDS", 60),
            downloads_per_hour=_env_int("BACKUP_GATEWAY_DOWNLOADS_PER_HOUR", 5),
            download_window_seconds=_env_int(
                "BACKUP_GATEWAY_DOWNLOAD_WINDOW_SECONDS", 3600
            ),
            max_failed_attempts=_env_int("BACKUP_GATEWAY_MAX_FAILED_ATTEMPTS", 5),
            failed_lock_seconds=_env_int("BACKUP_GATEWAY_FAILED_LOCK_SECONDS", 900),
            stale_after_seconds=_env_int("BACKUP_GATEWAY_STALE_AFTER_SECONDS", 93600),
            bcrypt_rounds=_env_int(
                "BACKUP_GATEWAY_BCRYPT_ROUNDS", 12, minimum=4, maximum=31
            ),
        )
