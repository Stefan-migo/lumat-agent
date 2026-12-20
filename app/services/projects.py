"""Minimal registry operations for agent-owned project namespaces."""

from dataclasses import dataclass
import re
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.services import kb

SIMILARITY_THRESHOLD = 0.85
MAX_CANDIDATES = 3

# Every user owns one General folder (S4). Its slug is per owner, so the same name
# names a different folder for each user, and the owner-scoped unique index keeps it
# to exactly one row.
GENERAL_SLUG = "general"
GENERAL_NAME = "General"
# The column is required; the folder is organizational, so this text never describes a
# purpose and the General is excluded from purpose matching (see `create`).
GENERAL_PURPOSE = "Personal general folder"


class ProjectSlugConflictError(ValueError):
    """A normalized project slug already exists for this owner."""

    def __init__(self, slug: str):
        self.slug = slug
        super().__init__(f"project slug {slug!r} already exists")


class ProjectAliasConflictError(ValueError):
    """A project alias already exists for this owner."""

    def __init__(self, alias: str):
        self.alias = alias
        super().__init__(f"project alias {alias!r} already exists")


@dataclass(frozen=True)
class _ProjectAuthorization:
    """Opaque capability issued by this service for one active namespace."""

    slug: str
    owner_id: int | None = None


@dataclass(frozen=True)
class _ApprovedProjectDecision:
    """Approval decision issued only by the assistant execution boundary."""

    operation: str
    decision: dict[str, Any]
    purpose_embedding: list[float] | None = None


@dataclass(frozen=True)
class ProjectCandidate:
    slug: str
    name: str
    similarity: float


@dataclass(frozen=True)
class ProjectResult:
    project: models.Project | None
    candidates: list[ProjectCandidate]
    requires_approval: bool = False


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def normalize_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def _owner_filter(model, owner_id: int | None):
    return model.owner_id.is_(None) if owner_id is None else model.owner_id == owner_id


def project_snapshot(project: models.Project) -> dict:
    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "status": _status_value(project.status),
    }


def _candidate_snapshot(candidate: ProjectCandidate) -> dict:
    return {
        "slug": candidate.slug,
        "name": candidate.name,
        "similarity": float(candidate.similarity),
    }


def _slug_conflict_project(session: Session, normalized_slug: str, owner_id: int | None):
    return session.scalar(
        select(models.Project).where(
            _owner_filter(models.Project, owner_id),
            func.lower(func.btrim(models.Project.slug)) == normalized_slug,
        )
    )


def _purpose_duplicate_project(session: Session, normalized_purpose: str, owner_id: int | None):
    return session.scalar(
        select(models.Project).where(
            _owner_filter(models.Project, owner_id),
            models.Project.slug != GENERAL_SLUG,
            func.lower(func.regexp_replace(models.Project.purpose, r"\s+", " ", "g"))
            == normalized_purpose,
        )
    )


def create_conflict_snapshot(
    session: Session, slug: str, name: str, purpose: str, *,
    owner_id: int | None = None, purpose_embedding: list[float] | None = None,
) -> dict:
    """Deterministic create preconditions: normalized identity and current conflicts."""
    normalized_slug = normalize_slug(slug)
    normalized_purpose = normalize(purpose)
    slug_conflict = _slug_conflict_project(session, normalized_slug, owner_id)
    duplicate = _purpose_duplicate_project(session, normalized_purpose, owner_id)
    purpose_conflict = (
        _candidate_snapshot(ProjectCandidate(duplicate.slug, duplicate.name, 1.0))
        if duplicate is not None
        else None
    )
    if purpose_embedding is None:
        purpose_embedding = embed_purpose(purpose)
    semantic = _semantic_candidates(session, purpose_embedding, owner_id).candidates
    return {
        "slug": normalized_slug,
        "name": name.strip(),
        "purpose": normalized_purpose,
        "slug_conflict": None if slug_conflict is None else project_snapshot(slug_conflict),
        "purpose_conflict": purpose_conflict,
        "semantic_candidates": [_candidate_snapshot(candidate) for candidate in semantic],
    }


def project_aliases_snapshot(session: Session, project: models.Project) -> list[str]:
    return sorted(
        session.scalars(
            select(models.ProjectAlias.alias).where(models.ProjectAlias.project_id == project.id)
        ).all()
    )


