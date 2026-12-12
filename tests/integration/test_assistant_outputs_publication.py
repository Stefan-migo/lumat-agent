"""S8/T4: assistant artifacts are published into the thread project's `outputs` folder.

The `default` project is the legacy shared space (S8, S10) and has no folder, so its artifacts stay
in the thread and nothing is promised for them. A publication that cannot resolve an active project
owned by the thread's user fails closed: no `ProjectFile` row, no `outputs` folder, nothing partial.
"""

from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    InternalChatThread,
    Project,
    ProjectFile,
    ProjectFolder,
    ProjectStatus,
    User,
)
from app.services.assistant_artifacts import append_revision, list_artifacts, publish_artifact, store_artifact
from app.services.project_files import list_project_files
from app.services.users import hash_password

STABLE_PDF = b"%PDF-1.7\nstable render\n%%EOF\n"


def _user(session, username: str, role: str = "admin") -> User:
    owner = User(username=username, password_hash=hash_password("pass"), role=role)
    session.add(owner)
    session.flush()
    return owner


def _project(session, owner: User, slug: str, status: ProjectStatus = ProjectStatus.ACTIVE) -> Project:
    project = Project(
        owner_id=owner.id,
        slug=slug,
        name=slug,
        purpose="Test",
        purpose_embedding=[0.0] * 384,
        status=status,
    )
    session.add(project)
    session.flush()
    return project


def _thread(session, owner: User, proyecto: str) -> InternalChatThread:
    thread = InternalChatThread(user_id=owner.id, proyecto=proyecto)
    session.add(thread)
    session.flush()
    return thread


def _no_published_rows(session) -> None:
    """A failed publication leaves no file row and no folder behind, for any project."""
    assert session.scalars(select(ProjectFile)).all() == []
    assert session.scalars(select(ProjectFolder)).all() == []


def test_project_thread_publishes_into_the_outputs_folder(client, monkeypatch, tmp_path):
    """S8: the published copy is a ProjectFile under `outputs`, holding the artifact's exact bytes."""
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    username = "outputs-publish-owner"
    with SessionLocal() as session:
        owner = _user(session, username)
        project = _project(session, owner, "outputs-project")
        thread = _thread(session, owner, project.slug)
        artifact = store_artifact(session, thread, "report.md", "artifact bytes", "assistant")
        pdf = store_artifact(session, thread, "artifact.pdf", STABLE_PDF, "assistant")

        published = publish_artifact(session, thread, artifact, "assistant")
        published_pdf = publish_artifact(session, thread, pdf, "assistant")
        session.commit()

        assert published is not None and published_pdf is not None
        assert (published.project_id, published_pdf.project_id) == (project.id, project.id)
        folder = session.get(ProjectFolder, published.folder_id)
        assert (folder.name, folder.parent_id, folder.project_id) == ("outputs", None, project.id)
        assert published_pdf.folder_id == folder.id
        assert Path(published.stored_path).read_bytes() == Path(artifact.stored_path).read_bytes() == b"artifact bytes"
        assert Path(published_pdf.stored_path).read_bytes() == STABLE_PDF
        assert (published.sha256, published.size) == (artifact.sha256, artifact.size)
        assert published_pdf.content_type == "application/pdf"
        assert {row.id for row in list_project_files(session, project.id)} == {published.id, published_pdf.id}

    # The project's own listing — what the worktree renders — exposes the published artifact.
    assert client.post("/panel/api/login", json={"username": username, "password": "pass"}).status_code == 200
    folders = client.get("/panel/api/projects/outputs-project/folders").json()["folders"]
    assert [(row["name"], row["parent_id"]) for row in folders] == [("outputs", None)]
    files = client.get("/panel/api/projects/outputs-project/files").json()["files"]
    listed = next(row for row in files if row["filename"] == "report.md")
    assert listed["id"] == published.id
    assert listed["folder_id"] == folder.id
    assert listed["sha256"] == artifact.sha256
    assert client.get(f"/panel/api/projects/outputs-project/files/{published.id}/download").content == b"artifact bytes"
    get_settings.cache_clear()


def test_legacy_default_thread_publishes_nothing_and_keeps_its_artifact(client, monkeypatch, tmp_path):
    """S8/S10: `default` has no folder, so nothing is published and the artifact stays in the thread."""
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    username = "outputs-default-owner"
    with SessionLocal() as session:
        session.add(User(username=username, password_hash=hash_password("pass"), role="admin"))
        session.commit()

    assert client.post("/panel/api/login", json={"username": username, "password": "pass"}).status_code == 200
    thread_id = client.post("/panel/api/chat/threads", json={"proyecto": "default"}).json()["thread"]["id"]
    with SessionLocal() as session:
        owner = session.scalar(select(User).where(User.username == username))
        # Even a project named `default` owned by the same user is untouched: `default` is the
        # legacy shared space, not a folder.
        _project(session, owner, "default")
        thread = session.get(InternalChatThread, thread_id)
        assert thread.proyecto == "default"
        artifact = store_artifact(session, thread, "report.md", "legacy bytes", "assistant")

        assert publish_artifact(session, thread, artifact, "assistant") is None
        session.commit()
        artifact_id = artifact.id
        _no_published_rows(session)

    # The artifact is still downloadable from its thread, exactly as today.
    assert client.get(f"/panel/api/chat/threads/{thread_id}/artifacts/{artifact_id}/download").content == b"legacy bytes"
    assert [row["id"] for row in client.get(f"/panel/api/chat/threads/{thread_id}").json()["artifacts"]] == [artifact_id]
    assert client.get("/panel/api/projects/default/files").json()["files"] == []
    assert client.get("/panel/api/projects/default/folders").json()["folders"] == []
    get_settings.cache_clear()


