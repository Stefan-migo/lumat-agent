"""S11 — the MCP catalog is closed, and the closure is proven through both doors.

Door one is the public one: `tools/list` advertises exactly the twenty-one read-only tools
(the seventeen tools of S11 plus the four Slice 6 reviewed reads), each with
`readOnlyHint: true` and a `title`. Without the annotation ChatGPT reads the read-only
catalog as a write catalog and asks for confirmation on every call (S3), so the annotation
is part of the contract, not decoration.

Door two is the one a listing assertion cannot reach: a tool outside that list must not
execute even when the client asks for it by name (S11: "el catálogo cerrado se prueba por
las dos puertas, no sólo por la pública"). The refusal has to happen at the name gate:
each excluded tool is called with arguments that would really write if the catalog were
only a display filter, and the test asserts both the refusal and that nothing was stored.

`app/mcp/catalog.py` and `app/mcp/adapter.py` are the surfaces T7/T8 name. Nothing here
fabricates a transport, an OAuth token or a connection row: the connection's identity
travels as the adapter's keyword arguments, which is exactly the signature the shared
`execute_tool` already consumes (S1).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.chat.assistant.tools.registry import TOOL_REGISTRY, ToolValidationError
from app.db import SessionLocal
from app.models import Memory, ProjectFile, Settings, User, UserRole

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

# One excluded tool per write family the catalog leaves out: an autonomous write, an
# approval-gated project write, and an approval-gated settings write. If the name gate
# were missing, `memory.write` would be the one that really stores a row.
EXCLUDED = ("memory.write", "project_file.save", "settings.update")

WRITE_ARGUMENTS = {
    "memory.write": {
        "titulo": "MCP door",
        "contenido": "This row must never be written by an out-of-catalog call.",
        "topic_key": "agent:mcp-catalog-door",
        "tipo": "discovery",
        "visibility": "global",
    },
    "project_file.save": {"filename": "mcp-door.txt", "content": "must never be written"},
    "settings.update": {"key": "assistant_persona", "value": "must never be written"},
}


def _stored_rows(session) -> tuple[int, int, int]:
    """Row counts of the three write targets an excluded tool would touch."""
    return tuple(
        session.scalar(select(func.count()).select_from(model))
        for model in (Memory, ProjectFile, Settings)
    )


def _list_tools() -> list[dict]:
    """`tools/list`, imported inside the call.

    `app.mcp` does not exist until T7. A module-level import would break T0 collection for
    every commit before it, so the import lives here — the same form block (e) of
    `tests/functional/test_isolation_matrix.py` uses — and every test still fails on it.
    """
    from app.mcp.catalog import list_tools

    return list_tools()


def _call_tool(session, name: str, arguments: dict, *, owner_id: int, role: str) -> dict:
    """`tools/call` through the adapter, imported here for the same reason as above."""
    from app.mcp.adapter import call_tool

    return call_tool(session, name, arguments, owner_id=owner_id, role=role)


def test_tools_list_advertises_exactly_the_twenty_one_read_only_tools():
    entries = _list_tools()

    assert len(entries) == 21
    assert {entry["name"] for entry in entries} == set(CATALOG)

    for entry in entries:
        name = entry["name"]
        annotations = entry["annotations"]
        assert annotations["readOnlyHint"] is True, name
        assert annotations["title"], name
        assert entry["description"], name
        assert isinstance(entry["inputSchema"], dict), name
        # S11 also fixes the shared-layer side: the same twenty-one definitions are
        # read-only and in tier "default", so the MCP catalog cannot drift from the
        # registry it adapts.
        definition = TOOL_REGISTRY[name]
        assert definition.read_only is True, name
        assert definition.tier == "default", name


def test_the_per_role_catalog_excludes_the_slice_6_reads_for_tecnico():
    from app.mcp.catalog import tool_names_for

    with SessionLocal() as session:
        names = set(tool_names_for(session, role="tecnico"))

    assert names < set(CATALOG)
    for excluded in (
        "users.assignable",
        "conversations.get",
        "conversations.failed_messages",
        "cases.get",
    ):
        assert excluded not in names


@pytest.mark.parametrize("name", EXCLUDED)
def test_tools_list_does_not_advertise_a_tool_outside_the_catalog(name):
    assert name not in {entry["name"] for entry in _list_tools()}


@pytest.mark.parametrize("name", EXCLUDED)
def test_tools_call_refuses_a_tool_outside_the_catalog_and_writes_nothing(name):
    with SessionLocal() as session:
        user = User(
            username=f"mcp-door-{name.replace('.', '-')}",
            password_hash="test-hash",
            role=UserRole.OPERADOR,
        )
        session.add(user)
        session.flush()
        before = _stored_rows(session)

        with pytest.raises(ToolValidationError) as refused:
            _call_tool(session, name, WRITE_ARGUMENTS[name], owner_id=user.id, role=ROLE)

        # The refusal must be the catalog gate, not some other one: an approval or
        # thread error would mean the name reached `execute_tool`.
        assert name in str(refused.value)
        session.rollback()
        assert _stored_rows(session) == before
