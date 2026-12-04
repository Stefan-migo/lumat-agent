"""Deterministic reply texts (S8): every customer-facing canned reply is a
settings key whose default is the current wording.

Booking, cancellation, rescheduling, handoff and the capture steps answer with
texts that do not come from the model. Moving them to settings changes where the
wording lives, never what the customer reads: the defaults must reproduce the
current string byte for byte.

Slots are whitelisted per key. The owner can drop a slot from a text, but not
introduce one the call site does not know how to fill: an unfilled `{{fecha}}`
would reach the customer.
"""

from unittest.mock import MagicMock

import pytest

from app.services import prompts
from app.services.settings import (
    REPLY_TEXTS_KEY,
    REPLY_TEXT_DEFAULTS,
    REPLY_TEXT_SLOTS,
    get_reply_texts,
    validate_reply_texts,
)

EXPECTED_KEYS = {
    "booking_offer",
    "availability_preview",
    "availability_preview_day",
    "availability_preview_day_none",
    "availability_ask_commune_day",
    "availability_ask_commune",
    "booking_no_more_today",
    "booking_window_unavailable",
    "booking_unclear",
    "booking_pick_offered",
    "booking_confirmed",
    "manage_no_visits",
    "manage_confirm_cancel",
    "manage_select",
    "manage_slots_offer",
    "manage_expired",
    "manage_appointment_unclear",
    "manage_slots_unclear",
    "manage_kept",
    "manage_reschedule_unavailable",
    "manage_rescheduled",
    "manage_cancel_prompt",
    "manage_cancel_unavailable",
    "manage_cancelled",
    "handoff",
    "handoff_cobertura",
    "handoff_persona",
    "handoff_unknown_intent_thrice",
    "handoff_campo_sin_respuesta",
    "handoff_booking_unavailable",
    "handoff_ruptura",
    "handoff_booking_change_ack",
    "gas_instruction_guard",
    "appliance_valve_guard",
    "excluded_appliance_scope",
    "out_of_catalogue_scope",
    "coverage_out_of_area",
    "capture_evidence",
    "capture_preventive_ack",
    "capture_quote_ack",
    "capture_availability_ack",
    "capture_availability_hold",
    "capture_confirm_contact",
    "capture_consent",
    "capture_consent_refused",
    "capture_consent_unclear",
    "capture_address_unverified",
    "capture_address_pin_offer",
    "capture_location_ack",
    "capture_ack",
    # Answer to a question about the visit the customer already holds
    # (odd/tasks/appointment-status-query.md).
    "appointment_line",
    "appointment_technician_unassigned",
    "appointment_status_one",
    "appointment_status_many",
    "appointment_status_none",
}


def test_the_key_is_reply_texts():
    assert REPLY_TEXTS_KEY == "reply.texts"


def test_the_catalog_covers_booking_manage_handoff_and_capture():
    assert set(REPLY_TEXT_DEFAULTS) == EXPECTED_KEYS
    assert set(REPLY_TEXT_SLOTS) == EXPECTED_KEYS


def test_availability_preview_defaults_follow_the_owner_chosen_question_shape():
    """The owner chose questions that make the availability preview the answer."""
    assert REPLY_TEXT_DEFAULTS["availability_preview"] == (
        "Tengo disponibilidad el {{dias}}. ¿Te sirve alguno de esos días?"
    )
    assert REPLY_TEXT_DEFAULTS["availability_preview_day"] == (
        "Para el {{dia}} tengo {{horas}}. ¿Cuál te acomoda?"
    )
    assert REPLY_TEXT_DEFAULTS["availability_preview_day_none"] == (
        "Para {{dia}} no me quedan horarios. ¿Te sirve otro día?"
    )
    assert all(
        REPLY_TEXT_DEFAULTS[key].endswith("?")
        for key in (
            "availability_preview",
            "availability_preview_day",
            "availability_preview_day_none",
        )
    )
    assert REPLY_TEXT_DEFAULTS["availability_preview_day"].replace(
        "{{dia}}", "sábado 5"
    ).replace("{{horas}}", "a las 09:00, 09:30 y 10:00") == (
        "Para el sábado 5 tengo a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?"
    )
    assert REPLY_TEXT_SLOTS["availability_preview"] == frozenset({"dias"})
    assert REPLY_TEXT_SLOTS["availability_preview_day"] == frozenset({"dia", "horas"})
    assert REPLY_TEXT_SLOTS["availability_preview_day_none"] == frozenset({"dia"})


