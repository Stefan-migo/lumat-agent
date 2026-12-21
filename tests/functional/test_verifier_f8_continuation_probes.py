"""Verifier regression probes for F8 continuation (T11/F2.1 S1, T12/F2.3 S21)."""

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    AuditLog, AutomationInstallation, DomainEvent, NotificationAttempt,
    NotificationOperation, Settings,
)
from app.services import automation, automation_installations, recipes, settings
from app.services.automation import evaluate_event
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers

AUTH = "/panel/api/notification-operations/authorized-recipients"
SEND = "/panel/api/notification-operations/test"
INSTALL = "/panel/api/automation-installations"


def _login(client, make_user, name):
    make_user(name, "pass-123", role="admin")
    assert client.post("/panel/api/login", json={"username": name, "password": "pass-123"}).status_code == 200


def test_email_validation_contract_exact_errors_and_bounds():
    valid = {
        "ops@example.com": "ops@example.com",
        " Ops@Example.COM ": "ops@example.com",
        "ops+alerts@sub.example.com": "ops+alerts@sub.example.com",
        "Team@my-team.example.com": "team@my-team.example.com",
        "a" * 64 + "@example.com": "a" * 64 + "@example.com",
    }
    for raw, expected in valid.items():
        assert recipes.normalize_recipient_list("email", [raw]) == [expected]
        assert settings.normalize_test_recipient("email", raw) == expected
    assert recipes.normalize_recipient_list("email", ["Ops@Example.com", " ops@example.com "]) == ["ops@example.com"]
    invalid = [
        "", "a@b..c", ".a@example.com", "a.@example.com", "a..b@example.com",
        "a@.example.com", "a@example.com.", "a@-example.com", "a@example-.com",
        "a@b.c", "a@b", "a@@b.com", "a@b@c.com", "a" * 65 + "@example.com",
        "a@" + "b" * 64 + ".com", "a" * 64 + "@" + "a" * 63 + "." + "b" * 63 + "." + "c" * 58 + ".com",
    ]
    for raw in invalid:
        with pytest.raises(ValueError) as exc:
            recipes.normalize_recipient_list("email", [raw])
        assert str(exc.value) == "parameter recipient_emails[0] is not a valid email address"
    with pytest.raises(ValueError) as exc:
        recipes.normalize_recipient_list("email", ["ok@example.com", "a@b..c"])
    assert str(exc.value) == "parameter recipient_emails[1] is not a valid email address"


def test_api_rejects_malformed_email_without_side_effects_and_legacy_fails_closed(client, make_user):
    _login(client, make_user, "probe-admin")
    bad = "a@b..c"
    r = client.post(INSTALL, json={"recipe_id": "case_new_request", "parameters": {
        "channel": "email", "recipient_emails": ["ok@example.com", bad]}})
    assert r.status_code == 422
    assert r.json()["detail"] == "parameter recipient_emails[1] is not a valid email address"
    r = client.put(AUTH, json={"recipients": [{"name": "A", "channel": "email", "recipient": bad}]})
    assert r.status_code == 422
    assert r.json()["detail"] == (
        "test authorized recipients[0].recipient is invalid for email: "
        "parameter recipient_emails[0] is not a valid email address")
    with SessionLocal() as session:
        assert session.query(AutomationInstallation).count() == 0
        assert session.query(AuditLog).filter(AuditLog.action.in_(
            ["automation.installation.create", "settings.change"])).count() == 0
        legacy = [{"name": "Legacy", "channel": "email", "recipient": bad}]
        session.add(Settings(key="notify.test_authorized_recipients", value=legacy))
        session.commit()
        row = session.get(Settings, "notify.test_authorized_recipients")
        value_before, updated_before = row.value, row.updated_at
    assert client.get(AUTH).json() == {"recipients": []}
    with SessionLocal() as session:
        row = session.get(Settings, "notify.test_authorized_recipients")
        assert row.value == value_before and row.updated_at == updated_before
        assert session.query(AuditLog).filter_by(action="settings.change").count() == 0
        assert automation.resolve_recipients(
            session, recipient_target="admin", channel="email", payload={},
            parameters={"channel": "email", "recipient_emails": [bad]}) == []
    sent = client.post(SEND, json={"channel": "email", "recipient": bad, "message": "hola"})
    assert sent.status_code == 422
    with SessionLocal() as session:
        assert session.query(NotificationOperation).count() == 0
        assert session.query(NotificationAttempt).count() == 0
    saved = client.put(AUTH, json={"recipients": [{"name": "Ops", "channel": "email", "recipient": "Ops@Example.COM"}]})
    assert saved.status_code == 200
    assert saved.json() == {"recipients": [{"name": "Ops", "channel": "email", "recipient": "ops@example.com"}]}


def test_mid_period_summary_recipient_semantics(migrated_db):
    day1 = datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc)
    day2 = day1 + timedelta(days=1)

    def rows(session, day):
        prefix = f"schedule:admin_daily_summary:{day}"
        return session.execute(
            select(NotificationOperation.recipient, DomainEvent.dedupe_key)
            .join(DomainEvent, NotificationOperation.event_id == DomainEvent.id)
            .where(DomainEvent.dedupe_key.startswith(prefix))).all()

    def tick(session, moment):
        evaluate_time_triggers(session, moment)
        for event in session.scalars(select(DomainEvent).where(
                DomainEvent.event_type == "admin.daily_summary_due").order_by(DomainEvent.id)).all():
            evaluate_event(session, event)
        session.flush()

    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        inst = automation_installations.install(session, "admin_daily_summary", {
            "channel": "email", "time": "11:00",
            "recipient_emails": ["x@team.example", "y@team.example"]}, actor="admin")
        automation_installations.set_enabled(session, inst, True, actor="admin")
        inst.activated_at = day1 - timedelta(days=2)
        session.flush()
        tick(session, day1)
        automation_installations.update_parameters(session, inst, {
            "channel": "email", "time": "11:00",
            "recipient_emails": ["y@team.example", "z@team.example"]}, actor="admin")
        session.flush()
        tick(session, day1)
        day1_rows = rows(session, "2026-11-03")
        counts = Counter(r for r, _ in day1_rows)
        assert counts == {"x@team.example": 1, "y@team.example": 1, "z@team.example": 1}
        automation_installations.update_parameters(session, inst, {
            "channel": "email", "time": "11:00",
            "recipient_emails": ["z@team.example", "w@team.example"]}, actor="admin")
        session.flush()
        tick(session, day2)
        assert rows(session, "2026-11-03") == day1_rows
        assert dict(Counter(r for r, _ in rows(session, "2026-11-04"))) == {
            "z@team.example": 1, "w@team.example": 1}
        session.commit()
