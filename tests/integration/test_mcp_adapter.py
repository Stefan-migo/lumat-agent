"""T8 — the MCP adapter is a translation layer, never a second permission layer (S1, S16, S18).

Everything the adapter does is in service of one sentence from S1: the MCP surface translates
the protocol into the keyword arguments `execute_tool` already consumes, and nothing more.
The tests here pin the four places where "thin" could quietly become "second implementation":

1. **The catalog is closed by both doors.** The public listing is asserted in
   `test_mcp_catalog.py`; here the second door is exercised with arguments that would really
   write if the name filter were only a display concern.
2. **Caller-supplied identity is refused, not honoured or ignored.** `owner_id`, `user_id`,
   `owner`, `role` and `project_id` do not exist in any tool schema and may never be read as
   one (S14). A personal-memory `entity_id` is refused with a message that names it, because
   the identity of that scope is derived from the connection (S16).
3. **Project context comes from the connection.** `project_id` and the project slug are
   adapter keywords, never request fields (S18).
4. **`execute_tool` is the only execution path.** A write-shaped name outside the catalog is
   refused before the shared layer is reached, and a delegated call is handed through
   unchanged — the adapter neither inspects nor rewrites the result.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.chat.assistant.tools.registry import TOOL_REGISTRY, ToolValidationError
from app.db import SessionLocal
from app.models import (
    Memory,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    Project,
    User,
    UserRole,
)
from app.services import tukulpan

ROLE = "operador"

# S11's closed catalog of v1 (seventeen names) plus the four Slice 6 reviewed reads.
CATALOG = (
    "assistant.capabilities",
    "customers.search",
    "customers.list",
    "customers.operational_history",
    "conversations.search",
    "conversations.list",
    "conversations.get",
    "conversations.failed_messages",
    "conversations.transcript",
    "appointments.upcoming",
    "cases.list",
    "cases.get",
    "kb.retrieve",
    "dashboard.summary",
    "analytics.chatbot_metrics",
    "analytics.chatbot_conversations",
    "memory.read",
    "memory.search",
    "project.list",
    "project.find",
    "users.assignable",
)

IDENTITY_ARGUMENTS = ("owner_id", "user_id", "owner", "role", "project_id")

WRITE_ARGUMENTS = {
    "memory.write": {
        "titulo": "Adapter door",
        "contenido": "This row must never be written by an out-of-catalog call.",
        "topic_key": "agent:mcp-adapter-door",
        "tipo": "discovery",
        "visibility": "global",
    },
}


def _call_tool(session, name: str, arguments: dict, *, owner_id: int, role: str = ROLE, **kwargs):
    """`tools/call` through the adapter, imported here so T0 stays collectable before T8."""
    from app.mcp.adapter import call_tool

    return call_tool(session, name, arguments, owner_id=owner_id, role=role, **kwargs)


def _list_tools() -> list[dict]:
    from app.mcp.catalog import list_tools

    return list_tools()


def _user(session, name: str = "mcp-adapter-user", *, role: UserRole = UserRole.OPERADOR) -> User:
    user = User(username=name, password_hash="test-hash", role=role)
    session.add(user)
    session.flush()
    return user


def _personal_memory(session, user: User, content: str) -> Memory:
    return tukulpan.upsert(
        session,
        scope="user",
        entity_id=f"user:{user.id}",
        owner_id=user.id,
        proyecto="default",
        topic_key="personal-preference",
        tipo=MemoryType.PREFERENCE,
        titulo="Personal preference",
        contenido=content,
        visibility=MemoryVisibility.GLOBAL,
        producer=MemoryProducer.SYSTEM,
    )


def test_the_catalog_is_closed_by_the_listing_and_by_the_name_gate():
    entries = _list_tools()
    assert {entry["name"] for entry in entries} == set(CATALOG)
    assert all(TOOL_REGISTRY[name].read_only for name in CATALOG)

    with SessionLocal() as session:
        user = _user(session)
        before = session.scalar(select(func.count()).select_from(Memory))

        with pytest.raises(ToolValidationError) as refused:
            _call_tool(session, "memory.write", WRITE_ARGUMENTS["memory.write"], owner_id=user.id)

        # The refusal names the tool: that is how this test tells the name gate apart from
        # the thread/approval errors `execute_tool` would raise if the name got through.
        assert "memory.write" in str(refused.value)
        session.rollback()
        assert session.scalar(select(func.count()).select_from(Memory)) == before


@pytest.mark.parametrize("argument", IDENTITY_ARGUMENTS)
def test_an_identity_shaped_argument_is_refused_before_execution(argument):
    value = {
        "owner_id": 2,
        "user_id": 2,
        "owner": "user:2",
        "role": "admin",
        "project_id": 1,
    }[argument]
    with SessionLocal() as session:
        user = _user(session)
        with pytest.raises(ToolValidationError) as refused:
            _call_tool(
                session,
                "memory.read",
                {"scope": "personal", "limit": 20, argument: value},
                owner_id=user.id,
            )
        assert argument in str(refused.value)


@pytest.mark.parametrize("name", ("memory.read", "memory.search"))
def test_a_personal_memory_entity_id_is_refused_and_names_the_argument(name):
    arguments = {"scope": "personal", "entity_id": "user:2", "limit": 20}
    if name == "memory.search":
        arguments["query"] = "anything"
    with SessionLocal() as session:
        user = _user(session)
        with pytest.raises(ToolValidationError) as refused:
            _call_tool(session, name, arguments, owner_id=user.id)
        assert "entity_id" in str(refused.value)


def test_project_context_comes_from_the_connection_only(monkeypatch):
    import app.chat.assistant.tools.registry as registry

    calls: list[tuple[tuple, dict]] = []

    def fake_execute_tool(*args, **kwargs):
        calls.append((args, kwargs))
        return {"delegated": True}

    monkeypatch.setattr(registry, "execute_tool", fake_execute_tool)

    with SessionLocal() as session:
        user = _user(session)
        project = Project(
            owner_id=user.id,
            slug="adapter-project",
            name="Adapter Project",
            purpose="A project context supplied by the connection",
            purpose_embedding=[0.0] * 384,
        )
        session.add(project)
        session.flush()

        result = _call_tool(
            session,
            "kb.retrieve",
            {"query": "calefont"},
            owner_id=user.id,
            role=ROLE,
            proyecto=project.slug,
            project_id=project.id,
        )

        assert result == {"delegated": True}
        assert len(calls) == 1
        _args, kwargs = calls[0]
        assert kwargs["owner_id"] == user.id
        assert kwargs["role"] == ROLE
        assert kwargs["proyecto"] == project.slug
        assert kwargs["project_id"] == project.id


def test_personal_memory_is_read_through_scope_personal_with_the_connection_identity():
    with SessionLocal() as session:
        user_a = _user(session, "adapter-personal-a")
        user_b = _user(session, "adapter-personal-b")
        own = _personal_memory(session, user_a, "A prefiere resúmenes breves.")
        other = _personal_memory(session, user_b, "B prefiere tablas extensas.")
        session.flush()

        read = _call_tool(
            session, "memory.read", {"scope": "personal", "limit": 20}, owner_id=user_a.id
        )
        assert {row["id"] for row in read["result"]} == {own.id}

        # The query is B's row, word for word: recall must not cross the owner even when the
        # text matches, and the connection identity is what keeps it on A's axis.
        search = _call_tool(
            session,
            "memory.search",
            {"scope": "personal", "query": "B prefiere tablas extensas.", "limit": 20},
            owner_id=user_a.id,
        )
        assert other.id not in {row["id"] for row in search["result"]}


def test_the_connection_whitelist_is_forwarded_to_execute_tool(monkeypatch):
    import app.chat.assistant.tools.registry as registry

    calls: list[dict] = []

    def fake_execute_tool(*args, **kwargs):
        calls.append(kwargs)
        return {"delegated": True}

    monkeypatch.setattr(registry, "execute_tool", fake_execute_tool)

    allowed = frozenset({"assistant.capabilities", "memory.read"})
    with SessionLocal() as session:
        user = _user(session)
        _call_tool(session, "assistant.capabilities", {}, owner_id=user.id, whitelist=allowed)
        _call_tool(session, "assistant.capabilities", {}, owner_id=user.id)

    assert calls[0]["whitelist"] == allowed
    assert calls[1]["whitelist"] is None


def test_capabilities_through_the_adapter_report_only_the_connection_whitelist():
    from app.mcp.catalog import list_tools_for, tool_names_for

    with SessionLocal() as session:
        user = _user(session, "adapter-capabilities-user")
        advertised = [entry["name"] for entry in list_tools_for(session, role=ROLE)]
        assert len(advertised) == 21

        full = _call_tool(
            session,
            "assistant.capabilities",
            {},
            owner_id=user.id,
            whitelist=frozenset(advertised),
        )
        full_result = full["result"]
        full_names = [
            line.split(" — ", 1)[0]
            for line in full_result["capabilities"].splitlines()[1:]
        ]
        assert full_result["tool_count"] == len(advertised)
        assert set(full_names) == set(advertised)

        narrowed = frozenset({"assistant.capabilities", "memory.read"})
        narrowed_result = _call_tool(
            session,
            "assistant.capabilities",
            {},
            owner_id=user.id,
            whitelist=narrowed,
        )["result"]
        narrowed_names = [
            line.split(" — ", 1)[0]
            for line in narrowed_result["capabilities"].splitlines()[1:]
        ]
        assert narrowed_result["tool_count"] == 2
        assert set(narrowed_names) == set(narrowed)

        tecnico_allowed = frozenset(tool_names_for(session, role="tecnico"))
        assert len(tecnico_allowed) < 21
        tecnico_advertised = {
            entry["name"] for entry in list_tools_for(session, role="tecnico")
        }
        tecnico_result = _call_tool(
            session,
            "assistant.capabilities",
            {},
            owner_id=user.id,
            role="tecnico",
            whitelist=tecnico_allowed,
        )["result"]
        tecnico_names = [
            line.split(" — ", 1)[0]
            for line in tecnico_result["capabilities"].splitlines()[1:]
        ]
        assert tecnico_result["tool_count"] == len(tecnico_allowed)
        assert set(tecnico_names) == tecnico_advertised


def test_a_tool_outside_the_connection_whitelist_is_refused():
    with SessionLocal() as session:
        user = _user(session, "adapter-whitelist-user")
        with pytest.raises(ToolValidationError) as refused:
            _call_tool(
                session,
                "customers.list",
                {"limit": 10},
                owner_id=user.id,
                whitelist=frozenset({"assistant.capabilities"}),
            )
        assert "customers.list" in str(refused.value)
        assert "whitelisted" in str(refused.value)


def test_the_delegated_result_is_returned_unchanged():
    import app.chat.assistant.tools.registry as registry

    with SessionLocal() as session:
        user = _user(session)
        delegated = registry.execute_tool(
            session,
            "customers.list",
            {"limit": 10},
            owner_id=user.id,
            role=ROLE,
            proyecto="default",
            project_id=None,
        )
        adapted = _call_tool(session, "customers.list", {"limit": 10}, owner_id=user.id)
        assert adapted == delegated


def test_execute_tool_is_the_only_execution_path_for_a_write_shaped_name(monkeypatch):
    import app.chat.assistant.tools.registry as registry

    calls: list[tuple[tuple, dict]] = []

    def fake_execute_tool(*args, **kwargs):
        calls.append((args, kwargs))
        return {"delegated": True}

    monkeypatch.setattr(registry, "execute_tool", fake_execute_tool)

    with SessionLocal() as session:
        user = _user(session)
        read = _call_tool(session, "assistant.capabilities", {}, owner_id=user.id)
        assert read == {"delegated": True}
        assert len(calls) == 1

        before = session.scalar(select(func.count()).select_from(Memory))
        with pytest.raises(ToolValidationError) as refused:
            _call_tool(session, "memory.write", WRITE_ARGUMENTS["memory.write"], owner_id=user.id)
        assert "memory.write" in str(refused.value)
        # No service-level shortcut: the shared entry point was never reached for a name the
        # catalog does not contain, so nothing could have been written on that path either.
        assert len(calls) == 1
        session.rollback()
        assert session.scalar(select(func.count()).select_from(Memory)) == before
