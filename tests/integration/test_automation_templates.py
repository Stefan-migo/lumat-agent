"""Automation recipes declare exact-match conditions and Meta templates (S1+)."""

from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AutomationRule,
    Case,
    Conversation,
    Customer,
    DomainEvent,
    NotificationAttempt,
    NotificationOperation,
    NotificationTemplateVersion,
    User,
    UserRole,
)
from app.services import notifications, notify, recipes, scheduling
from app.services.automation import evaluate_event
from app.services.automation_installations import install, set_enabled
from app.services.events import publish_event
from app.services.settings import SETTINGS_DEFAULTS, set_setting
from app.services.templates import TemplatePolicyError
from app.services.time_triggers import evaluate_time_triggers
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_automation_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE automation_executions, automation_rules, automation_installations, "
            "domain_events, notification_operations, appointment_history, appointments, "
            "audit_log RESTART IDENTITY CASCADE"
        )
    yield


def _reminder_appointment(session, *, starts_at, created_at, status=AppointmentStatus.BOOKED, name="Cliente Recordatorio"):
    suffix = uuid4().hex[:10]
    technician = User(username=f"rem-tech-{suffix}", password_hash="unused")
    customer = Customer(phone_e164=f"+56947{suffix[:6]}", name=name)
    session.add_all([technician, customer])
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    appointment = Appointment(
        service="calefont", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
        local_start=starts_at.astimezone(timezone.utc).replace(tzinfo=None), timezone="UTC",
        starts_at=starts_at, ends_at=starts_at + timedelta(hours=1), duration_minutes=60,
        status=status, created_at=created_at,
    )
    session.add(appointment)
    session.flush()
    return appointment, customer


def _book(session, *, actor: str):
    suffix = str(uuid4().int)[:10]
    technician = User(
        username=f"tech-{suffix}",
        password_hash="unused",
        role=UserRole.TECNICO,
        active=True,
    )
    customer = Customer(phone_e164=f"+56948{suffix[:6]}", name="Cliente Prueba")
    session.add_all([technician, customer])
    session.flush()
    # F3 U5 (S4): the visit requires an active configured TECNICO.
    scheduling.add_availability(
        session,
        technician_id=technician.id,
        starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
    )
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    appointment = scheduling.book(
        session, service="calefont", customer_id=customer.id, case_id=case.id,
        technician_id=technician.id, local_date=date(2026, 8, 20), local_time=time(10),
        timezone_name="America/Santiago", duration_minutes=60, actor=actor,
    )
    session.flush()
    return appointment


def test_appointment_confirmation_recipe_declares_panel_origin_condition():
    recipe = recipes.get_recipe("appointment_confirmation")
    fields = recipe.compile_rule_fields({"channel": "whatsapp"})
    assert fields["conditions"] == {"origin": "panel"}


def test_appointment_cancellation_recipe_declares_panel_origin_condition():
    recipe = recipes.get_recipe("appointment_cancellation")
    fields = recipe.compile_rule_fields({"channel": "whatsapp"})
    assert fields["conditions"] == {"origin": "panel"}


def test_recipe_without_conditions_still_compiles_to_empty_conditions():
    recipe = recipes.get_recipe("appointment_reminder")
    assert recipe.compile_rule_fields({"channel": "whatsapp"})["conditions"] == {}


def test_cancellation_recipe_fires_only_for_panel_cancellations(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session, "appointment_cancellation", {"channel": "whatsapp"}, actor="admin"
        )
        set_enabled(session, installation, True, actor="admin")
        session.flush()

        chat_appointment, _ = _template_appointment(
            session, starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc), name="Ana",
        )
        scheduling.cancel(session, chat_appointment, actor="assistant")
        chat_event = session.scalar(select(DomainEvent).where(
            DomainEvent.dedupe_key == f"appointment:{chat_appointment.id}:cancelled"
        ))
        assert chat_event.payload["origin"] == "assistant"
        assert evaluate_event(session, chat_event) == []

        panel_appointment, _ = _template_appointment(
            session, starts_at=datetime(2030, 1, 4, 10, 0, tzinfo=timezone.utc), name="Bea",
        )
        scheduling.cancel(session, panel_appointment, actor="operator1")
        panel_event = session.scalar(select(DomainEvent).where(
            DomainEvent.dedupe_key == f"appointment:{panel_appointment.id}:cancelled"
        ))
        assert panel_event.payload["origin"] == "panel"
        assert evaluate_event(session, panel_event) != []
        operation = session.scalar(select(NotificationOperation).where(
            NotificationOperation.event_id == panel_event.id
        ))
        assert operation is not None
        assert operation.source_id == str(panel_appointment.id)


