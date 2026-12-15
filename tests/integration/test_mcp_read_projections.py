"""Slice 0: MCP read projections keep the explicit contract and are never silently truncated."""

import json

from app.db import SessionLocal
from app.mcp.adapter import call_tool
from app.mcp.catalog import list_tools
from app.mcp.limits import cap_payload
from app.models import MemoryProducer, MemoryType, MemoryVisibility, User
from app.services import tukulpan

CUSTOMER_MEMORY_FIELDS = {
    "id",
    "scope",
    "entity_id",
    "topic_key",
    "titulo",
    "tipo",
    "contenido",
    "pin",
    "review_after",
    "created_at",
    "updated_at",
}


def test_mcp_memory_read_customer_projection_is_explicit_and_not_truncated(fake_embedder):
    with SessionLocal() as session:
        user = User(username="mcp-projection-owner", password_hash="test", role="operador")
        session.add(user)
        session.flush()
        for index in range(3):
            tukulpan.upsert(
                session,
                scope="customer",
                entity_id="customer:888",
                proyecto="default",
                topic_key=f"topic:{index}",
                tipo=MemoryType.PREFERENCE,
                titulo=f"Titulo {index}",
                contenido=f"{index}" + "C" * 4999,
                producer=MemoryProducer.SYSTEM,
                visibility=MemoryVisibility.THREAD,
            )
        session.commit()
        out = call_tool(
            session,
            "memory.read",
            {"scope": "customer", "entity_id": "customer:888", "limit": 20},
            owner_id=user.id,
            role="operador",
            whitelist=frozenset({"memory.read"}),
        )

        rows = out["result"]
        assert len(rows) == 3
        assert all(set(row) == CUSTOMER_MEMORY_FIELDS for row in rows)
        assert all(len(row["contenido"]) == 500 for row in rows)
        serialized = json.dumps(out, default=str)
        assert "embedding" not in serialized
        assert "normalized_hash" not in serialized
        assert "owner_id" not in serialized

        capped, truncated = cap_payload(out)
        assert truncated is False
        assert len(capped["result"]) == len(rows)


def test_mcp_catalog_stays_read_only_and_has_no_write_tools():
    entries = list_tools()
    assert len(entries) == 17
    assert all(entry["annotations"]["readOnlyHint"] is True for entry in entries)
    names = {entry["name"] for entry in entries}
    for write_tool in (
        "cases.create",
        "cases.update",
        "cases.archive",
        "cases.unarchive",
        "cases.ack",
        "cases.start_evaluation",
        "conversations.set_state",
        "conversations.assign",
        "conversations.reply",
        "conversations.retry_message",
    ):
        assert write_tool not in names
