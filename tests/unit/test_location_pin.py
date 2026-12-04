import pytest

from app.services.location import read_pin


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"location": {"latitude": -33.45, "longitude": -70.66}}, {"latitude": -33.45, "longitude": -70.66}),
        ({"location": {"latitude": -0.0, "longitude": -0.0}}, {"latitude": -0.0, "longitude": -0.0}),
        ({"location": {"latitude": "33.45", "longitude": "-70.66"}}, {"latitude": 33.45, "longitude": -70.66}),
        ({"location": {"latitude": True, "longitude": -70.66}}, None),
        ({"location": {"latitude": True, "longitude": True}}, None),
        ({"location": {"latitude": None, "longitude": None}}, None),
        ({"location": {"latitude": 91, "longitude": -70.66}}, None),
        ({"location": {"latitude": -33.45, "longitude": 181}}, None),
        ({"location": {"latitude": "nan", "longitude": -70.66}}, None),
        ({"location": {"latitude": "inf", "longitude": -70.66}}, None),
        ({"location": "not an object"}, None),
        ({"location": []}, None),
        (None, None),
        ({}, None),
        ({"location": {"latitude": "bad", "longitude": -70.66, "address": "Calle 1"}}, {"address": "Calle 1"}),
    ],
)
def test_read_pin_never_returns_a_partial_or_non_finite_pair(payload, expected):
    pin = read_pin(payload)

    if expected is None or "latitude" not in expected:
        assert pin == expected
        assert pin is None or not ({"latitude", "longitude"} & pin.keys())
    else:
        assert pin == expected
        assert "latitude" in pin and "longitude" in pin
