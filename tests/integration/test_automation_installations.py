import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, AutomationExecution, AutomationInstallation, AutomationRule, DomainEvent, NotificationOperation
from app.services import recipes
from app.services.automation_installations import (
    cancellation_counts,
    get_installation,
    install,
    list_installations,
    set_enabled,
    uninstall,
    update_parameters,
)
from app.services.events import publish_event
from app.services import notifications


SYNTHETIC = recipes.RecipeDefinition(
    recipe_id="test.synthetic",
    name="Aviso de prueba",
    description="Receta sintética para pruebas",
    category="operacion",
    trigger_kind="event",
    event_type="case.created",
    channel_allowed=frozenset({"email"}),
    parameters=(
        recipes.RecipeParameter("channel", "Canal", "channel", True),
        recipes.RecipeParameter("locale", "Idioma", "string", False, "es-CL"),
    ),
    cooldown_seconds=60,
)


@pytest.fixture()
def synthetic_recipe(monkeypatch):
    monkeypatch.setitem(recipes.RECIPES, SYNTHETIC.recipe_id, SYNTHETIC)


def test_recipe_catalog_compiles_and_validates_parameters():
    with pytest.raises(ValueError, match="unknown"):
        SYNTHETIC.validate_parameters({"channel": "email", "extra": 1})
    with pytest.raises(ValueError, match="required"):
        SYNTHETIC.validate_parameters({})
    with pytest.raises(ValueError, match="channel"):
        SYNTHETIC.validate_parameters({"channel": "whatsapp"})
    parameters = SYNTHETIC.validate_parameters({"channel": "email"})
    assert parameters == {"channel": "email", "locale": "es-CL"}
    fields = SYNTHETIC.compile_rule_fields(parameters)
    assert fields == {
        "event_type": "case.created", "conditions": {}, "channel": "email",
        "cooldown_seconds": 60,
        "recipient_target": "customer", "content": "",
    }
    assert len(recipes.RECIPES) == len({r.recipe_id for r in recipes.RECIPES.values()})


def test_catalog_has_compilable_recipes_with_unique_ids():
    assert len(recipes.RECIPES) == 12
    assert len(recipes.RECIPES) == len({recipe.recipe_id for recipe in recipes.RECIPES.values()})
    for recipe in recipes.RECIPES.values():
        assert recipe.trigger_kind in {"event", "offset", "schedule"}
        assert any(parameter.key == "channel" for parameter in recipe.parameters)
        channel = next(iter(recipe.channel_allowed))
        parameters = {"channel": channel}
        if recipe.recipient_target == "admin":
            parameters[
                "recipient_whatsapps" if channel == "whatsapp" else "recipient_emails"
            ] = ["+56912345678"] if channel == "whatsapp" else ["ops@example.com"]
        fields = recipe.compile_rule_fields(parameters)
        assert fields["event_type"] == recipe.event_type


def test_schedule_recipe_catalog_validates_and_compiles_calendar_parameters():
    from app.services.automation import ALLOWED_EVENTS

    daily = recipes.get_recipe("admin_daily_summary")
    weekly = recipes.get_recipe("admin_weekly_summary")
    assert daily is not None and weekly is not None
    for recipe, event_type in (
        (daily, "admin.daily_summary_due"),
        (weekly, "admin.weekly_summary_due"),
    ):
        assert recipe.trigger_kind == "schedule"
        assert recipe.recipient_target == "admin"
        assert recipe.event_type == event_type and event_type in ALLOWED_EVENTS
        fields = recipe.compile_rule_fields({"channel": "email", "recipient_emails": ["ops@example.com"]})
        assert fields["event_type"] == event_type
        assert fields["recipient_target"] == "admin"

    assert daily.validate_parameters({"channel": "email", "recipient_emails": ["ops@example.com"]})["time"] == "07:00"
    for value in ("7:00", "25:00", "07:60"):
        with pytest.raises(ValueError, match="parameter time must be a HH:MM time"):
            daily.validate_parameters({"channel": "email", "recipient_emails": ["ops@example.com"], "time": value})

    assert weekly.validate_parameters({"channel": "email", "recipient_emails": ["ops@example.com"]})["weekday"] == 1
    for weekday in range(1, 8):
        assert weekly.validate_parameters({"channel": "email", "recipient_emails": ["ops@example.com"], "weekday": weekday})["weekday"] == weekday
    for weekday in (0, 8, True):
        with pytest.raises(ValueError, match="parameter weekday must be a weekday 1-7"):
            weekly.validate_parameters({"channel": "email", "recipient_emails": ["ops@example.com"], "weekday": weekday})


