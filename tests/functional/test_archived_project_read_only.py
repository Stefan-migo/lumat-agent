"""S5/S7: an archived project's worktree is read-only at the API, not only in the UI.

The panel hides the write actions of an archived project, but the panel is not the
boundary: a direct API call has to be refused too, and it has to leave the stored
rows, the folder tree and the file bytes exactly as they were. Reads keep working,
and neither a read nor a refused write reactivates the project.
"""

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AuditLog, Project, ProjectFile, ProjectFolder, User
from app.services.project_files import create_project_folder, store_project_file

PASSWORD = "archived-pass"
ARCHIVED_SLUG = "archived-worktree"
ACTIVE_SLUG = "active-worktree"
WRITES = ("upload", "move file", "delete file", "create folder", "rename folder", "delete folder")


def _seed_project(owner_id, slug):
    """A project with a two-level folder tree and one stored file, created while active."""
    with SessionLocal() as session:
        owner = session.get(User, owner_id)
        project = Project(
            slug=slug, name=slug, purpose=f"Purpose {slug}", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        )
        session.add(project)
        session.flush()
        root = create_project_folder(session, project, owner, "Reportes")
        child = create_project_folder(session, project, owner, "Anual", parent_id=root.id)
        row = store_project_file(session, project, owner, "nota.txt", "text/plain", b"hola", child.id)
        session.commit()
        return {
            "project_id": project.id, "root_folder_id": root.id,
            "child_folder_id": child.id, "file_id": row.id,
        }


def _state(project_id):
    """Everything a refused write or a read must leave untouched."""
    with SessionLocal() as session:
        project = session.get(Project, project_id)
        files = session.scalars(
            select(ProjectFile).where(ProjectFile.project_id == project_id).order_by(ProjectFile.id)
        ).all()
        folders = session.scalars(
            select(ProjectFolder).where(ProjectFolder.project_id == project_id).order_by(ProjectFolder.id)
        ).all()
        return {
            "status": getattr(project.status, "value", str(project.status)),
            "files": [(row.id, row.filename, row.size, row.sha256, row.folder_id) for row in files],
            "folders": [(row.id, row.name, row.parent_id) for row in folders],
            "bytes_sha256": [hashlib.sha256(Path(row.stored_path).read_bytes()).hexdigest() for row in files],
            "audit_rows": session.scalar(select(func.count()).select_from(AuditLog)) or 0,
        }


def _login(client, username):
    response = client.post("/panel/api/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text


def _archive(client, slug):
    archived = client.post(f"/panel/api/projects/{slug}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["project"]["status"] == "archived"


def _perform(client, operation, slug, ids):
    file_id, folder_id = ids["file_id"], ids["root_folder_id"]
    if operation == "upload":
        return client.post(
            f"/panel/api/projects/{slug}/files",
            files={"file": ("subida.txt", b"new bytes", "text/plain")},
        )
    if operation == "move file":
        return client.patch(f"/panel/api/projects/{slug}/files/{file_id}", json={"folder_id": None})
    if operation == "delete file":
        return client.delete(f"/panel/api/projects/{slug}/files/{file_id}")
    if operation == "create folder":
        return client.post(f"/panel/api/projects/{slug}/folders", json={"name": "Nueva"})
    if operation == "rename folder":
        return client.patch(f"/panel/api/projects/{slug}/folders/{folder_id}", json={"name": "Renombrada"})
    if operation == "delete folder":
        return client.delete(f"/panel/api/projects/{slug}/folders/{folder_id}")
    raise AssertionError(f"unknown operation {operation!r}")


@pytest.mark.parametrize("operation", WRITES)
def test_archived_project_refuses_every_write_and_changes_nothing(operation, client, make_user):
    owner_id = make_user("archived-owner", PASSWORD)
    ids = _seed_project(owner_id, ARCHIVED_SLUG)
    _login(client, "archived-owner")
    _archive(client, ARCHIVED_SLUG)
    before = _state(ids["project_id"])

    response = _perform(client, operation, ARCHIVED_SLUG, ids)

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "archived" in detail, detail
    assert ARCHIVED_SLUG in detail, detail
    assert _state(ids["project_id"]) == before


def test_archived_project_keeps_listing_and_download(client, make_user):
    owner_id = make_user("archived-reader", PASSWORD)
    ids = _seed_project(owner_id, ARCHIVED_SLUG)
    _login(client, "archived-reader")
    _archive(client, ARCHIVED_SLUG)
    before = _state(ids["project_id"])

    files = client.get(f"/panel/api/projects/{ARCHIVED_SLUG}/files")
    assert files.status_code == 200, files.text
    assert [row["filename"] for row in files.json()["files"]] == ["nota.txt"]

    folders = client.get(f"/panel/api/projects/{ARCHIVED_SLUG}/folders")
    assert folders.status_code == 200, folders.text
    assert {row["name"] for row in folders.json()["folders"]} == {"Reportes", "Anual"}

    download = client.get(f"/panel/api/projects/{ARCHIVED_SLUG}/files/{ids['file_id']}/download")
    assert download.status_code == 200, download.text
    assert download.content == b"hola"

    # Reading an archived project never revives it.
    assert _state(ids["project_id"]) == before


def test_active_project_still_allows_every_operation(client, make_user):
    """The control twin: the refusals above are a project state, not a broken fixture."""
    owner_id = make_user("active-owner", PASSWORD)
    ids = _seed_project(owner_id, ACTIVE_SLUG)
    _login(client, "active-owner")

    uploaded = client.post(
        f"/panel/api/projects/{ACTIVE_SLUG}/files",
        files={"file": ("subida.txt", b"new bytes", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    new_file_id = uploaded.json()["file"]["id"]

    moved = client.patch(
        f"/panel/api/projects/{ACTIVE_SLUG}/files/{new_file_id}",
        json={"folder_id": ids["child_folder_id"]},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["file"]["folder_id"] == ids["child_folder_id"]

    created = client.post(
        f"/panel/api/projects/{ACTIVE_SLUG}/folders",
        json={"name": "Nueva", "parent_id": ids["root_folder_id"]},
    )
    assert created.status_code == 201, created.text
    new_folder_id = created.json()["folder"]["id"]

    renamed = client.patch(
        f"/panel/api/projects/{ACTIVE_SLUG}/folders/{new_folder_id}", json={"name": "Renombrada"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["folder"]["name"] == "Renombrada"

    deleted_file = client.delete(f"/panel/api/projects/{ACTIVE_SLUG}/files/{ids['file_id']}")
    assert deleted_file.status_code == 204, deleted_file.text

    deleted_folder = client.delete(f"/panel/api/projects/{ACTIVE_SLUG}/folders/{ids['root_folder_id']}")
    assert deleted_folder.status_code == 204, deleted_folder.text

    # Delegating the tree to the delete leaves nothing behind: the file uploaded into the
    # folder moved with it, and so did the seeded tree.
    after = _state(ids["project_id"])
    assert after["status"] == "active"
    assert after["files"] == []
    assert after["folders"] == []
