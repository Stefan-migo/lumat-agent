"""Assistant-produced downloadable artifacts, scoped to a chat thread.

An artifact is identified by its `root_id` and grows an append-only revision chain: `store_artifact`
creates version 1, `append_revision` inserts the next version with the full blob, and nothing is ever
updated in place or deleted. The current version is the row with the highest `version` for a root.
"""

import hashlib
import logging
import mimetypes
from pathlib import Path
from uuid import uuid4

from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session

_PENDING_FILES = "_pending_file_cleanup"
_FILES_HOOKED = "_file_cleanup_hooked"


def remove_files_after_commit(session: Session, paths: list[str]) -> None:
    """Unlink `paths` only after the current transaction commits successfully.

    Deleting a row and its file are two stores and cannot be atomic. The safe order is rows first,
    commit, then files: a failed commit or an explicit rollback leaves the rows, so the files must
    survive it too. `after_commit` fires only on a successful commit, and `after_rollback` discards
    the staged paths so a later commit of the same session never removes them.
    """
    from sqlalchemy import event

    session.info.setdefault(_PENDING_FILES, []).extend(paths)
    if session.info.get(_FILES_HOOKED):
        return
    session.info[_FILES_HOOKED] = True

    def _after_commit(_session: Session) -> None:
        for path in _session.info.pop(_PENDING_FILES, []):
            Path(path).unlink(missing_ok=True)

    def _after_rollback(_session: Session) -> None:
        _session.info.pop(_PENDING_FILES, None)

    event.listen(session, "after_commit", _after_commit)
    event.listen(session, "after_rollback", _after_rollback)

from app.config import get_settings
from app.models import (
    AssistantArtifact,
    InternalChatThread,
    Project,
    ProjectFile,
    ProjectFolder,
    ProjectStatus,
    User,
)
from app.services.audit import record_audit
from app.services import project_files
from app.services.projects import normalize_slug

logger = logging.getLogger(__name__)

MAX_ARTIFACT_CONTENT_CHARS = 200_000


def artifact_path(thread_id: int, opaque_id: str | None = None) -> Path:
    return Path(get_settings().media_dir) / "assistant_artifacts" / str(thread_id) / (opaque_id or uuid4().hex)


def safe_artifact_filename(filename: str) -> str:
    """A bare, bounded filename with no path components or control characters."""
    name = Path(filename).name.strip()
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:255] or "artifact.txt"


def owned_thread(session: Session, thread_id: int | None, owner_id: int | None) -> InternalChatThread | None:
    """Resolve a chat thread the owner may access, or None. Fails closed."""
    if owner_id is None or not isinstance(thread_id, int) or thread_id <= 0:
        return None
    return session.scalar(
        select(InternalChatThread).where(
            InternalChatThread.id == thread_id, InternalChatThread.user_id == owner_id
        )
    )


def _validated_bytes(content: str | bytes, *, filename: str, content_type: str | None = None) -> bytes:
    """Coerce and bound artifact writes, rejecting text for declared binary formats."""
    mime_type = content_type or mimetypes.guess_type(filename)[0] or "text/plain"
    textual_application_types = {"application/json", "application/xml", "application/javascript", "application/rtf"}
    is_textual = mime_type.startswith("text/") or mime_type in textual_application_types
    if isinstance(content, str) and not is_textual:
        raise ValueError(f"artifact content does not match declared binary type {mime_type}")
    data = content.encode("utf-8") if isinstance(content, str) else content
    if not data:
        raise ValueError("artifact content is empty")
    if Path(filename).suffix.lower() == ".pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("PDF artifact content must start with %PDF-")
    if len(data) > get_settings().assistant_artifact_max_bytes:
        raise ValueError("artifact size exceeds the configured limit")
    return data


