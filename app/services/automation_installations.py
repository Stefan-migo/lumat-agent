"""Persistence and compilation of installed automation recipes."""

from datetime import datetime, timezone

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.models import AutomationExecution, AutomationInstallation, AutomationRule, NotificationOperation
from app.services.audit import record_audit
from app.services.recipes import (
    configured_channels,
    get_recipe,
    parameters_send_modality,
    primary_channel_for_parameters,
    recipient_source_and_category,
    validate_channel_requirements,
)


class RecipeAlreadyInstalled(ValueError):
    """Raised when the catalog recipe already has a persisted installation."""


class IncompleteRecipientConfiguration(ValueError):
    """Raised when an admin-targeted installation has no valid recipient list."""


def lock_recipe_installations_for_write(session: Session) -> None:
    """Serialize approved recipe installs so the live-recipe check cannot race an insert."""
    if callable(getattr(session, "execute", None)):
        session.execute(text("LOCK TABLE automation_installations IN SHARE ROW EXCLUSIVE MODE"))


def active_installation_id(session: Session, recipe_id: str) -> int | None:
    return session.scalar(
        select(AutomationInstallation.id)
        .where(
            AutomationInstallation.recipe_id == recipe_id,
            AutomationInstallation.removed_at.is_(None),
        )
        .order_by(AutomationInstallation.id)
    )


def latest_installation_id(session: Session, recipe_id: str) -> int | None:
    return session.scalar(
        select(func.max(AutomationInstallation.id)).where(
            AutomationInstallation.recipe_id == recipe_id
        )
    )


def install_preconditions_snapshot(
    session: Session, recipe_id: str, parameters: dict
) -> dict:
    return {
        "recipe_id": recipe_id,
        "parameters": parameters,
        "active_installation_id": active_installation_id(session, recipe_id),
        "latest_installation_id": latest_installation_id(session, recipe_id),
    }


def installation_snapshot(installation: AutomationInstallation) -> dict:
    return {
        "id": installation.id,
        "recipe_id": installation.recipe_id,
        "parameters": installation.parameters or {},
        "enabled": installation.enabled,
        "activated_at": installation.activated_at.isoformat() if installation.activated_at else None,
        "send_modality": installation.send_modality,
        "primary_channel": installation.primary_channel,
        "created_by": installation.created_by,
        "created_at": installation.created_at.isoformat() if installation.created_at else None,
        "updated_at": installation.updated_at.isoformat() if installation.updated_at else None,
        "removed_at": installation.removed_at.isoformat() if installation.removed_at else None,
        "removed_by": installation.removed_by,
    }


def _recipient_configuration_error(
    session: Session, installation: AutomationInstallation
) -> str | None:
    recipe = get_recipe(installation.recipe_id)
    if recipe is None or recipe.recipient_target != "admin":
        return None
    try:
        validated = recipe.validate_parameters(installation.parameters or {})
    except ValueError as error:
        return str(error)
    try:
        validate_channel_requirements(session, recipe, validated)
    except ValueError as error:
        return str(error)
    from app.services.automation import resolve_recipients
    from app.services.recipes import RECIPIENT_SOURCE_GLOBAL

    source, category = recipient_source_and_category(validated)
    channels = configured_channels(validated)
    if source == RECIPIENT_SOURCE_GLOBAL:
        for channel in channels:
            if not resolve_recipients(
                session,
                recipient_target="admin",
                channel=channel,
                payload=None,
                parameters=validated,
            ):
                return (
                    f"inherited recipient category {category} has no recipients for channel {channel}"
                )
    return None


def _compile(session: Session, installation: AutomationInstallation, actor: str) -> AutomationRule:
    recipe = get_recipe(installation.recipe_id)
    fields = recipe.compile_rule_fields(installation.parameters or {})
    rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
    if rule is None:
        rule = AutomationRule(
            name=recipe.name,
            **fields,
            enabled=installation.enabled,
            created_by=actor,
            installation_id=installation.id,
        )
        session.add(rule)
    else:
        rule.name = recipe.name
        for key, value in fields.items():
            setattr(rule, key, value)
        rule.enabled = installation.enabled
    return rule


def install(
    session: Session,
    recipe_id: str,
    parameters: dict,
    *,
    actor: str,
    executor_origin: bool = False,
) -> AutomationInstallation:
    if actor == "assistant" and not executor_origin:
        raise PermissionError("assistant installations must originate from the approved tool executor")
    recipe = get_recipe(recipe_id)
    if recipe is None:
        raise ValueError("unknown recipe")
    if session.scalar(select(AutomationInstallation).where(AutomationInstallation.recipe_id == recipe_id, AutomationInstallation.removed_at.is_(None))) is not None:
        raise RecipeAlreadyInstalled("recipe already installed")
    validated = recipe.validate_parameters(parameters)
    validate_channel_requirements(session, recipe, validated)
    installation = AutomationInstallation(
        recipe_id=recipe_id,
        parameters=validated,
        enabled=False,
        send_modality=parameters_send_modality(validated),
        primary_channel=primary_channel_for_parameters(validated),
        created_by=actor,
    )
    session.add(installation)
    session.flush()
    _compile(session, installation, actor)
    session.flush()
    record_audit(session, actor=actor, action="automation.installation.create", entity="automation_installation", entity_id=str(installation.id), after=installation_snapshot(installation))
    return installation


def update_parameters(session: Session, installation: AutomationInstallation, parameters: dict, *, actor: str) -> AutomationInstallation:
    before = installation_snapshot(installation)
    recipe = get_recipe(installation.recipe_id)
    if recipe is None:
        raise ValueError("unknown recipe")
    validated = recipe.validate_parameters(parameters)
    validate_channel_requirements(session, recipe, validated)
    installation.parameters = validated
    installation.send_modality = parameters_send_modality(validated)
    installation.primary_channel = primary_channel_for_parameters(validated)
    _compile(session, installation, actor)
    session.flush()
    record_audit(session, actor=actor, action="automation.installation.update", entity="automation_installation", entity_id=str(installation.id), before=before, after=installation_snapshot(installation))
    return installation


def _lock_installation(session: Session, installation_id: int) -> AutomationInstallation:
    # populate_existing refreshes a copy already in the session identity map:
    # after waiting on the row lock the stale snapshot must not be trusted (a
    # concurrent enable would otherwise restamp `activated_at`).
    installation = session.scalar(
        select(AutomationInstallation)
        .where(AutomationInstallation.id == installation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if installation is None:
        raise ValueError("automation installation not found")
    return installation


def cancellation_counts(session: Session, installation: AutomationInstallation) -> dict[str, int]:
    operation_ids = select(AutomationExecution.operation_id).join(AutomationRule, AutomationRule.id == AutomationExecution.rule_id).where(
        AutomationRule.installation_id == installation.id, AutomationExecution.operation_id.is_not(None)
    ).distinct()
    pending = int(session.scalar(select(func.count()).select_from(NotificationOperation).where(
        NotificationOperation.id.in_(operation_ids), NotificationOperation.status.in_(("pending", "retryable"))
    )) or 0)
    in_flight = int(session.scalar(select(func.count()).select_from(NotificationOperation).where(
        NotificationOperation.id.in_(operation_ids), NotificationOperation.status == "sending"
    )) or 0)
    return {"cancelled": pending, "in_flight": in_flight}


def cancel_pending(session: Session, installation: AutomationInstallation) -> dict[str, int]:
    operation_ids = select(AutomationExecution.operation_id).join(AutomationRule, AutomationRule.id == AutomationExecution.rule_id).where(
        AutomationRule.installation_id == installation.id, AutomationExecution.operation_id.is_not(None)
    )
    result = session.execute(
        update(NotificationOperation)
        .where(
            NotificationOperation.id.in_(operation_ids),
            NotificationOperation.status.in_(("pending", "retryable")),
        )
        .values(status="cancelled", error="Automation deactivated before sending")
        .returning(NotificationOperation.id)
    )
    cancelled_ids = list(result.scalars())
    in_flight = int(
        session.scalar(
            select(func.count())
            .select_from(NotificationOperation)
            .where(
                NotificationOperation.id.in_(operation_ids),
                NotificationOperation.status == "sending",
            )
        )
        or 0
    )
    if cancelled_ids:
        from app.services import contextual_contexts

        contextual_contexts.cancel_pending_contexts_for_operations(
            session, cancelled_ids, reason="Automation deactivated before sending"
        )
    return {"cancelled": len(cancelled_ids), "in_flight": in_flight}


def set_enabled(session: Session, installation: AutomationInstallation, enabled: bool, *, actor: str) -> AutomationInstallation:
    installation = _lock_installation(session, installation.id)
    recipient_error = _recipient_configuration_error(session, installation)
    if enabled and recipient_error is not None:
        raise IncompleteRecipientConfiguration(
            f"recipient configuration is incomplete: {recipient_error}"
        )
    before = installation_snapshot(installation)
    was_enabled = installation.enabled
    installation.enabled = enabled
    if enabled and not was_enabled:
        # Only a disabled -> enabled transition starts a new activation window.
        # A repeated enable (double POST /enable, two concurrent requests) keeps
        # the existing stamp so it cannot drop the eligible window.
        installation.activated_at = datetime.now(timezone.utc)
    if recipient_error is None:
        _compile(session, installation, actor)
    else:
        # An incomplete legacy admin row cannot be recompiled until edited,
        # but it must still be possible to disable it safely.
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        if rule is not None:
            rule.enabled = installation.enabled
    counts = cancel_pending(session, installation) if not enabled else {"cancelled": 0, "in_flight": 0}
    session.flush()
    action = "automation.installation.enable" if enabled else "automation.installation.disable"
    record_audit(session, actor=actor, action=action, entity="automation_installation", entity_id=str(installation.id), before=before, after={**installation_snapshot(installation), **counts})
    return installation


def get_installation(session: Session, installation_id: int) -> AutomationInstallation | None:
    return session.get(AutomationInstallation, installation_id)


def list_installations(session: Session) -> list[AutomationInstallation]:
    return list(session.scalars(select(AutomationInstallation).where(AutomationInstallation.removed_at.is_(None)).order_by(AutomationInstallation.id)))


def uninstall(session: Session, installation: AutomationInstallation, *, actor: str) -> dict[str, int]:
    """Logically remove an installation while preserving its full execution history."""
    installation = _lock_installation(session, installation.id)
    before = installation_snapshot(installation)
    now = datetime.now(timezone.utc)
    installation.enabled = False
    installation.removed_at = now
    installation.removed_by = actor
    rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id).with_for_update())
    if rule is not None:
        rule.enabled = False
        rule.removed_at = now
        rule.removed_by = actor
    counts = cancel_pending(session, installation)
    session.flush()
    record_audit(session, actor=actor, action="automation.installation.remove", entity="automation_installation", entity_id=str(installation.id), before=before, after={**installation_snapshot(installation), **counts})
    return counts
