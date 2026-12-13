"""S17 — two operators, two connections: one business, two private spaces.

The scenario is the one the panel matrix already uses (two `operador` users with their own
populated data), moved to the surface the MCP server adapts. Everything is observed
through `app.mcp.adapter.call_tool`, whose identity comes from the connection — the
keyword arguments here — and never from the request arguments (S1/S14).

Three things the spec asks for and this file proves, in both directions where it applies:

- the business is shared: both connections read the same customers and conversations
  (`Customer` carries no owner column, `customers.*`/`conversations.*` read the whole
  business, S15);
- the private space is not: each connection sees only its own projects and only its own
  personal memory, both by listing and by a search that would otherwise recall the other
  user's row;
- caller-supplied identity is refused, not ignored: an `owner_id`-shaped argument and an
  `entity_id` inside a personal scope fail closed instead of being honoured or dropped.
"""

from __future__ import annotations

import pytest

from app.chat.assistant.tools.registry import ToolValidationError
from app.db import SessionLocal
from app.models import (
    Conversation,
    Customer,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    Project,
    User,
    UserRole,
)
from app.services import tukulpan

ROLE = "operador"

# Arguments that look like a connection identity. None of them exists in any tool schema,
# and none of them may ever be read as one (S14: "Ningún argumento que el cliente envíe
# puede sobrescribir la identidad ni el contexto de autorización").
IDENTITY_ARGUMENTS = ("owner_id", "user_id", "owner", "role", "project_id")


def _call(owner_id: int, name: str, arguments: dict) -> dict:
    """One `tools/call` as the connection owned by `owner_id`, and nothing else.

    The adapter is imported inside the call on purpose: `app.mcp` does not exist until T7/T8,
    and a module-level import would break T0 collection for every commit before it — the same
    form block (e) of `tests/functional/test_isolation_matrix.py` uses. Every test here still
    fails on that import until the surface exists.
    """
    from app.mcp.adapter import call_tool

    with SessionLocal() as session:
        return call_tool(session, name, arguments, owner_id=owner_id, role=ROLE)


@pytest.fixture
def two_connections():
    """A and B, each with a project and a personal memory; one business-wide customer."""
    with SessionLocal() as session:
        user_a = User(username="mcp-iso-a", password_hash="test-hash", role=UserRole.OPERADOR)
        user_b = User(username="mcp-iso-b", password_hash="test-hash", role=UserRole.OPERADOR)
        session.add_all((user_a, user_b))
        session.flush()
        session.add_all((
            Project(
                owner_id=user_a.id, slug="mcp-iso-a", name="A Project",
                purpose="A private working folder", purpose_embedding=[0.0] * 384,
            ),
            Project(
                owner_id=user_b.id, slug="mcp-iso-b", name="B Project",
                purpose="B private working folder", purpose_embedding=[0.0] * 384,
            ),
        ))
        contents = {
            user_a.id: "A prefiere resúmenes breves.",
            user_b.id: "B prefiere tablas extensas.",
        }
        memories = {
            owner_id: tukulpan.upsert(
                session, scope="user", entity_id=f"user:{owner_id}", owner_id=owner_id,
                proyecto="default", topic_key="personal-preference",
                tipo=MemoryType.PREFERENCE, titulo="Personal preference", contenido=content,
                visibility=MemoryVisibility.GLOBAL, producer=MemoryProducer.SYSTEM,
            )
            for owner_id, content in contents.items()
        }
        customer = Customer(phone_e164="+56911112222", name="Cliente Compartido")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164,
            summary="Consulta por calefont",
        )
        session.add(conversation)
        session.flush()
        payload = {
            "owner_a": user_a.id,
            "owner_b": user_b.id,
            "memory_a": memories[user_a.id].id,
            "memory_b": memories[user_b.id].id,
            "content_a": contents[user_a.id],
            "content_b": contents[user_b.id],
            "customer_id": customer.id,
            "conversation_id": conversation.id,
        }
        session.commit()
    return payload


def test_both_connections_read_the_same_business_data(two_connections):
    a_customers = _call(two_connections["owner_a"], "customers.list", {"limit": 10})
    b_customers = _call(two_connections["owner_b"], "customers.list", {"limit": 10})

    assert a_customers["status"] == "completed"
    assert [row["id"] for row in a_customers["result"]] == [two_connections["customer_id"]]
    # Same role, same business: the listing is identical, not merely non-empty.
    assert b_customers == a_customers

    a_conversations = _call(two_connections["owner_a"], "conversations.list", {"limit": 10})
    b_conversations = _call(two_connections["owner_b"], "conversations.list", {"limit": 10})

    assert [row[0] for row in a_conversations["result"]["rows"]] == [two_connections["conversation_id"]]
    assert b_conversations == a_conversations


def test_each_connection_reads_its_own_personal_memory_and_never_the_other_users(two_connections):
    for own, other in (("a", "b"), ("b", "a")):
        read = _call(
            two_connections[f"owner_{own}"], "memory.read", {"scope": "personal", "limit": 20},
        )
        read_ids = {row["id"] for row in read["result"]}
        assert two_connections[f"memory_{own}"] in read_ids
        assert two_connections[f"memory_{other}"] not in read_ids

        search = _call(
            two_connections[f"owner_{own}"], "memory.search",
            {"scope": "personal", "query": two_connections[f"content_{other}"], "limit": 20},
        )
        # The query is the other user's row, word for word: recall must not cross the
        # owner, no matter how well the text matches.
        assert two_connections[f"memory_{other}"] not in {row["id"] for row in search["result"]}


def test_each_connection_lists_only_its_own_projects(two_connections):
    a_projects = _call(two_connections["owner_a"], "project.list", {})["result"]
    b_projects = _call(two_connections["owner_b"], "project.list", {})["result"]

    assert {row["slug"] for row in a_projects} == {"mcp-iso-a"}
    assert {row["slug"] for row in b_projects} == {"mcp-iso-b"}


@pytest.mark.parametrize("argument", IDENTITY_ARGUMENTS)
def test_an_identity_shaped_argument_is_refused_not_honoured(two_connections, argument):
    value = {
        "owner_id": two_connections["owner_b"],
        "user_id": two_connections["owner_b"],
        "owner": f"user:{two_connections['owner_b']}",
        "role": "admin",
        "project_id": 1,
    }[argument]
    with pytest.raises(ToolValidationError):
        _call(
            two_connections["owner_a"], "memory.read",
            {"scope": "personal", "limit": 20, argument: value},
        )


def test_a_connection_cannot_read_another_users_personal_memory_by_id(two_connections):
    other = f"user:{two_connections['owner_b']}"
    for name, arguments in (
        ("memory.read", {"scope": "personal", "entity_id": other, "limit": 20}),
        ("memory.search", {"scope": "personal", "entity_id": other, "query": "tablas extensas"}),
    ):
        with pytest.raises(ToolValidationError) as refused:
            _call(two_connections["owner_a"], name, arguments)
        # The refusal has to name the argument it refused: a rejection that could just as
        # well be a schema typo is not proof that caller-supplied identity was refused.
        assert "entity_id" in str(refused.value)
