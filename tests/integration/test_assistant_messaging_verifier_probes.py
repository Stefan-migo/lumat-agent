"""Independent Slice 5 verifier probes (S2): lock-free provider call and no-effect refusals."""

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

from _testdb import admin_database_url
from app.chat.assistant.tools.registry import ToolValidationError
from app.db import SessionLocal
from app.models import (
    AuditLog, Conversation, ConversationState, Message, User,
)
from integration.test_assistant_messaging_db import (
    _approve, _audits, _outbound_count, _run, _seed_conversation,
    _seed_customer, _seed_inbound, _seed_outbound, _user,
)


def _message_state():
    with SessionLocal() as s:
        return [
            (m.id, m.conversation_id, m.text, getattr(m.delivery_status, "value", m.delivery_status),
             m.delivery_attempts)
            for m in s.scalars(select(Message).order_by(Message.id)).all()
        ]


def _audit_actions():
    with SessionLocal() as s:
        return [(a.action, a.actor, a.entity_id) for a in s.scalars(select(AuditLog).order_by(AuditLog.id)).all()]


def _audits_count(action, entity_id):
    with SessionLocal() as s:
        return len(s.scalars(
            select(AuditLog).where(AuditLog.action == action, AuditLog.entity_id == str(entity_id))
        ).all())


def test_reply_provider_is_called_after_commit_without_row_locks(migrated_db, monkeypatch):
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        conversation = _seed_conversation(seed, customer=_seed_customer(seed), state=ConversationState.HUMAN)
        _seed_inbound(seed, conversation, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        seed.commit()
        actor_id, conversation_id, phone = actor.id, conversation.id, conversation.wa_phone

    calls, observed = [], {}

    def rec(recipient, text):
        calls.append((recipient, text))
        with psycopg.connect(admin_database_url(), autocommit=True) as conn:
            observed["conversation_locked"] = False
            try:
                conn.execute("SELECT id FROM conversations WHERE id=%s FOR UPDATE NOWAIT", (conversation_id,))
            except psycopg.errors.LockNotAvailable:
                observed["conversation_locked"] = True
            observed["message_locked"] = False
            try:
                conn.execute(
                    "SELECT id FROM messages WHERE conversation_id=%s AND direction='outbound' FOR UPDATE NOWAIT",
                    (conversation_id,),
                )
            except psycopg.errors.LockNotAvailable:
                observed["message_locked"] = True
            observed["status_during_call"] = conn.execute(
                "SELECT delivery_status FROM messages WHERE conversation_id=%s AND direction='outbound'",
                (conversation_id,),
            ).fetchone()[0]
        return "wamid-lock"

    monkeypatch.setattr("app.services.send.send_text", rec)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "texto aprobado exacto"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        result = _run(session, "conversations.reply", arguments, approval, actor=actor)

    assert result["status"] == "completed"
    assert calls == [(phone, "texto aprobado exacto")]
    assert observed == {
        "conversation_locked": False,
        "message_locked": False,
        "status_during_call": "sending",
    }


def test_retry_phone_change_after_approval_is_rejected_without_effects(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.send.send_text", lambda p, t: (calls.append((p, t)), "w")[1])
    with SessionLocal() as seed:
        actor = _user(seed, role="admin")
        conversation = _seed_conversation(seed, customer=_seed_customer(seed), state=ConversationState.HUMAN)
        _seed_inbound(seed, conversation, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        failed = _seed_outbound(seed, conversation, text="reintento pendiente")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": message_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000077"
        concurrent.commit()
    before = (_message_state(), _audit_actions())
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(ToolValidationError):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert calls == []
    assert before == (_message_state(), _audit_actions())
    assert _audits_count("message.retry_requested", message_id) == 0
    assert _audits_count("message.delivery_sent", message_id) == 0


def test_stale_identity_map_phone_change_leaves_no_rejected_audit(migrated_db, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.send.send_text", lambda p, t: (calls.append((p, t)), "w")[1])
    with SessionLocal() as seed:
        actor = _user(seed, role="admin")
        conversation = _seed_conversation(seed, customer=_seed_customer(seed), state=ConversationState.HUMAN)
        _seed_inbound(seed, conversation, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        seed.commit()
        actor_id, conversation_id = actor.id, conversation.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "no debe salir"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        stale_conversation = session.get(Conversation, conversation_id)
        with SessionLocal() as concurrent:
            row = concurrent.get(Conversation, conversation_id)
            row.wa_phone = "+56990000088"
            concurrent.commit()
        assert stale_conversation.wa_phone != "+56990000088"
        with pytest.raises(ToolValidationError, match="^preconditions are no longer satisfied$"):
            _run(session, "conversations.reply", arguments, approval, actor=actor)
        session.rollback()

    assert calls == []
    with SessionLocal() as reader:
        assert _outbound_count(reader) == 0
        assert _audits(reader, "message.send_requested") == []
        assert _audits(reader, "message.send_rejected") == []
