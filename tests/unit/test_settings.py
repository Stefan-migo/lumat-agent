import pytest

from app.services.settings import (
    ASSISTANT_WRITABLE_SETTINGS,
    BURST_IDLE_SECONDS_DEFAULT,
    BURST_IDLE_SECONDS_KEY,
    MESSAGE_DEFAULTS,
    SETTINGS_DEFAULTS,
    TEST_AUTHORIZED_RECIPIENTS_KEY,
    get_burst_idle_seconds,
    get_hours_closure_enabled,
    get_message_templates,
    get_service_duration,
    get_test_authorized_recipients,
    validate_assistant_setting,
    validate_burst_idle_seconds,
    validate_message_templates,
    validate_test_authorized_recipients,
)


class FakeSession:
    def __init__(self, value=None):
        self.value = value

    def get(self, model, key):
        if self.value is not None:
            return type("Setting", (), {"value": self.value})()
        return None


def test_get_service_duration_returns_mapped_value():
    assert get_service_duration(FakeSession({"Caldera": 90}), "Caldera") == 90


def test_get_service_duration_defaults_for_unknown_and_empty_service():
    session = FakeSession({"Caldera": 90})
    assert get_service_duration(session, "Calefont") == 60
    assert get_service_duration(session, None) == 60
    assert get_service_duration(session, "") == 60


def test_get_service_duration_normalizes_case_and_accents():
    assert get_service_duration(FakeSession({"Calefón": 45}), "  CALEFON ") == 45


def test_get_service_duration_rejects_malformed_values():
    for value in ("45", 0, -1, True):
        assert get_service_duration(FakeSession({"Caldera": value}), "Caldera") == 60


def test_get_service_duration_empty_map_defaults():
    assert get_service_duration(FakeSession({}), "Caldera") == 60


def test_clarification_default_does_not_invent_a_menu():
    clarification = MESSAGE_DEFAULTS["clarification"].lower()

    assert "menú" not in clarification
    assert "elige una opción" not in clarification


def test_get_message_templates_returns_empty_for_unset_or_non_list():
    assert get_message_templates(FakeSession()) == []
    assert get_message_templates(FakeSession({"invalid": "stored value"})) == []


@pytest.mark.parametrize(
    "templates",
    [
        [],
        [{"id": "visit-confirmation", "text": "Hola {{nombre}}, visita {{visita}}"}],
    ],
)
def test_validate_message_templates_accepts_valid_lists(templates):
    assert validate_message_templates(templates) is templates


@pytest.mark.parametrize(
    "templates",
    [
        None,
        ["not a template"],
        [{"text": "Hola"}],
        [{"id": "  ", "text": "Hola"}],
        [{"id": "greeting"}],
        [{"id": "greeting", "text": "  "}],
        [
            {"id": "greeting", "text": "Hola"},
            {"id": "greeting", "text": "Hola de nuevo"},
        ],
        [{"id": "greeting", "text": "Hola {{unknown_slot}}"}],
    ],
)
def test_validate_message_templates_rejects_invalid_lists(templates):
    with pytest.raises(ValueError):
        validate_message_templates(templates)


def test_smalltalk_default_matches_the_approved_copy_byte_for_byte():
    assert MESSAGE_DEFAULTS["smalltalk"] == "Con gusto. ¿En qué más te puedo ayudar?"


def test_greeting_defaults_match_the_approved_variants_byte_for_byte():
    assert MESSAGE_DEFAULTS["greeting"] == "Hola, soy Max, el asistente virtual de Lumat. ¿Con quién tengo el gusto? Cuéntame en qué te puedo ayudar."
    assert MESSAGE_DEFAULTS["greeting_name"] == "Hola, {{nombre}}. Soy Max, el asistente virtual de Lumat. ¿En qué te puedo ayudar?"
    assert MESSAGE_DEFAULTS["greeting_short"] == "Hola, soy Max, de Lumat. ¿Con quién tengo el gusto? Ya te ayudo con eso."
    assert MESSAGE_DEFAULTS["greeting_short_name"] == "Hola, {{nombre}}. Soy Max, de Lumat. Ya te ayudo con eso."


