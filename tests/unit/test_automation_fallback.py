"""T7 unit coverage — fallback parameters and customer email backup contract.

Covers S10, S20, S21, S22 at the recipe-validation boundary.
"""

import pytest

from app.services import recipes


def test_admin_fallback_accepts_explicit_person_alternates_and_normalizes_them():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters(
        {
            "send_modality": "fallback",
            "channels": ["whatsapp", "email"],
            "primary_channel": "whatsapp",
            "recipient_whatsapps": ["+56911111111", "+56922222222"],
            "recipient_emails": ["backup@example.com"],
            "recipient_alternates": [
                {"primary": "+56 9 1111 1111", "alternate": " Person@Example.COM "},
            ],
        }
    )
    assert parameters["recipient_alternates"] == [
        {"primary": "+56911111111", "alternate": "person@example.com"}
    ]
    assert recipes.active_channels(parameters) == ["whatsapp"]


def test_admin_fallback_rejects_invalid_alternates_and_alternates_without_fallback():
    recipe = recipes.get_recipe("case_new_request")
    base = {
        "send_modality": "fallback",
        "channels": ["whatsapp", "email"],
        "primary_channel": "whatsapp",
        "recipient_whatsapps": ["+56911111111"],
        "recipient_emails": ["backup@example.com"],
    }
    with pytest.raises(ValueError, match="recipient_alternates"):
        recipe.validate_parameters(
            {**base, "recipient_alternates": [{"primary": "+56911111111", "alternate": "bad"}]}
        )
    with pytest.raises(ValueError, match="recipient_alternates"):
        recipe.validate_parameters(
            {**base, "recipient_alternates": [{"primary": "+56 9", "alternate": "a@example.com"}]}
        )
    with pytest.raises(ValueError, match="recipient_alternates"):
        recipe.validate_parameters(
            {
                **base,
                "recipient_alternates": [
                    {"primary": "+56911111111", "alternate": "a@example.com"},
                    {"primary": "56911111111", "alternate": "b@example.com"},
                ],
            }
        )
    with pytest.raises(ValueError, match="recipient_alternates"):
        recipe.validate_parameters(
            {
                "send_modality": "simultaneous",
                "channels": ["whatsapp", "email"],
                "recipient_whatsapps": ["+56911111111"],
                "recipient_emails": ["backup@example.com"],
                "recipient_alternates": [
                    {"primary": "+56911111111", "alternate": "a@example.com"}
                ],
            }
        )


@pytest.mark.parametrize(
    "recipe_id",
    ["appointment_confirmation", "appointment_cancellation", "appointment_reminder"],
)
def test_customer_backup_recipes_accept_configurable_email_backup_only(recipe_id):
    recipe = recipes.get_recipe(recipe_id)
    parameters = recipe.validate_parameters(
        {"channel": "whatsapp", "email_backup": True}
    )
    assert parameters == {"channel": "whatsapp", "email_backup": True}
    assert recipes.active_channels(parameters) == ["whatsapp"]
    assert recipe.compile_rule_fields(parameters)["channel"] == "whatsapp"
    with pytest.raises(ValueError, match="email_backup"):
        recipe.validate_parameters({"channel": "whatsapp", "email_backup": "yes"})
    # No simultaneous customer delivery channel is allowed.
    with pytest.raises(ValueError, match="channel"):
        recipe.validate_parameters(
            {
                "send_modality": "simultaneous",
                "channels": ["whatsapp", "email"],
                "email_backup": True,
            }
        )


@pytest.mark.parametrize(
    "recipe_id",
    [
        "appointment_review_request",
        "customer_maintenance",
        "appointment_followup",
        "appointment_followup_no_show",
        "appointment_no_show",
        "case_new_request",
    ],
)
def test_non_backup_recipes_reject_email_backup_configuration(recipe_id):
    recipe = recipes.get_recipe(recipe_id)
    base = {"channel": "whatsapp"}
    if recipe.recipient_target == "admin":
        base["recipient_whatsapps"] = ["+56911111111"]
    with pytest.raises(ValueError, match="email_backup"):
        recipe.validate_parameters({**base, "email_backup": True})