def test_availability_commune_prompts_have_closed_placeholders():
    assert REPLY_TEXT_DEFAULTS["availability_ask_commune_day"] == (
        "Sí, atendemos {{dia}}. Para confirmarte que llegamos hasta allá, "
        "¿en qué comuna estás?"
    )
    assert REPLY_TEXT_DEFAULTS["availability_ask_commune"] == (
        "Para confirmarte la disponibilidad necesito saber tu comuna. "
        "¿En qué comuna estás?"
    )
    assert REPLY_TEXT_SLOTS["availability_ask_commune_day"] == frozenset({"dia"})
    assert REPLY_TEXT_SLOTS["availability_ask_commune"] == frozenset()


def test_the_defaults_keep_the_current_wording():
    assert REPLY_TEXT_DEFAULTS["booking_offer"] == (
        "Tengo estos horarios disponibles para la visita técnica:\n"
        "{{opciones}}\n"
        "Responde con el número del horario que prefieres."
    )
    assert REPLY_TEXT_DEFAULTS["booking_confirmed"] == (
        "Tu visita técnica quedó confirmada para el {{fecha}} con {{tecnico}}."
    )
    # S1 (chatbot-experiencia): the owner approved this wording verbatim; the pin
    # keeps a refactor from quietly rewording what the customer reads.
    assert REPLY_TEXT_DEFAULTS["booking_no_more_today"] == (
        "Para ese día no me quedan más horarios. Te propongo estos otros días:\n"
        "{{opciones}}\n"
        "Responde con el número del horario que prefieres."
    )
    assert REPLY_TEXT_DEFAULTS["manage_cancelled"] == (
        "Tu visita del {{visita}} quedó cancelada."
    )
    assert REPLY_TEXT_DEFAULTS["capture_location_ack"] == "Recibí tu ubicación."
    assert REPLY_TEXT_SLOTS["capture_location_ack"] == frozenset()
    assert REPLY_TEXT_DEFAULTS["handoff"] == (
        "Un asesor revisará tu caso y te contactará a la brevedad."
    )
    assert REPLY_TEXT_DEFAULTS["handoff_ruptura"] == (
        "Lamento mucho cómo terminó esto. No voy a discutirlo contigo ni ofrecerte "
        "nada más: lo dejo en manos de una persona de Lumat, que va a revisar lo "
        "que pasó y te va a contactar."
    )
    assert REPLY_TEXT_DEFAULTS["capture_availability_ack"] == (
        "Anoté {{disponibilidad}} como preferencia; la visita la confirmamos al coordinar, "
        "todavía no queda agendada. "
    )
    assert REPLY_TEXT_DEFAULTS["handoff_booking_change_ack"] == (
        "Entiendo que necesitas cambiar la fecha y lamento el inconveniente. "
    )
    assert REPLY_TEXT_DEFAULTS["gas_instruction_guard"] == (
        "No manipules la llave ni la línea de gas. Un técnico de Lumat debe "
        "verificarlo; un asesor puede coordinar la visita."
    )
    # S1 (odd/tasks/caldera-valvula.md): this is the sentence the customer reads
    # instead of a valve instruction, so a refactor must not reword it silently.
    assert REPLY_TEXT_DEFAULTS["appliance_valve_guard"] == (
        "No manipules la llave de agua del equipo: si está en falla, esa "
        "intervención la hace un técnico de Lumat. Si hay una fuga de agua, corta "
        "el agua en la llave general de la casa. Un asesor puede coordinar la visita."
    )
    assert REPLY_TEXT_DEFAULTS["excluded_appliance_scope"] == (
        "No reparamos lavadoras, lavadoras-secadoras ni refrigeradores. Sí atendemos "
        "calderas, calefont y otros servicios del catálogo; si necesitas, coordinamos "
        "una visita técnica."
    )
    assert REPLY_TEXT_DEFAULTS["coverage_out_of_area"] == (
        "No tenemos cobertura habitual en {{comuna}}, pero igual podemos ayudarte: "
        "un asesor coordina la visita según disponibilidad."
    )


def test_every_default_slot_is_whitelisted_for_its_key():
    for key, text in REPLY_TEXT_DEFAULTS.items():
        assert prompts.placeholders(text) <= REPLY_TEXT_SLOTS[key], key


def test_the_slot_vocabulary_is_closed():
    assert REPLY_TEXT_SLOTS["handoff_ruptura"] == frozenset()
    assert set().union(*REPLY_TEXT_SLOTS.values()) == {
        "opciones", "fecha", "visita", "accion", "tecnico", "comuna",
        "nombre", "equipo", "problema", "disponibilidad", "momento",
        "direccion", "email", "dias", "dia", "horas", "servicio", "motivo",
    }


