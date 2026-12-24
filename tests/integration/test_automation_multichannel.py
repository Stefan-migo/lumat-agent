"""T6 integration coverage — multi-channel automation engine (S7, S8, S9, S15, S23)."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select
from _testdb import admin_database_url

from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    NotificationOperation,
    NotificationTemplateVersion,
)
from app.services import notifications, notify, recipes
from app.services.automation import evaluate_event
from app.services.automation_installations import (
    cancellation_counts,
    install,
    set_enabled,
    uninstall,
    update_parameters,
)
from app.services.events import publish_event
from app.services.notification_recipients import (
    CATEGORY_OPERATIONAL,
    create_recipient,
)
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers


@pytest.fixture(autouse=True)
def _clean_notification_recipients(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute("TRUNCATE notification_recipients RESTART IDENTITY CASCADE")
    yield


def _rule(session, installation_id):
    return session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation_id)
    )


def _operations(session):
    return session.scalars(
        select(NotificationOperation).order_by(NotificationOperation.id)
    ).all()


def _approved_template(session, event="case.new_request", *, approved=True, version=1):
    template = NotificationTemplateVersion(
        event=event,
        channel="whatsapp",
        locale="es",
        version=version,
        content="Template",
        required_variables=[],
        approved=approved,
        smtp_allowed=True,
        created_by="test",
    )
    session.add(template)
    session.flush()
    return template


def _event(session, key, *, event_type="case.created", entity_id="multi-case", payload=None):
    return publish_event(
        session,
        event_type=event_type,
        entity_type="case",
        entity_id=entity_id,
        payload=payload or {},
        dedupe_key=key,
    )


def _enable(session, recipe_id, parameters):
    installation = install(session, recipe_id, parameters, actor="admin")
    set_enabled(session, installation, True, actor="admin")
    return installation


def _long_email(length: int, *, marker: str = "one") -> str:
    local = "a" * 64
    tld = ".cl"
    remaining = length - len(local) - 1 - len(tld)
    labels: list[str] = []
    while remaining > 63:
        labels.append("b" * 63)
        remaining -= 64
    labels.append("z" * (remaining - len(marker)) + marker)
    email = f"{local}@{'.'.join(labels)}{tld}"
    assert len(email) == length
    return email


def _simultaneous_parameters(whatsapps, emails):
    return {
        "send_modality": "simultaneous",
        "channels": ["whatsapp", "email"],
        "recipient_whatsapps": list(whatsapps),
        "recipient_emails": list(emails),
    }


def test_legacy_single_channel_with_several_recipients_keeps_its_behaviour():
    with SessionLocal() as session:
        installation = _enable(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911111111", "+56922222222"]},
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:legacy-single")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()

        operations = _operations(session)
        assert [(operation.channel, operation.recipient) for operation in operations] == [
            ("whatsapp", "+56911111111"),
            ("whatsapp", "+56922222222"),
        ]
        assert [operation.idempotency_key for operation in operations] == [
            f"automation:{rule.id}:event:{event.id}:whatsapp:+56911111111",
            f"automation:{rule.id}:event:{event.id}:whatsapp:+56922222222",
        ]
        assert len({operation.idempotency_key for operation in operations}) == 2
        session.commit()


def test_simultaneous_channels_fan_out_one_independent_operation_per_channel_and_recipient():
    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(
                ["+56911111111", "+56933333333"],
                ["ops@example.com", "super@example.com"],
            ),
        )
        assert installation.send_modality == "simultaneous"
        assert installation.primary_channel is None
        rule = _rule(session, installation.id)
        event = _event(session, "t6:simultaneous")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()

        operations = _operations(session)
        assert sorted((operation.channel, operation.recipient) for operation in operations) == [
            ("email", "ops@example.com"),
            ("email", "super@example.com"),
            ("whatsapp", "+56911111111"),
            ("whatsapp", "+56933333333"),
        ]
        expected_keys = {
            f"automation:{rule.id}:event:{event.id}:{channel}:{recipient}"
            for channel, recipient in (
                ("whatsapp", "+56911111111"),
                ("whatsapp", "+56933333333"),
                ("email", "ops@example.com"),
                ("email", "super@example.com"),
            )
        }
        assert {operation.idempotency_key for operation in operations} == expected_keys
        executions = session.scalars(
            select(AutomationExecution).order_by(AutomationExecution.id)
        ).all()
        assert {execution.execution_key for execution in executions} == expected_keys
        assert len({execution.operation_id for execution in executions}) == 4
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "automation.evaluated")
        ).all()
        assert {audit.after["channel"] for audit in audits} == {"whatsapp", "email"}

        # Re-evaluating the same event never duplicates any pair.
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 4
        session.commit()


def test_same_person_on_both_channels_gets_one_operation_per_channel():
    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(["+56911111111"], ["ana@example.com"]),
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:same-person")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert [(operation.channel, operation.recipient) for operation in operations] == [
            ("whatsapp", "+56911111111"),
            ("email", "ana@example.com"),
        ]
        assert len({operation.idempotency_key for operation in operations}) == 2
        session.commit()


def test_partial_failure_on_one_channel_never_duplicates_the_successful_channel(
    migrated_db, monkeypatch
):
    rendered: list[str] = []
    emails: list[str] = []
    fail_email = {"enabled": True}

    def fake_template(phone, params, *, template_name=None):
        rendered.append(phone)
        return f"wamid:{phone}"

    def fake_email(session, recipient, subject, body, **kwargs):
        if fail_email["enabled"]:
            raise RuntimeError("smtp down")
        emails.append(recipient)
        return "smtp:ok"

    monkeypatch.setattr(notify, "send_template", fake_template)
    monkeypatch.setattr(notify, "send_email", fake_email)
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        lambda session, operation: fake_template(
            operation.recipient, [], template_name="case_new_request"
        ),
    )

    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:partial-failure")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = {
            operation.channel: operation for operation in _operations(session)
        }
        whatsapp_id = operations["whatsapp"].id
        email_id = operations["email"].id
        rule_id = rule.id
        installation_id = installation.id
        event_id = event.id
        due_at = max(operation.next_attempt_at for operation in operations.values())
        session.commit()

    with SessionLocal() as session:
        assert notifications.process_operation(
            session, whatsapp_id, now=due_at + timedelta(seconds=1)
        ) is True
        assert notifications.process_operation(
            session, email_id, now=due_at + timedelta(seconds=1)
        ) is False
        session.commit()

    with SessionLocal() as session:
        whatsapp = session.get(NotificationOperation, whatsapp_id)
        email = session.get(NotificationOperation, email_id)
        assert (whatsapp.status, whatsapp.attempts) == ("sent", 1)
        assert (email.status, email.attempts) == ("retryable", 1)
        assert rendered == ["+56911111111"]
        retry_at = email.next_attempt_at

    fail_email["enabled"] = False
    with SessionLocal() as session:
        assert notifications.process_operation(session, email_id, now=retry_at) is True
        session.commit()

    with SessionLocal() as session:
        whatsapp = session.get(NotificationOperation, whatsapp_id)
        email = session.get(NotificationOperation, email_id)
        assert (whatsapp.status, whatsapp.attempts) == ("sent", 1)
        assert (email.status, email.attempts) == ("sent", 2)
        assert rendered == ["+56911111111"]
        assert emails == ["ops@example.com"]
        # Grouped traceability: both operations stay tied to the same event and
        # installation while their delivery states are independent.
        assert whatsapp.event_id == email.event_id == event_id
        executions = session.scalars(
            select(AutomationExecution).where(
                AutomationExecution.operation_id.in_([whatsapp_id, email_id])
            )
        ).all()
        assert {execution.rule_id for execution in executions} == {rule_id}
        assert {execution.event_id for execution in executions} == {event_id}
        assert session.get(AutomationRule, rule_id).installation_id == installation_id


def test_legacy_execution_key_counts_as_served_for_its_active_channel_without_rewriting_history():
    with SessionLocal() as session:
        installation = _enable(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911111111", "+56922222222"]},
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:legacy-history")
        legacy_key = f"automation:{rule.id}:event:{event.id}:+56911111111"
        legacy_operation = notifications.create_operation(
            session,
            recipient="+56911111111",
            channel="whatsapp",
            content="Legacy delivered",
            source_entity="case",
            source_id=event.entity_id,
            idempotency_key=legacy_key,
            event_id=event.id,
            status="sent",
        )
        legacy_execution = AutomationExecution(
            rule_id=rule.id,
            event_id=event.id,
            execution_key=legacy_key,
            outcome="enqueued",
            reason="matched",
            operation_id=legacy_operation.id,
        )
        session.add(legacy_execution)
        session.flush()
        legacy_execution_id = legacy_execution.id
        legacy_operation_id = legacy_operation.id
        session.commit()

    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation.id)
        rule = _rule(session, installation.id)
        event = _event(session, "t6:legacy-history")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()

        # The legacy whatsapp delivery is not sent again, while the recipient
        # that never had a legacy row gets its new channel-scoped key.
        operations = _operations(session)
        assert [(operation.recipient, operation.channel) for operation in operations] == [
            ("+56911111111", "whatsapp"),
            ("+56922222222", "whatsapp"),
        ]
        legacy_operation = session.get(NotificationOperation, legacy_operation_id)
        assert legacy_operation.idempotency_key == legacy_key
        legacy_execution = session.get(AutomationExecution, legacy_execution_id)
        assert legacy_execution.execution_key == legacy_key
        new_execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.execution_key
                == f"automation:{rule.id}:event:{event.id}:whatsapp:+56922222222"
            )
        )
        assert new_execution is not None and new_execution.id != legacy_execution_id
        assert [operation.idempotency_key for operation in operations][1] == (
            f"automation:{rule.id}:event:{event.id}:whatsapp:+56922222222"
        )
        session.commit()


def test_legacy_key_does_not_mark_a_different_channel_as_served():
    with SessionLocal() as session:
        installation = _enable(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911111111"]},
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:legacy-channel-match")
        legacy_key = f"automation:{rule.id}:event:{event.id}:+56911111111"
        legacy_operation = notifications.create_operation(
            session,
            recipient="+56911111111",
            channel="whatsapp",
            content="Legacy delivered",
            source_entity="case",
            source_id=event.entity_id,
            idempotency_key=legacy_key,
            event_id=event.id,
            status="sent",
        )
        session.add(AutomationExecution(
            rule_id=rule.id,
            event_id=event.id,
            execution_key=legacy_key,
            outcome="enqueued",
            reason="matched",
            operation_id=legacy_operation.id,
        ))
        session.flush()
        _approved_template(session)
        update_parameters(
            session,
            installation,
            _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
            actor="admin",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = sorted(
            _operations(session), key=lambda operation: (operation.channel, operation.recipient)
        )
        assert [(operation.channel, operation.recipient) for operation in operations] == [
            ("email", "ops@example.com"),
            ("whatsapp", "+56911111111"),
        ]
        assert sum(1 for operation in operations if operation.channel == "whatsapp") == 1
        assert session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"automation:{rule.id}:event:{event.id}:email:ops@example.com"
            )
        ) is not None
        session.commit()


def test_long_recipient_idempotency_keys_are_bounded_and_collision_resistant():
    near_collision_a = _long_email(254, marker="one")
    near_collision_b = _long_email(254, marker="two")
    with SessionLocal() as session:
        installation = _enable(
            session,
            "case_new_request",
            {
                "send_modality": "single",
                "channels": ["email"],
                "recipient_emails": [near_collision_a, near_collision_b],
            },
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t13:long-idempotency")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()

        operations = _operations(session)
        assert sorted(operation.recipient for operation in operations) == sorted(
            [near_collision_a, near_collision_b]
        )
        keys = [operation.idempotency_key for operation in operations]
        assert len(set(keys)) == 2
        assert all(len(key) <= 255 for key in keys)
        executions = session.scalars(
            select(AutomationExecution).order_by(AutomationExecution.id)
        ).all()
        assert len(executions) == 2
        assert {execution.execution_key for execution in executions} == set(keys)
        assert all(len(execution.execution_key) <= 255 for execution in executions)

        # Re-evaluating the same event reuses the bounded deterministic keys.
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 2
        session.commit()


def test_historical_legacy_key_still_served_when_channel_key_exceeds_column():
    with SessionLocal() as session:
        installation = _enable(
            session,
            "case_new_request",
            {
                "send_modality": "single",
                "channels": ["email"],
                "recipient_emails": ["placeholder@example.com"],
            },
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t13:legacy-long")
        base = f"automation:{rule.id}:event:{event.id}"
        recipient = _long_email(253 - len(base), marker="leg")
        legacy_key = f"{base}:{recipient}"
        new_channel_key = f"{base}:email:{recipient}"
        assert len(legacy_key) <= 255
        assert len(new_channel_key) > 255
        update_parameters(
            session,
            installation,
            {
                "send_modality": "single",
                "channels": ["email"],
                "recipient_emails": [recipient],
            },
            actor="admin",
        )
        legacy_operation = notifications.create_operation(
            session,
            recipient=recipient,
            channel="email",
            content="Legacy delivered",
            source_entity="case",
            source_id=event.entity_id,
            idempotency_key=legacy_key,
            event_id=event.id,
            status="sent",
        )
        session.add(
            AutomationExecution(
                rule_id=rule.id,
                event_id=event.id,
                execution_key=legacy_key,
                outcome="enqueued",
                reason="matched",
                operation_id=legacy_operation.id,
            )
        )
        session.flush()
        legacy_operation_id = legacy_operation.id
        session.commit()

    with SessionLocal() as session:
        event = _event(session, "t13:legacy-long")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert [
            (operation.recipient, operation.channel, operation.idempotency_key)
            for operation in operations
        ] == [(recipient, "email", legacy_key)]
        assert session.get(NotificationOperation, legacy_operation_id).idempotency_key == legacy_key
        session.commit()


def test_changing_recipients_and_channels_never_replays_existing_deliveries():
    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:change-config")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        original_keys = {
            operation.idempotency_key for operation in _operations(session)
        }
        assert len(original_keys) == 2

        update_parameters(
            session,
            installation,
            _simultaneous_parameters(
                ["+56911111111", "+56933333333"],
                ["ops@example.com", "new@example.com"],
            ),
            actor="admin",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        counts = {}
        for operation in operations:
            counts[operation.idempotency_key] = counts.get(operation.idempotency_key, 0) + 1
        assert all(counts[key] == 1 for key in original_keys)
        assert all(count == 1 for count in counts.values())
        assert {operation.channel for operation in operations} == {"whatsapp", "email"}

        # A subsequent event uses only the current configuration.
        second = _event(session, "t6:change-config-next", entity_id="multi-case-2")
        assert evaluate_event(session, second) == [rule.id]
        session.flush()
        second_operations = session.scalars(
            select(NotificationOperation).where(NotificationOperation.event_id == second.id)
        ).all()
        assert sorted(
            (operation.channel, operation.recipient) for operation in second_operations
        ) == [
            ("email", "new@example.com"),
            ("email", "ops@example.com"),
            ("whatsapp", "+56911111111"),
            ("whatsapp", "+56933333333"),
        ]
        session.commit()


def test_activation_deactivation_and_uninstall_cancel_every_channel_operation():
    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(
                ["+56911111111", "+56922222222"],
                ["ops@example.com", "super@example.com"],
            ),
        )
        event = _event(session, "t6:cancel-multi")
        assert evaluate_event(session, event) != []
        session.flush()
        assert len(_operations(session)) == 4
        assert cancellation_counts(session, installation) == {
            "cancelled": 4,
            "in_flight": 0,
        }
        session.commit()

    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation.id)
        set_enabled(session, installation, False, actor="admin")
        session.flush()
        assert all(
            operation.status == "cancelled"
            for operation in _operations(session)
        )
        session.commit()

    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation.id)
        set_enabled(session, installation, True, actor="admin")
        event = _event(session, "t6:cancel-multi-uninstall", entity_id="multi-case-uninstall")
        assert evaluate_event(session, event) != []
        session.flush()
        pending = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        ).all()
        assert len(pending) == 4
        counts = uninstall(session, installation, actor="admin")
        assert counts == {"cancelled": 4, "in_flight": 0}
        session.flush()
        assert all(
            session.get(NotificationOperation, operation.id).status == "cancelled"
            for operation in pending
        )
        session.commit()


def test_simultaneous_cooldown_counts_one_event_not_one_per_channel(migrated_db, monkeypatch):
    recipe = replace(recipes.get_recipe("case_new_request"), cooldown_seconds=60)
    monkeypatch.setitem(recipes.RECIPES, recipe.recipe_id, recipe)
    with SessionLocal() as session:
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
        )
        rule = _rule(session, installation.id)
        first = _event(session, "t6:cooldown-1")
        assert evaluate_event(session, first) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 2
        first_executions = session.scalars(
            select(AutomationExecution).where(AutomationExecution.event_id == first.id)
        ).all()
        assert len(first_executions) == 2

        second = _event(session, "t6:cooldown-2", entity_id="multi-case")
        assert evaluate_event(session, second) == []
        session.flush()
        skipped = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == second.id)
        )
        assert (skipped.outcome, skipped.reason) == ("skipped", "cooldown")
        assert len(_operations(session)) == 2

        # Aging the first event's executions past the window reopens the quota
        # for both channels.
        past = datetime.now(timezone.utc) - timedelta(seconds=120)
        for execution in first_executions:
            execution.created_at = past
        session.flush()
        third = _event(session, "t6:cooldown-3", entity_id="multi-case")
        assert evaluate_event(session, third) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 4
        session.commit()


def test_whatsapp_multi_channel_requires_approved_template_while_email_does_not():
    with SessionLocal() as session:
        with pytest.raises(ValueError, match="(?i)whatsapp.*template"):
            install(
                session,
                "case_new_request",
                _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
                actor="admin",
            )
        assert session.scalars(select(AutomationInstallation)).all() == []

        email_only = install(
            session,
            "case_new_request",
            {
                "send_modality": "single",
                "channels": ["email"],
                "recipient_emails": ["ops@example.com"],
            },
            actor="admin",
        )
        assert email_only.send_modality == "single"
        set_enabled(session, email_only, True, actor="admin")

        uninstall(session, email_only, actor="admin")
        session.flush()
        _approved_template(session, approved=False, version=1)
        with pytest.raises(ValueError, match="(?i)whatsapp.*template"):
            install(
                session,
                "case_new_request",
                _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
                actor="admin",
            )
        _approved_template(session, approved=True, version=2)
        created = install(
            session,
            "case_new_request",
            _simultaneous_parameters(["+56911111111"], ["ops@example.com"]),
            actor="admin",
        )
        assert created.send_modality == "simultaneous"
        session.commit()


def test_fallback_stores_modality_and_primary_and_enqueues_only_primary_fanout():
    with SessionLocal() as session:
        _approved_template(session)
        parameters = {
            "send_modality": "fallback",
            "channels": ["whatsapp", "email"],
            "primary_channel": "email",
            "recipient_whatsapps": ["+56911111111"],
            "recipient_emails": ["ops@example.com", "super@example.com"],
        }
        installation = _enable(session, "case_new_request", parameters)
        assert installation.send_modality == "fallback"
        assert installation.primary_channel == "email"
        assert installation.parameters == parameters
        rule = _rule(session, installation.id)
        assert rule.channel == "email"
        event = _event(session, "t6:fallback")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert [(operation.channel, operation.recipient) for operation in operations] == [
            ("email", "ops@example.com"),
            ("email", "super@example.com"),
        ]
        assert all(":whatsapp:" not in operation.idempotency_key for operation in operations)
        session.commit()


def test_simultaneous_summary_stays_one_per_period_per_channel_and_recipient():
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = _enable(
            session,
            "admin_daily_summary",
            {
                "send_modality": "simultaneous",
                "channels": ["whatsapp", "email"],
                "time": "11:00",
                "recipient_whatsapps": ["+56911111111"],
                "recipient_emails": ["ops@example.com", "super@example.com"],
            },
        )
        installation.activated_at = moment - timedelta(days=2)
        session.flush()
        rule = _rule(session, installation.id)

        assert evaluate_time_triggers(session, moment) == 3
        session.flush()
        from app.models import DomainEvent

        for domain_event in session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "admin.daily_summary_due")
        ):
            assert evaluate_event(session, domain_event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert sorted((operation.channel, operation.recipient) for operation in operations) == [
            ("email", "ops@example.com"),
            ("email", "super@example.com"),
            ("whatsapp", "+56911111111"),
        ]
        assert len({operation.event_id for operation in operations}) == 3

        # Re-ticking the same period creates no new events or operations.
        assert evaluate_time_triggers(session, moment) == 3
        for domain_event in session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "admin.daily_summary_due")
        ):
            assert evaluate_event(session, domain_event) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 3
        session.commit()


def test_simultaneous_global_recipients_resolve_independently_per_channel():
    with SessionLocal() as session:
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops WhatsApp",
            channel="whatsapp",
            value="+56 9 1111 1111",
            actor="admin",
        )
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops Email",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session)
        installation = _enable(
            session,
            "case_new_request",
            {
                "send_modality": "simultaneous",
                "channels": ["whatsapp", "email"],
                "recipient_source": "global",
                "recipient_category": CATEGORY_OPERATIONAL,
            },
        )
        rule = _rule(session, installation.id)
        event = _event(session, "t6:global")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        assert sorted((operation.channel, operation.recipient) for operation in _operations(session)) == [
            ("email", "ops@example.com"),
            ("whatsapp", "+56911111111"),
        ]
        session.commit()