def test_assistant_writable_settings_is_the_curated_allowlist():
    assert ASSISTANT_WRITABLE_SETTINGS == frozenset({
        "tone.style",
        "messages.greeting",
        "messages.greeting_short",
        "messages.greeting_name",
        "messages.greeting_short_name",
        "messages.smalltalk",
        "messages.farewell",
        "messages.clarification",
        "messages.cannot_answer",
        "messages.out_of_hours",
        "hours.timezone",
        "hours.schedule",
        "scope_rules",
        "chat.conduct",
        "chat.burst_idle_seconds",
        "capture.questions",
        "messages.templates",
        "reply.texts",
        "persona.texts",
        "emergency.keywords",
        "emergency.protocol",
        "coverage.communes",
        "booking.service_durations",
        "booking.lead_minutes",
        "tarifa.precios",
        "cost.conversation_limit",
        "cost.daily_limit",
    })


@pytest.mark.parametrize(
    "key,value",
    [
        ("tone.style", "formal"),
        ("tone.style", "cercano"),
        ("messages.greeting", "Hola, soy Lumat."),
        ("messages.greeting_short", "Hola!"),
        ("messages.greeting_name", "Hola, {{nombre}}."),
        ("messages.greeting_short_name", "Hola, {{nombre}}."),
        ("messages.smalltalk", "Con gusto."),
        ("messages.out_of_hours", "Estamos cerrados."),
        ("hours.timezone", "America/Santiago"),
        ("hours.timezone", "UTC"),
        ("hours.schedule", []),
        ("hours.schedule", [{"days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00"}]),
        ("chat.burst_idle_seconds", 0),
        ("chat.burst_idle_seconds", 5),
        ("chat.burst_idle_seconds", 15.0),
    ],
)
def test_validate_assistant_setting_accepts_valid_values(key, value):
    validate_assistant_setting(key, value)


@pytest.mark.parametrize(
    "key,value",
    [
        ("tone.style", "sarcastico"),
        ("tone.style", 3),
        ("messages.greeting", ""),
        ("messages.greeting", "   "),
        ("messages.greeting", 123),
        ("messages.greeting_name", "Hola, {{otro}}."),
        ("messages.cannot_answer", "Hola, {{nombre}}."),
        ("hours.timezone", "Marte/Crater"),
        ("hours.timezone", ""),
        ("hours.schedule", "not-a-list"),
        ("hours.schedule", [{"days": [1], "open": "18:00", "close": "09:00"}]),
        ("hours.schedule", [{"days": [9], "open": "09:00", "close": "18:00"}]),
        ("hours.schedule", [{"days": [1], "open": "9:00", "close": "18:00"}]),
        ("hours.schedule", [{"days": [1, 1], "open": "09:00", "close": "18:00"}]),
        (
            "hours.schedule",
            [
                {"days": [1], "open": "09:00", "close": "18:00"},
                {"days": [1], "open": "09:00", "close": "13:00"},
            ],
        ),
        ("chat.burst_idle_seconds", -0.5),
        ("chat.burst_idle_seconds", 15.5),
        ("chat.burst_idle_seconds", True),
        ("chat.burst_idle_seconds", "5"),
    ],
)
def test_validate_assistant_setting_rejects_invalid_values(key, value):
    with pytest.raises(ValueError):
        validate_assistant_setting(key, value)


def test_hours_closure_enabled_defaults_to_false_and_reads_stored_boolean():
    assert SETTINGS_DEFAULTS["hours.closure_enabled"] is False
    assert get_hours_closure_enabled(FakeSession()) is False
    assert get_hours_closure_enabled(FakeSession(True)) is True


def test_burst_idle_seconds_default_is_five_seconds():
    assert BURST_IDLE_SECONDS_DEFAULT == 5.0
    assert SETTINGS_DEFAULTS[BURST_IDLE_SECONDS_KEY] == 5.0


@pytest.mark.parametrize(
    "value,expected",
    [(0, 0.0), (0.5, 0.5), (5, 5.0), (15, 15.0), (7.25, 7.25)],
)
def test_validate_burst_idle_seconds_accepts_zero_to_fifteen(value, expected):
    assert validate_burst_idle_seconds(value) == expected


