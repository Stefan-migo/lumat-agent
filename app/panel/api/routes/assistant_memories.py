"""Owner-scoped audit API for the assistant's memory axes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.chat.assistant.tools.registry import BUSINESS_MEMORY_ROLES
from app.models import Memory, MemoryStatus, Project, User
from app.panel.api.deps import get_current_user_json
from app.panel.api.routes.realtime import publish_sidebar_change
from app.panel.api.serializers import to_assistant_memory_dict
from app.panel.deps import get_db
from app.services import projects as project_service
from app.services import tukulpan
from app.services.audit import record_audit

router = APIRouter(tags=["panel-api-assistant-memories"])

logger = logging.getLogger(__name__)


def _require_business_memory_role(current: User) -> None:
    if current.role.value not in BUSINESS_MEMORY_ROLES:
        raise HTTPException(status_code=403, detail="panel role required")


def _find_owned_project(session: Session, current: User, slug: str) -> Project | None:
    """Resolve one project by normalized slug, and only when the caller owns it.

    Another operator's project may share the slug (`projects` is unique per owner),
    so ownership is the identity that keeps the two memory namespaces apart.
    """
    return session.scalar(
        select(Project).where(
            func.lower(func.btrim(Project.slug)) == project_service.normalize_slug(slug),
            Project.owner_id == current.id,
        )
    )


def _owned_project_or_404(session: Session, current: User, slug: str) -> Project:
    project = _find_owned_project(session, current, slug)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


def _owned_memory_or_404(session: Session, current: User, memory_id: int) -> Memory:
    """Return only a canonical row on an axis the caller owns.

    The user axis belongs to the authenticated owner; the project axis belongs to
    the owner of the project named by `proyecto`. A row owned by the caller but on
    another axis (thread or client) is not deletable through this surface.
    """
    row = session.scalar(
        select(Memory).where(
            Memory.id == memory_id,
            Memory.owner_id == current.id,
            Memory.status != MemoryStatus.ARCHIVED,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="memory not found")
    if (
        row.scope == "user"
        and row.entity_id == tukulpan.user_memory_entity(current.id)
        and row.proyecto == tukulpan.WRITABLE_PROYECTO
    ):
        return row
    if (
        row.scope == "agent"
        and row.proyecto != tukulpan.WRITABLE_PROYECTO
        and row.entity_id == tukulpan.agent_memory_entity(row.proyecto)
        and _find_owned_project(session, current, row.proyecto) is not None
    ):
        return row
    raise HTTPException(status_code=404, detail="memory not found")


def _user_axis_rows(session: Session, current: User) -> list[Memory]:
    return list(session.scalars(
        select(Memory)
        .where(
            Memory.scope == "user",
            Memory.entity_id == f"user:{current.id}",
            Memory.owner_id == current.id,
            Memory.proyecto == "default",
            Memory.status != MemoryStatus.ARCHIVED,
        )
        .order_by(Memory.created_at.desc(), Memory.id.desc())
    ).all())


def _project_axis_dict(row: Memory) -> dict:
    """A project-axis row names its group at the API boundary.

    The user axis keeps its historical allow-listed shape, so the two groups are
    distinguishable without changing the response the existing audit surface reads:
    `memories` is the person, `project.memories` is the project, and every row there
    also says `axis: "project"` plus its `proyecto`.
    """
    return {**to_assistant_memory_dict(row), "axis": "project", "proyecto": row.proyecto}


@router.get("/assistant/memories")
def assistant_memories_list(
    project: str | None = None,
    session: Session = Depends(get_db),
    current: User = Depends(get_current_user_json),
) -> dict:
    """List the caller's active user-axis memories, plus one owned project's axis.

    Without `project` the response keeps its previous shape exactly. With it, the
    response adds a `project` group (`slug`, `name`, `memories`) for a project the
    caller owns; an unknown or foreign slug is a 404, never another operator's rows.
    """
    _require_business_memory_role(current)
    payload: dict = {
        "memories": [to_assistant_memory_dict(row) for row in _user_axis_rows(session, current)],
    }
    if project:
        project_row = _owned_project_or_404(session, current, project)
        rows = [
            row
            for row in tukulpan.list_for_entity(
                session,
                scope="agent",
                entity_id=tukulpan.agent_memory_entity(project_row.slug),
                proyecto=project_row.slug,
                owner_id=current.id,
            )
            if row.status != MemoryStatus.ARCHIVED
        ]
        rows.sort(key=lambda row: (row.created_at, row.id), reverse=True)
        payload["project"] = {
            "slug": project_row.slug,
            "name": project_row.name,
            "memories": [_project_axis_dict(row) for row in rows],
        }
    return payload


@router.delete("/assistant/memories/{memory_id}", status_code=204)
def assistant_memory_delete(
    memory_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(get_current_user_json),
) -> Response:
    """Delete one memory the caller owns, on the user or an owned project axis."""
    _require_business_memory_role(current)
    row = _owned_memory_or_404(session, current, memory_id)
    project_slug = row.proyecto if row.scope == "agent" else None
    try:
        tukulpan.delete(session, memory_id)
        record_audit(
            session,
            actor=current.username,
            action="memory.deleted",
            entity="memory",
            entity_id=str(memory_id),
            before={
                "owner_id": current.id,
                "topic_key": row.topic_key,
                "axis": row.scope,
                "proyecto": row.proyecto,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        logger.exception("assistant memory delete failed for memory %s", memory_id)
        raise HTTPException(status_code=500, detail="failed to delete memory")
    # After the commit: a client that refetches on the signal must see the deletion.
    publish_sidebar_change("memories", project_slug, recipient=current.id)
    return Response(status_code=204)