def test_confirmation_recipe_fires_only_for_panel_bookings(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        session.flush()

        assistant = publish_event(
            session, event_type="appointment.booked", entity_type="appointment", entity_id="1",
            payload={"customer_id": 1, "recipient": "+56900000001", "origin": "assistant"},
            dedupe_key="booked:assistant",
        )
        panel = publish_event(
            session, event_type="appointment.booked", entity_type="appointment", entity_id="2",
            payload={"customer_id": 2, "recipient": "+56900000002", "origin": "panel"},
            dedupe_key="booked:panel",
        )
        session.flush()

        assert evaluate_event(session, assistant) == []
        assert evaluate_event(session, panel) != []
        assert session.scalars(select(NotificationOperation.recipient)).all() == ["+56900000002"]
        session.commit()


@pytest.mark.parametrize(("actor", "expected"), [("assistant", "assistant"), ("oper", "panel")])
def test_book_publishes_origin_in_the_event_payload(migrated_db, actor, expected):
    with SessionLocal() as session:
        appointment = _book(session, actor=actor)
        event = session.scalar(
            select(DomainEvent).where(
                DomainEvent.event_type == "appointment.booked",
                DomainEvent.entity_id == str(appointment.id),
            )
        )
        assert event is not None
        assert event.payload["origin"] == expected
        session.commit()


TEMPLATE_RECIPE = recipes.RecipeDefinition(
    recipe_id="test.template",
    name="Plantilla de prueba",
    description="Receta sintética con template",
    category="operacion",
    trigger_kind="event",
    event_type="case.created",
    channel_allowed=frozenset({"whatsapp"}),
    parameters=(recipes.RecipeParameter("channel", "Canal", "channel", True),),
    template_event="test.template",
)


def test_recipe_without_template_event_keeps_the_generic_path():
    assert recipes.get_recipe("admin_daily_summary").template_event is None


def test_recipe_declares_its_template_event():
    assert TEMPLATE_RECIPE.template_event == "test.template"
    fields = TEMPLATE_RECIPE.compile_rule_fields({"channel": "whatsapp"})
    assert fields["event_type"] == "case.created"


def test_recipe_with_template_event_delivers_through_its_renderer(migrated_db, monkeypatch):
    monkeypatch.setitem(recipes.RECIPES, TEMPLATE_RECIPE.recipe_id, TEMPLATE_RECIPE)
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS, "test.template",
        lambda session, operation: "rendered",
    )
    with SessionLocal() as session:
        installation = install(session, TEMPLATE_RECIPE.recipe_id, {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session, event_type="case.created", entity_type="case", entity_id="tpl-1",
            payload={"recipient": "+56900000009"}, dedupe_key="tpl:event",
        )
        session.flush()
        assert evaluate_event(session, event) != []
        operation = session.scalar(select(NotificationOperation))
        assert operation.recipient == "+56900000009"
        assert notifications.process_operation(session, operation.id) is True
        attempt = session.scalar(select(NotificationAttempt).order_by(NotificationAttempt.id.desc()))
        assert attempt.external_id == "rendered"
        session.commit()


def test_reminder_recipe_declares_event_template_and_recipient():
    recipe = recipes.get_recipe("appointment_reminder")
    assert recipe is not None
    assert recipe.trigger_kind == "offset"
    assert recipe.event_type == "appointment.reminder_due"
    assert recipe.template_event == "appointment.reminder.24h"
    assert recipe.recipient_target == "customer"
    assert recipe.channel_allowed == frozenset({"whatsapp"})
    assert recipe.delay_seconds == 0


@pytest.mark.parametrize(
    "recipe_id,event_type,template_event",
    [
        ("appointment_followup", "appointment.completed", "appointment.followup.completed"),
        ("appointment_followup_no_show", "appointment.no_show", "appointment.followup.no_show"),
    ],
)
def test_followup_recipes_declare_delay_and_template(recipe_id, event_type, template_event):
    recipe = recipes.get_recipe(recipe_id)
    assert recipe is not None
    assert recipe.delay_seconds == 86400
    assert recipe.event_type == event_type
    assert recipe.template_event == template_event
    assert recipe.recipient_target == "admin"


def test_time_trigger_publishes_reminder_for_a_visit_booked_more_than_24h_ahead(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(session, "appointment_reminder", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=1)
        session.flush()
        appointment, customer = _reminder_appointment(
            session, starts_at=now + timedelta(hours=20), created_at=now - timedelta(days=2)
        )

        evaluate_time_triggers(session, now)
        event = session.scalar(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        ))
        assert event is not None
        assert event.dedupe_key == f"appointment:{appointment.id}:reminder:{appointment.starts_at.isoformat()}"
        assert event.payload == {
            "customer_id": customer.id,
            "appointment_id": appointment.id,
            "recipient": customer.phone_e164,
        }
        session.commit()


def test_time_trigger_skips_reminder_for_short_notice_and_cancelled_visits(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(session, "appointment_reminder", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=1)
        session.flush()
        # Booked now for a visit inside 24h: no reminder.
        short_notice, _ = _reminder_appointment(
            session, starts_at=now + timedelta(hours=20), created_at=now
        )
        # A cancelled visit is never reminded, even when otherwise eligible.
        cancelled, _ = _reminder_appointment(
            session, starts_at=now + timedelta(hours=20), created_at=now - timedelta(days=2),
            status=AppointmentStatus.CANCELLED,
        )

        evaluate_time_triggers(session, now)
        for appointment in (short_notice, cancelled):
            assert session.scalar(select(DomainEvent).where(
                DomainEvent.event_type == "appointment.reminder_due",
                DomainEvent.entity_id == str(appointment.id),
            )) is None
        session.commit()


def test_evaluate_event_delays_the_followup_by_the_recipe_delay(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session, "appointment_followup",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56900000999"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        before = datetime.now(timezone.utc)
        event = publish_event(
            session, event_type="appointment.completed", entity_type="appointment", entity_id="999",
            payload={"recipient": None, "customer_id": 1, "case_id": 1, "outcome": "completed"},
            dedupe_key="appointment:999:completed",
        )
        session.flush()

        assert evaluate_event(session, event) != []
        operation = session.scalar(select(NotificationOperation))
        assert operation is not None
        assert abs(operation.next_attempt_at - (before + timedelta(seconds=86400))) < timedelta(seconds=60)
        session.commit()


# --- T2/S2: five new Meta template renderers and their settings/recipes ---

NEW_TEMPLATE_RECIPES = [
    ("appointment_confirmation", "appointment.confirmation", "event", "appointment.booked", "customer", "whatsapp"),
    ("appointment_cancellation", "appointment.cancellation", "event", "appointment.cancelled", "customer", "whatsapp"),
    ("appointment_no_show", "appointment.no_show", "event", "appointment.no_show", "admin", "whatsapp"),
    ("appointment_review_request", "appointment.review_request", "offset", "appointment.review_due", "customer", "whatsapp"),
    ("customer_maintenance", "customer.maintenance", "offset", "customer.maintenance_due", "customer", "whatsapp"),
]

NEW_TEMPLATE_SETTINGS = [
    ("notify.confirmation_template_name", "appointment_confirmation"),
    ("notify.cancellation_template_name", "appointment_cancellation"),
    ("notify.no_show_template_name", "appointment_no_show"),
    ("notify.review_request_template_name", "appointment_review_request"),
    ("notify.maintenance_template_name", "customer_maintenance"),
]


@pytest.mark.parametrize(
    "recipe_id,template_event,trigger_kind,event_type,recipient_target,channel",
    NEW_TEMPLATE_RECIPES,
)
def test_new_template_recipes_declare_template_event(
    recipe_id, template_event, trigger_kind, event_type, recipient_target, channel,
):
    recipe = recipes.get_recipe(recipe_id)
    assert recipe is not None
    assert recipe.template_event == template_event
    assert recipe.trigger_kind == trigger_kind
    assert recipe.event_type == event_type
    assert recipe.recipient_target == recipient_target
    assert channel in recipe.channel_allowed


@pytest.mark.parametrize("setting_key,template_name", NEW_TEMPLATE_SETTINGS)
def test_new_template_settings_defaults(setting_key, template_name):
    assert SETTINGS_DEFAULTS[setting_key] == template_name


@pytest.mark.parametrize("template_event", [item[1] for item in NEW_TEMPLATE_RECIPES])
def test_new_template_renderers_are_registered(template_event):
    assert template_event in notifications._TEMPLATE_RENDERERS


def _template_appointment(session, *, starts_at, name="Ana", status=AppointmentStatus.BOOKED):
    suffix = uuid4().hex[:10]
    technician = User(username=f"tpl-tech-{suffix}", password_hash="unused")
    customer = Customer(phone_e164=f"+56946{suffix[:6]}", name=name)
    session.add_all([technician, customer])
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    appointment = Appointment(
        service="calefont", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
        local_start=starts_at.astimezone(timezone.utc).replace(tzinfo=None), timezone="UTC",
        starts_at=starts_at, ends_at=starts_at + timedelta(hours=1), duration_minutes=60,
        status=status,
    )
    session.add(appointment)
    session.flush()
    return appointment, customer


def _install_enabled(session, recipe_id, **parameters):
    values = {"channel": "whatsapp", **parameters}
    recipe = recipes.get_recipe(recipe_id)
    if recipe is not None and recipe.recipient_target == "admin" and "recipient_whatsapps" not in values:
        values["recipient_whatsapps"] = ["+56900000999"]
    installation = install(session, recipe_id, values, actor="admin")
    set_enabled(session, installation, True, actor="admin")
    return installation


def _approved_template(session, event, *, approved=True):
    session.add(NotificationTemplateVersion(
        event=event, channel="whatsapp", locale="es", version=1, content="x",
        required_variables=[], approved=approved, smtp_allowed=True, created_by="test",
    ))
    session.flush()


def _fire_event_recipe(session, recipe_id, appointment, customer, *, event_type, extra=None):
    _install_enabled(session, recipe_id)
    payload = {"customer_id": customer.id, "recipient": customer.phone_e164, **(extra or {})}
    event = publish_event(
        session, event_type=event_type, entity_type="appointment",
        entity_id=str(appointment.id), payload=payload,
        dedupe_key=f"tpl:{recipe_id}:{appointment.id}",
    )
    assert evaluate_event(session, event) != []
    return session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))


def _template_event_operation(session, event_type):
    event = session.scalar(select(DomainEvent).where(DomainEvent.event_type == event_type))
    assert event is not None
    assert evaluate_event(session, event) != []
    return session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))


