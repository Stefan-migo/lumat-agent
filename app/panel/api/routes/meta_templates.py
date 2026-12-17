"""Admin Meta template snapshot, read-only sync and local registry routes (S8)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.models import User
from app.panel.api.deps import require_admin_json
from app.panel.api.serializers import to_template_dict
from app.panel.deps import get_db
from app.services import meta_templates

router = APIRouter(tags=["panel-api-meta-templates"])


@router.get("/meta-templates")
def list_meta_templates(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return meta_templates.templates_state(session)


@router.post("/meta-templates/sync")
def sync_meta_templates(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    try:
        meta_templates.sync_meta_templates(session, actor=current.username)
        return meta_templates.templates_state(session)
    except meta_templates.MetaTemplatesError as exc:
        session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise


@router.post("/meta-templates/{name}/register-local")
def register_local_template(
    name: str,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    try:
        template = meta_templates.register_local_template(session, name, created_by=current.username)
        return {"ok": True, "template": to_template_dict(template)}
    except meta_templates.MetaTemplateNotFound as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except meta_templates.MetaTemplateValidationError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise
