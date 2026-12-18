"""Independent verifier probe for Slice 6 (S2/S3): catalog closure, write refusal, técnico/role gates, max-row cap."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.chat.assistant.tools.registry import FAILED_MESSAGE_FIELDS, TOOL_REGISTRY, ToolValidationError
from app.db import SessionLocal
from app.mcp.adapter import call_tool
from app.mcp.catalog import list_tools, tool_names_for
from app.mcp.limits import cap_payload
from app.models import (
    Case,
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)

NEW = ("users.assignable", "conversations.get", "conversations.failed_messages", "cases.get")
# Names the closed catalog must never execute. Most are registered writes; `customers.merge_preview`
# is read-only but deliberately outside the catalog, so this list is about exclusion, not a write class.
EXCLUDED_NAMES = (
    "cases.create", "cases.update", "cases.archive", "cases.unarchive", "cases.ack",
    "cases.start_evaluation", "conversations.set_state", "conversations.assign",
    "conversations.reply", "conversations.retry_message", "memory.write", "settings.update",
    "settings.revert", "project_file.save", "customers.create", "customers.update",
    "customers.set_state", "customers.archive", "customers.unarchive", "customers.merge",
    "customers.merge_preview",
)


def test_catalog_is_21_read_only_default_and_excluded_names_never_execute():
    entries = list_tools()
    assert len(entries) == 21
    assert all(e["annotations"]["readOnlyHint"] is True for e in entries)
    for e in entries:
        d = TOOL_REGISTRY[e["name"]]
        assert d.read_only is True and d.tier == "default"
    names = {e["name"] for e in entries}
    for w in EXCLUDED_NAMES:
        assert w not in names
        with SessionLocal() as s:
            with pytest.raises(ToolValidationError, match="not part of the MCP catalog"):
                call_tool(s, w, {"case_id": 1}, owner_id=1, role="admin")


def test_tecnico_never_sees_or_executes_the_four_reads_and_role_arg_refused():
    with SessionLocal() as s:
        assert not (set(NEW) & set(tool_names_for(s, role="tecnico")))
        assert set(NEW) <= set(tool_names_for(s, role="admin"))
        for t in NEW:
            with pytest.raises(ToolValidationError, match="not authorized for role tecnico"):
                call_tool(s, t, {"domain": "cases"}, owner_id=1, role="tecnico")
            with pytest.raises(ToolValidationError, match="caller-supplied identity argument: role"):
                call_tool(s, t, {"domain": "cases", "role": "admin"}, owner_id=1, role="admin")


def test_four_reads_projections_previews_has_more_and_cap_payload():
    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        admin = User(username="vp-adm", password_hash="h", role=UserRole.ADMIN)
        opa = User(username="vp-opa", password_hash="h", role=UserRole.OPERADOR, name="Opa")
        opb = User(username="vp-opb", password_hash="h", role=UserRole.OPERADOR)
        s.add_all([admin, opa, opb])
        s.flush()
        for i in range(18):
            s.add(User(username=f"vp-op-{i:02d}", password_hash="h", role=UserRole.OPERADOR, name="N" * 60))
        cust = Customer(phone_e164="+56970001111", name="VP")
        s.add(cust)
        s.flush()
        conv = Conversation(
            customer_id=cust.id, wa_phone=cust.phone_e164, state=ConversationState.HUMAN,
            responsible_id=opa.id, summary="S" * 3000,
        )
        s.add(conv)
        s.flush()
        s.add(Message(
            conversation_id=conv.id, direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="hi", status=MessageStatus.PROCESSED, created_at=now - timedelta(hours=1),
        ))
        for i in range(20):
            s.add(Message(
                conversation_id=conv.id, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
                text="T" * 4096, status=MessageStatus.PROCESSED, delivery_status=DeliveryStatus.FAILED,
                delivery_error="E" * 4096, delivery_attempts=2,
                last_attempt_at=now - timedelta(minutes=1 + i),
            ))
        case = Case(
            customer_id=cust.id, service="Rep", summary="M" * 7000, amount=Decimal("123.45"),
            status="escalado", priority="alta", emergency=True, responsible_id=opa.id,
            evaluation_started_by="legacy-op", ack_by="legacy-ack", reminder_count=4,
            bundle={"secret": "leak"}, simulated=True,
        )
        s.add(case)
        s.flush()
        u = call_tool(
            s, "users.assignable", {"domain": "conversations", "limit": 20},
            owner_id=admin.id, role="admin",
        )
        assert len(u["result"]["users"]) == 20
        assert all(set(r) <= {"id", "username", "name", "role"} for r in u["result"]["users"])
        op = call_tool(
            s, "users.assignable", {"domain": "conversations"}, owner_id=opa.id, role="operador",
        )
        assert op["result"]["users"] == [
            {"id": opa.id, "username": "vp-opa", "name": "Opa", "role": "operador"}
        ]
        g = call_tool(
            s, "conversations.get", {"conversation_id": conv.id}, owner_id=opa.id, role="operador",
        )["result"]
        assert len(g) == 12 and g["summary"] == "S" * 1999 + "…"
        assert not {"captured_data", "bundle", "turn_count", "simulated"} & set(g)
        f = call_tool(
            s, "conversations.failed_messages", {"customer_id": cust.id, "limit": 1},
            owner_id=opa.id, role="operador",
        )["result"]
        assert f["fields"] == list(FAILED_MESSAGE_FIELDS) and len(f["fields"]) == 10
        assert f["has_more"] is True and len(f["rows"]) == 1
        row = dict(zip(f["fields"], f["rows"][0]))
        assert row["text"] == "T" * 47 + "…" and row["delivery_error"] == "E" * 29 + "…"
        c = call_tool(
            s, "cases.get", {"case_id": case.id}, owner_id=opa.id, role="operador",
        )["result"]
        assert len(c) == 21 and c["summary"] == "M" * 5999 + "…"
        assert c["amount"] == 123.45
        assert c["evaluation_started_by"] == "legacy-op" and c["ack_by"] == "legacy-ack"
        assert not {"bundle", "simulated"} & set(c)
        m = call_tool(
            s, "conversations.failed_messages", {"customer_id": cust.id, "limit": 20},
            owner_id=admin.id, role="admin",
        )
        assert len(m["result"]["rows"]) == 20
        for out in (u, op, g, f, c, m):
            capped, truncated = cap_payload(out)
            assert truncated is False
        assert len(cap_payload(m)[0]["result"]["rows"]) == 20
        assert len(cap_payload(u)[0]["result"]["users"]) == 20
        s.rollback()