@pytest.mark.parametrize(
    ("recipe_id", "trigger_event", "parameter_key", "default"),
    [
        ("appointment_review_request", "appointment.review_due", "days_after", 3),
        ("customer_maintenance", "customer.maintenance_due", "months", 6),
    ],
)
def test_offset_recipe_catalog_and_compilation(recipe_id, trigger_event, parameter_key, default):
    recipe = recipes.get_recipe(recipe_id)
    assert recipe is not None
    assert recipe.trigger_kind == "offset"
    assert any(parameter.key == "channel" for parameter in recipe.parameters)
    numeric = next(parameter for parameter in recipe.parameters if parameter.key == parameter_key)
    assert numeric.type == "number" and numeric.default == default
    fields = recipe.compile_rule_fields({"channel": "whatsapp"})
    assert fields["event_type"] == trigger_event
    assert fields["channel"] == "whatsapp"


@pytest.mark.parametrize("value", ["3", 3.0, True, 0, -1])
def test_numeric_recipe_parameter_rejects_invalid_values(value):
    recipe = recipes.get_recipe("appointment_review_request")
    with pytest.raises(ValueError, match="parameter days_after must be a positive integer"):
        recipe.validate_parameters({"channel": "whatsapp", "days_after": value})


def test_numeric_recipe_parameter_applies_default_when_omitted():
    recipe = recipes.get_recipe("appointment_review_request")
    assert recipe.validate_parameters({"channel": "whatsapp"})["days_after"] == 3


def test_compile_without_channel_parameter_raises_clear_error():
    recipe = recipes.RecipeDefinition(
        recipe_id="test.no-channel", name="No channel", description="", category="operacion",
        trigger_kind="event", event_type="case.created", channel_allowed=frozenset({"email"}), parameters=(),
    )
    with pytest.raises(ValueError, match="recipe has no channel parameter"):
        recipe.compile_rule_fields({})


def test_compile_rejects_unsupported_recipient_target():
    recipe = recipes.RecipeDefinition(
        recipe_id="test.invalid-target", name="Invalid target", description="", category="operacion",
        trigger_kind="event", event_type="case.created", channel_allowed=frozenset({"email"}),
        parameters=(recipes.RecipeParameter("channel", "Canal", "channel", True),),
        recipient_target="unknown",
    )
    with pytest.raises(ValueError, match="unsupported recipient target"):
        recipe.compile_rule_fields({"channel": "email"})


