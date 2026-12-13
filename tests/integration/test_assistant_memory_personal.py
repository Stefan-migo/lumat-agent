"""S16 — the personal memory axis of `memory.read` and `memory.search`, populated.

The five rows of the S16 table are written straight to the database and read through
`execute_tool`, the only entry point the MCP adapter may use (S1). No service is mocked
and no thread is fabricated (S16: "un hilo inventado es contexto inventado"), because
`scope="personal"` derives its entity from the authenticated `owner_id` — never from the
caller's arguments.

What each test stakes:

- `scope="personal"` returns the authenticated user's own row and never another user's,
  the business row, the owned entity row, or a row from a different `proyecto`;
- `scope="personal"` refuses an `entity_id`: caller-supplied identity is an error, not an
  ignored argument (the refusal has to name the argument it refused — one that could just
  as well be a schema typo is not proof of anything);
- `scope="personal"` fails closed without a positive authenticated owner;
- `scope="customer"` keeps today's semantics exactly: the business row (`owner_id IS
  NULL`) comes back and an entity row carrying `owner_id=A` does not. That pair is the
  regression guard for the assistant behaviour
  `tests/integration/test_assistant_tool_owner_isolation.py:49-230` already asserts.

The last four tests are expected to pass before the extension exists; the first four
cannot, because `personal` is not in the tool schema yet.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event

from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import (
    MemoryType,
    MemoryVisibility,
    Project,
    User,
    UserRole,
)
from app.services import projects, tukulpan

ROLE = "admin"


def _execute(session, name: str, arguments: dict, *, owner_id: int | None = None) -> dict:
    return execute_tool(session, name, arguments, owner_id=owner_id, role=ROLE)


@pytest.fixture
def populated_memory():
    """A's personal memory, B's, the business row, an owned entity row, a foreign project.

    Seeded through `tukulpan.upsert`, the seam the precedent uses
    (`test_assistant_tool_owner_isolation.py:70-88`), never with a hand-written INSERT.
    The database enforces the visibility/scope coherence of
    `db/migrations/059_memory_user_scope.sql:10` —
    `(visibility = 'global') = (scope IN ('agent', 'user'))` — so entity-scoped rows are
    written with `THREAD` visibility and only the user axis carries `GLOBAL`.

    `owner_id` stays exactly where S16 puts it: absent on the business row, present on
    the owned entity row and on A's personal rows.
    """
    content = {
        "personal_a": "A prefiere resúmenes breves.",
        "personal_b": "B prefiere tablas extensas.",
        "business": "El cliente 9 paga por transferencia.",
        "owned_customer_row": "Fila de entidad con dueño A.",
        "foreign_project": "A en otro proyecto.",
    }
    with SessionLocal() as session:
        user_a = User(username="mcp-memory-a", password_hash="test-hash", role=UserRole.ADMIN)
        user_b = User(username="mcp-memory-b", password_hash="test-hash", role=UserRole.ADMIN)
        session.add_all((user_a, user_b))
        session.flush()
        session.add(Project(
            owner_id=user_a.id, slug="otro-proyecto", name="Otro proyecto",
            purpose="A private working folder", purpose_embedding=[0.0] * 384,
        ))
        session.flush()
        # The same capability the panel obtains before writing outside `default`.
        foreign_project = projects.agent_context(session, "otro-proyecto", owner_id=user_a.id)
        rows = {
            "personal_a": tukulpan.upsert(
                session, scope="user", entity_id=tukulpan.user_memory_entity(user_a.id),
                owner_id=user_a.id, proyecto="default", topic_key="personal:a",
                tipo=MemoryType.PREFERENCE, titulo="A personal preference",
                contenido=content["personal_a"], visibility=MemoryVisibility.GLOBAL,
            ),
            "personal_b": tukulpan.upsert(
                session, scope="user", entity_id=tukulpan.user_memory_entity(user_b.id),
                owner_id=user_b.id, proyecto="default", topic_key="personal:b",
                tipo=MemoryType.PREFERENCE, titulo="B personal preference",
                contenido=content["personal_b"], visibility=MemoryVisibility.GLOBAL,
            ),
            "business": tukulpan.upsert(
                session, scope="customer", entity_id="customer:9", proyecto="default",
                topic_key="business:9", tipo=MemoryType.PREFERENCE, titulo="Cliente 9",
                contenido=content["business"], visibility=MemoryVisibility.THREAD,
            ),
            "owned_customer_row": tukulpan.upsert(
                session, scope="customer", entity_id="customer:9", owner_id=user_a.id,
                proyecto="default", topic_key="business:9:owned",
                tipo=MemoryType.PREFERENCE, titulo="Cliente 9 con dueño",
                contenido=content["owned_customer_row"], visibility=MemoryVisibility.THREAD,
            ),
            "foreign_project": tukulpan.upsert(
                session, scope="user", entity_id=tukulpan.user_memory_entity(user_a.id),
                owner_id=user_a.id, proyecto="otro-proyecto",
                authorization=foreign_project, topic_key="personal:a:foreign",
                tipo=MemoryType.PREFERENCE, titulo="A en otro proyecto",
                contenido=content["foreign_project"], visibility=MemoryVisibility.GLOBAL,
            ),
        }
        ids = {key: row.id for key, row in rows.items()}
        payload = {"owner_a": user_a.id, "owner_b": user_b.id, "ids": ids, "content": content}
        session.commit()
    return payload


def test_personal_read_returns_only_the_callers_personal_memory(populated_memory):
    with SessionLocal() as session:
        result = _execute(
            session, "memory.read", {"scope": "personal", "limit": 20},
            owner_id=populated_memory["owner_a"],
        )

    assert result["status"] == "completed"
    returned = {row["id"] for row in result["result"]}
    assert populated_memory["ids"]["personal_a"] in returned
    for foreign in ("personal_b", "business", "owned_customer_row", "foreign_project"):
        assert populated_memory["ids"][foreign] not in returned, foreign


def test_personal_read_returns_a_curated_digest_without_internal_columns(populated_memory):
    """The row is read by a language model over MCP: the embedding vector and the internal
    bookkeeping columns are noise there, not context."""
    with SessionLocal() as session:
        result = _execute(
            session, "memory.read", {"scope": "personal", "limit": 20},
            owner_id=populated_memory["owner_a"],
        )

    row = next(
        item for item in result["result"]
        if item["id"] == populated_memory["ids"]["personal_a"]
    )
    assert set(row) == {"id", "tipo", "titulo", "contenido", "topic_key", "updated_at"}
    assert "embedding" not in row
    assert row["contenido"] == populated_memory["content"]["personal_a"]


def test_personal_read_applies_topic_and_limit_in_the_query(populated_memory):
    """T16: the bound and the topic filter are SQL, not a slice over everything.

    The returned rows would look identical either way, so the statements are captured while the
    tool runs — a `LIMIT` and the `topic_key` predicate have to be in the query itself.
    """
    seen: list[tuple[str, object]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if "FROM memories" in statement:
            seen.append((statement, parameters))

    with SessionLocal() as session:
        connection = session.connection()
        event.listen(connection, "before_cursor_execute", capture)
        try:
            result = _execute(
                session, "memory.read",
                {"scope": "personal", "topic": "personal:a", "limit": 1},
                owner_id=populated_memory["owner_a"],
            )
        finally:
            event.remove(connection, "before_cursor_execute", capture)

    assert result["status"] == "completed"
    # One row: A's personal memory with that topic, and nothing else to slice down from.
    assert [row["id"] for row in result["result"]] == [populated_memory["ids"]["personal_a"]]

    reads = [entry for entry in seen if "FROM memories" in entry[0]]
    assert reads, "the personal read did not query `memories` at all"
    statement, parameters = reads[-1]
    values = parameters.values() if isinstance(parameters, dict) else parameters
    assert "LIMIT" in statement.upper(), statement
    assert "personal:a" in values, (statement, parameters)


def test_personal_search_returns_only_the_callers_personal_memory(populated_memory):
    with SessionLocal() as session:
        result = _execute(
            session, "memory.search",
            {"scope": "personal", "query": populated_memory["content"]["personal_a"], "limit": 20},
            owner_id=populated_memory["owner_a"],
        )

    assert result["status"] == "completed"
    returned = {row["id"] for row in result["result"]}
    assert populated_memory["ids"]["personal_a"] in returned
    for foreign in ("personal_b", "business", "owned_customer_row", "foreign_project"):
        assert populated_memory["ids"][foreign] not in returned, foreign


def test_personal_read_refuses_an_entity_id_argument(populated_memory):
    with SessionLocal() as session, pytest.raises(ToolValidationError) as refused:
        _execute(
            session, "memory.read",
            {"scope": "personal", "entity_id": f"user:{populated_memory['owner_b']}", "limit": 20},
            owner_id=populated_memory["owner_a"],
        )
    assert "entity_id" in str(refused.value)


def test_personal_search_refuses_an_entity_id_argument(populated_memory):
    with SessionLocal() as session, pytest.raises(ToolValidationError) as refused:
        _execute(
            session, "memory.search",
            {
                "scope": "personal",
                "entity_id": f"user:{populated_memory['owner_b']}",
                "query": populated_memory["content"]["personal_b"],
            },
            owner_id=populated_memory["owner_a"],
        )
    assert "entity_id" in str(refused.value)


def test_personal_read_fails_closed_without_a_positive_owner(populated_memory):
    with SessionLocal() as session, pytest.raises(ToolValidationError) as refused:
        _execute(session, "memory.read", {"scope": "personal", "limit": 20})
    # The refusal names the missing authenticated owner: "invalid arguments" would not
    # distinguish a closed guard from a schema that merely does not know the scope.
    assert "owner" in str(refused.value).lower()


def test_personal_search_fails_closed_without_a_positive_owner(populated_memory):
    with SessionLocal() as session, pytest.raises(ToolValidationError) as refused:
        _execute(
            session, "memory.search",
            {"scope": "personal", "query": populated_memory["content"]["personal_a"]},
        )
    assert "owner" in str(refused.value).lower()


def test_customer_read_keeps_todays_business_memory_semantics(populated_memory):
    with SessionLocal() as session:
        result = _execute(
            session, "memory.read", {"scope": "customer", "entity_id": "customer:9", "limit": 20},
            owner_id=populated_memory["owner_a"],
        )

    returned = {row["id"] for row in result["result"]}
    assert populated_memory["ids"]["business"] in returned
    assert populated_memory["ids"]["owned_customer_row"] not in returned
    assert populated_memory["ids"]["personal_a"] not in returned


def test_customer_search_keeps_todays_business_memory_semantics(populated_memory):
    with SessionLocal() as session:
        result = _execute(
            session, "memory.search",
            {"scope": "customer", "entity_id": "customer:9", "query": populated_memory["content"]["business"]},
            owner_id=populated_memory["owner_a"],
        )

    returned = {row["id"] for row in result["result"]}
    assert populated_memory["ids"]["business"] in returned
    assert populated_memory["ids"]["owned_customer_row"] not in returned
    assert populated_memory["ids"]["personal_a"] not in returned
