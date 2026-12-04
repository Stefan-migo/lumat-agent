"""Shared parsing for WhatsApp location pins."""

from __future__ import annotations

import math


def read_pin(payload: object) -> dict | None:
    """Read a Meta location object, including coordinates only as a valid pair.

    Optional label fields remain available when coordinates are malformed: a
    readable address/name can still answer the address question, while callers
    never receive half a coordinate pair.
    """
    if not isinstance(payload, dict):
        return None
    location = payload.get("location")
    if not isinstance(location, dict):
        return None

    pin: dict = {}
    latitude = location.get("latitude")
    longitude = location.get("longitude")
    if not isinstance(latitude, bool) and not isinstance(longitude, bool):
        try:
            latitude_value = float(latitude)
            longitude_value = float(longitude)
        except (TypeError, ValueError, OverflowError):
            pass
        else:
            if (
                math.isfinite(latitude_value)
                and math.isfinite(longitude_value)
                and -90 <= latitude_value <= 90
                and -180 <= longitude_value <= 180
            ):
                pin["latitude"] = latitude_value
                pin["longitude"] = longitude_value

    for key in ("name", "address", "url"):
        value = location.get(key)
        if value is not None:
            pin[key] = value
    return pin or None