@pytest.mark.parametrize(
    "value",
    [-0.1, 15.1, 20, True, "5", None, float("nan"), float("inf")],
)
def test_validate_burst_idle_seconds_rejects_out_of_range_and_non_numbers(value):
    with pytest.raises(ValueError):
        validate_burst_idle_seconds(value)


def test_get_burst_idle_seconds_prefers_the_stored_value_over_the_fallback():
    assert get_burst_idle_seconds(FakeSession(7.5), fallback=3.0) == 7.5
    assert get_burst_idle_seconds(FakeSession(), fallback=3.0) == 3.0
    assert get_burst_idle_seconds(FakeSession()) == 5.0
    assert get_burst_idle_seconds(FakeSession(99), fallback=3.0) == 3.0
    assert get_burst_idle_seconds(FakeSession("lento"), fallback=3.0) == 3.0


def test_validate_assistant_setting_rejects_keys_outside_the_allowlist():
    with pytest.raises(ValueError):
        validate_assistant_setting("notify.smtp_host", "smtp.example")
    with pytest.raises(ValueError):
        validate_assistant_setting("smtp_password", "leak")


@pytest.mark.parametrize(
    "key",
    [
        "meta_pricing",
        "notify.owner_email",
        "kpi.window_days",
        "tone.style ",
        "TONE.STYLE",
    ],
)
def test_validate_assistant_setting_rejects_near_miss_and_privileged_keys(key):
    with pytest.raises(ValueError):
        validate_assistant_setting(key, 0)


def test_validate_assistant_setting_rejects_an_overlong_message():
    with pytest.raises(ValueError):
        validate_assistant_setting("messages.greeting", "x" * 2001)


def test_validate_test_authorized_recipients_normalizes_name_channel_and_recipient():
    assert TEST_AUTHORIZED_RECIPIENTS_KEY == "notify.test_authorized_recipients"
    assert validate_test_authorized_recipients([
        {"name": "  Guardia  ", "channel": "whatsapp", "recipient": " +56 9 1234 5678 "},
        {"name": "Operaciones", "channel": "email", "recipient": " Ops@Example.COM "},
        {"name": "Alertas", "channel": "email", "recipient": " Ops+Alerts@Sub.Example.COM "},
    ]) == [
        {"name": "Guardia", "channel": "whatsapp", "recipient": "+56912345678"},
        {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"},
        {"name": "Alertas", "channel": "email", "recipient": "ops+alerts@sub.example.com"},
    ]


def test_validate_test_authorized_recipients_accepts_empty_list():
    assert validate_test_authorized_recipients([]) == []


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        "not-a-list",
        ["not-an-object"],
        [{"name": "   ", "channel": "whatsapp", "recipient": "+56912345678"}],
        [{"channel": "whatsapp", "recipient": "+56912345678"}],
        [{"name": "A", "channel": "whatsapp", "recipient": "+56912345678", "extra": 1}],
        [{"name": "A", "channel": "sms", "recipient": "+56912345678"}],
        [{"name": "A", "channel": "whatsapp", "recipient": "abc"}],
        [{"name": "A", "channel": "email", "recipient": "not-an-email"}],
        [{"name": "A", "channel": "email", "recipient": "a@b..c"}],
        [
            {"name": "A", "channel": "whatsapp", "recipient": "+56912345678"},
            {"name": "B", "channel": "whatsapp", "recipient": "+56 9 1234 5678"},
        ],
        [
            {"name": "A", "channel": "email", "recipient": "ops@example.com"},
            {"name": "B", "channel": "email", "recipient": " OPS@Example.COM "},
        ],
    ],
)
def test_validate_test_authorized_recipients_rejects_invalid_and_duplicate_entries(value):
    with pytest.raises(ValueError):
        validate_test_authorized_recipients(value)


def test_get_test_authorized_recipients_reads_stored_list_and_fails_closed_when_malformed():
    stored = [{"name": "Ops", "channel": "email", "recipient": "ops@example.com"}]
    assert get_test_authorized_recipients(FakeSession(stored)) == stored
    assert get_test_authorized_recipients(FakeSession({"bad": "shape"})) == []
    assert get_test_authorized_recipients(FakeSession()) == []
