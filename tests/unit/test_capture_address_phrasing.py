"""The owner asked for the reason in each rejected-address re-ask."""

import pytest

from app.chat.nodes import capture as capture_node
from app.services.settings import REPLY_TEXT_DEFAULTS


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("unparseable", "no se pudo leer la dirección"),
        ("street_not_found", "no encontré esa calle en esa comuna"),
        ("street_fuzzy_match", "no encontré exactamente esa calle en esa comuna"),
        ("street_has_no_numbering", "esa calle no tiene numeración registrada"),
        ("number_outside_ranges", "ese número no aparece en esa calle"),
        ("commune_not_covered", "no tengo el mapa de calles de esa comuna"),
        ("number_in_range", "no pude comprobarla"),
        ("unexpected_reason", "no pude comprobarla"),
    ],
)
def test_address_validation_reason_maps_to_neutral_motive(reason, expected):
    assert capture_node._address_reason_motive(reason) == expected


@pytest.mark.parametrize(
    ("street_name", "expected"),
    [
        ("Av Las Condes", "el número 01 no aparece en Av Las Condes"),
        (None, "ese número no aparece en esa calle"),
    ],
)
def test_number_outside_ranges_names_the_known_street_or_keeps_generic(street_name, expected):
    assert capture_node._address_reason_motive(
        "number_outside_ranges", street_name=street_name, number="01"
    ) == expected


@pytest.mark.parametrize(
    ("offer_pin", "expected"),
    [
        (
            True,
            "No pude validar esa dirección: ese número no aparece en esa calle. "
            "¿Me la repites? O si te es más fácil, puedes enviarme tu ubicación "
            "con el pin de WhatsApp.",
        ),
        (
            False,
            "No pude validar esa dirección: ese número no aparece en esa calle. "
            "¿Me la repites?",
        ),
    ],
)
def test_address_reask_explains_reason_and_optionally_offers_pin(offer_pin, expected):
    reply = capture_node._address_reask_question(
        "¿Cuál es tu dirección?",
        reason="number_outside_ranges",
        texts=REPLY_TEXT_DEFAULTS,
        offer_pin=offer_pin,
    )

    assert reply == expected