def rename_preconditions_snapshot(
    session: Session, project: models.Project, name: str
) -> dict:
    new_name = name.strip()
    alias = normalize(new_name)
    slug_conflict = session.scalar(
        select(models.Project.slug)
        .where(
            _owner_filter(models.Project, project.owner_id),
            func.lower(models.Project.slug) == alias,
        )
        .order_by(models.Project.id)
    )
    alias_conflict = session.scalar(
        select(models.ProjectAlias.id)
        .where(
            _owner_filter(models.ProjectAlias, project.owner_id),
            models.ProjectAlias.alias == alias,
        )
        .order_by(models.ProjectAlias.id)
    )
    return {
        "project": project_snapshot(project),
        "target_alias": alias,
        "project_conflict": slug_conflict,
        "alias_conflict": alias_conflict,
    }


def archive_preconditions_snapshot(project: models.Project) -> dict:
    return {"project": project_snapshot(project)}


def lock_project_namespace_for_write(session: Session) -> None:
    """Take both project namespace table locks in the one fixed order (R3-001)."""
    if callable(getattr(session, "execute", None)):
        session.execute(text("LOCK TABLE projects IN SHARE ROW EXCLUSIVE MODE"))
        session.execute(text("LOCK TABLE project_aliases IN SHARE ROW EXCLUSIVE MODE"))


def embed_purpose(purpose: str) -> list[float]:
    embeddings, _ = kb.embed_texts([purpose])
    return embeddings[0]


def list(session: Session, owner_id: int | None = None) -> list[models.Project]:
    """Return every project, including archived entries."""
    return session.scalars(select(models.Project).where(models.Project.owner_id == owner_id).order_by(models.Project.slug)).all()


def find(
    session: Session,
    query: str,
    *,
    owner_id: int | None = None,
    _approval: _ApprovedProjectDecision | None = None,
) -> ProjectResult:
    """Resolve an exact slug or return at most three approval-bound candidates."""
    slug = normalize_slug(query)
    owner_filter = models.Project.owner_id.is_(None) if owner_id is None else models.Project.owner_id == owner_id
    exact = session.scalar(select(models.Project).where(owner_filter, func.lower(models.Project.slug) == slug))
    if exact is not None:
        return ProjectResult(project=exact, candidates=[])

    embeddings, _ = kb.embed_texts([query])
    result = _semantic_candidates(session, embeddings[0], owner_id)
    if _approval is not None and _approval.operation == "find":
        selected_slug = _approval.decision.get("selected_slug")
        if selected_slug and any(candidate.slug == selected_slug for candidate in result.candidates):
            project = session.scalar(select(models.Project).where(models.Project.slug == selected_slug, owner_filter))
            if project is not None:
                return ProjectResult(project=project, candidates=result.candidates)
    return result


def _semantic_candidates(session: Session, vector: list[float], owner_id: int | None = None) -> ProjectResult:
    similarity = (1 - models.Project.purpose_embedding.cosine_distance(vector)).label("similarity")
    owner_filter = models.Project.owner_id.is_(None) if owner_id is None else models.Project.owner_id == owner_id
    rows = session.execute(
        select(models.Project, similarity)
        .where(
            owner_filter,
            models.Project.slug != GENERAL_SLUG,
            models.Project.purpose_embedding.cosine_distance(vector) <= 1 - SIMILARITY_THRESHOLD,
        )
        .order_by(similarity.desc(), models.Project.slug, models.Project.id)
        .limit(MAX_CANDIDATES)
    ).all()
    candidates = [ProjectCandidate(row[0].slug, row[0].name, float(row[1])) for row in rows]
    return ProjectResult(project=None, candidates=candidates, requires_approval=bool(candidates))

def _create_decision(_approval: _ApprovedProjectDecision | None) -> dict[str, Any]:
    if _approval is None or _approval.operation != "create":
        return {}
    return _approval.decision if isinstance(_approval.decision, dict) else {}


def _resolve_create_conflict(
    session: Session,
    decision: dict[str, Any],
    candidates: list[ProjectCandidate],
    owner_id: int | None,
) -> tuple[models.Project | ProjectResult | None, bool]:
    """Answer a create conflict with the owner's decision, or raise the informed gate.

    `create_distinct` is consent to proceed, never consent to duplicate: once a conflict exists the
    only answers are reusing one of the projects *this call found* or asking for a deliberate
    duplicate (`create_anyway`) with that conflict on screen. Returning `(None, True)` means the
    owner already saw it and still wants a new project; anything else is the answer to return.
    """
    selected_slug = decision.get("selected_slug")
    if isinstance(selected_slug, str):
        if any(candidate.slug == selected_slug for candidate in candidates):
            owner_filter = (
                models.Project.owner_id.is_(None) if owner_id is None else models.Project.owner_id == owner_id
            )
            project = session.scalar(
                select(models.Project).where(models.Project.slug == selected_slug, owner_filter)
            )
            if project is not None:
                return project, False
        return ProjectResult(project=None, candidates=candidates, requires_approval=True), False
    if decision.get("create_anyway") is True:
        return None, True
    return ProjectResult(project=None, candidates=candidates, requires_approval=True), False


