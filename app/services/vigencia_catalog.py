"""Canonical catalog of contextual vigencia definitions (I2-D7-3, F1-E1 S1).

Single source of truth for every configurable contextual vigencia: stable
id, functional responsibility, default value, unit, allowed range, temporal
anchor and admin metadata. Settings keys and defaults are derived from this
catalog; no second copy of the default values lives in ``SETTINGS_DEFAULTS``.

The approved anchors and caps are invariants: an admin may change the
duration inside the allowed range, never redefine the meaning of the
automation.
"""

from __future__ import annotations

from dataclasses import dataclass

CATALOG_REVISION = "vigencias.v1"
SETTINGS_KEY_PREFIX = "vigencias."


@dataclass(frozen=True)
class VigenciaSpec:
    """One contextual vigencia definition from the canonical catalog."""

    id: str
    responsibility: str
    label: str
    description: str
    unit: str  # "hours" | "days"
    default: int
    min_value: int
    max_value: int
    anchor: str  # "ends_at" | "acceptance" | "transition"
    cap: str | None = None  # "starts_at" for acceptance windows capped by the visit
    affected_communications: tuple[str, ...] = ()


_CATALOG_TUPLE: tuple[VigenciaSpec, ...] = (
    VigenciaSpec(
        id="appointment_reminder",
        responsibility="Recordatorio de visita (componente informativo)",
        label="Recordatorio de visita",
        description="Horas posteriores al fin planificado de la visita (ends_at).",
        unit="hours",
        default=2,
        min_value=1,
        max_value=24,
        anchor="ends_at",
        affected_communications=("appointment_reminder",),
    ),
    VigenciaSpec(
        id="appointment_confirmation",
        responsibility="Confirmación de reserva",
        label="Confirmación de reserva",
        description="Horas desde la aceptación del aviso, con tope absoluto en el inicio planificado.",
        unit="hours",
        default=24,
        min_value=1,
        max_value=72,
        anchor="acceptance",
        cap="starts_at",
        affected_communications=("appointment_confirmation",),
    ),
    VigenciaSpec(
        id="appointment_cancellation",
        responsibility="Aviso de cancelación",
        label="Cancelación de visita",
        description="Horas desde la aceptación del aviso de cancelación.",
        unit="hours",
        default=48,
        min_value=1,
        max_value=168,
        anchor="acceptance",
        affected_communications=("appointment_cancellation",),
    ),
    VigenciaSpec(
        id="appointment_review_request",
        responsibility="Solicitud de encuesta de satisfacción",
        label="Encuesta de satisfacción",
        description="Días desde la aceptación de la solicitud de evaluación.",
        unit="days",
        default=7,
        min_value=1,
        max_value=30,
        anchor="acceptance",
        affected_communications=("appointment_review_request",),
    ),
    VigenciaSpec(
        id="customer_maintenance",
        responsibility="Recordatorio de mantención preventiva",
        label="Mantención preventiva",
        description="Días desde la aceptación del recordatorio de mantención.",
        unit="days",
        default=30,
        min_value=1,
        max_value=90,
        anchor="acceptance",
        affected_communications=("customer_maintenance",),
    ),
    VigenciaSpec(
        id="appointment_reconfirmation",
        responsibility="Solicitud de reconfirmación de asistencia (F3)",
        label="Reconfirmación de asistencia",
        description="Horas desde la aceptación, con tope absoluto en el inicio planificado.",
        unit="hours",
        default=24,
        min_value=1,
        max_value=72,
        anchor="acceptance",
        cap="starts_at",
        affected_communications=("appointment_reconfirmation",),
    ),
    VigenciaSpec(
        id="en_route",
        responsibility="Aviso de técnico en camino",
        label="Técnico en camino",
        description="Horas desde la transición efectiva a en_route.",
        unit="hours",
        default=3,
        min_value=1,
        max_value=12,
        anchor="transition",
        affected_communications=("visit_state:en_route",),
    ),
    VigenciaSpec(
        id="arrived",
        responsibility="Aviso de técnico en domicilio",
        label="Técnico llegó",
        description="Horas desde la transición efectiva a arrived.",
        unit="hours",
        default=1,
        min_value=1,
        max_value=6,
        anchor="transition",
        affected_communications=("visit_state:arrived",),
    ),
)

CATALOG: dict[str, VigenciaSpec] = {spec.id: spec for spec in _CATALOG_TUPLE}


def get_spec(vigencia_id: str) -> VigenciaSpec | None:
    """Return the catalog definition for ``vigencia_id`` or None (state E)."""
    if not isinstance(vigencia_id, str):
        return None
    return CATALOG.get(vigencia_id)


def settings_key_for(vigencia_id: str) -> str:
    """Stable Settings key for a vigencia id."""
    return f"{SETTINGS_KEY_PREFIX}{vigencia_id}"


def validate_vigencia_value(spec: VigenciaSpec | None, value: object) -> int:
    """Validate one vigencia duration and return it as an int.

    Rejects booleans (bool is an int subclass), floats, strings, None and
    out-of-range values with an explicit message naming the vigencia and its
    allowed range. Never clamps silently.
    """
    if spec is None:
        raise ValueError("unknown vigencia definition")
    allowed = f"{spec.id} must be an integer between {spec.min_value} and {spec.max_value} {spec.unit}"
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(allowed)
    if not (spec.min_value <= value <= spec.max_value):
        raise ValueError(allowed)
    return value


def to_timedelta(spec: VigenciaSpec, value: int):
    """Convert a validated vigencia value to a timedelta in its unit."""
    from datetime import timedelta

    if spec.unit == "days":
        return timedelta(days=value)
    return timedelta(hours=value)
