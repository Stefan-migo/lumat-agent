"""Regressions pinned by the organizational-projects work (S4, S15).

Three properties that nothing else in the suite holds:

1. Two concurrent first uses of the same user converge on one General folder (S4) instead
   of racing to a duplicate or an exception.
2. Provisioning never touches the embedder, so a first `GET /panel/api/projects` cannot
   take the projects a user already had down with an unavailable embedding model — and
   neither can reviving an archived General, by listing or by binding a thread to it.
3. Two concurrent recoveries of the same archived General converge on one row and write a
   single `project.reactivate` audit entry (S4).
4. Every tool the agent registry whitelists, and every tool the role allowlist names,
   exists in `TOOL_REGISTRY`, so retiring a tool can never make
   `resolve_effective_config` raise `KeyError` on the assistant path (S15).
"""

from __future__ import annotations

import threading
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import InternalChatThread, Project, ProjectAudit, User
from app.services import projects
from app.services.users import hash_password

PASSWORD = "regression-pass"


def _user(session, role="operador") -> User:
    user = User(
        username=f"regression-{uuid4().hex[:10]}",
        password_hash=hash_password(PASSWORD),
        role=role,
    )
    session.add(user)
    session.flush()
    return user


def test_concurrent_first_use_converges_on_one_general_folder(monkeypatch):
    """S4: two first uses at once converge on one General folder, not a duplicate or a 500.

    The barrier sits inside the first `flush()` of each worker, which is the window between
    "no General found" and the INSERT. A barrier before the calls would let the two of them
    run one after the other and the test would never reach the race it claims to cover.
    """
    from sqlalchemy.orm import Session

    with SessionLocal() as session:
        owner = _user(session)
        session.commit()
        owner_id = owner.id

    barrier = threading.Barrier(2)
    worker_state = threading.local()
    original_flush = Session.flush

    def synchronized_flush(self, *args, **kwargs):
        if threading.current_thread() is not threading.main_thread() and not getattr(
            worker_state, "waited", False
        ):
            worker_state.waited = True
            barrier.wait(timeout=30)
        return original_flush(self, *args, **kwargs)

    monkeypatch.setattr(Session, "flush", synchronized_flush)
    outcomes: list[tuple[int | None, BaseException | None]] = []
    guard = threading.Lock()

    def first_use() -> None:
        with SessionLocal() as session:
            try:
                project = projects.ensure_general(session, owner_id)
                session.commit()
                outcome: tuple[int | None, BaseException | None] = (project.id, None)
            except BaseException as exc:  # noqa: BLE001 — reported to the assert below
                session.rollback()
                outcome = (None, exc)
        with guard:
            outcomes.append(outcome)

    workers = [threading.Thread(target=first_use) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)

    assert len(outcomes) == 2
    assert [error for _, error in outcomes if error is not None] == []
    with SessionLocal() as session:
        rows = session.scalars(
            select(Project).where(
                Project.owner_id == owner_id, Project.slug == projects.GENERAL_SLUG
            )
        ).all()
        assert session.scalar(
            select(func.count()).select_from(Project).where(Project.owner_id == owner_id)
        ) == 1
    assert len(rows) == 1
    assert [project_id for project_id, _ in outcomes] == [rows[0].id, rows[0].id]


def test_concurrent_general_recovery_converges_and_audits_once(monkeypatch):
    """S4: two recoveries of one archived General converge and audit exactly once.

    The barrier sits in `find_general`, after each worker has read the archived row and
    before either may write: that is the window where both requests hold the same
    pre-transition status. Two recoveries must still leave one project row, one shared id
    and a single archived->active audit entry.
    """
    with SessionLocal() as session:
        owner = _user(session)
        general = projects.ensure_general(session, owner.id)
        projects.archive(session, general, owner_id=owner.id, actor="operator")
        session.commit()
        owner_id, general_id = owner.id, general.id

    barrier = threading.Barrier(2)
    original_find_general = projects.find_general

    def synchronized_find_general(session, owner_id):
        found = original_find_general(session, owner_id)
        barrier.wait(timeout=30)
        return found

    monkeypatch.setattr(projects, "find_general", synchronized_find_general)
    outcomes: list[tuple[int | None, BaseException | None]] = []
    guard = threading.Lock()

    def recover() -> None:
        with SessionLocal() as session:
            try:
                project = projects.ensure_general(session, owner_id)
                session.commit()
                outcome: tuple[int | None, BaseException | None] = (project.id, None)
            except BaseException as exc:  # noqa: BLE001 — reported to the assert below
                session.rollback()
                outcome = (None, exc)
        with guard:
            outcomes.append(outcome)

    workers = [threading.Thread(target=recover) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)

    assert len(outcomes) == 2
    assert [error for _, error in outcomes if error is not None] == []
    assert [project_id for project_id, _ in outcomes] == [general_id, general_id]
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(Project).where(Project.owner_id == owner_id)
        ) == 1
        assert session.scalar(
            select(func.count()).select_from(ProjectAudit).where(
                ProjectAudit.project_id == general_id,
                ProjectAudit.action == "project.reactivate",
            )
        ) == 1