def test_confirmation_renderer_sends_date_time_in_default_and_overridden_template(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-confirmation",
    )
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc), name="Ana",
        )
        operation = _fire_event_recipe(
            session, "appointment_confirmation", appointment, customer,
            event_type="appointment.booked", extra={"origin": "panel"},
        )
        _approved_template(session, "appointment.confirmation")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [(customer.phone_e164, ["03/01/2030", "14:35"], "appointment_confirmation")]
        assert operation.status == "sent"

        set_setting(session, "notify.confirmation_template_name", "confirmation_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["appointment.confirmation"](session, operation)
        assert calls[-1] == (customer.phone_e164, ["03/01/2030", "14:35"], "confirmation_override")


def test_cancellation_renderer_sends_date_time_in_default_and_overridden_template(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-cancellation",
    )
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc), name="Ana",
        )
        operation = _fire_event_recipe(
            session, "appointment_cancellation", appointment, customer,
            event_type="appointment.cancelled", extra={"origin": "panel"},
        )
        _approved_template(session, "appointment.cancellation")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [(customer.phone_e164, ["03/01/2030", "14:35"], "appointment_cancellation")]

        set_setting(session, "notify.cancellation_template_name", "cancellation_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["appointment.cancellation"](session, operation)
        assert calls[-1] == (customer.phone_e164, ["03/01/2030", "14:35"], "cancellation_override")


def test_no_show_renderer_sends_name_date_time_to_team(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-no-show",
    )
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc), name="Ana",
        )
        operation = _fire_event_recipe(
            session, "appointment_no_show", appointment, customer,
            event_type="appointment.no_show",
        )
        _approved_template(session, "appointment.no_show")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [("+56900000999", ["Ana", "03/01/2030", "14:35"], "appointment_no_show")]

        set_setting(session, "notify.no_show_template_name", "no_show_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["appointment.no_show"](session, operation)
        assert calls[-1] == ("+56900000999", ["Ana", "03/01/2030", "14:35"], "no_show_override")


def test_review_request_renderer_resolves_time_trigger_operation_and_sends_name_date(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-review",
    )
    now = datetime(2030, 1, 10, 12, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=now - timedelta(days=5), name="Ana",
            status=AppointmentStatus.COMPLETED,
        )
        installation = _install_enabled(session, "appointment_review_request", days_after=3)
        real_now = datetime.now(timezone.utc)
        installation.created_at = real_now - timedelta(days=10)
        installation.activated_at = real_now - timedelta(days=10)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        operation = _template_event_operation(session, "appointment.review_due")
        assert (operation.source_entity, operation.source_id) == ("appointment", str(appointment.id))
        _approved_template(session, "appointment.review_request")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [(customer.phone_e164, ["Ana", "05/01/2030"], "appointment_review_request")]

        set_setting(session, "notify.review_request_template_name", "review_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["appointment.review_request"](session, operation)
        assert calls[-1] == (customer.phone_e164, ["Ana", "05/01/2030"], "review_override")


def test_maintenance_renderer_resolves_time_trigger_operation_and_sends_name_only(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-maintenance",
    )
    now = datetime(2030, 1, 10, 12, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=now - timedelta(days=300), name="Bea",
            status=AppointmentStatus.COMPLETED,
        )
        installation = _install_enabled(session, "customer_maintenance", months=6)
        real_now = datetime.now(timezone.utc)
        installation.created_at = real_now - timedelta(days=300)
        installation.activated_at = real_now - timedelta(days=300)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        operation = _template_event_operation(session, "customer.maintenance_due")
        assert (operation.source_entity, operation.source_id) == ("customer", str(customer.id))
        _approved_template(session, "customer.maintenance")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [(customer.phone_e164, ["Bea"], "customer_maintenance")]

        set_setting(session, "notify.maintenance_template_name", "maintenance_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["customer.maintenance"](session, operation)
        assert calls[-1] == (customer.phone_e164, ["Bea"], "maintenance_override")


@pytest.mark.parametrize("template_event", [item[1] for item in NEW_TEMPLATE_RECIPES])
def test_new_template_renderers_reject_missing_or_unapproved_registry_row(
    migrated_db, template_event, monkeypatch,
):
    monkeypatch.setattr(notify, "send_template", lambda *args, **kwargs: "wamid")
    with SessionLocal() as session:
        appointment, customer = _template_appointment(
            session, starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc), name="Ana",
        )
        if template_event == "customer.maintenance":
            source_entity, source_id = "customer", str(customer.id)
        else:
            source_entity, source_id = "appointment", str(appointment.id)
        operation = notifications.create_operation(
            session, recipient=customer.phone_e164, channel="whatsapp", content="x",
            source_entity=source_entity, source_id=source_id,
            idempotency_key=f"tpl-gate:{template_event}:{appointment.id}",
        )
        renderer = notifications._TEMPLATE_RENDERERS[template_event]
        with pytest.raises(TemplatePolicyError):
            renderer(session, operation)
        _approved_template(session, template_event, approved=False)
        with pytest.raises(TemplatePolicyError):
            renderer(session, operation)


# --- T4/S5: case_new_request recipe, renderer and emergency_alert contract ---

def test_case_new_request_recipe_declares_template_event_and_keeps_its_settings():
    recipe = recipes.get_recipe("case_new_request")
    assert recipe is not None
    assert recipe.template_event == "case.new_request"
    assert recipe.event_type == "case.created"
    assert recipe.recipient_target == "admin"
    assert recipe.channel_allowed == frozenset({"whatsapp", "email"})
    assert recipe.cooldown_seconds == 0
    assert recipe.cooldown_scope == "source_entity"
    assert recipe.content == "Nueva solicitud de un cliente en Lumat."


def test_case_new_request_setting_default_and_renderer_registered():
    assert SETTINGS_DEFAULTS["notify.case_new_request_template_name"] == "case_new_request"
    assert "case.new_request" in notifications._TEMPLATE_RENDERERS


def _case_and_customer(session, *, name="Ana", phone=None):
    suffix = uuid4().hex[:10]
    customer = Customer(phone_e164=phone or f"+56945{suffix[:6]}", name=name)
    session.add(customer)
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return case, customer, conversation


def _case_created_operation(session, case, customer):
    _install_enabled(session, "case_new_request")
    event = publish_event(
        session, event_type="case.created", entity_type="case", entity_id=str(case.id),
        payload={"customer_id": customer.id, "recipient": "+56900000999"},
        dedupe_key=f"tpl:case_new:{case.id}",
    )
    assert evaluate_event(session, event) != []
    return session.scalar(
        select(NotificationOperation).where(NotificationOperation.event_id == event.id)
    )


def test_case_new_request_renderer_sends_name_and_phone_default_and_overridden_template(
    migrated_db, monkeypatch,
):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-case",
    )
    with SessionLocal() as session:
        case, customer, _ = _case_and_customer(
            session, name="Ana", phone="+56945111222",
        )
        operation = _case_created_operation(session, case, customer)
        assert (operation.source_entity, operation.source_id) == ("case", str(case.id))
        _approved_template(session, "case.new_request")
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is True
        assert calls == [("+56900000999", ["Ana", "+56945111222"], "case_new_request")]
        assert operation.status == "sent"

        set_setting(session, "notify.case_new_request_template_name", "case_new_request_override")
        session.flush()
        notifications._TEMPLATE_RENDERERS["case.new_request"](session, operation)
        assert calls[-1] == (
            "+56900000999", ["Ana", "+56945111222"], "case_new_request_override",
        )


def test_case_new_request_renderer_rejects_missing_or_unapproved_registry_row(
    migrated_db, monkeypatch,
):
    monkeypatch.setattr(notify, "send_template", lambda *args, **kwargs: "wamid")
    with SessionLocal() as session:
        case, customer, _ = _case_and_customer(session)
        operation = notifications.create_operation(
            session, recipient="+56900000999", channel="whatsapp", content="x",
            source_entity="case", source_id=str(case.id),
            idempotency_key=f"tpl-gate:case.new_request:{case.id}",
        )
        renderer = notifications._TEMPLATE_RENDERERS["case.new_request"]
        with pytest.raises(TemplatePolicyError):
            renderer(session, operation)
        _approved_template(session, "case.new_request", approved=False)
        with pytest.raises(TemplatePolicyError):
            renderer(session, operation)


def test_case_new_request_dispatch_fails_closed_without_registry_row(
    migrated_db, monkeypatch,
):
    calls = []
    monkeypatch.setattr(notify, "send_template", lambda *args, **kwargs: calls.append(args) or "wamid")
    monkeypatch.setattr(
        notifications, "send_whatsapp",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("free-form used")),
    )
    with SessionLocal() as session:
        case, customer, _ = _case_and_customer(session)
        operation = _case_created_operation(session, case, customer)
        assert notifications.process_operation(session, operation.id, now=operation.next_attempt_at) is False
        assert calls == []
        assert operation.status in {"retryable", "permanently_failed"}
        assert "case.new_request" in (operation.error or "")