def _write_blob(destination: Path, data: bytes) -> None:
    """Write the stored bytes, removing a partial file so a failed write leaves no orphan blob."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.write_bytes(data)
    except OSError:
        destination.unlink(missing_ok=True)
        raise


def store_artifact(session: Session, thread: InternalChatThread, filename: str, content: str, actor: str) -> AssistantArtifact:
    name = safe_artifact_filename(filename)
    data = _validated_bytes(content, filename=name)
    destination = artifact_path(thread.id)
    # The row is its own root, and `root_id` is NOT NULL, so the identity is taken from the same
    # sequence before the insert instead of patching `root_id` afterwards.
    root_id = session.execute(text("SELECT nextval('assistant_artifacts_id_seq')")).scalar_one()
    row = AssistantArtifact(
        id=root_id,
        root_id=root_id,
        version=1,
        thread_id=thread.id,
        filename=name,
        content_type=mimetypes.guess_type(name)[0] or "text/plain",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        stored_path=str(destination),
    )
    # The row lands before the bytes: a failed write then rolls the row back instead of leaving a
    # blob on disk that nothing references.
    session.add(row)
    session.flush()
    _write_blob(destination, data)
    record_audit(session, actor=actor, action="assistant_artifact.created", entity="assistant_artifact",
                 entity_id=str(row.id), after={"thread_id": thread.id, "filename": name, "size": len(data),
                                               "root_id": row.root_id, "version": row.version})
    return row


def latest_for_root(session: Session, thread_id: int, root_id: int) -> AssistantArtifact | None:
    return session.scalar(
        select(AssistantArtifact)
        .where(AssistantArtifact.thread_id == thread_id, AssistantArtifact.root_id == root_id)
        .order_by(AssistantArtifact.version.desc())
        .limit(1)
    )


def append_revision(
    session: Session, thread: InternalChatThread, artifact: AssistantArtifact, content: str, actor: str
) -> tuple[AssistantArtifact, bool]:
    """Append the next version of `artifact`. Returns (row, changed).

    Identical bytes are not a new version (S7): the current row comes back unchanged with
    `changed=False`. The root row is locked before the next version is computed, so concurrent edits
    of the same artifact serialize instead of racing for one version number (S11).
    """
    session.scalar(
        select(AssistantArtifact.id).where(AssistantArtifact.id == artifact.root_id).with_for_update()
    )
    latest = latest_for_root(session, thread.id, artifact.root_id)
    if latest is None:
        raise ValueError("artifact not found")
    data = _validated_bytes(content, filename=latest.filename, content_type=latest.content_type)
    digest = hashlib.sha256(data).hexdigest()
    if latest.sha256 == digest:
        return latest, False
    destination = artifact_path(thread.id)
    row = AssistantArtifact(
        thread_id=thread.id,
        root_id=latest.root_id,
        version=latest.version + 1,
        filename=latest.filename,
        content_type=latest.content_type,
        size=len(data),
        sha256=digest,
        stored_path=str(destination),
    )
    session.add(row)
    session.flush()
    _write_blob(destination, data)
    record_audit(session, actor=actor, action="assistant_artifact.updated", entity="assistant_artifact",
                 entity_id=str(row.id), after={"thread_id": thread.id, "filename": row.filename,
                                               "size": len(data), "root_id": row.root_id,
                                               "version": row.version,
                                               "previous_version": latest.version})
    return row, True


def save_or_append(
    session: Session, thread: InternalChatThread, filename: str, content: str | bytes, actor: str
) -> tuple[AssistantArtifact, bool]:
    """Create one named deliverable or append its next content revision."""
    name = safe_artifact_filename(filename)
    data = _validated_bytes(content, filename=name)
    digest = hashlib.sha256(data).hexdigest()
    # Artifact writes for one thread serialize here. Two concurrent first saves of the same filename
    # would otherwise both read no current row and each open its own root, which is the duplicate this
    # function exists to prevent. The lock order is thread then root, always.
    session.scalar(
        select(InternalChatThread.id).where(InternalChatThread.id == thread.id).with_for_update()
    )
    current = next((row for row in list_artifacts(session, thread.id) if row.filename == name), None)
    if current is None:
        return store_artifact(session, thread, name, data, actor), True
    if current.sha256 == digest:
        return current, False
    return append_revision(session, thread, current, data, actor)


def publish_artifact(
    session: Session, thread: InternalChatThread, artifact: AssistantArtifact, actor: str
) -> ProjectFile | None:
    """Best-effort publication of an artifact into its owning project's outputs folder.

    Publication only targets an **active** project of the thread's own owner: `default` is the
    legacy shared space with no folder (S8), and an archived, missing or foreign project is no
    folder to publish into either. Every one of those answers `None` before a single row is
    written, so a publication that cannot resolve its target never leaves a partial `ProjectFile`.

    A savepoint bounds every write below: a publication that cannot complete must leave the artifact
    operation intact, and a failed flush would otherwise poison the caller's transaction and lose the
    artifact row the turn exists to produce.
    """
    try:
        slug = normalize_slug(thread.proyecto) if thread.proyecto else ""
        if not slug or slug == "default":
            return None
        project = session.scalar(select(Project).where(
            Project.slug == slug,
            Project.owner_id == thread.user_id,
            Project.status == ProjectStatus.ACTIVE,
        ))
        owner = session.get(User, thread.user_id)
        if project is None or owner is None:
            return None
        try:
            project_files.allowed_project_file(artifact.filename, artifact.content_type, artifact.size)
        except ValueError:
            return None
        content = Path(artifact.stored_path).read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        with session.begin_nested():
            folder = session.scalar(select(ProjectFolder).where(
                ProjectFolder.project_id == project.id,
                ProjectFolder.name == "outputs",
                ProjectFolder.parent_id.is_(None),
            ))
            if folder is None:
                folder = project_files.create_project_folder(session, project, owner, "outputs")
            row = session.scalar(select(ProjectFile).where(
                ProjectFile.project_id == project.id,
                ProjectFile.source_artifact_root_id == artifact.root_id,
            ))
            if row is None:
                row = project_files.store_project_file(
                    session, project, owner, artifact.filename, artifact.content_type, content,
                    folder_id=folder.id,
                )
                row.source_artifact_root_id = artifact.root_id
                action = "assistant_artifact.published"
            elif row.sha256 == digest:
                # The published copy already carries these exact bytes: nothing to write and nothing to
                # audit. Re-saving an unchanged deliverable is the duplicate this feature removes, and
                # re-parenting a file the operator may have moved would be an unasked-for mutation.
                return row
            else:
                Path(row.stored_path).write_bytes(content)
                row.size = len(content)
                row.sha256 = digest
                action = "assistant_artifact.republished"
            record_audit(session, actor=actor, action=action, entity="project_file", entity_id=str(row.id),
                         after={"project_id": project.id, "artifact_root_id": artifact.root_id,
                                "artifact_id": artifact.id, "version": artifact.version,
                                "filename": artifact.filename})
            session.flush()
        return row
    except Exception as exc:
        logger.warning("assistant artifact publication degraded: %s", exc)
        return None


def list_artifacts(session: Session, thread_id: int) -> list[AssistantArtifact]:
    """One row per artifact: the current version of each root (S2)."""
    current = (
        select(AssistantArtifact.root_id, func.max(AssistantArtifact.version).label("version"))
        .where(AssistantArtifact.thread_id == thread_id)
        .group_by(AssistantArtifact.root_id)
        .subquery()
    )
    return list(session.scalars(
        select(AssistantArtifact)
        .join(current, and_(
            AssistantArtifact.root_id == current.c.root_id,
            AssistantArtifact.version == current.c.version,
        ))
        .where(AssistantArtifact.thread_id == thread_id)
        .order_by(AssistantArtifact.root_id)
    ))


def revision_chain(session: Session, thread_id: int) -> dict[int, list[AssistantArtifact]]:
    """Every revision of every artifact in the thread, grouped by root, oldest version first."""
    rows = session.scalars(
        select(AssistantArtifact)
        .where(AssistantArtifact.thread_id == thread_id)
        .order_by(AssistantArtifact.root_id, AssistantArtifact.version)
    )
    chain: dict[int, list[AssistantArtifact]] = {}
    for row in rows:
        chain.setdefault(row.root_id, []).append(row)
    return chain


def get_artifact(session: Session, thread_id: int, artifact_id: int) -> AssistantArtifact | None:
    return session.scalar(select(AssistantArtifact).where(AssistantArtifact.thread_id == thread_id, AssistantArtifact.id == artifact_id))


def get_current(session: Session, thread_id: int, artifact_id: int) -> AssistantArtifact | None:
    """Resolve any revision id of a thread to the current version of its artifact."""
    row = get_artifact(session, thread_id, artifact_id)
    if row is None:
        return None
    return latest_for_root(session, thread_id, row.root_id)


def get_revision(session: Session, thread_id: int, artifact_id: int, version: int) -> AssistantArtifact | None:
    """Resolve any revision id of a thread plus a version to that exact revision."""
    row = get_artifact(session, thread_id, artifact_id)
    if row is None:
        return None
    return session.scalar(
        select(AssistantArtifact).where(
            AssistantArtifact.thread_id == thread_id,
            AssistantArtifact.root_id == row.root_id,
            AssistantArtifact.version == version,
        )
    )


def delete_artifact(session: Session, thread_id: int, artifact_id: int) -> dict | None:
    """Hard-delete every version of one artifact (rows and blobs). Returns a summary or None.

    Deleting resolves the artifact by its `root_id`, so any revision id names the whole chain; the
    blobs are removed first, then the rows, so a failed file removal never strands a row and a failed
    row flush never strands a blob.
    """
    row = get_artifact(session, thread_id, artifact_id)
    if row is None:
        return None
    versions = session.scalars(
        select(AssistantArtifact).where(
            AssistantArtifact.thread_id == thread_id,
            AssistantArtifact.root_id == row.root_id,
        )
    ).all()
    blob_paths = [version.stored_path for version in versions]
    for version in versions:
        session.delete(version)
    session.flush()
    # R3-001: remove the files only after the commit, so a failed commit or rollback keeps them.
    remove_files_after_commit(session, blob_paths)
    record_audit(session, actor="assistant", action="assistant_artifact.deleted", entity="assistant_artifact",
                 entity_id=str(row.id), after={"thread_id": thread_id, "filename": row.filename,
                                              "root_id": row.root_id, "versions_deleted": len(versions)})
    return {"artifact_id": artifact_id, "root_id": row.root_id, "filename": row.filename,
            "versions_deleted": len(versions), "deleted": True}
