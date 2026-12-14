"""Owner-scoped project registry and creation."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import InternalChatThread, Project, User
from app.panel.api.deps import require_agent_surface_json
from app.panel.api.routes.realtime import publish_sidebar_change
from app.panel.api.serializers import to_project_dict
from app.panel.deps import get_db
from app.services import projects as project_service

router = APIRouter(tags=["panel-api-projects"])


class ProjectRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)


class ProjectMoveFilesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_slug: str = Field(min_length=1, max_length=100)


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    purpose: str = Field(min_length=1, max_length=500)


@router.get("/projects")
def projects_list(
    session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json)
) -> dict:
    # First use of the organizational surface: every user owns one General folder (S4).
    # Provisioning is idempotent, so a repeated listing creates nothing.
    project_service.ensure_general(session, current.id)
    session.flush()
    return {"projects": [to_project_dict(project) for project in session.scalars(select(Project).where(Project.owner_id == current.id).order_by(Project.slug))]}


@router.get("/projects/{slug}")
def project_detail(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json)
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    # Only the registry fields travel: instructions, skills and the inherited tool
    # ceiling are no longer configuration this surface can show or write (S1, S16).
    return {"project": to_project_dict(project)}


@router.get("/projects/{slug}/deletion-impact")
def project_deletion_impact(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json),
) -> dict:
    if slug == "default":
        raise HTTPException(status_code=400, detail="default project cannot be deleted")
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    counts, *_ = project_service.deletion_impact(session, project, owner_id=current.id)
    return {"impact": counts}


@router.get("/projects/{slug}/agents")
def project_agents(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json)
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    thread = session.scalar(
        select(InternalChatThread)
        .where(InternalChatThread.proyecto == slug, InternalChatThread.user_id == current.id)
        .order_by(InternalChatThread.updated_at.desc(), InternalChatThread.id.desc())
        .limit(1)
    )
    live = (thread.assistant_state or {}).get("live") if thread else None
    latest_run = None
    if isinstance(live, dict) and live.get("status"):
        latest_run = {
            "status": live["status"],
            "tool": live.get("tool"),
            "at": thread.updated_at.isoformat() if thread.updated_at else None,
        }

    return {
        "agents": [
            {"key": "orchestrator", "name": "Orquestador", "role": "Asistente del proyecto",
             "description": "Responde consultas del proyecto y ejecuta las herramientas disponibles según la solicitud.", "read_only": False},
            {"key": "verifier", "name": "Verificador", "role": "Verificación independiente",
             "description": "Contrasta un criterio con evidencia y, cuando corresponde, consulta herramientas de solo lectura.", "read_only": True},
            {"key": "explorer", "name": "Explorador", "role": "Investigación de solo lectura",
             "description": "Investiga mediante las herramientas de solo lectura habilitadas para la delegación.", "read_only": True},
        ],
        "latest_run": latest_run,
    }


@router.patch("/projects/{slug}")
def project_rename(
    slug: str, payload: ProjectRenameRequest, session: Session = Depends(get_db),
    current: User = Depends(require_agent_surface_json),
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        project = project_service.rename(session, project, payload.name, owner_id=current.id, actor=current.username)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="project alias already exists") from exc
    publish_sidebar_change("projects", recipient=current.id)
    return {"project": to_project_dict(project)}


@router.post("/projects/{slug}/archive")
def project_archive(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json),
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        project = project_service.archive(session, project, owner_id=current.id, actor=current.username)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    publish_sidebar_change("projects", recipient=current.id)
    return {"project": to_project_dict(project)}


@router.post("/projects/{slug}/reactivate")
def project_reactivate(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json),
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    project = project_service.reactivate(session, project, owner_id=current.id, actor=current.username)
    session.commit()
    publish_sidebar_change("projects", recipient=current.id)
    return {"project": to_project_dict(project)}


@router.post("/projects/{slug}/move-files")
def project_move_files(
    slug: str, payload: ProjectMoveFilesRequest, session: Session = Depends(get_db),
    current: User = Depends(require_agent_surface_json),
) -> dict:
    source = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    target = session.scalar(select(Project).where(Project.slug == payload.target_slug, Project.owner_id == current.id))
    if source is None or target is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        counts = project_service.move_files(session, source, target, owner_id=current.id, actor=current.username)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Both worktrees changed: the source lost its files and the target gained them.
    publish_sidebar_change("files", slug, recipient=current.id)
    publish_sidebar_change("files", payload.target_slug, recipient=current.id)
    return {"ok": True, **counts}


@router.delete("/projects/{slug}")
def project_delete(
    slug: str, session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json),
) -> dict:
    project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == current.id))
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        counts = project_service.delete_project(session, project, owner_id=current.id, actor=current.username)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    publish_sidebar_change("projects", recipient=current.id)
    return {"ok": True, "deleted": counts}


@router.post("/projects", status_code=201)
def projects_create(
    payload: ProjectCreateRequest,
    session: Session = Depends(get_db), current: User = Depends(require_agent_surface_json),
) -> dict:
    try:
        project = project_service.create(session, payload.slug, payload.name, payload.purpose, owner_id=current.id)
    except project_service.ProjectSlugConflictError as exc:
        # The panel contract for a duplicate slug has always been 409; the service now
        # pre-validates it with a typed error instead of letting the constraint raise.
        raise HTTPException(status_code=409, detail="project slug already exists") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(project, project_service.ProjectResult):
        return JSONResponse(status_code=409, content={
            "detail": "project purpose conflicts with existing projects",
            "candidates": [{"slug": item.slug, "name": item.name, "similarity": item.similarity} for item in project.candidates],
        })
    try:
        session.flush()
        created = {"project": to_project_dict(project)}
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="project slug already exists") from exc
    publish_sidebar_change("projects", recipient=current.id)
    return created
