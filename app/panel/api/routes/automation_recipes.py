from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User
from app.panel.api.deps import require_admin_json
from app.panel.api.serializers import to_installation_dict, to_recipe_dict
from app.panel.deps import get_db
from app.services import automation_installations, automation_preview
from app.services.notification_recipients import CATEGORY_LABELS
from app.services.recipes import RECIPES, RECIPIENT_CATEGORY_KEY, available_channels

router = APIRouter(tags=["panel-api-automation-recipes"])


class InstallationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe_id: str
    parameters: dict[str, object]


class ParametersBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parameters: dict[str, object]


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="automation installation not found")


def _installation(session: Session, installation_id: int):
    installation = automation_installations.get_installation(session, installation_id)
    if installation is None or installation.removed_at is not None:
        raise _not_found()
    return installation


def _recipe_payload(session: Session, recipe) -> dict:
    payload = to_recipe_dict(recipe)
    offered = available_channels(session, recipe)
    payload["channel_allowed"] = [
        channel for channel in payload["channel_allowed"] if channel in offered
    ]
    if recipe.global_recipient_categories:
        for parameter in payload["parameters"]:
            if parameter["key"] == RECIPIENT_CATEGORY_KEY:
                parameter["choices"] = [
                    {
                        "value": category,
                        "label": CATEGORY_LABELS.get(category, category),
                    }
                    for category in sorted(recipe.global_recipient_categories)
                ]
    return payload


@router.get("/automation-recipes")
def list_recipes(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return {"recipes": [_recipe_payload(session, recipe) for recipe in RECIPES.values()]}


@router.get("/automation-installations")
def list_installations(session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    try:
        return {"installations": [to_installation_dict(item) for item in automation_installations.list_installations(session)]}
    except Exception:
        session.rollback()
        raise


@router.post("/automation-installations", status_code=status.HTTP_201_CREATED)
def create_installation(body: InstallationBody, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    try:
        installation = automation_installations.install(session, body.recipe_id, body.parameters, actor=current.username)
        session.commit()
        return {"installation": to_installation_dict(installation)}
    except automation_installations.RecipeAlreadyInstalled:
        session.rollback()
        raise HTTPException(status_code=409, detail="recipe already installed")
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="recipe already installed")
    except ValueError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error))
    except Exception:
        session.rollback()
        raise


@router.patch("/automation-installations/{installation_id}")
def update_installation(installation_id: int, body: ParametersBody, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    try:
        installation = _installation(session, installation_id)
        automation_installations.update_parameters(session, installation, body.parameters, actor=current.username)
        session.commit()
        return {"installation": to_installation_dict(installation)}
    except HTTPException:
        session.rollback()
        raise
    except ValueError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error))
    except Exception:
        session.rollback()
        raise


def _set_enabled(installation_id: int, enabled: bool, session: Session, current: User) -> dict:
    try:
        installation = automation_installations._lock_installation(session, installation_id)
        if installation.removed_at is not None:
            raise _not_found()
        impact = automation_installations.cancellation_counts(session, installation) if not enabled else {"cancelled": 0, "in_flight": 0}
        automation_installations.set_enabled(session, installation, enabled, actor=current.username)
        session.commit()
        return {"ok": True, "installation": to_installation_dict(installation), **impact}
    except HTTPException:
        session.rollback()
        raise
    except automation_installations.IncompleteRecipientConfiguration as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error))
    except ValueError:
        session.rollback()
        raise _not_found()
    except Exception:
        session.rollback()
        raise


@router.post("/automation-installations/{installation_id}/enable")
def enable_installation(installation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    return _set_enabled(installation_id, True, session, current)


@router.post("/automation-installations/{installation_id}/disable")
def disable_installation(installation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    return _set_enabled(installation_id, False, session, current)


@router.get("/automation-installations/{installation_id}/impact")
def installation_impact(installation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    installation = _installation(session, installation_id)
    return automation_installations.cancellation_counts(session, installation)


@router.get("/automation-installations/{installation_id}/preview")
def installation_preview(installation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    """Read-only preview of the sends the installation would enqueue if enabled now.

    Works for inactive installations (nothing historical is promised, S4/S14).
    Unknown ids answer 404; a removed installation also answers 404 with a
    distinct detail because a removed recipe slot is historical and can never be
    activated again (reinstalling creates a new id)."""
    installation = automation_installations.get_installation(session, installation_id)
    if installation is None:
        raise _not_found()
    if installation.removed_at is not None:
        raise HTTPException(status_code=404, detail="automation installation removed")
    return automation_preview.preview_pending(session, installation)


@router.delete("/automation-installations/{installation_id}")
def delete_installation(installation_id: int, session: Session = Depends(get_db), current: User = Depends(require_admin_json)) -> dict:
    try:
        installation = _installation(session, installation_id)
        impact = automation_installations.uninstall(session, installation, actor=current.username)
        session.commit()
        return {"ok": True, **impact}
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