def test_install_update_enable_and_lookup(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        with pytest.raises(ValueError, match="unknown recipe"):
            install(session, "missing", {}, actor="admin")
        installation = install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        assert rule.event_type == "case.created"
        assert rule.conditions == {} and rule.channel == "email"
        assert rule.cooldown_seconds == 60
        assert rule.enabled is installation.enabled is False
        with pytest.raises(ValueError, match="already installed"):
            install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        update_parameters(session, installation, {"channel": "email", "locale": "es"}, actor="admin")
        assert installation.parameters["locale"] == "es"
        assert rule.channel == "email"
        set_enabled(session, installation, True, actor="admin")
        assert installation.enabled and rule.enabled
        assert get_installation(session, installation.id) is installation
        assert list_installations(session) == [installation]
        session.flush()  # the audit trail is caller-flushed (autoflush is off)
        actions = session.scalars(select(AuditLog.action).where(AuditLog.action.like("automation.installation.%"))).all()
        assert set(actions) == {"automation.installation.create", "automation.installation.update", "automation.installation.enable"}
        session.commit()


def test_install_appointment_confirmation_compiles_content_and_recipient_target(migrated_db):
    recipe = recipes.get_recipe("appointment_confirmation")
    with SessionLocal() as session:
        installation = install(session, recipe.recipe_id, {"channel": "whatsapp"}, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        assert (rule.event_type, rule.channel, rule.recipient_target, rule.content) == (
            "appointment.booked", "whatsapp", "customer", recipe.content,
        )


def test_assistant_install_requires_executor_origin(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        with pytest.raises(PermissionError):
            install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="assistant")
        assert install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="assistant", executor_origin=True)


def test_uninstall_preserves_installation_rule_and_execution_history(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        installation = install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        event = publish_event(
            session, event_type="case.created", entity_type="case", entity_id="1",
            payload={}, dedupe_key="uninstall:event",
        )
        operation = NotificationOperation(recipient="customer", channel="email", content="History", source_entity="case", source_id="1", idempotency_key="uninstall:operation")
        session.add(operation)
        session.flush()
        execution = AutomationExecution(rule_id=rule.id, event_id=event.id, execution_key="uninstall:exec", outcome="enqueued", operation_id=operation.id)
        session.add(execution)
        session.flush()
        installation_id, rule_id = installation.id, rule.id

        uninstall(session, installation, actor="admin")
        session.flush()

        assert get_installation(session, installation_id) is not None
        assert session.get(AutomationInstallation, installation_id).removed_at is not None
        assert session.get(AutomationInstallation, installation_id).removed_by == "admin"
        assert session.scalar(select(AutomationRule).where(AutomationRule.id == rule_id)).removed_at is not None
        preserved_execution = session.scalar(select(AutomationExecution).where(AutomationExecution.rule_id == rule_id))
        assert preserved_execution.operation_id == operation.id
        assert session.get(NotificationOperation, operation.id).idempotency_key == "uninstall:operation"
        assert session.get(AutomationRule, rule_id).installation_id == installation_id
        actions = session.scalars(select(AuditLog.action).where(AuditLog.action == "automation.installation.remove")).all()
        assert actions == ["automation.installation.remove"]
        # A live recipe slot is freed without deleting the historical installation.
        assert install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin").id != installation_id
        session.commit()


def test_disable_cancels_pending_and_retryable_but_preserves_in_flight(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        installation = install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        event = publish_event(session, event_type="case.created", entity_type="case", entity_id="cancel", payload={}, dedupe_key="cancel:event")
        operations = [
            NotificationOperation(recipient="customer", channel="email", content="Queued", source_entity="case", source_id="1", idempotency_key=f"cancel:{status}", status=status, attempts=attempts)
            for status, attempts in (("pending", 0), ("retryable", 5), ("sending", 1))
        ]
        session.add_all(operations)
        session.flush()
        session.add_all([AutomationExecution(rule_id=rule.id, event_id=event.id, execution_key=f"cancel:{index}", outcome="enqueued", operation_id=operation.id) for index, operation in enumerate(operations)])
        session.flush()
        assert cancellation_counts(session, installation) == {"cancelled": 2, "in_flight": 1}
        original_parameters = dict(installation.parameters)
        set_enabled(session, installation, False, actor="admin")
        session.commit()
        for operation in operations:
            session.refresh(operation)
        assert [operation.status for operation in operations] == ["cancelled", "cancelled", "sending"]
        assert [operation.attempts for operation in operations] == [0, 5, 1]
        assert installation.enabled is False and installation.parameters == original_parameters
        attempted = []
        assert notifications.process_operation(session, operations[0].id, deliver=lambda *_: attempted.append(True)) is False
        assert attempted == []


def test_provider_failure_after_deactivation_does_not_schedule_retry(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        installation = install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        event = publish_event(session, event_type="case.created", entity_type="case", entity_id="retry-race", payload={}, dedupe_key="retry-race:event")
        operation = NotificationOperation(recipient="customer", channel="email", content="Failure", source_entity="case", source_id="retry-race", idempotency_key="retry-race:operation")
        session.add(operation)
        session.flush()
        session.add(AutomationExecution(rule_id=rule.id, event_id=event.id, execution_key="retry-race:execution", outcome="enqueued", operation_id=operation.id))
        session.commit()
        installation_id, operation_id = installation.id, operation.id

    def deactivate_then_fail(*_):
        with SessionLocal() as control:
            installation = control.get(AutomationInstallation, installation_id)
            assert cancellation_counts(control, installation) == {"cancelled": 0, "in_flight": 1}
            set_enabled(control, installation, False, actor="admin")
            control.commit()
            assert control.get(NotificationOperation, operation_id).status == "sending"
        raise RuntimeError("temporary provider failure")

    with SessionLocal() as session:
        # The delivery sweep is the production path: it yields its transaction before the provider call.
        assert notifications.process_operation(
            session, operation_id, deliver=deactivate_then_fail, yield_transaction=True
        ) is False
        session.commit()
        operation = session.get(NotificationOperation, operation_id)
        assert operation.status == "cancelled"
        assert operation.error == "Automation deactivated before retry scheduling"
        assert operation.attempts == 1


def test_uninstall_without_compiled_rule_is_safe(migrated_db, synthetic_recipe):
    with SessionLocal() as session:
        installation = install(session, SYNTHETIC.recipe_id, {"channel": "email"}, actor="admin")
        session.execute(
            AutomationRule.__table__.delete().where(AutomationRule.installation_id == installation.id)
        )
        session.flush()
        uninstall(session, installation, actor="admin")
        session.flush()
        assert get_installation(session, installation.id).removed_at is not None
        session.commit()
