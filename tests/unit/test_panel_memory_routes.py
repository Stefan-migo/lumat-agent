from __future__ import annotations

import pytest
from uuid import uuid4
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, Memory, MemoryProducer, MemoryStatus, MemoryType, MemoryVisibility, Project, User, UserRole
from app.services import projects, tukulpan
from app.services.users import hash_password


@pytest.fixture(autouse=True)
def _fake_memory_embedding(monkeypatch):
    monkeypatch.setattr(tukulpan, "_embed", lambda texts: [[0.0] * 384 for _ in texts])


@pytest.fixture
def panel_users():
    created_ids: list[int] = []

    def create(username: str, role: str = "operador") -> tuple[int, str, str]:
        username = f"{username}-{uuid4().hex}"
        password = "test-password"
        with SessionLocal() as session:
            user = User(
                username=username,
                password_hash=hash_password(password),
                role=UserRole(role),
                active=True,
            )
            session.add(user)
            session.flush()
            user_id = user.id
            session.commit()
        created_ids.append(user_id)
        return user_id, password, username

    yield create

    with SessionLocal() as session:
        session.execute(Project.__table__.delete().where(Project.owner_id.in_(created_ids)))
        session.execute(Memory.__table__.delete().where(Memory.owner_id.in_(created_ids)))
        session.execute(User.__table__.delete().where(User.id.in_(created_ids)))
        session.commit()


def _upsert_user_memory(owner_id: int, topic_key: str, content: str) -> Memory:
    with SessionLocal() as session:
        row = tukulpan.upsert(
            session,
            scope="user",
            entity_id=f"user:{owner_id}",
            owner_id=owner_id,
            proyecto="default",
            topic_key=topic_key,
            tipo=MemoryType.PREFERENCE,
            titulo=topic_key,
            contenido=content,
            visibility=MemoryVisibility.GLOBAL,
            producer=MemoryProducer.SYSTEM,
        )
        session.commit()
        return row


def _create_project(owner_id: int, slug: str, name: str) -> None:
    with SessionLocal() as session:
        session.add(Project(
            owner_id=owner_id,
            slug=slug,
            name=name,
            purpose=f"{name} purpose",
            purpose_embedding=[0.0] * 384,
        ))
        session.commit()


def _upsert_project_memory(owner_id: int, slug: str, topic_key: str, content: str) -> Memory:
    with SessionLocal() as session:
        authorization = projects.agent_context(session, slug, owner_id=owner_id)
        row = tukulpan.upsert(
            session,
            scope="agent",
            entity_id=tukulpan.agent_memory_entity(slug),
            owner_id=owner_id,
            proyecto=slug,
            authorization=authorization,
            topic_key=topic_key,
            tipo=MemoryType.DECISION,
            titulo=topic_key,
            contenido=content,
            visibility=MemoryVisibility.GLOBAL,
            producer=MemoryProducer.SYSTEM,
        )
        session.commit()
        return row


def _login(client: TestClient, username: str, password: str) -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def test_list_returns_only_callers_user_axis_rows_and_excludes_archived(client, panel_users):
    owner_id, password, username = panel_users("mem-owner")
    other_id, _, _ = panel_users("mem-other")
    own_old = _upsert_user_memory(owner_id, "own-old", "old personal fact")
    own_new = _upsert_user_memory(owner_id, "own-new", "new personal fact")
    archived = _upsert_user_memory(owner_id, "own-archived", "archived personal fact")
    other = _upsert_user_memory(other_id, "other", "another user's fact")
    with SessionLocal() as session:
        archived_row = session.get(Memory, archived.id)
        archived_row.status = MemoryStatus.ARCHIVED
        session.commit()

    _login(client, username, password)
    response = client.get("/panel/api/assistant/memories")

    assert response.status_code == 200
    payload = response.json()
    assert list(payload) == ["memories"]
    rows = payload["memories"]
    assert [row["id"] for row in rows] == [own_new.id, own_old.id]
    assert all(row["id"] != other.id for row in rows)
    assert all(set(row) == {"id", "titulo", "contenido", "tipo", "topic_key", "created_at", "updated_at", "review_after"} for row in rows)
    assert [row["topic_key"] for row in rows] == ["own-new", "own-old"]


