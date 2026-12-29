"""Contextual vigencia resolution over Settings (I2-D7-3, F1-E1 S1).

Settings (``vigencias.<id>``) is the only storage for admin customizations.
The canonical catalog provides defaults, units, bounds, anchors and metadata.
A missing row (state A) or a reset (state B) resolves to the catalog default;
a stored invalid/corrupt value (state D) or a read failure (state F) is
FAIL-CLOSED: it never falls back silently to the default.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from sqlalchemy.orm import Session

from app.models import Settings
from app.services import settings as settings_service
from app.services.settings import delete_setting, set_setting
from app.services.vigencia_catalog import (
    CATALOG,
    VigenciaSpec,
    get_spec,
    settings_key_for,
    validate_vigencia_value,
)

logger = logging.getLogger(__name__)


class VigenciaStatus(str, Enum):
    """Resolution outcomes for one contextual vigencia (I2-D7-3 states A–F)."""

    DEFAULT = "default"          # A (no row) / B (reset) -> catalog default
    CUSTOM = "custom"            # C valid customization
    INVALID = "invalid"          # D stored value invalid/corrupt (fail-closed)
    UNKNOWN_DEFINITION = "unknown_definition"  # E id not in catalog (fail-closed)
    UNAVAILABLE = "unavailable"  # F Settings read failure (fail-closed)


@dataclass(frozen=True)
class VigenciaResolution:
    vigencia_id: str
    status: VigenciaStatus
    spec: VigenciaSpec | None = None
    value: int | None = None
    unit: str | None = None
    error: str | None = None

    @property
    def usable(self) -> bool:
        """True only when a concrete value may be applied (default or valid custom)."""
        return self.status in (VigenciaStatus.DEFAULT, VigenciaStatus.CUSTOM) and self.value is not None


def resolve_vigencia(session: Session, vigencia_id: str) -> VigenciaResolution:
    """Resolve the effective value of one vigencia without silent fallbacks."""
    spec = get_spec(vigencia_id)
    if spec is None:
        return VigenciaResolution(
            vigencia_id=str(vigencia_id),
            status=VigenciaStatus.UNKNOWN_DEFINITION,
            error=f"unknown vigencia definition: {vigencia_id!r}",
        )
    key = settings_key_for(spec.id)
    try:
        row = session.get(Settings, key)
    except Exception as exc:  # state F: Settings unavailable / read error
        logger.warning("vigencia reading failed for %s: %s", key, exc)
        return VigenciaResolution(
            vigencia_id=spec.id,
            status=VigenciaStatus.UNAVAILABLE,
            spec=spec,
            unit=spec.unit,
            error=f"settings storage unavailable: {exc}",
        )
    if row is None:
        return VigenciaResolution(
            vigencia_id=spec.id,
            status=VigenciaStatus.DEFAULT,
            spec=spec,
            value=spec.default,
            unit=spec.unit,
        )
    try:
        value = validate_vigencia_value(spec, row.value)
    except ValueError as exc:
        logger.warning("invalid stored vigencia %s: %s", key, exc)
        return VigenciaResolution(
            vigencia_id=spec.id,
            status=VigenciaStatus.INVALID,
            spec=spec,
            unit=spec.unit,
            error=str(exc),
        )
    return VigenciaResolution(
        vigencia_id=spec.id,
        status=VigenciaStatus.CUSTOM,
        spec=spec,
        value=value,
        unit=spec.unit,
    )


def list_vigencias_admin(session: Session) -> list[dict]:
    """Admin view of every catalog vigencia with its effective value and state."""
    items: list[dict] = []
    for spec in CATALOG.values():
        resolution = resolve_vigencia(session, spec.id)
        items.append(
            {
                "id": spec.id,
                "settings_key": settings_key_for(spec.id),
                "label": spec.label,
                "description": spec.description,
                "responsibility": spec.responsibility,
                "unit": spec.unit,
                "default": spec.default,
                "min_value": spec.min_value,
                "max_value": spec.max_value,
                "anchor": spec.anchor,
                "cap": spec.cap,
                "affected_communications": list(spec.affected_communications),
                "status": resolution.status.value,
                "value": resolution.value,
                "customized": resolution.status is VigenciaStatus.CUSTOM,
                "error": resolution.error,
            }
        )
    return items


def set_vigencia(
    session: Session,
    vigencia_id: str,
    value: object,
    *,
    actor: str,
    updated_by: int | None = None,
) -> VigenciaResolution:
    """Validate and persist one customization (caller commits)."""
    spec = get_spec(vigencia_id)
    if spec is None:
        raise ValueError(f"unknown vigencia definition: {vigencia_id!r}")
    validated = validate_vigencia_value(spec, value)
    set_setting(
        session,
        settings_key_for(spec.id),
        validated,
        updated_by=updated_by,
        actor=actor,
    )
    return resolve_vigencia(session, spec.id)


def apply_vigencia_updates(
    session: Session,
    values: dict[str, object],
    *,
    actor: str,
    updated_by: int | None = None,
) -> list[VigenciaResolution]:
    """Validate every entry first, then persist the whole section atomically.

    Caller commits; on any validation error nothing has been written.
    """
    validated: list[tuple[VigenciaSpec, int]] = []
    for vigencia_id, raw_value in values.items():
        spec = get_spec(vigencia_id)
        if spec is None:
            raise ValueError(f"unknown vigencia definition: {vigencia_id!r}")
        validated.append((spec, validate_vigencia_value(spec, raw_value)))
    results: list[VigenciaResolution] = []
    for spec, value in validated:
        set_setting(
            session,
            settings_key_for(spec.id),
            value,
            updated_by=updated_by,
            actor=actor,
        )
        results.append(resolve_vigencia(session, spec.id))
    return results


def reset_vigencia(
    session: Session,
    vigencia_id: str,
    *,
    actor: str,
) -> bool:
    """Delete one customization so the catalog default applies again."""
    spec = get_spec(vigencia_id)
    if spec is None:
        raise ValueError(f"unknown vigencia definition: {vigencia_id!r}")
    return delete_setting(session, settings_key_for(spec.id), actor=actor)


def reset_vigencias(
    session: Session,
    ids: list[str] | None,
    *,
    actor: str,
) -> int:
    """Reset selected vigencia ids (or all when ``ids`` is None); caller commits."""
    if ids is None:
        targets = list(CATALOG)
    else:
        targets = []
        for vigencia_id in ids:
            if get_spec(vigencia_id) is None:
                raise ValueError(f"unknown vigencia definition: {vigencia_id!r}")
            targets.append(vigencia_id)
    deleted = 0
    for vigencia_id in dict.fromkeys(targets):
        if delete_setting(
            session, settings_key_for(vigencia_id), actor=actor
        ):
            deleted += 1
    return deleted


def read_contextual_engine_flag(session: Session) -> bool:
    """Read the contextual flag, propagating storage errors to the caller.

    The observation hook runs this read inside a SAVEPOINT, so a real SQL
    error must raise (and roll back to the savepoint) instead of being
    swallowed while the outer transaction is left aborted.
    """
    value = settings_service.get_setting(
        session,
        settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY,
        default=False,
    )
    return value is True


def is_contextual_engine_enabled(session: Session) -> bool:
    """Feature flag (default OFF). Only an explicit boolean True enables it."""
    try:
        return read_contextual_engine_flag(session)
    except Exception as exc:  # fail-closed: unreadable flag stays disabled
        logger.warning("contextual engine flag unreadable: %s", exc)
        return False
