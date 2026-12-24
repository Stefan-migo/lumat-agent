"""T5 unit coverage — recipe-level global recipient inheritance (S18)."""

import pytest

from app.services import recipes


def test_admin_recipe_declares_compatible_global_categories_and_parses_global_mode():
    recipe = recipes.get_recipe("case_new_request")
    assert recipe is not None
    assert recipe.recipient_target == "admin"
    assert recipe.global_recipient_categories == frozenset({"operational"})
    source_param = next(
        parameter for parameter in recipe.parameters
        if parameter.type == "recipient_source"
    )
    category_param = next(
        parameter for parameter in recipe.parameters
        if parameter.type == "recipient_category"
    )
    assert (source_param.key, source_param.default) == ("recipient_source", "own")
    assert category_param.key == "recipient_category"

    parameters = recipe.validate_parameters({
        "channel": "whatsapp",
        "recipient_source": "global",
        "recipient_category": "operational",
    })
    assert parameters == {
        "channel": "whatsapp",
        "recipient_source": "global",
        "recipient_category": "operational",
    }
    fields = recipe.compile_rule_fields(parameters)
    assert fields["event_type"] == "case.created"
    assert fields["channel"] == "whatsapp"
    assert fields["recipient_target"] == "admin"


def test_admin_recipe_rejects_incompatible_or_incomplete_global_configuration():
    recipe = recipes.get_recipe("case_new_request")
    with pytest.raises(ValueError, match="recipient_category"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "emergencies",
        })
    with pytest.raises(ValueError, match="recipient_category"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "global",
        })
    with pytest.raises(ValueError, match="recipient_source"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_category": "operational",
        })
    with pytest.raises(ValueError, match="recipient_source"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "inherited",
            "recipient_category": "operational",
        })
    with pytest.raises(ValueError, match="recipient"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "operational",
            "recipient_whatsapps": ["+56912345678"],
        })
    with pytest.raises(ValueError, match="recipient"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "own",
            "recipient_category": "operational",
            "recipient_whatsapps": ["+56912345678"],
        })
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "own",
        })


def test_default_own_configuration_without_source_keeps_existing_shape():
    recipe = recipes.get_recipe("case_new_request")
    assert recipe.validate_parameters({
        "channel": "whatsapp",
        "recipient_whatsapps": ["+56912345678"],
    }) == {
        "channel": "whatsapp",
        "recipient_whatsapps": ["+56912345678"],
    }
    assert recipe.validate_parameters({
        "channel": "email",
        "recipient_emails": ["ops@example.com"],
        "recipient_source": "own",
    }) == {
        "channel": "email",
        "recipient_emails": ["ops@example.com"],
        "recipient_source": "own",
    }


def test_customer_recipe_cannot_inherit_internal_recipients():
    recipe = recipes.get_recipe("appointment_confirmation")
    assert all(
        parameter.type not in {"recipient_source", "recipient_category"}
        for parameter in recipe.parameters
    )
    with pytest.raises(ValueError, match="recipient"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "operational",
        })
    with pytest.raises(ValueError, match="recipient"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_category": "operational",
        })