def test_list_project_axis_returns_only_the_callers_owned_project_memories(client, panel_users):
    owner_id, password, username = panel_users("mem-project-owner")
    other_id, _, _ = panel_users("mem-project-other")
    # Two operators may each own a project named `ops`; the memory namespace is the slug,
    # so the owner filter is the only thing that keeps the two listings apart.
    _create_project(owner_id, "ops", "Operaciones")
    _create_project(other_id, "ops", "Operaciones ajenas")
    personal = _upsert_user_memory(owner_id, "own-personal", "a personal fact")
    own_project = _upsert_project_memory(owner_id, "ops", "own-project", "the caller's project fact")
    foreign_project = _upsert_project_memory(other_id, "ops", "foreign-project", "another operator's project fact")

    _login(client, username, password)
    response = client.get("/panel/api/assistant/memories", params={"project": "ops"})

    assert response.status_code == 200
    payload = response.json()
    assert [row["id"] for row in payload["memories"]] == [personal.id]
    assert payload["project"]["slug"] == "ops"
    assert payload["project"]["name"] == "Operaciones"
    rows = payload["project"]["memories"]
    assert [row["id"] for row in rows] == [own_project.id]
    assert all(row["id"] != foreign_project.id for row in rows)
    assert all(row["axis"] == "project" and row["proyecto"] == "ops" for row in rows)
    assert set(rows[0]) == {
        "id", "titulo", "contenido", "tipo", "topic_key", "created_at", "updated_at",
        "review_after", "axis", "proyecto",
    }


def test_project_axis_of_a_project_the_caller_does_not_own_is_not_found(client, panel_users):
    other_id, _, _ = panel_users("mem-project-private")
    _create_project(other_id, "solo-del-otro", "Solo del otro")
    _upsert_project_memory(other_id, "solo-del-otro", "private", "only the other operator can read this")
    _, password, username = panel_users("mem-project-outsider")

    _login(client, username, password)
    response = client.get("/panel/api/assistant/memories", params={"project": "solo-del-otro"})

    assert response.status_code == 404
    assert response.json() == {"detail": "project not found"}


def test_project_axis_with_no_memories_returns_an_empty_group(client, panel_users):
    owner_id, password, username = panel_users("mem-project-empty")
    _create_project(owner_id, "vacio", "Vacío")

    _login(client, username, password)
    response = client.get("/panel/api/assistant/memories", params={"project": "vacio"})

    assert response.status_code == 200
    assert response.json()["project"] == {"slug": "vacio", "name": "Vacío", "memories": []}


def test_delete_own_project_memory_returns_204_and_removes_row(client, panel_users):
    owner_id, password, username = panel_users("mem-project-delete-owner")
    _create_project(owner_id, "ops", "Operaciones")
    row = _upsert_project_memory(owner_id, "ops", "delete-own", "delete this project fact")
    _login(client, username, password)

    response = client.delete(f"/panel/api/assistant/memories/{row.id}")

    assert response.status_code == 204
    assert response.content == b""
    with SessionLocal() as session:
        assert session.get(Memory, row.id) is None
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "memory.deleted", AuditLog.entity_id == str(row.id)))
        assert audit is not None
        assert audit.actor == username


def test_delete_another_operators_project_memory_is_not_found_even_with_the_same_slug(client, panel_users):
    owner_id, password, username = panel_users("mem-project-delete-caller")
    other_id, _, _ = panel_users("mem-project-delete-other")
    _create_project(owner_id, "ops", "Operaciones")
    _create_project(other_id, "ops", "Operaciones ajenas")
    row = _upsert_project_memory(other_id, "ops", "not-yours", "keep another operator's project fact")
    _login(client, username, password)

    response = client.delete(f"/panel/api/assistant/memories/{row.id}")

    assert response.status_code == 404
    with SessionLocal() as session:
        assert session.get(Memory, row.id) is not None


def test_list_requires_authentication(client):
    response = client.get("/panel/api/assistant/memories")
    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}


def test_outside_business_memory_roles_are_denied(client, panel_users):
    _, password, username = panel_users("mem-technician", role="tecnico")
    _login(client, username, password)

    response = client.get("/panel/api/assistant/memories")

    assert response.status_code == 403
    assert response.json() == {"detail": "panel role required"}


def test_delete_own_memory_returns_204_and_removes_row(client, panel_users):
    owner_id, password, username = panel_users("mem-delete-owner")
    row = _upsert_user_memory(owner_id, "delete-own", "delete this personal fact")
    _login(client, username, password)

    response = client.delete(f"/panel/api/assistant/memories/{row.id}")

    assert response.status_code == 204
    assert response.content == b""
    with SessionLocal() as session:
        assert session.get(Memory, row.id) is None
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "memory.deleted", AuditLog.entity_id == str(row.id)))
        assert audit is not None
        assert audit.actor == username


def test_delete_another_users_memory_is_not_found_and_preserves_row(client, panel_users):
    owner_id, password, username = panel_users("mem-delete-caller")
    other_id, _, _ = panel_users("mem-delete-other")
    row = _upsert_user_memory(other_id, "not-yours", "keep another user's fact")
    _login(client, username, password)

    response = client.delete(f"/panel/api/assistant/memories/{row.id}")

    assert response.status_code == 404
    with SessionLocal() as session:
        assert session.get(Memory, row.id) is not None