def test_publication_fails_closed_when_the_project_cannot_be_resolved(monkeypatch, tmp_path):
    """S8: archived, missing, foreign-owner and unreadable-blob publications create nothing."""
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    with SessionLocal() as session:
        owner = _user(session, "outputs-closed-owner")
        other = _user(session, "outputs-closed-other")
        archived = _project(session, owner, "archived-project", status=ProjectStatus.ARCHIVED)
        foreign = _project(session, other, "foreign-project")

        archived_thread = _thread(session, owner, archived.slug)
        archived_artifact = store_artifact(session, archived_thread, "report.md", "archived bytes", "assistant")
        assert publish_artifact(session, archived_thread, archived_artifact, "assistant") is None
        _no_published_rows(session)

        missing_thread = _thread(session, owner, "deleted-project")
        missing_artifact = store_artifact(session, missing_thread, "report.md", "missing bytes", "assistant")
        assert publish_artifact(session, missing_thread, missing_artifact, "assistant") is None
        _no_published_rows(session)

        foreign_thread = _thread(session, owner, foreign.slug)
        foreign_artifact = store_artifact(session, foreign_thread, "report.md", "foreign bytes", "assistant")
        assert publish_artifact(session, foreign_thread, foreign_artifact, "assistant") is None
        _no_published_rows(session)
        assert list_project_files(session, foreign.id) == []

        live = _project(session, owner, "unreadable-blob-project")
        live_thread = _thread(session, owner, live.slug)
        live_artifact = store_artifact(session, live_thread, "report.md", "gone bytes", "assistant")
        Path(live_artifact.stored_path).unlink()
        assert publish_artifact(session, live_thread, live_artifact, "assistant") is None
        _no_published_rows(session)

        # The artifacts themselves survive every failed publication.
        assert len(list_artifacts(session, archived_thread.id)) == 1
        assert len(list_artifacts(session, missing_thread.id)) == 1
        assert len(list_artifacts(session, foreign_thread.id)) == 1
        session.rollback()
    get_settings.cache_clear()


def test_republishing_keeps_one_outputs_copy_at_the_current_revision(monkeypatch, tmp_path):
    """S8: a new revision updates the published copy in place; a root never gets a second row."""
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    with SessionLocal() as session:
        owner = _user(session, "outputs-republish-owner")
        project = _project(session, owner, "republish-project")
        thread = _thread(session, owner, project.slug)
        artifact = store_artifact(session, thread, "report.md", "first", "assistant")
        published = publish_artifact(session, thread, artifact, "assistant")
        assert published is not None and Path(published.stored_path).read_bytes() == b"first"

        updated, changed = append_revision(session, thread, artifact, "second", "assistant")
        republished = publish_artifact(session, thread, updated, "assistant")

        assert changed is True
        assert republished is not None
        assert republished.id == published.id
        assert republished.folder_id == published.folder_id
        assert Path(republished.stored_path).read_bytes() == Path(updated.stored_path).read_bytes() == b"second"
        assert (republished.sha256, republished.size) == (updated.sha256, updated.size)
        assert [row.id for row in list_project_files(session, project.id)] == [published.id]
        assert len(session.scalars(select(ProjectFile).where(
            ProjectFile.source_artifact_root_id == artifact.root_id
        )).all()) == 1

        # Re-publishing the current revision is a no-op: same row, same bytes.
        again = publish_artifact(session, thread, updated, "assistant")
        assert again is not None and again.id == published.id
        assert Path(again.stored_path).read_bytes() == b"second"
        assert [row.id for row in list_project_files(session, project.id)] == [published.id]

        # A distinct artifact root gets its own row, still inside the single `outputs` folder.
        sibling = store_artifact(session, thread, "summary.txt", "sibling", "assistant")
        sibling_published = publish_artifact(session, thread, sibling, "assistant")
        assert sibling_published is not None
        assert sibling_published.id != published.id
        assert sibling_published.folder_id == published.folder_id
        assert {row.id for row in list_project_files(session, project.id)} == {published.id, sibling_published.id}
        assert len(session.scalars(select(ProjectFolder).where(
            ProjectFolder.project_id == project.id
        )).all()) == 1
        session.rollback()
    get_settings.cache_clear()
