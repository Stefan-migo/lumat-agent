"""Unit tests for shared contact normalization and global notification recipients (T1)."""

import pytest

from app.services import notification_recipients, recipient_contacts, recipes, settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" +56 9 1234 5678 ", "+56912345678"),
        ("912345678", "+56912345678"),
        ("56912345678", "+56912345678"),
        ("+56912345678", "+56912345678"),
        ("+1 555 000 0000", "+15550000000"),
        ("+56-9-8765-4321", "+56987654321"),
    ],
)
def test_whatsapp_phone_normalization_matches_recipe_rules(raw, expected):
    assert recipient_contacts.normalize_contact("whatsapp", raw) == expected
    assert settings.normalize_test_recipient("whatsapp", raw) == expected
    assert recipes.normalize_recipient_list("whatsapp", [raw]) == [expected]


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "abc",
        "+56 9 1234",
        "12345",
        "1234567890",
        "+569123456789",
        "+56 9 abc 5678",
        123456789,
    ],
)
def test_whatsapp_phone_rejects_same_values_as_recipe_rules(raw):
    with pytest.raises(ValueError) as contact_error:
        recipient_contacts.normalize_contact("whatsapp", raw)
    with pytest.raises(ValueError) as settings_error:
        settings.normalize_test_recipient("whatsapp", raw)
    with pytest.raises(ValueError) as recipe_error:
        recipes.normalize_recipient_list("whatsapp", [raw])
    assert str(settings_error.value) == str(recipe_error.value)
    assert isinstance(contact_error.value, ValueError)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" Ops@Example.COM ", "ops@example.com"),
        ("ops+alerts@sub.example.com", "ops+alerts@sub.example.com"),
        ("Team@my-team.example.com", "team@my-team.example.com"),
        ("a" * 64 + "@example.com", "a" * 64 + "@example.com"),
    ],
)
def test_email_normalization_matches_recipe_rules(raw, expected):
    assert recipient_contacts.normalize_contact("email", raw) == expected
    assert settings.normalize_test_recipient("email", raw) == expected
    assert recipes.normalize_recipient_list("email", [raw]) == [expected]


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-an-email",
        "a@b..c",
        ".a@example.com",
        "a.@example.com",
        "a..b@example.com",
        "a@.example.com",
        "a@example.com.",
        "a@-example.com",
        "a@example-.com",
        "a@b.c",
        "a@b",
        "a@@b.com",
        "a@b@c.com",
        "a" * 65 + "@example.com",
        "a@" + "b" * 64 + ".com",
        123,
    ],
)
def test_email_rejects_same_values_as_recipe_rules(raw):
    with pytest.raises(ValueError) as contact_error:
        recipient_contacts.normalize_contact("email", raw)
    with pytest.raises(ValueError) as settings_error:
        settings.normalize_test_recipient("email", raw)
    with pytest.raises(ValueError) as recipe_error:
        recipes.normalize_recipient_list("email", [raw])
    assert str(settings_error.value) == str(recipe_error.value)
    assert isinstance(contact_error.value, ValueError)


def test_settings_f8_normalize_test_recipient_keeps_exact_errors_and_unsupported_channel():
    with pytest.raises(ValueError) as email_error:
        settings.normalize_test_recipient("email", "a@b..c")
    assert str(email_error.value) == "parameter recipient_emails[0] is not a valid email address"

    with pytest.raises(ValueError) as phone_error:
        settings.normalize_test_recipient("whatsapp", "abc")
    assert str(phone_error.value) == "parameter recipient_whatsapps[0] is not a valid phone number"

    with pytest.raises(ValueError) as channel_error:
        settings.normalize_test_recipient("sms", "+56912345678")
    assert str(channel_error.value) == "unsupported channel"


def test_notification_recipient_categories_are_the_four_code_constants_with_labels():
    assert notification_recipients.CATEGORY_ORDER == (
        "emergencies",
        "emergency_reminders",
        "costs",
        "operational",
    )
    assert set(notification_recipients.CATEGORY_LABELS) == set(
        notification_recipients.CATEGORY_ORDER
    )
    assert notification_recipients.CATEGORY_LABELS == {
        "emergencies": "Emergencias",
        "emergency_reminders": "Recordatorios y escalamiento de emergencias",
        "costs": "Alertas de costos",
        "operational": "Alertas operativas",
    }