def test_appointment_status_defaults_and_slots_are_pinned():
    """The held visit names its date, its service and its technician."""
    assert REPLY_TEXT_DEFAULTS["appointment_line"] == (
        "{{fecha}} — {{servicio}}, técnico {{tecnico}}"
    )
    assert REPLY_TEXT_DEFAULTS["appointment_technician_unassigned"] == "por asignar"
    assert REPLY_TEXT_DEFAULTS["appointment_status_one"] == (
        "Tienes una visita agendada: {{visita}}."
    )
    assert REPLY_TEXT_DEFAULTS["appointment_status_many"] == (
        "Tienes estas visitas agendadas:\n{{opciones}}"
    )
    assert REPLY_TEXT_DEFAULTS["appointment_status_none"] == (
        "No tienes visitas agendadas por ahora. Si quieres, te agendo una."
    )
    assert REPLY_TEXT_SLOTS["appointment_line"] == frozenset(
        {"fecha", "servicio", "tecnico"}
    )
    assert REPLY_TEXT_SLOTS["appointment_technician_unassigned"] == frozenset()
    assert REPLY_TEXT_SLOTS["appointment_status_one"] == frozenset({"visita"})
    assert REPLY_TEXT_SLOTS["appointment_status_many"] == frozenset({"opciones"})
    assert REPLY_TEXT_SLOTS["appointment_status_none"] == frozenset()


def test_only_the_coverage_derivation_takes_optional_equipment_slot():
    """S5: coverage names the equipo; other derivations keep their contract."""
    assert REPLY_TEXT_SLOTS["handoff_cobertura"] == frozenset({"comuna", "equipo"})
    for key in (
        "handoff_persona",
        "handoff_unknown_intent_thrice",
        "handoff_campo_sin_respuesta",
        "handoff_booking_unavailable",
        "handoff_ruptura",
        "handoff_booking_change_ack",
    ):
        assert REPLY_TEXT_SLOTS[key] == frozenset(), key


def test_validate_accepts_a_complete_map():
    assert validate_reply_texts(dict(REPLY_TEXT_DEFAULTS)) == REPLY_TEXT_DEFAULTS


def test_validate_accepts_a_text_that_drops_its_slot():
    value = {**REPLY_TEXT_DEFAULTS, "booking_confirmed": "Tu visita quedó agendada."}

    assert validate_reply_texts(value)["booking_confirmed"] == "Tu visita quedó agendada."


def test_validate_accepts_legacy_coverage_text_without_optional_equipment_slot():
    value = {
        **REPLY_TEXT_DEFAULTS,
        "handoff_cobertura": "Derivamos la atención en {{comuna}}.",
    }

    assert validate_reply_texts(value)["handoff_cobertura"] == value["handoff_cobertura"]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param([], id="not-a-map"),
        pytest.param("handoff=hola", id="not-a-map-string"),
        pytest.param({}, id="empty"),
        pytest.param(
            {key: text for key, text in REPLY_TEXT_DEFAULTS.items() if key != "handoff"},
            id="missing-a-text",
        ),
        pytest.param({**REPLY_TEXT_DEFAULTS, "handoff": ""}, id="empty-text"),
        pytest.param({**REPLY_TEXT_DEFAULTS, "handoff": "   "}, id="blank-text"),
        pytest.param({**REPLY_TEXT_DEFAULTS, "handoff": 5}, id="non-string-text"),
        pytest.param({**REPLY_TEXT_DEFAULTS, "un_asesor": "..."}, id="unknown-key"),
        pytest.param(
            {**REPLY_TEXT_DEFAULTS, "manage_kept": "De acuerdo, {{fecha}}."},
            id="slot-not-allowed-for-the-key",
        ),
        pytest.param(
            {**REPLY_TEXT_DEFAULTS, "booking_confirmed": "Confirmado {{telefono}}."},
            id="unknown-slot",
        ),
        pytest.param(
            {**REPLY_TEXT_DEFAULTS, "handoff_persona": "Te paso con {{comuna}}."},
            id="comuna-not-allowed-for-the-key",
        ),
    ],
)
def test_validate_rejects_malformed_maps(value):
    with pytest.raises(ValueError):
        validate_reply_texts(value)


def test_get_falls_back_to_the_defaults_without_a_row():
    session = MagicMock()
    session.get.return_value = None

    assert get_reply_texts(session) == REPLY_TEXT_DEFAULTS


def test_get_merges_a_stored_text_over_the_default():
    row = MagicMock()
    row.value = {"handoff": "Ya te contactamos."}
    session = MagicMock()
    session.get.return_value = row

    texts = get_reply_texts(session)

    assert texts["handoff"] == "Ya te contactamos."
    assert texts["manage_kept"] == REPLY_TEXT_DEFAULTS["manage_kept"]
