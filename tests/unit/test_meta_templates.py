"""Unit coverage: Meta template binding catalog and read-only Graph fetch (S1/S7)."""

from types import SimpleNamespace

import pytest
import respx

from app.services import meta_templates


def _settings(monkeypatch, *, waba="waba-123", token="secret-template-token"):
    monkeypatch.setattr(
        meta_templates,
        "get_settings",
        lambda: SimpleNamespace(
            meta_waba_id=waba,
            meta_templates_access_token=token,
        ),
    )


def test_catalog_matches_s1_matrix():
    catalog = meta_templates.META_TEMPLATE_CATALOG
    assert list(catalog) == [
        "appointment_confirmation",
        "appointment_cancellation",
        "appointment_no_show",
        "appointment_review_request",
        "customer_maintenance",
        "appointment_reminder_24h",
        "appointment_followup",
        "appointment_followup_no_show",
        "en_route",
        "arrived",
        "appointment_rescheduled",
        "case_new_request",
        "emergency_alert",
    ]
    assert {name for name, binding in catalog.items() if binding.renderer} == {
        "appointment_confirmation",
        "appointment_cancellation",
        "appointment_no_show",
        "appointment_review_request",
        "customer_maintenance",
        "appointment_reminder_24h",
        "appointment_followup",
        "appointment_followup_no_show",
        "case_new_request",
    }
    assert catalog["appointment_confirmation"].event == "appointment.confirmation"
    assert catalog["appointment_confirmation"].setting_key == "notify.confirmation_template_name"
    assert catalog["appointment_confirmation"].consumer == "appointment_confirmation"
    assert catalog["appointment_confirmation"].parameters == ("fecha", "hora")
    assert catalog["appointment_no_show"].event == "appointment.no_show"
    assert catalog["appointment_no_show"].parameters == ("nombre", "fecha", "hora")
    assert catalog["customer_maintenance"].parameters == ("nombre",)
    assert catalog["appointment_reminder_24h"].event == "appointment.reminder.24h"
    assert catalog["appointment_reminder_24h"].parameters == ("fecha", "hora")
    assert catalog["appointment_followup"].event == "appointment.followup.completed"
    assert catalog["appointment_followup_no_show"].event == "appointment.followup.no_show"
    assert catalog["en_route"].event is None
    assert catalog["en_route"].setting_key == "notify.en_route_template_name"
    assert catalog["en_route"].consumer == "visit_actions"
    assert catalog["en_route"].parameters == ("nombre", "tecnico", "fecha", "hora")
    assert catalog["arrived"].consumer == "visit_actions"
    assert catalog["appointment_rescheduled"].event is None
    assert catalog["appointment_rescheduled"].setting_key is None
    assert catalog["appointment_rescheduled"].consumer == "retired"
    assert catalog["case_new_request"].event == "case.new_request"
    assert catalog["case_new_request"].setting_key == "notify.case_new_request_template_name"
    assert catalog["case_new_request"].parameters == ("nombre", "telefono")
    assert catalog["emergency_alert"].event is None
    assert catalog["emergency_alert"].setting_key is None
    assert catalog["emergency_alert"].consumer == "emergency"
    assert catalog["emergency_alert"].parameters == ("nombre", "telefono", "ubicacion", "contexto")


@respx.mock
def test_fetch_meta_templates_parses_components_and_variable_count(monkeypatch):
    _settings(monkeypatch)
    route = respx.get(meta_templates.templates_url("waba-123")).respond(
        json={
            "data": [
                {
                    "id": "123",
                    "name": "appointment_confirmation",
                    "status": "APPROVED",
                    "language": "es",
                    "category": "UTILITY",
                    "components": [
                        {"type": "HEADER", "format": "TEXT", "text": "Hola"},
                        {"type": "BODY", "text": "Visita el {{1}} a las {{2}}"},
                    ],
                    "rejected_reason": "NONE",
                },
                {
                    "id": "456",
                    "name": "hello_world",
                    "status": "APPROVED",
                    "language": "en_US",
                    "category": "UTILITY",
                    "components": [{"type": "BODY", "text": "Hello World"}],
                    "rejected_reason": "NONE",
                },
            ]
        }
    )

    templates = meta_templates.fetch_meta_templates()

    assert route.called
    assert route.calls[0].request.headers["authorization"] == "Bearer secret-template-token"
    assert templates == [
        {
            "name": "appointment_confirmation",
            "language": "es",
            "category": "UTILITY",
            "status": "APPROVED",
            "meta_template_id": "123",
            "rejected_reason": None,
            "header": "Hola",
            "body": "Visita el {{1}} a las {{2}}",
            "variable_count": 2,
        },
        {
            "name": "hello_world",
            "language": "en_US",
            "category": "UTILITY",
            "status": "APPROVED",
            "meta_template_id": "456",
            "rejected_reason": None,
            "header": None,
            "body": "Hello World",
            "variable_count": 0,
        },
    ]


@pytest.mark.parametrize(
    ("waba", "token"),
    [(None, "secret-template-token"), ("waba-123", None), ("", "secret-template-token")],
)
def test_fetch_meta_templates_requires_credentials(monkeypatch, waba, token):
    _settings(monkeypatch, waba=waba, token=token)
    with pytest.raises(meta_templates.MetaTemplatesError, match="META_WABA_ID"):
        meta_templates.fetch_meta_templates()


@respx.mock
def test_fetch_meta_templates_scrubs_token_from_http_error(monkeypatch):
    _settings(monkeypatch)
    respx.get(meta_templates.templates_url("waba-123")).respond(
        401, json={"error": {"message": "Invalid token secret-template-token"}}
    )

    with pytest.raises(meta_templates.MetaTemplatesError) as excinfo:
        meta_templates.fetch_meta_templates()

    message = str(excinfo.value)
    assert "401" in message
    assert "secret-template-token" not in message
    assert "***" in message