def test_case_new_request_renderer_falls_back_to_event_payload_customer(
    migrated_db, monkeypatch,
):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-fallback",
    )
    with SessionLocal() as session:
        case, customer, _ = _case_and_customer(
            session, name="Bea", phone="+56945333444",
        )
        event = publish_event(
            session, event_type="case.created", entity_type="case", entity_id="not-a-case-id",
            payload={"customer_id": customer.id, "recipient": "+56900000999"},
            dedupe_key=f"tpl:case:fallback:{case.id}",
        )
        operation = notifications.create_operation(
            session, recipient="+56900000999", channel="whatsapp", content="x",
            source_entity="case", source_id="not-a-case-id", event_id=event.id,
            idempotency_key=f"tpl-case-fallback:{case.id}",
        )
        _approved_template(session, "case.new_request")
        notifications._TEMPLATE_RENDERERS["case.new_request"](session, operation)
        assert calls == [("+56900000999", ["Bea", "+56945333444"], "case_new_request")]


@pytest.mark.parametrize(
    "event",
    [
        "case.new_request",
        "customer.maintenance",
        "appointment.no_show",
        "appointment.review_request",
        "appointment.followup.completed",
        "appointment.followup.no_show",
    ],
)
def test_template_renderers_use_name_fallback_for_nameless_customer(
    migrated_db, monkeypatch, event,
):
    """A customer created by webhook without a captured name must not send null.

    `Customer.name` is nullable and Meta template parameters are text, so every
    renderer that embeds the customer name falls back to the same placeholder
    emergency_alert already uses instead of handing `None` to the provider.
    """
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name=None:
            calls.append((phone, params, template_name)) or "wamid-noname",
    )
    with SessionLocal() as session:
        if event == "case.new_request":
            case, customer, _ = _case_and_customer(session, name=None)
            operation = notifications.create_operation(
                session, recipient="+56900000999", channel="whatsapp", content="x",
                source_entity="case", source_id=str(case.id),
                idempotency_key=f"noname:case:{customer.id}",
            )
        elif event == "customer.maintenance":
            customer = Customer(phone_e164=f"+56946{uuid4().int % 10**6:06d}", name=None)
            session.add(customer)
            session.flush()
            operation = notifications.create_operation(
                session, recipient=customer.phone_e164, channel="whatsapp", content="x",
                source_entity="customer", source_id=str(customer.id),
                idempotency_key=f"noname:customer:{customer.id}",
            )
        else:
            status = (
                AppointmentStatus.BOOKED if event == "appointment.review_request"
                else AppointmentStatus.COMPLETED if event == "appointment.followup.completed"
                else AppointmentStatus.NO_SHOW
            )
            appointment, customer = _reminder_appointment(
                session,
                starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc),
                created_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
                status=status,
                name=None,
            )
            operation = notifications.create_operation(
                session, recipient=customer.phone_e164, channel="whatsapp", content="x",
                source_entity="appointment", source_id=str(appointment.id),
                idempotency_key=f"noname:appointment:{appointment.id}",
            )
        _approved_template(session, event)
        notifications._TEMPLATE_RENDERERS[event](session, operation)
        assert len(calls) == 1
        params = calls[0][1]
        assert params[0] == "sin nombre"
        assert all(isinstance(param, str) and param.strip() for param in params)