def create(
    session: Session,
    slug: str,
    name: str,
    purpose: str,
    *,
    owner_id: int | None = None,
    _approval: _ApprovedProjectDecision | None = None,
    purpose_embedding: "list[float] | None" = None,
) -> models.Project | ProjectResult:
    """Create a project only when no exact or semantic purpose candidate exists."""
    decision = _create_decision(_approval)
    normalized_slug = normalize_slug(slug)
    owner_filter = models.Project.owner_id.is_(None) if owner_id is None else models.Project.owner_id == owner_id
    if _slug_conflict_project(session, normalized_slug, owner_id) is not None:
        raise ProjectSlugConflictError(normalized_slug)
    normalized_purpose = normalize(purpose)
    duplicate = _purpose_duplicate_project(session, normalized_purpose, owner_id)
    if duplicate is not None:
        conflict = [ProjectCandidate(duplicate.slug, duplicate.name, 1.0)]
        resolved, create_now = _resolve_create_conflict(session, decision, conflict, owner_id)
        if not create_now:
            return resolved

    if purpose_embedding is None and _approval is not None:
        purpose_embedding = _approval.purpose_embedding
    if purpose_embedding is None:
        purpose_embedding = embed_purpose(purpose)
    semantic_result = _semantic_candidates(session, purpose_embedding, owner_id)
    if semantic_result.requires_approval:
        resolved, create_now = _resolve_create_conflict(
            session, decision, semantic_result.candidates, owner_id
        )
        if not create_now:
            return resolved

    project = models.Project(
        slug=normalized_slug,
        name=name.strip(),
        purpose=purpose.strip(),
        purpose_embedding=purpose_embedding,
        owner_id=owner_id,
    )
    session.add(project)
    return project


def find_general(session: Session, owner_id: int) -> models.Project | None:
    """This owner's General row, or ``None`` when it has not been provisioned yet.

    Status-agnostic on purpose: the owner-scoped unique index on the normalized slug makes
    this the user's single General row, so provisioning must find an archived one instead
    of reading "no active General" as "never provisioned" and creating a second folder.
    """
    return session.scalar(
        select(models.Project).where(
            models.Project.owner_id == owner_id,
            func.lower(func.btrim(models.Project.slug)) == GENERAL_SLUG,
        )
    )


