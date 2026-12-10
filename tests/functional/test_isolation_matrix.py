"""T5 — the isolation matrix: two users with the same role (S4).

Two operators, A and B. B owns a project, a folder, a file, a thread with a message, an
artifact and a personal memory. The four blocks stay separate on purpose, because a
filtered listing and a rejected direct access are different results:

(a) listings answer 200 with nothing of B in them — including the `general` slug both
    owners own, which is what makes the filter load-bearing instead of vacuous,
(b) direct access by id answers 404/403, never 200 and never B's data,
(c) rejected mutations leave B's rows and bytes exactly as they were,
(d) A's own resources — including a twin project with the same structure — stay usable.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    AssistantArtifact,
    InternalChatMessage,
    InternalChatThread,
    Memory,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    Project,
    ProjectFile,
    ProjectFolder,
    User,
)
from app.services import assistant_artifacts, tukulpan

ROLE = "operador"
PASSWORD = "isolation-pass"
REJECTED = {403, 404}


@pytest.fixture(autouse=True)
def _fake_memory_embedding(monkeypatch):
    monkeypatch.setattr(tukulpan, "_embed", lambda texts: [[0.0] * 384 for _ in texts])


def _login(client, username: str) -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200


def _logout(client) -> None:
    assert client.post("/panel/api/logout").status_code == 200


def _rejected(response, where: str) -> None:
    assert response.status_code in REJECTED, f"{where} answered {response.status_code}"


def _file_sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def world(client, make_user, monkeypatch, tmp_path):
    """B owns one of everything, created as B would create it."""
    from app.config import get_settings

    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()

    owner_id = make_user("iso-b", PASSWORD, role=ROLE)
    with SessionLocal() as session:
        project = Project(
            owner_id=owner_id, slug="iso-b-project", name="B Project",
            purpose="B private working folder", purpose_embedding=[0.0] * 384,
        )
        session.add(project)
        session.flush()
        thread = InternalChatThread(user_id=owner_id, proyecto=project.slug)
        session.add(thread)
        session.flush()
        session.add(InternalChatMessage(thread_id=thread.id, author="user", content="B private question"))
        artifact = assistant_artifacts.store_artifact(session, thread, "report.txt", "B-ARTIFACT-BYTES", actor="iso-b")
        memory = tukulpan.upsert(
            session,
            scope="user",
            entity_id=f"user:{owner_id}",
            owner_id=owner_id,
            proyecto="default",
            topic_key="b-private-fact",
            tipo=MemoryType.PREFERENCE,
            titulo="b-private-fact",
            contenido="B personal fact",
            visibility=MemoryVisibility.GLOBAL,
            producer=MemoryProducer.SYSTEM,
        )
        session.commit()
        thread_id, artifact_id, memory_id = thread.id, artifact.id, memory.id

    _login(client, "iso-b")
    folder = client.post("/panel/api/projects/iso-b-project/folders", json={"name": "docs"})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["folder"]["id"]
    upload = client.post(
        "/panel/api/projects/iso-b-project/files",
        files={"file": ("plan.txt", b"B-PRIVATE-BYTES", "text/plain")},
        data={"folder_id": str(folder_id)},
    )
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["file"]["id"]
    _logout(client)

    with SessionLocal() as session:
        row = session.get(ProjectFile, file_id)
        stored_path, row_sha = row.stored_path, row.sha256
        project_id = session.get(Project, row.project_id).id

    yield {
        "owner_id": owner_id,
        "project_id": project_id,
        "project_slug": "iso-b-project",
        "folder_id": folder_id,
        "file_id": file_id,
        "file_path": stored_path,
        "file_sha256": row_sha,
        "thread_id": thread_id,
        "artifact_id": artifact_id,
        "memory_id": memory_id,
    }
    get_settings.cache_clear()


def _owner_snapshot(owner_id: int) -> dict:
    """Everything B owns, comparable before and after an attempted mutation."""
    with SessionLocal() as session:
        projects = session.scalars(select(Project).where(Project.owner_id == owner_id)).all()
        project_ids = [row.id for row in projects]
        # Folders carry no owner column, so they are scoped through the owner's projects.
        # Block (c) attempts a folder creation in B's project: without this row set the
        # snapshot could not prove that the rejected attempt wrote nothing.
        folders = session.scalars(
            select(ProjectFolder).where(ProjectFolder.project_id.in_(project_ids))
        ).all() if project_ids else []
        threads = session.scalars(select(InternalChatThread).where(InternalChatThread.user_id == owner_id)).all()
        thread_ids = [row.id for row in threads]
        messages = session.scalars(
            select(InternalChatMessage).where(InternalChatMessage.thread_id.in_(thread_ids))
        ).all() if thread_ids else []
        files = session.scalars(select(ProjectFile).where(ProjectFile.owner_id == owner_id)).all()
        artifacts = session.scalars(
            select(AssistantArtifact).where(AssistantArtifact.thread_id.in_(thread_ids))
        ).all() if thread_ids else []
        memories = session.scalars(select(Memory).where(Memory.owner_id == owner_id)).all()
        return {
            "projects": sorted((row.id, row.slug, row.name, row.status) for row in projects),
            "threads": sorted((row.id, row.proyecto) for row in threads),
            "messages": sorted((row.id, row.thread_id, row.content) for row in messages),
            "folders": sorted((row.id, row.name, row.parent_id) for row in folders),
            "files": sorted((row.id, row.filename, row.sha256, row.size) for row in files),
            "file_bytes": {row.id: _file_sha256(row.stored_path) for row in files},
            "artifacts": sorted((row.id, row.filename, row.sha256) for row in artifacts),
            "artifact_bytes": {row.id: _file_sha256(row.stored_path) for row in artifacts},
            "memories": sorted((row.id, row.topic_key, row.contenido, row.status.value) for row in memories),
        }


# --- (a) listings: 200, filtered ---------------------------------------------


def test_block_a_listings_answer_200_with_nothing_of_the_other_user(client, make_user, world):
    make_user("iso-a", PASSWORD, role=ROLE)

    # A owns a listing that can actually falsify the ownership filter: one project with
    # one folder and one file, and a file in A's own General. Asserting the absence of
    # B's ids from a listing keyed by project id proves nothing, because those ids could
    # never be in it; the shared `general` slug below is where the filter is load-bearing.
    _login(client, "iso-a")
    # The rail lists before it shows anything, which is also what provisions A's General.
    projects = client.get("/panel/api/projects")
    assert projects.status_code == 200, projects.text
    created = client.post("/panel/api/projects", json={
        "slug": "iso-a-listing", "name": "A Listing", "purpose": "Carpetas privadas de Ana",
    })
    assert created.status_code == 201, created.text
    folder = client.post("/panel/api/projects/iso-a-listing/folders", json={"name": "docs"})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["folder"]["id"]
    upload = client.post(
        "/panel/api/projects/iso-a-listing/files",
        files={"file": ("a-plan.txt", b"A-LISTING-BYTES", "text/plain")},
        data={"folder_id": str(folder_id)},
    )
    assert upload.status_code == 201, upload.text
    own_file_id = upload.json()["file"]["id"]
    general_upload = client.post(
        "/panel/api/projects/general/files",
        files={"file": ("a-general.txt", b"A-GENERAL-BYTES", "text/plain")},
    )
    assert general_upload.status_code == 201, general_upload.text
    own_general_file_id = general_upload.json()["file"]["id"]
    own_general_id = client.get("/panel/api/projects/general").json()["project"]["id"]

    threads = client.get("/panel/api/chat/threads", params={"limit": 10})
    threads_of_b_project = client.get("/panel/api/chat/threads", params={"proyecto": world["project_slug"], "limit": 10})
    memories = client.get("/panel/api/assistant/memories")
    own_files = client.get("/panel/api/projects/iso-a-listing/files")
    own_folders = client.get("/panel/api/projects/iso-a-listing/folders")

    for response in (projects, threads, threads_of_b_project, memories, own_files, own_folders):
        assert response.status_code == 200, response.text

    # A's own listing is exact: a broken owner filter could only make it wrong here.
    assert [row["id"] for row in own_files.json()["files"]] == [own_file_id]
    assert [row["id"] for row in own_folders.json()["folders"]] == [folder_id]

    assert world["project_slug"] not in {row["slug"] for row in projects.json()["projects"]}
    assert world["thread_id"] not in {row["id"] for row in threads.json()["threads"]}
    assert threads_of_b_project.json()["threads"] == []
    assert world["memory_id"] not in {row["id"] for row in memories.json()["memories"]}
    _logout(client)

    # Shared slug: both users own a project called `general`, so the slug alone must never
    # resolve across owners — B's listing of it answers B's items only, and the detail
    # route answers a different id to each owner.
    _login(client, "iso-b")
    b_projects = client.get("/panel/api/projects")
    assert b_projects.status_code == 200, b_projects.text
    b_general = client.get("/panel/api/projects/general")
    b_general_files = client.get("/panel/api/projects/general/files")
    assert b_general.status_code == b_general_files.status_code == 200
    assert b_general.json()["project"]["id"] != own_general_id
    assert own_general_file_id not in {row["id"] for row in b_general_files.json()["files"]}
    b_upload = client.post(
        "/panel/api/projects/general/files",
        files={"file": ("b-general.txt", b"B-GENERAL-BYTES", "text/plain")},
    )
    assert b_upload.status_code == 201, b_upload.text
    b_general_file_id = b_upload.json()["file"]["id"]
    assert [row["id"] for row in client.get("/panel/api/projects/general/files").json()["files"]] == [b_general_file_id]
    _logout(client)

    _login(client, "iso-a")
    a_general_files = client.get("/panel/api/projects/general/files")
    assert a_general_files.status_code == 200, a_general_files.text
    assert [row["id"] for row in a_general_files.json()["files"]] == [own_general_file_id]


# --- (b) direct access: rejected ---------------------------------------------


def test_block_b_direct_access_by_id_is_rejected(client, make_user, world):
    make_user("iso-a", PASSWORD, role=ROLE)
    _login(client, "iso-a")

    project = client.get(f"/panel/api/projects/{world['project_slug']}")
    thread = client.get(f"/panel/api/chat/threads/{world['thread_id']}")
    transcript = client.get(f"/panel/api/chat/threads/{world['thread_id']}/export")
    artifact = client.get(f"/panel/api/chat/threads/{world['thread_id']}/artifacts/{world['artifact_id']}/download")
    download = client.get(f"/panel/api/projects/{world['project_slug']}/files/{world['file_id']}/download")
    files = client.get(f"/panel/api/projects/{world['project_slug']}/files")
    folders = client.get(f"/panel/api/projects/{world['project_slug']}/folders")

    for response, where in (
        (project, "project detail"),
        (thread, "thread transcript"),
        (transcript, "thread export"),
        (artifact, "artifact download"),
        (download, "file download"),
        (files, "file listing of another owner"),
        (folders, "folder listing of another owner"),
    ):
        _rejected(response, where)
        assert "B private question" not in response.text
        assert "B-PRIVATE-BYTES" not in response.text
        assert "B-ARTIFACT-BYTES" not in response.text
        assert "b-private-fact" not in response.text


# --- (c) rejected mutations: no effect ---------------------------------------


def test_block_c_rejected_mutations_leave_the_other_users_data_intact(client, make_user, world):
    make_user("iso-a", PASSWORD, role=ROLE)
    _login(client, "iso-a")
    before = _owner_snapshot(world["owner_id"])

    writes = {
        "upload into another owner's project": client.post(
            f"/panel/api/projects/{world['project_slug']}/files",
            files={"file": ("intruder.txt", b"INTRUDER", "text/plain")},
        ),
        "folder in another owner's project": client.post(
            f"/panel/api/projects/{world['project_slug']}/folders", json={"name": "intruder"},
        ),
        "delete another owner's project": client.delete(f"/panel/api/projects/{world['project_slug']}"),
        "delete another owner's thread": client.delete(f"/panel/api/chat/threads/{world['thread_id']}"),
        "delete another owner's file": client.delete(
            f"/panel/api/projects/{world['project_slug']}/files/{world['file_id']}"
        ),
        "delete another owner's artifact": client.delete(
            f"/panel/api/chat/threads/{world['thread_id']}/artifacts/{world['artifact_id']}"
        ),
        "delete another owner's memory": client.delete(f"/panel/api/assistant/memories/{world['memory_id']}"),
    }
    for where, response in writes.items():
        _rejected(response, where)

    assert _owner_snapshot(world["owner_id"]) == before


# --- (d) the owner's own resources stay reachable ----------------------------


def test_block_d_the_owners_own_resources_stay_reachable(client, make_user, world):
    make_user("iso-a", PASSWORD, role=ROLE)
    _login(client, "iso-a")
    listing = client.get("/panel/api/projects")
    assert listing.status_code == 200
    assert "general" in {row["slug"] for row in listing.json()["projects"]}

    # A twin of B's project: same structure, different owner.
    created = client.post("/panel/api/projects", json={
        "slug": "iso-a-project", "name": "A Project", "purpose": "Repuestos hidráulicos de Ana",
    })
    assert created.status_code == 201, created.text
    folder = client.post("/panel/api/projects/iso-a-project/folders", json={"name": "docs"})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["folder"]["id"]
    upload = client.post(
        "/panel/api/projects/iso-a-project/files",
        files={"file": ("plan.txt", b"A-PRIVATE-BYTES", "text/plain")},
        data={"folder_id": str(folder_id)},
    )
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["file"]["id"]

    assert [row["id"] for row in client.get("/panel/api/projects/iso-a-project/files").json()["files"]] == [file_id]
    assert [row["name"] for row in client.get("/panel/api/projects/iso-a-project/folders").json()["folders"]] == ["docs"]
    download = client.get(f"/panel/api/projects/iso-a-project/files/{file_id}/download")
    assert download.status_code == 200
    assert download.content == b"A-PRIVATE-BYTES"

    thread = client.post("/panel/api/chat/threads", json={"proyecto": "iso-a-project"})
    assert thread.status_code == 201, thread.text
    thread_id = thread.json()["thread"]["id"]
    with SessionLocal() as session:
        session.add(InternalChatMessage(thread_id=thread_id, author="user", content="A private question"))
        session.commit()
    assert [row["id"] for row in client.get("/panel/api/chat/threads", params={"limit": 10}).json()["threads"]] == [thread_id]
    opened = client.get(f"/panel/api/chat/threads/{thread_id}")
    assert opened.status_code == 200
    assert [row["content"] for row in opened.json()["messages"]] == ["A private question"]

    with SessionLocal() as session:
        owner = session.scalar(select(User).where(User.username == "iso-a"))
        memory = tukulpan.upsert(
            session, scope="user", entity_id=f"user:{owner.id}", owner_id=owner.id,
            proyecto="default", topic_key="a-private-fact", tipo=MemoryType.PREFERENCE,
            titulo="a-private-fact", contenido="A personal fact", visibility=MemoryVisibility.GLOBAL,
            producer=MemoryProducer.SYSTEM,
        )
        session.commit()
        memory_id = memory.id
    assert [row["id"] for row in client.get("/panel/api/assistant/memories").json()["memories"]] == [memory_id]

    assert client.delete(f"/panel/api/projects/iso-a-project/files/{file_id}").status_code == 204
    assert client.delete(f"/panel/api/chat/threads/{thread_id}").status_code == 200
    assert client.delete(f"/panel/api/assistant/memories/{memory_id}").status_code == 204
    deleted = client.delete("/panel/api/projects/iso-a-project")
    assert deleted.status_code == 200, deleted.text
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Project).where(Project.slug == "iso-a-project")) == 0
