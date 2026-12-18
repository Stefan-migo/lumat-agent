"""Independent verifier probes for asistente-hardening (S1, S2, S3, S5)."""
from datetime import date, datetime, timedelta, timezone
import threading
import time

from pydantic import ValidationError
import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session as OrmSession

from app.db import SessionLocal, engine
from app.mcp import limits
from app.models import (
    Case,
    Conversation,
    ConversationState,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
)
from app.chat.assistant.tools.registry import FailedMessagesArgs
from app.services.send import APPROVED_RECIPIENT_CHANGED_ERROR, deliver_message
import app.services.send as send_module
from integration import test_assistant_cases_concurrency as cc
from integration import test_assistant_messaging_db as md


def _locked_tables(stmts):
    out = []
    for st in stmts:
        low = st.lower()
        if "for update" not in low:
            continue
        for t in ("customers", "cases"):
            if (f"from {t}" in low or f"update {t}" in low) and t not in out:
                out.append(t)
    return out


def test_s1_case_write_lock_order_and_row_lock_contention(migrated_db):
    def seed_case(s, status="abierto", **kw):
        c = cc._seed_customer(s)
        return c, cc._seed_case(s, customer=c, status=status, **kw)

    scenarios = {
        "cases.create": (lambda s: (cc._seed_customer(s), None), lambda d: {"customer_id": d[0].id, "service": "r"}),
        "cases.update": (lambda s: seed_case(s), lambda d: {"case_id": d[1].id, "status": "pendiente"}),
        "cases.update-closed": (lambda s: seed_case(s), lambda d: {"case_id": d[1].id, "status": "cerrado"}),
        "cases.archive": (lambda s: seed_case(s, status="cerrado"), lambda d: {"case_id": d[1].id}),
        "cases.unarchive": (
            lambda s: seed_case(s, status="cerrado", archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            lambda d: {"case_id": d[1].id},
        ),
        "cases.ack": (lambda s: seed_case(s, emergency=True), lambda d: {"case_id": d[1].id}),
        "cases.start_evaluation": (lambda s: seed_case(s), lambda d: {"case_id": d[1].id}),
    }
    expected = {
        "cases.create": ["customers"],
        "cases.update": ["cases"],
        "cases.update-closed": ["customers", "cases"],
        "cases.archive": ["cases"],
        "cases.unarchive": ["cases"],
        "cases.ack": ["cases"],
        "cases.start_evaluation": ["customers", "cases"],
    }
    for key, (seeder, argser) in scenarios.items():
        tool = key.split("-")[0]
        with SessionLocal() as s:
            actor = cc._user(s, role="operador")
            data = seeder(s)
            s.commit()
            args = argser(data)
            actor_id = actor.id
            approval = cc._approve(s, tool, args, actor=actor)
        seen = []

        def listen(conn, cursor, statement, parameters, context, executemany):
            if "for update" in statement.lower():
                seen.append(statement)

        event.listen(engine, "before_cursor_execute", listen)
        try:
            with SessionLocal() as s:
                assert cc._run(s, tool, args, approval, actor=s.get(User, actor_id))["status"] == "completed"
                s.commit()
        finally:
            event.remove(engine, "before_cursor_execute", listen)
        assert _locked_tables(seen) == expected[key], (key, _locked_tables(seen))

    with SessionLocal() as s:
        actor = cc._user(s, role="operador")
        _, case = seed_case(s)
        s.commit()
        actor_id, case_id = actor.id, case.id
        args = {"case_id": case_id, "status": "pendiente"}
        approval = cc._approve(s, "cases.update", args, actor=actor)
    holder = SessionLocal()
    holder.scalar(select(Case).where(Case.id == case_id).with_for_update()).status = "urgente"
    box = {}

    def worker():
        try:
            with SessionLocal() as s:
                cc._run(s, "cases.update", args, approval, actor=s.get(User, actor_id))
                s.commit()
        except Exception as exc:
            box["error"] = str(exc)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    time.sleep(0.6)
    assert t.is_alive()
    holder.commit()
    holder.close()
    t.join(10)
    assert "preconditions are no longer satisfied" in box.get("error", "")


def test_s2_s3_provider_call_holds_no_tx_and_mismatch_commits_once(migrated_db, monkeypatch):
    with SessionLocal() as seed:
        actor = md._user(seed, role="operador")
        customer = md._seed_customer(seed)
        conv = md._seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        md._seed_inbound(seed, conv, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        seed.commit()
        actor_id, conv_id, phone = actor.id, conv.id, conv.wa_phone
    with SessionLocal() as s:
        msg = Message(
            conversation_id=conv_id, author_id=actor_id, request_id="vprobe-tx",
            direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT, text="x",
            status=MessageStatus.PROCESSED, delivery_status=DeliveryStatus.PENDING,
        )
        s.add(msg)
        s.commit()
        mid = msg.id
    observed = {}

    def provider(p, text):
        with SessionLocal() as other:
            row = other.get(Message, mid)
            observed["status"] = row.delivery_status.value
            observed["attempts"] = row.delivery_attempts
        from _testdb import admin_database_url
        import psycopg

        with psycopg.connect(admin_database_url(), autocommit=True) as conn:
            try:
                conn.execute("SELECT id FROM messages WHERE id=%s FOR UPDATE NOWAIT", (mid,))
                observed["lock"] = False
            except psycopg.errors.LockNotAvailable:
                observed["lock"] = True
        return "wamid-1"

    monkeypatch.setattr(send_module, "send_text", provider)
    assert deliver_message(mid, recipient=None).delivery_status == DeliveryStatus.SENT
    assert observed == {"status": "sending", "attempts": 1, "lock": False}

    with SessionLocal() as s:
        msg = Message(
            conversation_id=conv_id, author_id=actor_id, request_id="vprobe-mismatch",
            direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT, text="y",
            status=MessageStatus.PROCESSED, delivery_status=DeliveryStatus.PENDING,
        )
        s.add(msg)
        s.commit()
        mismatch_id = msg.id
    with SessionLocal() as c:
        c.get(Conversation, conv_id).wa_phone = "+56999990001"
        c.commit()
    calls = []
    monkeypatch.setattr(send_module, "send_text", lambda p, t: calls.append(p))
    commits = []
    on_commit = lambda sess: commits.append(1)
    event.listen(OrmSession, "after_commit", on_commit)
    try:
        delivered = deliver_message(mismatch_id, recipient=phone)
    finally:
        event.remove(OrmSession, "after_commit", on_commit)
    assert calls == [] and len(commits) == 1
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert delivered.delivery_attempts == 0


def test_s5_operational_history_multiple_budgets_and_date_boundary(migrated_db):
    op = {
        "status": "completed",
        "result": {
            "cases": [{"id": i, "summary": "c" * 100} for i in range(3)],
            "appointments": [{"id": i, "service": "a" * 100} for i in range(10)],
            "has_more": {"cases": False, "appointments": False},
        },
    }
    orig = limits.payload_bytes(op)
    for mb in (700, 1200, 1500):
        capped, truncated = limits.cap_payload(op, max_bytes=mb)
        assert truncated and limits.payload_bytes(capped) <= mb
        assert capped["original_bytes"] == orig and capped["available"] == 13
        rc = capped["result"]
        assert rc["has_more"] == {
            "cases": len(rc["cases"]) < 3,
            "appointments": len(rc["appointments"]) < 10,
        }
        if rc["appointments"]:
            assert len(rc["cases"]) == 3
    with pytest.raises(ValidationError):
        FailedMessagesArgs(date_to=date(9999, 12, 31))
    assert FailedMessagesArgs(date_to=date(9999, 12, 30)).date_to == date(9999, 12, 30)
