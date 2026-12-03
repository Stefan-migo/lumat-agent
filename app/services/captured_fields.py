"""Allow-listed serialization contract for conversation-captured fields."""

from __future__ import annotations

from numbers import Number

# (canonical key, display label, accepted aliases in precedence order)
CAPTURED_FIELDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("name", "Nombre", ("nombre",)),
    ("email", "Correo", ("correo",)),
    ("phone", "Teléfono", ("telefono", "phone_e164")),
    ("comuna", "Comuna", ()),
    ("address", "Dirección", ("direccion",)),
    ("equipment", "Equipo", ("tipo_equipo",)),
    ("failure", "Problema", ()),
)


def _scalar_text(value: object) -> str | None:
    if isinstance(value, bool):
        text = str(value)
    elif isinstance(value, (str, Number)):
        text = str(value)
    else:
        return None
    text = text.strip()
    return text or None


def normalize_captured(captured: object) -> dict[str, str] | None:
    """Return recognized, trimmed capture values in contract order, or ``None``."""
    if not isinstance(captured, dict):
        return None
    normalized: dict[str, str] = {}
    for canonical, _label, aliases in CAPTURED_FIELDS:
        for key in (canonical, *aliases):
            if key not in captured:
                continue
            value = _scalar_text(captured[key])
            if value is not None:
                normalized[canonical] = value
                break
    return normalized or None
