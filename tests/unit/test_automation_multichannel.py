"""T6 unit coverage — multi-channel recipe parameters (S7, S8, S9, S23)."""

import pytest

from app.services import recipes


def test_catalog_declares_supported_channels_and_customer_recipes_stay_whatsapp_only():
    customer = recipes.get_recipe("appointment_confirmation")
    internal = recipes.get_recipe("case_new_request")
    assert customer is not None and internal is not None
    assert customer.channel_allowed == frozenset({"whatsapp"})
    assert internal.channel_allowed == frozenset({"whatsapp", "email"})
    with pytest.raises(ValueError, match="channel"):
        customer.validate_parameters({
            "send_modality": "simultaneous",
            "channels": ["whatsapp", "email"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="unsupported channel"):
        customer.validate_parameters({
            "channel": "email",
        })


def test_simultaneous_parameters_keep_independent_recipients_per_channel():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "send_modality": "simultaneous",
        "channels": ["whatsapp", "email"],
        "recipient_whatsapps": ["+56 9 1234 5678", "56912345678"],
        "recipient_emails": [" Ops@Example.COM ", "team@example.com"],
    })
    assert parameters == {
        "send_modality": "simultaneous",
        "channels": ["whatsapp", "email"],
        "recipient_whatsapps": ["+56912345678"],
        "recipient_emails": ["ops@example.com", "team@example.com"],
    }
    assert recipes.configured_channels(parameters) == ["whatsapp", "email"]
    assert recipes.active_channels(parameters) == ["whatsapp", "email"]
    assert recipes.parameters_send_modality(parameters) == "simultaneous"
    assert recipes.recipe_rule_channel(parameters) == "whatsapp"
    fields = recipe.compile_rule_fields(parameters)
    assert fields["channel"] == "whatsapp"


def test_each_enabled_channel_requires_its_own_recipient_configuration():
    recipe = recipes.get_recipe("case_new_request")
    with pytest.raises(ValueError, match="recipient_emails"):
        recipe.validate_parameters({
            "send_modality": "simultaneous",
            "channels": ["whatsapp", "email"],
            "recipient_whatsapps": ["+56912345678"],
        })
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({
            "send_modality": "simultaneous",
            "channels": ["whatsapp", "email"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="recipient_emails"):
        recipe.validate_parameters({
            "send_modality": "single",
            "channels": ["whatsapp"],
            "recipient_whatsapps": ["+56912345678"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="unsupported channel"):
        recipe.validate_parameters({
            "send_modality": "single",
            "channels": ["sms"],
            "recipient_whatsapps": ["+56912345678"],
        })
    with pytest.raises(ValueError, match="channel"):
        recipe.validate_parameters({
            "send_modality": "simultaneous",
            "channels": [],
            "recipient_whatsapps": ["+56912345678"],
        })


def test_single_channel_uses_the_legacy_shape_when_no_multichannel_fields_are_sent():
    recipe = recipes.get_recipe("case_new_request")
    legacy = {
        "channel": "whatsapp",
        "recipient_whatsapps": ["+56912345678"],
    }
    assert recipe.validate_parameters(legacy) == legacy
    assert recipes.configured_channels(legacy) == ["whatsapp"]
    assert recipes.active_channels(legacy) == ["whatsapp"]
    assert recipes.parameters_send_modality(legacy) == "single"


def test_fallback_stores_modality_and_primary_and_only_primary_is_active_in_t6():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "send_modality": "fallback",
        "channels": ["whatsapp", "email"],
        "primary_channel": "email",
        "recipient_whatsapps": ["+56912345678"],
        "recipient_emails": ["ops@example.com"],
    })
    assert parameters == {
        "send_modality": "fallback",
        "channels": ["whatsapp", "email"],
        "primary_channel": "email",
        "recipient_whatsapps": ["+56912345678"],
        "recipient_emails": ["ops@example.com"],
    }
    assert recipes.parameters_send_modality(parameters) == "fallback"
    assert recipes.configured_channels(parameters) == ["whatsapp", "email"]
    assert recipes.active_channels(parameters) == ["email"]
    assert recipes.recipe_rule_channel(parameters) == "email"
    assert recipe.compile_rule_fields(parameters)["channel"] == "email"
    with pytest.raises(ValueError, match="primary_channel"):
        recipe.validate_parameters({
            "send_modality": "fallback",
            "channels": ["whatsapp", "email"],
            "recipient_whatsapps": ["+56912345678"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="primary_channel"):
        recipe.validate_parameters({
            "send_modality": "fallback",
            "channels": ["whatsapp", "email"],
            "primary_channel": "sms",
            "recipient_whatsapps": ["+56912345678"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="fallback"):
        recipe.validate_parameters({
            "send_modality": "fallback",
            "channels": ["email"],
            "primary_channel": "email",
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="modality"):
        recipe.validate_parameters({
            "send_modality": "backup",
            "channels": ["email"],
            "recipient_emails": ["ops@example.com"],
        })


def test_multichannel_global_inheritance_keeps_supported_category_validation():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "send_modality": "simultaneous",
        "channels": ["whatsapp", "email"],
        "recipient_source": "global",
        "recipient_category": "operational",
    })
    assert parameters == {
        "send_modality": "simultaneous",
        "channels": ["whatsapp", "email"],
        "recipient_source": "global",
        "recipient_category": "operational",
    }
    with pytest.raises(ValueError, match="recipient"):
        recipe.validate_parameters({
            "send_modality": "simultaneous",
            "channels": ["whatsapp", "email"],
            "recipient_source": "global",
            "recipient_category": "operational",
            "recipient_whatsapps": ["+56912345678"],
        })