def test_provisioning_never_needs_the_embedder(client, monkeypatch):
    """An unavailable embedder must not cost a user the projects they already own."""
    from app.services import kb

    with SessionLocal() as session:
        owner = _user(session)
        session.add(Project(
            owner_id=owner.id,
            slug="existing-folder",
            name="Existing",
            purpose="Pre-existing folder",
            purpose_embedding=[0.0] * kb.EMBED_DIMS,
        ))
        session.commit()
        owner_id, username = owner.id, owner.username

    def _explode(*_args, **_kwargs):
        raise AssertionError("provisioning must not call the embedder")

    monkeypatch.setattr(kb, "get_embedder", _explode)
    monkeypatch.setattr(kb, "embed_texts", _explode)

    with SessionLocal() as session:
        general = projects.ensure_general(session, owner_id)
        session.commit()
        general_id = general.id

    assert client.post("/panel/api/login", json={"username": username, "password": PASSWORD}).status_code == 200
    listing = client.get("/panel/api/projects")
    assert listing.status_code == 200, listing.text
    assert {row["slug"] for row in listing.json()["projects"]} == {"general", "existing-folder"}
    assert next(row["id"] for row in listing.json()["projects"] if row["slug"] == "general") == general_id


def test_archived_general_revives_without_the_embedder(client, monkeypatch):
    """S4: reviving an archived General must not need the embedder either.

    Archiving is a status, so the repair reuses the row and embeds nothing; a model that
    is unavailable may cost a new project, never the folder the user already owns.
    """
    from app.services import kb

    with SessionLocal() as session:
        owner = _user(session)
        general = projects.ensure_general(session, owner.id)
        projects.archive(session, general, owner_id=owner.id, actor="operator")
        session.commit()
        owner_id, username, general_id = owner.id, owner.username, general.id

    def _explode(*_args, **_kwargs):
        raise AssertionError("reviving a General must not call the embedder")

    monkeypatch.setattr(kb, "get_embedder", _explode)
    monkeypatch.setattr(kb, "embed_texts", _explode)

    assert client.post("/panel/api/login", json={"username": username, "password": PASSWORD}).status_code == 200

    # (a) the listing revives it
    listing = client.get("/panel/api/projects")
    assert listing.status_code == 200, listing.text
    revived = [row for row in listing.json()["projects"] if row["slug"] == "general"]
    assert [(row["id"], row["status"]) for row in revived] == [(general_id, "active")]

    # (b) so does binding a conversation to it, with no listing in between
    with SessionLocal() as session:
        archived = session.get(Project, general_id)
        projects.archive(session, archived, owner_id=owner_id, actor="operator")
        session.commit()

    thread = client.post("/panel/api/chat/threads", json={"proyecto": "general"})
    assert thread.status_code == 201, thread.text
    assert thread.json()["thread"]["proyecto"] == "general"
    with SessionLocal() as session:
        status = session.get(Project, general_id).status
    assert getattr(status, "value", status) == "active"


@pytest.mark.parametrize("role", [None, "admin", "operador", "tecnico"])
def test_every_registry_whitelisted_tool_exists_in_the_tool_registry(role):
    """S15: retiring a tool must never leave a whitelisted name the registry cannot resolve."""
    from app.chat.assistant.tools.registry import ROLE_TOOL_ALLOWLIST, TOOL_REGISTRY
    from app.services.prompts import load_assistant_config

    whitelist = load_assistant_config(role=role).tools_whitelist

    assert sorted(set(whitelist) - set(TOOL_REGISTRY)) == []
    assert set(ROLE_TOOL_ALLOWLIST) - set(TOOL_REGISTRY) == set()

def _project_state(session, project_id: int) -> tuple:
    row = session.get(Project, project_id)
    status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return (row.id, row.slug, row.name, row.purpose, dict(row.config), status, row.owner_id)


def test_a_failed_bind_to_a_missing_project_provisions_nothing(client):
    """The General repair belongs to binding General, never to a bind that will fail.

    `thread_context` revives the owner's General before delegating to `agent_context`. If
    that repair ran unconditionally, a thread aimed at a missing folder would leave a
    General row behind as a side effect of a request that answers 400.
    """
    with SessionLocal() as session:
        owner = _user(session)
        session.commit()
        owner_id, username = owner.id, owner.username

    assert client.post("/panel/api/login", json={"username": username, "password": PASSWORD}).status_code == 200
    response = client.post("/panel/api/chat/threads", json={"proyecto": "no-such-folder"})

    assert response.status_code == 400
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(Project).where(Project.owner_id == owner_id)
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(InternalChatThread).where(InternalChatThread.user_id == owner_id)
        ) == 0


def test_reviving_one_owners_general_leaves_the_other_owners_row_untouched(client):
    """S4: two owners share the slug `general`; reviving one must not touch the other."""
    with SessionLocal() as session:
        owner, other = _user(session), _user(session)
        general = projects.ensure_general(session, owner.id)
        projects.ensure_general(session, other.id)
        projects.archive(session, general, owner_id=owner.id, actor="operator")
        session.commit()
        general_id, other_general_id = general.id, projects.find_general(session, other.id).id
        other_state = _project_state(session, other_general_id)
        owner_id, username, other_id = owner.id, owner.username, other.id

    assert client.post("/panel/api/login", json={"username": username, "password": PASSWORD}).status_code == 200
    created = client.post("/panel/api/chat/threads", json={"proyecto": "general"})

    assert created.status_code == 201, created.text
    assert created.json()["thread"]["proyecto"] == "general"
    with SessionLocal() as session:
        revived = _project_state(session, general_id)
        assert revived[5] == "active"
        assert _project_state(session, other_general_id) == other_state
        thread = session.get(InternalChatThread, created.json()["thread"]["id"])
        assert thread.user_id == owner_id
        assert session.scalar(
            select(func.count()).select_from(InternalChatThread).where(InternalChatThread.user_id == other_id)
        ) == 0
