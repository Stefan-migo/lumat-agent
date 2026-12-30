"""Integration tests — vigencia resolution service (F1-E1 S1 / D7-3, D7-6, D7-8).

Covers the six D7-3 states: absence (A), reset (B), valid custom (C), invalid
or corrupt stored value (D), unknown catalog definition (E) and Settings read
failure (F). Only A and B fall back to the default; D and F never do.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models import AuditLog, Settings
from app.services import settings as settings_service
from app.services import vigencias
from app.services.vigencias import VigenciaStatus


def test_absence_is_default_not_custom():
    with SessionLocal() as session:
        resolved = vigencias.resolve_vigencia(session, "appointment_confirmation")
        assert resolved.status is VigenciaStatus.DEFAULT
        assert resolved.value == 24
        assert resolved.unit == "hours"
        assert session.get(Settings, "vigencias.appointment_confirmation") is None


def test_valid_custom_value_persists_audits_and_resolves_custom():
    with SessionLocal() as session:
        vigencias.set_vigencia(
            session, "appointment_review_request", 5, actor="adm-test"
        )
        session.commit()
        row = session.get(Settings, "vigencias.appointment_review_request")
        assert row.value == 5
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "settings.change",
                AuditLog.entity_id == "vigencias.appointment_review_request",
            )
        )
        assert audit is not None
        assert audit.actor == "adm-test"
        assert audit.before is None
        assert audit.after == {"value": 5}

        resolved = vigencias.resolve_vigencia(session, "appointment_review_request")
        assert resolved.status is VigenciaStatus.CUSTOM
        assert resolved.value == 5
        assert resolved.unit == "days"


def test_invalid_value_is_rejected_before_writing():
    with SessionLocal() as session:
        with pytest.raises(ValueError):
            vigencias.set_vigencia(session, "en_route", 13, actor="adm-test")
        session.commit()
        assert session.get(Settings, "vigencias.en_route") is None
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "settings.change")
        ).all() == []


def test_corrupt_stored_value_is_invalid_and_never_silently_defaults():
    with SessionLocal() as session:
        session.add(
            Settings(
                key="vigencias.appointment_confirmation",
                value="not-a-number",
                updated_by=None,
            )
        )
        session.commit()

        resolved = vigencias.resolve_vigencia(session, "appointment_confirmation")
        assert resolved.status is VigenciaStatus.INVALID
        assert resolved.value is None
        assert resolved.spec is not None and resolved.spec.id == "appointment_confirmation"
        assert resolved.error

        payload = {item["id"]: item for item in vigencias.list_vigencias_admin(session)}
        item = payload["appointment_confirmation"]
        assert item["status"] == "invalid"
        assert item["value"] is None
        assert item["default"] == 24
        assert item["error"]


def test_bool_and_out_of_range_stored_values_are_invalid():
    with SessionLocal() as session:
        session.add(Settings(key="vigencias.en_route", value=True, updated_by=None))
        session.add(Settings(key="vigencias.arrived", value=99, updated_by=None))
        session.commit()
        assert vigencias.resolve_vigencia(session, "en_route").status is VigenciaStatus.INVALID
        assert vigencias.resolve_vigencia(session, "arrived").status is VigenciaStatus.INVALID


def test_reset_deletes_row_and_returns_to_default_with_audit():
    with SessionLocal() as session:
        vigencias.set_vigencia(session, "appointment_cancellation", 72, actor="adm-test")
        session.commit()
        deleted = vigencias.reset_vigencia(
            session, "appointment_cancellation", actor="adm-test"
        )
        session.commit()
        assert deleted is True
        assert session.get(Settings, "vigencias.appointment_cancellation") is None
        resolved = vigencias.resolve_vigencia(session, "appointment_cancellation")
        assert resolved.status is VigenciaStatus.DEFAULT
        assert resolved.value == 48
        reset_rows = session.scalars(
            select(AuditLog).where(AuditLog.action == "settings.reset")
        ).all()
        assert len(reset_rows) == 1
        assert reset_rows[0].entity_id == "vigencias.appointment_cancellation"


def test_unknown_definition_is_state_e():
    with SessionLocal() as session:
        resolved = vigencias.resolve_vigencia(session, "not_in_catalog")
        assert resolved.status is VigenciaStatus.UNKNOWN_DEFINITION
        assert resolved.value is None
        assert resolved.spec is None


class _BrokenSession:
    def get(self, *_args, **_kwargs):
        raise RuntimeError("settings storage unavailable")


def test_settings_read_failure_is_state_f_not_default():
    resolved = vigencias.resolve_vigencia(_BrokenSession(), "arrived")
    assert resolved.status is VigenciaStatus.UNAVAILABLE
    assert resolved.value is None
    assert resolved.error

    admin_items = vigencias.list_vigencias_admin(_BrokenSession())
    assert len(admin_items) == 8
    assert {item["status"] for item in admin_items} == {"unavailable"}
    assert all(item["value"] is None for item in admin_items)


def test_atomic_section_update_validates_everything_before_writing():
    with SessionLocal() as session:
        with pytest.raises(ValueError):
            vigencias.apply_vigencia_updates(
                session,
                {"appointment_confirmation": 12, "en_route": 0},
                actor="adm-test",
            )
        session.commit()
        assert session.get(Settings, "vigencias.appointment_confirmation") is None
        assert session.get(Settings, "vigencias.en_route") is None

        vigencias.apply_vigencia_updates(
            session,
            {"appointment_confirmation": 12, "en_route": 4},
            actor="adm-test",
        )
        session.commit()
        assert session.get(Settings, "vigencias.appointment_confirmation").value == 12
        assert session.get(Settings, "vigencias.en_route").value == 4


def test_reset_all_and_specific_ids():
    with SessionLocal() as session:
        vigencias.apply_vigencia_updates(
            session,
            {"appointment_confirmation": 12, "en_route": 4},
            actor="adm-test",
        )
        session.commit()
        assert vigencias.reset_vigencias(session, ["en_route"], actor="adm-test") == 1
        session.commit()
        assert session.get(Settings, "vigencias.en_route") is None
        assert session.get(Settings, "vigencias.appointment_confirmation").value == 12
        assert vigencias.reset_vigencias(session, None, actor="adm-test") == 1
        session.commit()
        assert session.get(Settings, "vigencias.appointment_confirmation") is None


def test_contextual_engine_flag_default_and_absent_are_false():
    assert (
        settings_service.SETTINGS_DEFAULTS[
            settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY
        ]
        is False
    )
    with SessionLocal() as session:
        assert (
            session.get(Settings, settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY)
            is None
        )
        assert vigencias.is_contextual_engine_enabled(session) is False


def test_contextual_engine_flag_explicit_boolean_true_enables():
    with SessionLocal() as session:
        session.add(
            Settings(
                key=settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY,
                value=True,
                updated_by=None,
            )
        )
        session.commit()
        assert vigencias.is_contextual_engine_enabled(session) is True


@pytest.mark.parametrize(
    "stored_value",
    ["true", "1", 1, "yes", {"enabled": True}, [True]],
)
def test_contextual_engine_flag_non_boolean_values_never_enable(stored_value):
    with SessionLocal() as session:
        session.add(
            Settings(
                key=settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY,
                value=stored_value,
                updated_by=None,
            )
        )
        session.commit()
        assert vigencias.is_contextual_engine_enabled(session) is False


def test_contextual_engine_flag_read_failure_returns_false_and_warns(
    monkeypatch, caplog
):
    def broken_get_setting(*_args, **_kwargs):
        raise RuntimeError("settings storage unavailable")

    monkeypatch.setattr(settings_service, "get_setting", broken_get_setting)
    with caplog.at_level(logging.WARNING, logger="app.services.vigencias"):
        with SessionLocal() as session:
            assert vigencias.is_contextual_engine_enabled(session) is False
    warnings = [
        record for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "contextual engine flag unreadable" in message
    assert "settings storage unavailable" in message
