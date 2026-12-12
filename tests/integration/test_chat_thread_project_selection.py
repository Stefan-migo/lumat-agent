from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import InternalChatThread, Project, ProjectAudit, ProjectStatus, User
from app.services import projects
from app.services.users import hash_password


def _user(username: str, role: str) -> int:
    with SessionLocal() as session:
        row = User(username=username, password_hash=hash_password("pass"), role=role)
        session.add(row)
        session.commit()
        return row.id


def _login(client, username: str):
    response = client.post("/panel/api/login", json={"username": username, "password": "pass"})
    assert response.status_code == 200


def _project_snapshot(session, project_id: int) -> tuple:
    """Everything a revival must leave untouched, plus the status it is allowed to flip."""
    row = session.get(Project, project_id)
    status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return (row.id, row.slug, row.name, row.purpose, dict(row.config), status, row.owner_id)


@pytest.fixture(autouse=True)
def clean_chat_tables(migrated_db):
    with SessionLocal() as session:
        session.query(InternalChatThread).delete()
        session.query(Project).delete()
        session.query(User).delete()
        session.commit()


def test_thread_creation_without_body_requires_explicit_project(client, migrated_db):
    _user("chat-no-body", "admin")
    _login(client, "chat-no-body")

    response = client.post("/panel/api/chat/threads")

    assert response.status_code == 422


def test_thread_creation_with_empty_object_requires_explicit_project(client, migrated_db):
    _user("chat-empty-body", "admin")
    _login(client, "chat-empty-body")

    response = client.post("/panel/api/chat/threads", json={})

    assert response.status_code == 422


def test_thread_creation_rejects_another_users_project_without_creating_thread(client, migrated_db):
    caller_id = _user("chat-caller", "admin")
    owner_id = _user("chat-other-owner", "admin")
    project_slug = f"other-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Other project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        session.commit()
    _login(client, "chat-caller")

    response = client.post("/panel/api/chat/threads", json={"proyecto": project_slug})

    assert response.status_code == 400
    with SessionLocal() as session:
        assert session.scalar(select(InternalChatThread).where(InternalChatThread.user_id == caller_id)) is None


def test_thread_creation_still_refuses_an_archived_non_general_project(client, migrated_db):
    """Binding to General is self-healing; every other archived folder keeps refusing.

    The General repair is deliberately narrow: it exists because a user cannot be left
    without the folder they own (S4), not as a general "unarchive on use" rule.
    """
    owner_id = _user("chat-archived-owner", "admin")
    project_slug = f"archived-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Archived project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id, status=ProjectStatus.ARCHIVED,
        ))
        session.commit()
    _login(client, "chat-archived-owner")

    response = client.post("/panel/api/chat/threads", json={"proyecto": project_slug})

    assert response.status_code == 400
    with SessionLocal() as session:
        assert session.scalar(select(Project).where(Project.slug == project_slug)).status == ProjectStatus.ARCHIVED
        assert session.scalar(select(InternalChatThread).where(InternalChatThread.user_id == owner_id)) is None


def test_thread_creation_accepts_callers_own_project(client, migrated_db):
    owner_id = _user("chat-project-owner", "admin")
    project_slug = f"owned-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Owned project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        session.commit()
    _login(client, "chat-project-owner")

    response = client.post("/panel/api/chat/threads", json={"proyecto": project_slug})

    assert response.status_code == 201
    assert response.json()["thread"]["proyecto"] == project_slug


def test_thread_creation_accepts_explicit_default_project(client, migrated_db):
    _user("chat-explicit-default", "admin")
    _login(client, "chat-explicit-default")

    response = client.post("/panel/api/chat/threads", json={"proyecto": "default"})

    assert response.status_code == 201
    assert response.json()["thread"]["proyecto"] == "default"


def test_thread_patch_moves_thread_to_owned_project(client, migrated_db):
    owner_id = _user("chat-move-owner", "admin")
    project_slug = f"move-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Move target", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        session.commit()
    _login(client, "chat-move-owner")
    thread_id = client.post("/panel/api/chat/threads", json={"proyecto": "default"}).json()["thread"]["id"]

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": project_slug})

    assert response.status_code == 200
    assert response.json()["thread"]["proyecto"] == project_slug


def test_thread_patch_rejects_invalid_project_and_default_for_non_business_role(client, migrated_db):
    owner_id = _user("chat-move-invalid", "tecnico")
    project_slug = f"tech-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Tech project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        thread = InternalChatThread(user_id=owner_id, proyecto=project_slug)
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, "chat-move-invalid")

    invalid = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "missing-project"})
    default = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "default"})

    assert invalid.status_code == 400
    assert default.status_code == 400


def test_thread_patch_requires_a_field_and_preserves_title_rename(client, migrated_db):
    _user("chat-patch-title", "admin")
    _login(client, "chat-patch-title")
    thread_id = client.post("/panel/api/chat/threads", json={"proyecto": "default"}).json()["thread"]["id"]

    empty = client.patch(f"/panel/api/chat/threads/{thread_id}", json={})
    renamed = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"title": "Renamed thread"})

    assert empty.status_code == 422
    assert renamed.status_code == 200
    assert renamed.json()["thread"]["title"] == "Renamed thread"


def test_thread_patch_conflicts_while_run_is_active(client, migrated_db):
    owner_id = _user("chat-patch-running", "admin")
    with SessionLocal() as session:
        thread = InternalChatThread(user_id=owner_id, proyecto="default", assistant_state={"live": {"status": "running"}})
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, "chat-patch-running")

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"title": "Blocked"})

    assert response.status_code == 409