def test_emergency_alert_contract_sends_fixed_four_positional_params(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name="emergency_alert":
            calls.append((phone, params, template_name)) or "wamid-emergency",
    )
    assert notify.EMERGENCY_TEMPLATE_NAME == "emergency_alert"
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        case, customer, conversation = _case_and_customer(session, phone="+56945123456")
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="fuga de gas",
        )
        assert result["channel"] == "queued"
        assert calls == []
        pending = session.scalars(select(NotificationOperation)).all()
        assert [(op.channel, op.status) for op in pending] == [("whatsapp", "pending")]
        assert notifications.process_emergency_operations(session) == 1
        assert calls == [
            (
                "+56900000999",
                ["Ana", "+56945123456", "sin ubicación", "fuga de gas"],
                "emergency_alert",
            ),
        ]
        located_case, located_customer, located_conv = _case_and_customer(
            session, phone="+56945777888",
        )
        located_conv.captured_data = {"address": "Av. Siempre Viva 123"}
        session.flush()
        result = notify.send_emergency_notification(
            session, located_case, located_customer, located_conv, context="incendio",
        )
        assert result["channel"] == "queued"
        assert len(calls) == 1
        assert notifications.process_emergency_operations(session) == 1
        assert calls[-1] == (
            "+56900000999",
            ["Ana", "+56945777888", "Av. Siempre Viva 123", "incendio"],
            "emergency_alert",
        )
        assert notifications.process_emergency_operations(session) == 0
