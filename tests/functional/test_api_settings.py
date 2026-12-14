"""Settings GET/POST contracts for fixed message defaults, option catalogs and S5."""

from secrets import token_hex

from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, Settings
from app.services import settings as settings_service

# Throwaway credential for the disposable test database: generated per run so the file
# never carries a literal that a secret scanner has to judge.
_ADMIN_PASSWORD = token_hex(16)


def _login(client, make_user):
    make_user("adm", _ADMIN_PASSWORD, role="admin")
    response = client.post(
        "/panel/api/login",
        json={"username": "adm", "password": _ADMIN_PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text


def _audit_entries(action: str) -> list[AuditLog]:
    with SessionLocal() as session:
        return list(session.scalars(select(AuditLog).where(AuditLog.action == action)))


def test_settings_get_exposes_every_fixed_message_default_and_option_catalog(client, make_user):
    _login(client, make_user)

    response = client.get("/panel/api/settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["messages"] == settings_service.MESSAGE_DEFAULTS
    assert "smalltalk" in payload["messages"]
    assert payload["options"]["tones"] == list(settings_service.TONE_STYLES)
    assert payload["options"]["tarifa_labels"] == settings_service.TARIFA_LABELS


def test_settings_get_exposes_simulation_state_defaulting_off(client, make_user):
    _login(client, make_user)

    response = client.get("/panel/api/settings")

    assert response.status_code == 200
    assert response.json()["chatbot"] == {"simulation_enabled": False}


def test_admin_toggles_simulation_and_the_change_is_audited(client, make_user):
    _login(client, make_user)

    enabled = client.post("/panel/api/settings/simulation", json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["chatbot"] == {"simulation_enabled": True}

    with SessionLocal() as session:
        assert settings_service.get_simulation_enabled(session) is True
    audits = _audit_entries("settings.change")
    assert len(audits) == 1
    assert audits[0].actor == "adm"
    assert audits[0].entity == "settings"
    assert audits[0].entity_id == settings_service.SIMULATION_ENABLED_KEY
    assert audits[0].after == {"value": True}

    assert client.get("/panel/api/settings").json()["chatbot"] == {
        "simulation_enabled": True
    }

    disabled = client.post("/panel/api/settings/simulation", json={"enabled": False})
    assert disabled.status_code == 200
    assert disabled.json()["chatbot"] == {"simulation_enabled": False}
    with SessionLocal() as session:
        assert settings_service.get_simulation_enabled(session) is False
    assert len(_audit_entries("settings.change")) == 2


def test_simulation_toggle_requires_an_admin(client, make_user):
    password = token_hex(16)
    make_user("oper", password, role="operador")
    login = client.post(
        "/panel/api/login",
        json={"username": "oper", "password": password},
        follow_redirects=False,
    )
    assert login.status_code == 200, login.text

    response = client.post("/panel/api/settings/simulation", json={"enabled": True})

    assert response.status_code == 403
    with SessionLocal() as session:
        assert settings_service.get_simulation_enabled(session) is False
    assert _audit_entries("settings.change") == []


def test_simulation_toggle_rejects_a_non_boolean_body(client, make_user):
    _login(client, make_user)

    for body in (
        {"enabled": "true"},
        {"enabled": 1},
        {"enabled": 0},
        {"enabled": None},
        {},
    ):
        response = client.post("/panel/api/settings/simulation", json=body)

        assert response.status_code == 400, body
        assert response.headers["content-type"].startswith("application/json")

    assert not any(
        audit.entity_id == settings_service.SIMULATION_ENABLED_KEY
        for audit in _audit_entries("settings.change")
    )
    with SessionLocal() as session:
        assert session.get(Settings, settings_service.SIMULATION_ENABLED_KEY) is None