def _active_general(session: Session, project: models.Project) -> models.Project:
    """Return ``project`` active, reactivating an archived General through the audited path.

    Archiving writes a status, it does not remove the folder: the row, its id, its files
    and folders and every other column stay exactly as they were. Reusing it is therefore
    the only repair that keeps the user's General contents, and it goes through the same
    `reactivate` operation the explicit route uses, so the audit trail keeps its shape.
    An already-active General is returned untouched, so a repeated listing writes nothing.

    Two recoveries can arrive holding the same archived row, so the decision is taken
    under a row lock that re-reads the status it protects: whoever wins the lock flips
    archived -> active and audits once, and whoever finds it already active writes
    nothing. Without the re-read, the loser keeps its pre-transition status in the
    identity map and audits a second, non-existent transition.
    """
    if _status_value(project.status) == "active":
        return project
    locked = session.scalars(
        select(models.Project)
        .where(models.Project.id == project.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    ).one_or_none()
    if locked is None:
        raise ValueError(f"project {project.slug!r} not found")
    if _status_value(locked.status) == "active":
        return locked
    return reactivate(session, locked, owner_id=locked.owner_id, actor="system")


def ensure_general(session: Session, owner_id: int) -> models.Project:
    """Return this owner's **active** General folder, creating it once (S4).

    Idempotent: a repeated first use finds the row, and two concurrent first uses
    converge through the owner-scoped unique index instead of duplicating the folder.

    Archiving cannot leave a user without a General (S4). The simple rail lists active
    projects, so an archived General would vanish from the rail while every thread
    creation in it answered 400: the user would own a folder and still be unable to use
    it. Provisioning therefore revives the owner's own row in place, keeping its id and
    its contents, instead of creating a replacement.

    Provisioning never embeds anything. The folder is organizational, its purpose only
    exists because the column is required, and `_semantic_candidates` excludes it by
    slug, so a zero vector carries exactly the information it needs. Calling the local
    embedder here would make the first `GET /projects` of a user fail whenever that
    model was unavailable, taking every project the user already had down with it.
    """
    existing = find_general(session, owner_id)
    if existing is not None:
        return _active_general(session, existing)
    project = models.Project(
        owner_id=owner_id,
        slug=GENERAL_SLUG,
        name=GENERAL_NAME,
        purpose=GENERAL_PURPOSE,
        purpose_embedding=[0.0] * kb.EMBED_DIMS,
        status=models.ProjectStatus.ACTIVE,
    )
    try:
        with session.begin_nested():
            session.add(project)
            session.flush()
    except IntegrityError:
        existing = find_general(session, owner_id)
        if existing is None:
            raise
        # The concurrent first use lost the race to a row that is now committed: reuse it
        # through the same activation rule, which also covers an archived winner.
        return _active_general(session, existing)
    return project


def agent_context(session: Session, proyecto: str, owner_id: int | None = None) -> _ProjectAuthorization:
    """Issue the canonical service capability for an active project namespace."""
    slug = normalize_slug(proyecto)
    owner_filter = models.Project.owner_id.is_(None) if owner_id is None else models.Project.owner_id == owner_id
    project = session.scalar(select(models.Project).where(models.Project.slug == slug, owner_filter))
    if project is None or _status_value(project.status) != "active":
        raise ValueError(f"project {proyecto!r} is not an active project")
    return _ProjectAuthorization(slug=project.slug, owner_id=project.owner_id)


def thread_context(session: Session, proyecto: str, owner_id: int) -> _ProjectAuthorization:
    """Resolve the active namespace a new thread binds to, provisioning General first.

    Binding a conversation to the owner's own General is what keeps that folder usable
    (S4): archiving writes a status, and a user must not have to list projects before a
    conversation can exist in the one folder they always own. Reviving it here reuses
    `ensure_general`, so it is the same row, contents and audited transition the listing
    performs — the repair belongs to the binding, not to browsing.

    The rule is deliberately narrow. Every other project resolves exactly as
    `agent_context` resolves it, so an archived non-General folder still refuses the
    thread. `default` never reaches this function: S14 decides it in `create_thread`,
    including which roles may bind to the business-shared memory.
    """
    if normalize_slug(proyecto) == GENERAL_SLUG:
        ensure_general(session, owner_id)
    return agent_context(session, proyecto, owner_id=owner_id)


def _project_id(project: models.Project | str) -> str:
    return project.slug if isinstance(project, models.Project) else normalize_slug(project)


def _status_value(status: models.ProjectStatus | str) -> str:
    return status.value if isinstance(status, models.ProjectStatus) else str(status)


def _resolve_owner_id(projects: tuple[models.Project | str, ...], owner_id: int | None) -> int | None:
    project_owners = {
        project.owner_id
        for project in projects
        if isinstance(project, models.Project) and project.owner_id is not None
    }
    if owner_id is None:
        if len(project_owners) > 1:
            raise ValueError("cannot merge projects across owners")
        owner_id = next(iter(project_owners), None)
    if any(project_owner != owner_id for project_owner in project_owners):
        raise ValueError("cannot merge projects across owners")
    return owner_id


def _lock_projects(
    session: Session,
    *projects: models.Project | str,
    owner_id: int | None = None,
    refresh: bool = False,
) -> dict[str, models.Project]:
    slugs = {_project_id(project) for project in projects}
    selected_owner = _resolve_owner_id(projects, owner_id)
    owner_filter = models.Project.owner_id.is_(None) if selected_owner is None else models.Project.owner_id == selected_owner
    statement = (
        select(models.Project)
        .where(models.Project.slug.in_(slugs), owner_filter)
        .order_by(models.Project.id)
        .with_for_update()
    )
    if refresh:
        statement = statement.execution_options(populate_existing=True)
    rows = session.scalars(statement).all()
    locked = {row.slug: row for row in rows}
    if len(locked) != len(slugs):
        missing = sorted(slugs - locked.keys())[0]
        raise ValueError(f"project {missing!r} not found")
    return locked


def lock_project_for_write(session: Session, slug: str, *, owner_id: int | None = None) -> models.Project:
    normalized = normalize_slug(slug)
    return _lock_projects(session, normalized, owner_id=owner_id, refresh=True)[normalized]


def _validate_namespace(session: Session, project: models.Project) -> None:
    """Validate that the namespace has no duplicate composite keys before mutation."""
    rows = session.execute(
        select(
            models.Memory.scope,
            models.Memory.entity_id,
            models.Memory.topic_key,
            func.count(models.Memory.id),
        )
        .where(models.Memory.proyecto == project.slug)
        .where(models.Memory.owner_id == project.owner_id)
        .group_by(models.Memory.scope, models.Memory.entity_id, models.Memory.topic_key)
        .having(func.count(models.Memory.id) > 1)
    ).all()
    if rows:
        raise ValueError(f"namespace migration failed for {project.slug!r}")


def _audit(session: Session, project_id: int, action: str, actor: str, before: Any, after: Any) -> None:
    session.add(models.ProjectAudit(
        project_id=project_id, actor=actor, action=action, before=before, after=after
    ))


def rename(session: Session, project: models.Project | str, name: str, *, owner_id: int | None = None, actor: str = "agent") -> models.Project:
    locked = _lock_projects(session, project, owner_id=owner_id)
    row = locked[_project_id(project)]
    _validate_namespace(session, row)
    old = {"slug": row.slug, "name": row.name, "status": _status_value(row.status)}
    new_name = name.strip()
    if not new_name:
        raise ValueError("project name cannot be empty")
    alias = normalize(new_name)
    conflict = rename_preconditions_snapshot(session, row, new_name)
    if conflict["project_conflict"] is not None or conflict["alias_conflict"] is not None:
        raise ValueError(f"project alias {alias!r} already exists")
    row.name = new_name
    session.add(models.ProjectAlias(project_id=row.id, owner_id=row.owner_id, alias=alias))
    _audit(session, row.id, "rename", actor, old, {"slug": row.slug, "name": new_name, "status": _status_value(row.status)})
    session.flush()
    return row


def archive(session: Session, project: models.Project | str, *, owner_id: int | None = None, actor: str = "agent") -> models.Project:
    locked = _lock_projects(session, project, owner_id=owner_id)
    row = locked[_project_id(project)]
    if row.slug == "default":
        raise ValueError("default project cannot be archived")
    old = {"slug": row.slug, "name": row.name, "status": _status_value(row.status)}
    row.status = models.ProjectStatus.ARCHIVED
    _audit(session, row.id, "archive", actor, old, {**old, "status": "archived"})
    session.flush()
    return row


def reactivate(session: Session, project: models.Project | str, *, owner_id: int | None = None, actor: str = "agent") -> models.Project:
    locked = _lock_projects(session, project, owner_id=owner_id)
    row = locked[_project_id(project)]
    old = {"slug": row.slug, "name": row.name, "status": _status_value(row.status)}
    row.status = models.ProjectStatus.ACTIVE
    _audit(session, row.id, "project.reactivate", actor, old, {**old, "status": "active"})
    session.flush()
    return row


def move_files(session: Session, source: models.Project | str, target: models.Project | str, *, owner_id: int | None = None, actor: str = "agent") -> dict:
    """Move project files and merge same-named folders while preserving the tree."""
    selected_owner = _resolve_owner_id((source, target), owner_id)
    locked = _lock_projects(session, source, target, owner_id=selected_owner)
    source_row, target_row = locked[_project_id(source)], locked[_project_id(target)]
    if source_row.id == target_row.id:
        raise ValueError("cannot move files to the same project")
    if source_row.owner_id != target_row.owner_id or source_row.owner_id != selected_owner:
        raise ValueError("cannot move files across owners")
    if _status_value(target_row.status) != "active":
        raise ValueError("target project must be active")

    folders = session.scalars(select(models.ProjectFolder).where(models.ProjectFolder.project_id == source_row.id).order_by(models.ProjectFolder.id)).all()
    target_folders = session.scalars(select(models.ProjectFolder).where(models.ProjectFolder.project_id == target_row.id)).all()
    folder_map: dict[int, int] = {}
    merged_folder_ids: list[int] = []
    by_parent_name = {(folder.parent_id, folder.name): folder for folder in target_folders}
    pending = folders.copy()
    while pending:
        remaining = []
        progressed = False
        for folder in pending:
            if folder.parent_id is not None and folder.parent_id not in folder_map:
                remaining.append(folder)
                continue
            parent_id = folder_map.get(folder.parent_id) if folder.parent_id is not None else None
            existing = by_parent_name.get((parent_id, folder.name))
            if existing is None:
                folder.project_id = target_row.id
                folder.parent_id = parent_id
                by_parent_name[(parent_id, folder.name)] = folder
                folder_map[folder.id] = folder.id
            else:
                folder_map[folder.id] = existing.id
                merged_folder_ids.append(folder.id)
            progressed = True
        if not progressed and remaining:
            raise ValueError("project folder hierarchy is invalid")
        pending = remaining

    files = session.scalars(select(models.ProjectFile).where(models.ProjectFile.project_id == source_row.id)).all()
    for file in files:
        file.project_id = target_row.id
        if file.folder_id is not None:
            file.folder_id = folder_map[file.folder_id]
        if file.kb_document_id is not None:
            document = session.get(models.KbDocument, file.kb_document_id)
            if document is not None:
                document.project_id = target_row.id
    for folder_id in merged_folder_ids:
        folder = session.get(models.ProjectFolder, folder_id)
        if folder is not None:
            session.delete(folder)
    _audit(session, target_row.id, "project.move_files", actor,
           {"source": source_row.slug, "target": target_row.slug},
           {"source": source_row.slug, "target": target_row.slug, "files": len(files), "folders": len(folders)})
    session.flush()
    return {"files": len(files), "folders": len(folders)}


def deletion_impact(session: Session, project: models.Project, *, owner_id: int) -> tuple[dict[str, int], list[int], list[int], list[str], list[str]]:
    """Return owner-scoped deletion counts and the rows/blob paths needed by deletion."""
    thread_ids = session.scalars(select(models.InternalChatThread.id).where(
        models.InternalChatThread.proyecto == project.slug, models.InternalChatThread.user_id == owner_id
    )).all()
    thread_filter = models.InternalChatMessage.thread_id.in_(thread_ids) if thread_ids else False
    artifact_paths = session.scalars(select(models.AssistantArtifact.stored_path).where(models.AssistantArtifact.thread_id.in_(thread_ids))).all() if thread_ids else []
    attachment_paths = session.scalars(select(models.AssistantAttachment.stored_path).where(models.AssistantAttachment.thread_id.in_(thread_ids))).all() if thread_ids else []
    file_paths = session.scalars(select(models.ProjectFile.stored_path).where(models.ProjectFile.project_id == project.id)).all()
    document_ids = session.scalars(select(models.KbDocument.id).where(models.KbDocument.project_id == project.id)).all()
    memory_filter = (models.Memory.proyecto == project.slug) & (models.Memory.owner_id == owner_id)
    counts = {
        "threads": len(thread_ids),
        "messages": session.scalar(select(func.count()).select_from(models.InternalChatMessage).where(thread_filter)) or 0,
        "files": len(file_paths),
        "folders": session.scalar(select(func.count()).select_from(models.ProjectFolder).where(models.ProjectFolder.project_id == project.id)) or 0,
        "kb_documents": len(document_ids),
        "kb_chunks": session.scalar(select(func.count()).select_from(models.KbChunk).where(models.KbChunk.document_id.in_(document_ids))) if document_ids else 0,
        "memories": session.scalar(select(func.count()).select_from(models.Memory).where(memory_filter)) or 0,
        "artifacts": session.scalar(select(func.count()).select_from(models.AssistantArtifact).where(models.AssistantArtifact.thread_id.in_(thread_ids))) if thread_ids else 0,
        "attachments": session.scalar(select(func.count()).select_from(models.AssistantAttachment).where(models.AssistantAttachment.thread_id.in_(thread_ids))) if thread_ids else 0,
    }
    return counts, thread_ids, document_ids, file_paths, [*artifact_paths, *attachment_paths]


def delete_project(session: Session, project: models.Project | str, *, owner_id: int, actor: str) -> dict:
    """Stage a complete owner-scoped project deletion; caller commits once."""
    locked = _lock_projects(session, project, owner_id=owner_id)
    row = locked[_project_id(project)]
    if row.slug == "default":
        raise ValueError("default project cannot be deleted")
    from app.services.assistant_artifacts import remove_files_after_commit

    counts, thread_ids, document_ids, file_paths, thread_blob_paths = deletion_impact(session, row, owner_id=owner_id)
    memory_ids = session.scalars(select(models.Memory.id).where(
        models.Memory.proyecto == row.slug, models.Memory.owner_id == owner_id
    )).all()
    from app.services.audit import record_audit
    record_audit(session, actor=actor, action="project.delete", entity="project", entity_id=str(row.id),
                 before={"slug": row.slug, "name": row.name}, after={"deleted": counts})
    if memory_ids:
        session.execute(delete(models.MemoryObservation).where(models.MemoryObservation.memory_id.in_(memory_ids)))
        session.execute(delete(models.MemoryRelation).where(
            (models.MemoryRelation.id_a.in_(memory_ids)) | (models.MemoryRelation.id_b.in_(memory_ids))
        ))
    if thread_ids:
        session.execute(delete(models.InternalChatThread).where(
            models.InternalChatThread.id.in_(thread_ids), models.InternalChatThread.user_id == owner_id
        ))
    session.execute(delete(models.Memory).where(models.Memory.proyecto == row.slug, models.Memory.owner_id == owner_id))
    if document_ids:
        session.execute(delete(models.KbChunk).where(models.KbChunk.document_id.in_(document_ids)))
    session.execute(delete(models.KbDocument).where(models.KbDocument.project_id == row.id))
    session.execute(delete(models.ProjectAlias).where(models.ProjectAlias.project_id == row.id))
    session.execute(delete(models.ProjectAudit).where(models.ProjectAudit.project_id == row.id))
    session.delete(row)
    session.flush()
    remove_files_after_commit(session, [*file_paths, *thread_blob_paths])
    return counts


def _memory_equivalent(left: models.Memory, right: models.Memory) -> bool:
    return all(getattr(left, field) == getattr(right, field) for field in (
        "scope", "entity_id", "topic_key", "tipo", "titulo", "contenido",
        "embedding", "pin", "review_after", "status",
    ))


def merge_preconditions_snapshot(
    session: Session,
    source: models.Project,
    target: models.Project,
    *,
    lock: bool = False,
) -> dict:
    alias_filter = _owner_filter(models.ProjectAlias, source.owner_id)
    alias_conflict = session.scalar(
        select(models.ProjectAlias.id)
        .where(alias_filter, models.ProjectAlias.alias == source.slug)
        .order_by(models.ProjectAlias.id)
    )
    # Always re-read Memory rows from the database: the handler and provider share the
    # Session, and SQLAlchemy would otherwise serve stale identity-map state after a
    # concurrent committed memory update.
    source_statement = (
        select(models.Memory)
        .where(
            models.Memory.proyecto == source.slug,
            models.Memory.owner_id == source.owner_id,
        )
        .order_by(models.Memory.id)
        .execution_options(populate_existing=True)
    )
    target_statement = (
        select(models.Memory)
        .where(
            models.Memory.proyecto == target.slug,
            models.Memory.owner_id == target.owner_id,
        )
        .order_by(models.Memory.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        source_statement = source_statement.with_for_update()
        target_statement = target_statement.with_for_update()
    source_memories = [*session.scalars(source_statement).all()]
    target_memories = [*session.scalars(target_statement).all()]
    target_by_key = {(m.scope, m.entity_id, m.topic_key): m for m in target_memories}
    target_by_hash = {
        (m.scope, m.entity_id, m.normalized_hash): m
        for m in target_memories
        if m.normalized_hash is not None
    }
    memory_conflicts: list[dict] = []
    memory_collisions: list[dict] = []
    for memory in sorted(
        source_memories, key=lambda row: (row.scope, row.entity_id, row.topic_key, row.id)
    ):
        existing = target_by_key.get((memory.scope, memory.entity_id, memory.topic_key))
        hash_existing = (
            target_by_hash.get((memory.scope, memory.entity_id, memory.normalized_hash))
            if memory.normalized_hash is not None
            else None
        )
        if existing is not None:
            memory_collisions.append({
                "kind": "composite",
                "scope": memory.scope,
                "entity_id": memory.entity_id,
                "topic_key": memory.topic_key,
                "source_id": memory.id,
                "target_id": existing.id,
            })
            if not _memory_equivalent(memory, existing):
                memory_conflicts.append({
                    "scope": memory.scope,
                    "entity_id": memory.entity_id,
                    "topic_key": memory.topic_key,
                })
        elif hash_existing is not None:
            memory_collisions.append({
                "kind": "hash",
                "scope": memory.scope,
                "entity_id": memory.entity_id,
                "topic_key": memory.topic_key,
                "normalized_hash": memory.normalized_hash,
                "source_id": memory.id,
                "target_id": hash_existing.id,
            })
    return {
        "source": project_snapshot(source),
        "target": project_snapshot(target),
        "aliases": {
            "source": project_aliases_snapshot(session, source),
            "target": project_aliases_snapshot(session, target),
        },
        "alias_conflict": alias_conflict,
        "memory_conflicts": memory_conflicts,
        "memory_collisions": memory_collisions,
        "resolution": {
            "source_slug": source.slug,
            "target_slug": target.slug,
            "source_status": "archived",
            "target_alias": source.slug,
        },
    }


def merge(session: Session, source: models.Project | str, target: models.Project | str, *, owner_id: int | None = None, actor: str = "agent") -> models.Project:
    selected_owner = _resolve_owner_id((source, target), owner_id)
    locked = _lock_projects(session, source, target, owner_id=selected_owner)
    source_row, target_row = locked[_project_id(source)], locked[_project_id(target)]
    if source_row.id == target_row.id:
        raise ValueError("cannot merge a project into itself")
    if source_row.owner_id != target_row.owner_id or source_row.owner_id != selected_owner:
        raise ValueError("cannot merge projects across owners")
    if source_row.slug == "default":
        raise ValueError("default project cannot be merged away")
    alias_filter = (
        models.ProjectAlias.owner_id.is_(None)
        if source_row.owner_id is None
        else models.ProjectAlias.owner_id == source_row.owner_id
    )
    if session.scalar(
        select(models.ProjectAlias).where(
            alias_filter,
            models.ProjectAlias.alias == source_row.slug,
        )
    ) is not None:
        raise ProjectAliasConflictError(source_row.slug)

    source_memories = session.scalars(
        select(models.Memory).where(
            models.Memory.proyecto == source_row.slug,
            models.Memory.owner_id == source_row.owner_id,
        )
    ).all()
    target_memories = session.scalars(
        select(models.Memory).where(
            models.Memory.proyecto == target_row.slug,
            models.Memory.owner_id == target_row.owner_id,
        )
    ).all()
    target_by_key = {(m.scope, m.entity_id, m.topic_key): m for m in target_memories}
    target_by_hash = {
        (m.scope, m.entity_id, m.normalized_hash): m
        for m in target_memories
        if m.normalized_hash is not None
    }
    for memory in source_memories:
        existing = target_by_key.get((memory.scope, memory.entity_id, memory.topic_key))
        if existing is not None and not _memory_equivalent(memory, existing):
            raise ValueError("merge conflict: byte-different memory composite key")

    for memory in source_memories:
        existing = target_by_key.get((memory.scope, memory.entity_id, memory.topic_key))
        hash_existing = (
            target_by_hash.get((memory.scope, memory.entity_id, memory.normalized_hash))
            if memory.normalized_hash is not None
            else None
        )
        if existing is None:
            if hash_existing is None:
                memory.proyecto = target_row.slug
                target_by_key[(memory.scope, memory.entity_id, memory.topic_key)] = memory
                if memory.normalized_hash is not None:
                    target_by_hash[(memory.scope, memory.entity_id, memory.normalized_hash)] = memory
            else:
                session.execute(update(models.MemoryObservation).where(models.MemoryObservation.memory_id == memory.id).values(memory_id=hash_existing.id))
                session.execute(update(models.MemoryRelation).where(models.MemoryRelation.id_a == memory.id).values(id_a=hash_existing.id))
                session.execute(update(models.MemoryRelation).where(models.MemoryRelation.id_b == memory.id).values(id_b=hash_existing.id))
                hash_existing.duplicate_count += memory.duplicate_count
                hash_existing.last_seen_at = func.now()
                session.delete(memory)
        else:
            session.execute(update(models.MemoryObservation).where(models.MemoryObservation.memory_id == memory.id).values(memory_id=existing.id))
            session.execute(update(models.MemoryRelation).where(models.MemoryRelation.id_a == memory.id).values(id_a=existing.id))
            session.execute(update(models.MemoryRelation).where(models.MemoryRelation.id_b == memory.id).values(id_b=existing.id))
            session.delete(memory)
    target_row_alias = models.ProjectAlias(project_id=target_row.id, owner_id=target_row.owner_id, alias=source_row.slug)
    session.add(target_row_alias)
    before = {"source": source_row.slug, "target": target_row.slug, "source_status": _status_value(source_row.status)}
    source_row.status = models.ProjectStatus.ARCHIVED
    _audit(session, target_row.id, "merge", actor, before, {"target": target_row.slug, "source": source_row.slug, "source_status": "archived"})
    session.flush()
    return target_row