def test_thread_patch_revives_the_owners_archived_general_without_a_listing(client, migrated_db):
    """A1: reassignment binds General through the same revival rule as thread creation.

    The two paths used to disagree: `POST /chat/threads` revived through
    `projects.thread_context` while `PATCH /chat/threads/{id}` resolved the same slug
    through `agent_context` and answered 400. A user could therefore create a
    conversation in the folder they own but never move one back into it. The repair is
    a status flip on the owner's existing row, so identity, contents and the audit trail
    survive, and no prior listing is needed.
    """
    owner_id = _user("chat-patch-general", "admin")
    with SessionLocal() as session:
        general = projects.ensure_general(session, owner_id)
        projects.archive(session, general, owner_id=owner_id, actor="operator")
        session.commit()
        general_id = general.id
        archived_state = _project_snapshot(session, general_id)
        thread = InternalChatThread(user_id=owner_id, proyecto="default")
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, "chat-patch-general")

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "general"})

    assert response.status_code == 200, response.text
    assert response.json()["thread"]["proyecto"] == "general"
    with SessionLocal() as session:
        revived = _project_snapshot(session, general_id)
        reactivations = session.scalar(
            select(func.count()).select_from(ProjectAudit).where(
                ProjectAudit.project_id == general_id,
                ProjectAudit.action == "project.reactivate",
            )
        )
    assert revived[:5] == archived_state[:5]
    assert revived[5] == "active"
    assert revived[6] == archived_state[6]
    assert reactivations == 1


def test_thread_patch_still_refuses_an_archived_non_general_project(client, migrated_db):
    """The General repair stays narrow: every other archived folder keeps refusing."""
    owner_id = _user("chat-patch-archived", "admin")
    keep_slug = f"keep-{uuid4().hex[:8]}"
    archived_slug = f"archived-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=keep_slug, name="Keep project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        session.add(Project(
            slug=archived_slug, name="Archived project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id, status=ProjectStatus.ARCHIVED,
        ))
        session.commit()
        thread = InternalChatThread(user_id=owner_id, proyecto=keep_slug)
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, "chat-patch-archived")

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": archived_slug})

    assert response.status_code == 400
    with SessionLocal() as session:
        assert session.scalar(select(Project).where(Project.slug == archived_slug)).status == ProjectStatus.ARCHIVED
        assert session.get(InternalChatThread, thread_id).proyecto == keep_slug


def test_thread_patch_reviving_a_general_leaves_the_other_owners_row_untouched(client, migrated_db):
    """S4: two owners share the slug `general`; reviving one must not touch the other."""
    owner_id = _user("chat-patch-owner", "admin")
    other_id = _user("chat-patch-other", "admin")
    with SessionLocal() as session:
        general = projects.ensure_general(session, owner_id)
        other_general = projects.ensure_general(session, other_id)
        projects.archive(session, general, owner_id=owner_id, actor="operator")
        session.commit()
        other_general_id = other_general.id
        other_state = _project_snapshot(session, other_general_id)
        thread = InternalChatThread(user_id=owner_id, proyecto="default")
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, "chat-patch-owner")

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "general"})

    assert response.status_code == 200, response.text
    with SessionLocal() as session:
        assert _project_snapshot(session, other_general_id) == other_state
        assert session.scalar(
            select(func.count()).select_from(ProjectAudit).where(ProjectAudit.project_id == other_general_id)
        ) == 0


def test_thread_patch_revives_an_archived_general_without_the_embedder(client, migrated_db, monkeypatch):
    """Reviving reuses the row and embeds nothing, so a missing model cannot block binding."""
    from app.services import kb

    owner_id = _user("chat-patch-embedder", "admin")
    with SessionLocal() as session:
        general = projects.ensure_general(session, owner_id)
        projects.archive(session, general, owner_id=owner_id, actor="operator")
        session.commit()
        general_id = general.id
    _login(client, "chat-patch-embedder")
    thread_id = client.post("/panel/api/chat/threads", json={"proyecto": "default"}).json()["thread"]["id"]

    def _explode(*_args, **_kwargs):
        raise AssertionError("reviving a General must not call the embedder")

    monkeypatch.setattr(kb, "get_embedder", _explode)
    monkeypatch.setattr(kb, "embed_texts", _explode)

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "general"})

    assert response.status_code == 200, response.text
    assert response.json()["thread"]["proyecto"] == "general"
    with SessionLocal() as session:
        assert _project_snapshot(session, general_id)[5] == "active"


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_thread_patch_still_binds_default_for_business_memory_roles(client, migrated_db, role):
    """S14: `default` keeps its own rule; business-memory roles may still bind to it."""
    owner_id = _user(f"chat-patch-default-{role}", role)
    project_slug = f"role-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        session.add(Project(
            slug=project_slug, name="Role project", purpose="A", purpose_embedding=[0.0] * 384,
            owner_id=owner_id,
        ))
        session.commit()
        thread = InternalChatThread(user_id=owner_id, proyecto=project_slug)
        session.add(thread)
        session.commit()
        thread_id = thread.id
    _login(client, f"chat-patch-default-{role}")

    response = client.patch(f"/panel/api/chat/threads/{thread_id}", json={"proyecto": "default"})

    assert response.status_code == 200, response.text
    assert response.json()["thread"]["proyecto"] == "default"
