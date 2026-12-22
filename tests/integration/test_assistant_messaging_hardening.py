"""Hardening coverage (H2/H3/S4): messaging replay, recipient atomicity, attempt generation."""

from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.chat.assistant import graph as assistant_graph
from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import execution_context_inputs, issue_approval
from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    InternalChatMessage,
    InternalChatThread,
    Message,
    DeliveryStatus,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
)
from app.services import conversations
from app.services.agent_chat import approve_plan, create_run_message
from app.chat.assistant.tools.registry import ToolValidationError
from app.services.send import (
    APPROVED_RECIPIENT_CHANGED_ERROR,
    deliver_message,
)
from app.services.users import hash_password
from _testdb import admin_database_url
from integration.test_assistant_messaging_db import (
    _approve,
    _audits,
    _run,
    _seed_conversation,
    _seed_customer,
    _seed_inbound,
    _seed_outbound,
    _user,
)


class _ResponderCompletions:
    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Listo."))])
        ]


def _provider_http_error() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://graph.facebook.com/test")
    response = httpx.Response(500, request=request)
    return httpx.HTTPStatusError("provider down", request=request, response=response)


def _login(client, username, password="pass"):
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def _seed_pending_retry_approval(session, *, actor):
    customer = _seed_customer(session)
    conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
    _seed_inbound(
        session, conversation,
        created_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    failed = _seed_outbound(session, conversation, text="Texto a reintentar")
    arguments = {"conversation_id": conversation.id, "message_id": failed.id}
    plan = {
        "kind": "tool",
        "tool": "conversations.retry_message",
        "arguments": arguments,
        "summary": "Reintentar envío",
        "requires_approval": True,
        "follow_up": False,
    }
    run_id = f"hardening-{uuid4().hex[:10]}"
    thread = InternalChatThread(
        user_id=actor.id, proyecto="default", active_run_id=run_id, current_plan=plan
    )
    session.add(thread)
    session.flush()
    scope = {"thread_id": thread.id, "proyecto": "default"}
    issued = execution_context_inputs(
        session, plan["tool"], arguments, actor=actor, actor_role="admin", scope=scope
    )
    approval = issue_approval(plan, context=issued)
    thread.assistant_state = {
        "stage": "approval_pending",
        "execution_status": "pending",
        "approval": approval,
        "actor_role": "admin",
        "tool_results": [],
        "tool_steps": 0,
        "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
    }
    session.add(
        InternalChatMessage(
            thread_id=thread.id,
            author="admin",
            content="reintentá el mensaje",
            status="approval_pending",
            assistant_metadata={"run_id": run_id, "approval": approval},
        )
    )
    return thread, approval, run_id, conversation, failed


# ---------------------------------------------------------------------------
# H2/S2 — replay and realistic interruption recovery
# ---------------------------------------------------------------------------


def test_retry_message_replay_after_failed_delivery_does_not_send_again_or_duplicate_audit(
    migrated_db, monkeypatch
):
    calls = []

    def failing_send(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", failing_send)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Texto aprobado")
        seed.commit()
        actor_id, conversation_id, failed_id = actor.id, conversation.id, failed.id
        approved_phone, approved_text = conversation.wa_phone, failed.text

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first = _run(session, "conversations.retry_message", arguments, approval, actor=actor)

    assert first["status"] == "completed"
    assert first["result"]["delivery_status"] == "failed"
    assert calls == [(approved_phone, approved_text)]

    def succeeding_send(phone, text):
        calls.append((phone, text))
        return "wamid-second"

    monkeypatch.setattr("app.services.send.send_text", succeeding_send)
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        replay = _run(fresh, "conversations.retry_message", arguments, approval, actor=actor)

    assert replay["status"] == "completed"
    assert replay["result"]["delivery_status"] == "failed"
    assert replay["result"]["delivery_attempts"] == 1
    assert calls == [(approved_phone, approved_text)]
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 1
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_failed", str(failed_id))) == 1
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


def test_interrupted_retry_approval_recovery_via_public_get_never_resends(
    migrated_db, monkeypatch, client
):
    calls = []

    def first_fails(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", first_fails)
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=_ResponderCompletions())),
    )
    real_verify = assistant_graph.verify_effects
    crashed = {"done": False}

    def crashing_verify(state):
        if not crashed["done"]:
            crashed["done"] = True
            raise RuntimeError("simulated crash after handler commit")
        return real_verify(state)

    monkeypatch.setattr(assistant_graph, "verify_effects", crashing_verify)

    with SessionLocal() as seed:
        admin = User(
            username=f"h2-admin-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role="admin",
        )
        seed.add(admin)
        seed.flush()
        thread, approval, run_id, conversation, failed = _seed_pending_retry_approval(
            seed, actor=admin
        )
        seed.commit()
        thread_id, failed_id, admin_id = thread.id, failed.id, admin.id
        admin_username = admin.username

    with SessionLocal() as dying:
        thread = dying.get(InternalChatThread, thread_id)
        admin = dying.get(User, admin_id)
        with pytest.raises(RuntimeError, match="simulated crash"):
            approve_plan(dying, thread, admin, run_id, approval["token"])
        dying.rollback()

    assert calls == [(conversation.wa_phone, "Texto a reintentar")]
    with SessionLocal() as reader:
        stored = reader.get(InternalChatThread, thread_id)
        message = reader.get(Message, failed_id)
        # The real flow committed the claim ('running') and the handler's retry audit before
        # the crash: approval is consumed, the provider attempt failed and is persisted.
        assert stored.assistant_state["stage"] == "executing"
        assert stored.assistant_state["execution_status"] == "running"
        assert stored.assistant_state["approval"]["status"] == "consumed"
        assert message.delivery_status == DeliveryStatus.FAILED
        assert message.delivery_attempts == 1
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1

    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-second")[1],
    )
    _login(client, admin_username)
    immediate = client.get(f"/panel/api/chat/threads/{thread_id}")
    assert immediate.status_code == 200
    assert calls == [(conversation.wa_phone, "Texto a reintentar")]
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 1
        assert row.wamid is None
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_failed", str(failed_id))) == 1
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []

    # A later real message run resets `execution_status` to 'pending' through the production
    # helper the message route commits, leaving the interrupted approval's stage in place.
    with SessionLocal() as starting:
        thread = starting.get(InternalChatThread, thread_id)
        admin = starting.get(User, admin_id)
        create_run_message(starting, thread, admin, "nueva consulta")
        starting.commit()
        assert thread.assistant_state["stage"] == "executing"
        assert thread.assistant_state["execution_status"] == "pending"

    response = client.get(f"/panel/api/chat/threads/{thread_id}")
    assert response.status_code == 200

    assert calls == [(conversation.wa_phone, "Texto a reintentar")]
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 1
        assert row.wamid is None
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_failed", str(failed_id))) == 1
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


def test_reply_replay_statuses_sent_failed_unknown_never_call_provider_twice(
    migrated_db, monkeypatch
):
    """`conversations.reply` replay semantics for SENT/FAILED/UNKNOWN."""
    calls = []
    outcomes = {"mode": "ok"}

    def recorder(phone, text):
        calls.append((phone, text))
        if outcomes["mode"] == "fail":
            raise _provider_http_error()
        if outcomes["mode"] == "unknown":
            raise httpx.ReadTimeout("timed out", request=httpx.Request("POST", "https://graph.facebook.com/test"))
        return "wamid-ok"

    monkeypatch.setattr("app.services.send.send_text", recorder)

    def seed():
        with SessionLocal() as seed_session:
            actor = _user(seed_session, role="operador")
            customer = _seed_customer(seed_session)
            conversation = _seed_conversation(
                seed_session, customer=customer, state=ConversationState.HUMAN
            )
            _seed_inbound(
                seed_session, conversation,
                created_at=datetime.now(timezone.utc) - timedelta(hours=1),
            )
            seed_session.commit()
            return actor.id, conversation.id

    # SENT: replay returns stored projection and does not call the provider again.
    outcomes["mode"] = "ok"
    actor_id, conversation_id = seed()
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "Hola"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        first = _run(session, "conversations.reply", arguments, approval, actor=actor)
    assert first["result"]["delivery_status"] == "sent"
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        replay = _run(fresh, "conversations.reply", arguments, approval, actor=actor)
    assert replay["result"]["delivery_status"] == "sent"
    assert replay["result"]["id"] == first["result"]["id"]
    assert len(calls) == 1

    # FAILED: replay is refused without sending again.
    calls.clear()
    outcomes["mode"] = "fail"
    actor_id, conversation_id = seed()
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "Fallará"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        first = _run(session, "conversations.reply", arguments, approval, actor=actor)
    assert first["result"]["delivery_status"] == "failed"
    assert len(calls) == 1
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(ToolValidationError) as replay_error:
            _run(fresh, "conversations.reply", arguments, approval, actor=actor)
    assert "No pudimos entregar el mensaje." in str(replay_error.value)
    assert len(calls) == 1

    # UNKNOWN: ambiguous provider outcome is never resent automatically.
    calls.clear()
    outcomes["mode"] = "unknown"
    actor_id, conversation_id = seed()
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "Incierto"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        first = _run(session, "conversations.reply", arguments, approval, actor=actor)
    assert first["result"]["delivery_status"] == "unknown"
    assert len(calls) == 1
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(ToolValidationError) as replay_error:
            _run(fresh, "conversations.reply", arguments, approval, actor=actor)
    assert "No pudimos confirmar si el mensaje fue entregado." in str(replay_error.value)
    assert len(calls) == 1


def test_reply_replay_while_pending_or_sending_returns_in_progress_without_resend(
    migrated_db, monkeypatch
):
    calls = []
    started = Event()
    release = Event()

    def provider(phone, text):
        calls.append((phone, text))
        started.set()
        release.wait(timeout=10)
        return "wamid-first"

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id, conversation_id = actor.id, conversation.id

    # PENDING: a persisted message with the operation's request_id is still in progress.
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "Pendiente"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        conversations.send_operator_message(
            session,
            conversation_id,
            actor,
            arguments["text"],
            approval["operation_id"],
            commit=False,
        )
        session.commit()
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^El mensaje se está enviando\\. Esperá a que termine antes de reintentarlo\\.$",
        ):
            _run(fresh, "conversations.reply", arguments, approval, actor=actor)
    assert calls == []

    # SENDING: an in-flight attempt committed SENDING and its provider call is blocked.
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "En vuelo"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
    results = {}

    def first_run():
        with SessionLocal() as running:
            actor = running.get(User, actor_id)
            results["first"] = _run(
                running, "conversations.reply", arguments, approval, actor=actor
            )

    thread = Thread(target=first_run, daemon=True)
    thread.start()
    assert started.wait(timeout=10), "provider call never started"
    with SessionLocal() as reader:
        in_flight = reader.scalar(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == approval["operation_id"],
            )
        )
        assert in_flight.delivery_status == DeliveryStatus.SENDING
        assert in_flight.delivery_attempts == 1
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^El mensaje se está enviando\\. Esperá a que termine antes de reintentarlo\\.$",
        ):
            _run(fresh, "conversations.reply", arguments, approval, actor=actor)
    assert len(calls) == 1
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert results["first"]["result"]["delivery_status"] == "sent"
    assert len(calls) == 1


def test_retry_replay_after_unknown_outcome_returns_recorded_result_without_resend(
    migrated_db, monkeypatch
):
    calls = []

    def unknown(phone, text):
        calls.append((phone, text))
        raise httpx.ReadTimeout("timed out", request=httpx.Request("POST", "https://graph.facebook.com/test"))

    monkeypatch.setattr("app.services.send.send_text", unknown)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Reintento incierto")
        seed.commit()
        actor_id, conversation_id, failed_id = actor.id, conversation.id, failed.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first = _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert first["result"]["delivery_status"] == "unknown"
    assert len(calls) == 1
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        replay = _run(fresh, "conversations.retry_message", arguments, approval, actor=actor)
    assert replay["status"] == "completed"
    assert replay["result"]["id"] == failed_id
    assert replay["result"]["delivery_status"] == "unknown"
    assert replay["result"]["delivery_attempts"] == 1
    assert replay["result"] == first["result"]
    assert set(replay) == set(first)
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.UNKNOWN
        assert row.delivery_attempts == 1
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


def test_retry_message_new_approval_on_sent_message_is_rejected_without_effects(
    migrated_db, monkeypatch
):
    calls = []

    def sent(phone, text):
        calls.append((phone, text))
        return "wamid-sent"

    monkeypatch.setattr("app.services.send.send_text", sent)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Reintento ya enviado")
        seed.commit()
        actor_id, conversation_id, failed_id = actor.id, conversation.id, failed.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        first_approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        new_approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        assert new_approval["operation_id"] != first_approval["operation_id"]
        first = _run(
            session, "conversations.retry_message", arguments, first_approval, actor=actor
        )
    assert first["result"]["delivery_status"] == "sent"
    assert len(calls) == 1

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^Solo se pueden reintentar mensajes con entrega fallida\\.$",
        ):
            execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="operador",
                scope={"thread_id": 1, "proyecto": "default"},
            )
        session.rollback()
        with pytest.raises(
            ToolValidationError,
            match="^Solo se pueden reintentar mensajes con entrega fallida\\.$",
        ):
            _run(session, "conversations.retry_message", arguments, new_approval, actor=actor)

    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_sent", str(failed_id))) == 1


def test_retry_message_replay_requires_exact_consumed_approval_and_identity(
    migrated_db, monkeypatch
):
    calls = []

    def sent(phone, text):
        calls.append((phone, text))
        return "wamid-sent"

    monkeypatch.setattr("app.services.send.send_text", sent)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        other_actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Reintento exacto")
        other_failed = _seed_outbound(seed, conversation, text="Otro fallido")
        other_conversation = _seed_conversation(
            seed, customer=customer, state=ConversationState.HUMAN
        )
        _seed_inbound(
            seed, other_conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id, other_actor_id = actor.id, other_actor.id
        conversation_id, failed_id = conversation.id, failed.id
        other_failed_id, other_conversation_id = other_failed.id, other_conversation.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        pending_approval = issue_approval(
            {"tool": "conversations.retry_message", "arguments": arguments},
            context=execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="operador",
                scope={"thread_id": 1, "proyecto": "default"},
            ),
        )
        assert pending_approval["status"] == "pending"
        first = _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert first["result"]["delivery_status"] == "sent"
    assert len(calls) == 1

    expired = {**approval, "expires_at": "2000-01-01T00:00:00+00:00"}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(ToolValidationError):
            _run(session, "conversations.retry_message", arguments, pending_approval, actor=actor)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^Solo se pueden reintentar mensajes con entrega fallida\\.$",
        ):
            _run(session, "conversations.retry_message", arguments, expired, actor=actor)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^Solo se pueden reintentar mensajes con entrega fallida\\.$",
        ):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor, scope={"thread_id": 99, "proyecto": "otro"})
    with SessionLocal() as session:
        actor = session.get(User, other_actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^Solo se pueden reintentar mensajes con entrega fallida\\.$",
        ):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError, match="^approval does not match exact tool arguments$"
        ):
            _run(
                session,
                "conversations.retry_message",
                {"conversation_id": conversation_id, "message_id": other_failed_id},
                approval,
                actor=actor,
            )
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(ToolValidationError):
            _run(
                session,
                "conversations.retry_message",
                {"conversation_id": other_conversation_id, "message_id": failed_id},
                approval,
                actor=actor,
            )

    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_sent", str(failed_id))) == 1
        other = reader.get(Message, other_failed_id)
        assert other.delivery_status == DeliveryStatus.FAILED
        assert other.delivery_attempts == 0
        assert _audits(reader, "message.retry_requested", str(other_failed_id)) == []
        assert _audits(reader, "message.delivery_sent", str(other_failed_id)) == []


def test_retry_replay_returns_operation_recorded_outcome_after_later_retry_succeeds(
    migrated_db, monkeypatch
):
    calls = []
    fail = {"now": True}

    def provider(phone, text):
        calls.append((phone, text))
        if fail["now"]:
            raise _provider_http_error()
        return "wamid-later"

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Reintento A")
        seed.commit()
        actor_id, conversation_id, failed_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": failed_id}

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_a = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first_a = _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert first_a["result"]["delivery_status"] == "failed"
    assert first_a["result"]["delivery_attempts"] == 1
    assert len(calls) == 1

    fail["now"] = False
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_b = _approve(session, "conversations.retry_message", arguments, actor=actor)
        assert approval_b["operation_id"] != approval_a["operation_id"]
        first_b = _run(session, "conversations.retry_message", arguments, approval_b, actor=actor)
    assert first_b["result"]["delivery_status"] == "sent"
    assert first_b["result"]["delivery_attempts"] == 2
    assert len(calls) == 2

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        replay_a = _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert replay_a["result"] == first_a["result"]
    assert replay_a["result"]["delivery_status"] == "failed"
    assert replay_a["result"]["delivery_attempts"] == 1
    assert len(calls) == 2
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 2
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 2
        assert len(_audits(reader, "message.retry_outcome", str(failed_id))) == 2
        assert len(_audits(reader, "message.delivery_failed", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_sent", str(failed_id))) == 1


def test_external_io_messaging_writes_never_auto_retry_failed_tool_steps():
    from app.chat.assistant.nodes import _tool_failure_retryable

    base = {"status": "error", "tool_steps": 1, "tool_results": [{"status": "completed"}]}
    assert _tool_failure_retryable(base, "conversations.reply") is False
    assert _tool_failure_retryable(base, "conversations.retry_message") is False


def test_panel_duplicate_retry_of_failed_delivery_keeps_502_without_second_send(
    migrated_db, monkeypatch, client
):
    calls = []

    def failing(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", failing)
    with SessionLocal() as seed:
        actor = User(
            username=f"panel-retry-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role="operador",
        )
        seed.add(actor)
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Reintento panel")
        seed.commit()
        username, conversation_id, message_id = actor.username, conversation.id, failed.id

    _login(client, username)
    url = f"/panel/api/conversations/{conversation_id}/messages/{message_id}/retry"
    body = {"request_id": "panel-retry-failed", "expected_status": "failed"}
    first = client.post(url, json=body)
    duplicate = client.post(url, json=body)

    assert first.status_code == 502
    assert duplicate.status_code == 502
    assert first.json() == {
        "detail": {
            "code": "delivery_failed",
            "message": "No pudimos entregar el mensaje.",
        }
    }
    assert duplicate.json() == first.json()
    assert len(calls) == 1
    with SessionLocal() as reader:
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 1
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 1


# ---------------------------------------------------------------------------
# H3/S3 — recipient transactional consistency and attempt generation
# ---------------------------------------------------------------------------


def test_recipient_mismatch_detection_and_failed_audit_are_atomic_single_transaction(
    migrated_db, monkeypatch
):
    calls = []

    def forbidden_send(phone, text):
        calls.append((phone, text))
        return "wamid-never"

    monkeypatch.setattr("app.services.send.send_text", forbidden_send)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id, conversation_id = actor.id, conversation.id
        approved_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        message = conversations.send_operator_message(
            session, conversation_id, actor, "Atomicidad destinatario", "atomic-recipient",
            commit=False,
        )
        session.commit()
        message_id = message.id

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000099"
        concurrent.commit()

    import app.services.send as send_module

    real_record_audit = send_module.record_audit
    observed = {}

    def inspecting_record_audit(session, **kwargs):
        if kwargs.get("action") == "message.delivery_failed" and "checked" not in observed:
            observed["checked"] = True
            with psycopg.connect(admin_database_url(), autocommit=True) as conn:
                locked = False
                try:
                    conn.execute(
                        "SELECT id FROM messages WHERE id=%s FOR UPDATE NOWAIT", (message_id,)
                    )
                except psycopg.errors.LockNotAvailable:
                    locked = True
                observed["message_locked"] = locked
                observed["visible_status"] = conn.execute(
                    "SELECT delivery_status FROM messages WHERE id=%s", (message_id,)
                ).fetchone()[0]
                observed["visible_failed_audits"] = conn.execute(
                    "SELECT count(*) FROM audit_log WHERE action='message.delivery_failed' AND entity_id=%s",
                    (str(message_id),),
                ).fetchone()[0]
        return real_record_audit(session, **kwargs)

    monkeypatch.setattr(send_module, "record_audit", inspecting_record_audit)
    delivered = deliver_message(message_id, recipient=approved_phone)

    assert observed == {
        "checked": True,
        "message_locked": True,
        "visible_status": "pending",
        "visible_failed_audits": 0,
    }
    assert calls == []
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert delivered.delivery_attempts == 0
    assert delivered.delivered_at is None and delivered.wamid is None
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
        assert row.delivery_attempts == 0
        failed = _audits(reader, "message.delivery_failed", str(message_id))
        assert len(failed) == 1
        assert failed[0].after["error"] == APPROVED_RECIPIENT_CHANGED_ERROR
        assert _audits(reader, "message.delivery_sent", str(message_id)) == []


def test_recipient_mismatch_persistence_rolls_back_as_one_unit_on_interruption(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        "app.services.send.send_text", lambda phone, text: "wamid-never"
    )
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id, conversation_id = actor.id, conversation.id
        approved_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        message = conversations.send_operator_message(
            session, conversation_id, actor, "Interrupción atómica", "atomic-crash",
            commit=False,
        )
        session.commit()
        message_id = message.id

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000123"
        concurrent.commit()

    import app.services.send as send_module

    real_record_audit = send_module.record_audit

    def crashing_record_audit(session, **kwargs):
        if kwargs.get("action") == "message.delivery_failed":
            raise RuntimeError("crash inside rejection transaction")
        return real_record_audit(session, **kwargs)

    monkeypatch.setattr(send_module, "record_audit", crashing_record_audit)
    with pytest.raises(RuntimeError, match="crash inside rejection transaction"):
        deliver_message(message_id, recipient=approved_phone)

    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.PENDING
        assert row.delivery_error is None
        assert row.delivery_attempts == 0
        assert _audits(reader, "message.delivery_failed", str(message_id)) == []


def _seed_pending_message(phone_suffix: str = "000"):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        conversation.wa_phone = f"+5699{phone_suffix}"
        session.flush()
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        message = Message(
            conversation_id=conversation.id,
            author_id=actor.id,
            request_id=f"attempt-{uuid4().hex[:8]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Texto con intentos",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="initial failure",
        )
        session.add(message)
        session.commit()
        return message.id, conversation.id, conversation.wa_phone


@pytest.mark.parametrize(
    ("newer_status", "late_outcome"),
    [
        ("sent", "failed"),
        ("failed", "sent"),
        ("unknown", "sent"),
    ],
)
def test_late_finalization_of_old_attempt_does_not_overwrite_newer_attempt(
    migrated_db, monkeypatch, newer_status, late_outcome
):
    message_id, _conversation_id, _phone = _seed_pending_message(
        phone_suffix=f"{uuid4().int % 1000:03d}"
    )
    attempt1_started = Event()
    release_attempt1 = Event()
    calls = []
    calls_lock = Lock()

    def provider(phone, text):
        with calls_lock:
            calls.append((phone, text))
            index = len(calls)
        if index == 1:
            attempt1_started.set()
            release_attempt1.wait(timeout=10)
            if late_outcome == "failed":
                raise _provider_http_error()
            return "wamid-attempt1"
        if newer_status == "sent":
            return "wamid-attempt2"
        if newer_status == "failed":
            raise _provider_http_error()
        raise httpx.ReadTimeout("attempt2 timed out", request=httpx.Request("POST", "https://graph.facebook.com/test"))

    monkeypatch.setattr("app.services.send.send_text", provider)

    results = {}

    def run_attempt1():
        try:
            results["attempt1"] = deliver_message(message_id)
        except Exception as exc:  # pragma: no cover - debugging aid
            results["error"] = exc

    thread = Thread(target=run_attempt1, daemon=True)
    thread.start()
    assert attempt1_started.wait(timeout=10), "attempt 1 never reached the provider"
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1

    # Simulate that attempt 1 was superseded after an interruption: the row is available for
    # a newer attempt while the old provider call is still in flight.
    with SessionLocal() as reconciling:
        row = reconciling.get(Message, message_id)
        row.delivery_status = DeliveryStatus.FAILED
        row.delivery_error = "attempt 1 interrupted"
        reconciling.commit()

    delivered = deliver_message(message_id)
    expected_status = getattr(DeliveryStatus, newer_status.upper())
    assert delivered.delivery_status == expected_status
    assert delivered.delivery_attempts == 2

    release_attempt1.set()
    thread.join(timeout=10)
    assert not thread.is_alive(), "attempt 1 did not finish"
    assert "error" not in results

    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == expected_status
        assert row.delivery_attempts == 2
        if newer_status == "sent":
            assert row.wamid == "wamid-attempt2"
            assert row.delivery_error is None
            assert len(_audits(reader, "message.delivery_sent", str(message_id))) == 1
            assert _audits(reader, "message.delivery_failed", str(message_id)) == []
            assert _audits(reader, "message.delivery_unknown", str(message_id)) == []
        elif newer_status == "failed":
            assert row.wamid is None
            assert row.delivery_error
            assert _audits(reader, "message.delivery_sent", str(message_id)) == []
            assert len(_audits(reader, "message.delivery_failed", str(message_id))) == 1
            assert _audits(reader, "message.delivery_unknown", str(message_id)) == []
        else:
            assert row.wamid is None
            assert row.delivery_status == DeliveryStatus.UNKNOWN
            assert _audits(reader, "message.delivery_sent", str(message_id)) == []
            assert _audits(reader, "message.delivery_failed", str(message_id)) == []
            assert len(_audits(reader, "message.delivery_unknown", str(message_id))) == 1


def test_late_finalization_of_old_attempt_does_not_overwrite_newer_sending_attempt(
    migrated_db, monkeypatch
):
    message_id, _conversation_id, _phone = _seed_pending_message(phone_suffix="321")
    attempt1_started = Event()
    release_attempt1 = Event()
    attempt2_started = Event()
    release_attempt2 = Event()
    calls = []
    calls_lock = Lock()

    def provider(phone, text):
        with calls_lock:
            calls.append((phone, text))
            index = len(calls)
        if index == 1:
            attempt1_started.set()
            release_attempt1.wait(timeout=10)
            return "wamid-late-attempt1"
        attempt2_started.set()
        release_attempt2.wait(timeout=10)
        return "wamid-attempt2"

    monkeypatch.setattr("app.services.send.send_text", provider)
    thread1 = Thread(target=lambda: deliver_message(message_id), daemon=True)
    thread1.start()
    assert attempt1_started.wait(timeout=10)

    with SessionLocal() as reconciling:
        row = reconciling.get(Message, message_id)
        row.delivery_status = DeliveryStatus.FAILED
        row.delivery_error = "attempt 1 interrupted"
        reconciling.commit()

    thread2 = Thread(target=lambda: deliver_message(message_id), daemon=True)
    thread2.start()
    assert attempt2_started.wait(timeout=10)
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 2

    # Attempt 1's late success must not finalize attempt 2's in-flight row.
    release_attempt1.set()
    thread1.join(timeout=10)
    assert not thread1.is_alive()
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 2
        assert row.wamid is None
        assert _audits(reader, "message.delivery_sent", str(message_id)) == []

    release_attempt2.set()
    thread2.join(timeout=10)
    assert not thread2.is_alive()
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 2
        assert row.wamid == "wamid-attempt2"
        assert len(_audits(reader, "message.delivery_sent", str(message_id))) == 1


def test_changed_conversation_phone_fails_closed_without_attempt_or_provider_call(
    migrated_db, monkeypatch
):
    calls = []

    def recorder(phone, text):
        calls.append((phone, text))
        return "wamid-approved"

    monkeypatch.setattr("app.services.send.send_text", recorder)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.commit()
        actor_id, conversation_id = actor.id, conversation.id
        approved_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        message = conversations.send_operator_message(
            session, conversation_id, actor, "Solo al aprobado", "approved-only",
            commit=False,
        )
        session.commit()
        message_id = message.id

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000777"
        concurrent.commit()

    delivered = deliver_message(message_id, recipient=approved_phone)
    assert calls == []
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert delivered.delivery_attempts == 0
    assert delivered.wamid is None


def test_retry_policy_text_only_loads_conversation_and_rejects_media_without_effects(
    migrated_db,
):
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed,
            conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(
            seed, conversation, text="Imagen fallida", msg_type=MessageType.IMAGE
        )
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id

    policy = conversations.RetryPolicy(
        name="text-only",
        require_human_state=False,
        require_open_window=False,
        text_only=True,
    )
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(HTTPException) as exc:
            conversations.retry_operator_message(
                session,
                conversation_id,
                message_id,
                actor,
                "text-only-policy",
                "failed",
                policy=policy,
            )
        assert exc.value.status_code == 422
        assert exc.value.detail == {
            "code": "media_not_supported",
            "message": "El asistente solo puede reintentar mensajes de texto.",
        }

    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_error == "Meta rejected delivery"
        assert row.delivery_attempts == 0
        assert row.last_attempt_at is None
        assert row.delivered_at is None
        assert row.wamid is None
        assert _audits(reader, "message.retry_requested", str(message_id)) == []


def test_retry_replay_missing_recorded_outcome_fails_explicitly_without_resend_or_attribution(
    migrated_db, monkeypatch
):
    calls = []

    def first_failure(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", first_failure)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Fallo A")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_a = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first_a = _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert first_a["result"]["delivery_status"] == "failed"
    assert first_a["result"]["delivery_attempts"] == 1
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "DELETE FROM audit_log WHERE entity_id=%s AND action='message.retry_outcome' "
            "AND after->>'request_id'=%s",
            (str(message_id), approval_a["operation_id"]),
        )

    def later_failure(phone, text):
        calls.append((phone, text))
        raise ValueError("later attempt failure")

    monkeypatch.setattr("app.services.send.send_text", later_failure)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_b = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first_b = _run(session, "conversations.retry_message", arguments, approval_b, actor=actor)
    assert first_b["result"]["delivery_status"] == "failed"
    assert first_b["result"]["delivery_error"] == "later attempt failure"
    assert first_b["result"]["delivery_attempts"] == 2
    assert len(calls) == 2
    with SessionLocal() as reader:
        before = reader.get(Message, message_id)
        before_state = (before.delivery_status, before.delivery_attempts, before.delivery_error)

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^recorded retry outcome is missing; manual reconciliation required$",
        ):
            _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert len(calls) == 2
    with SessionLocal() as reader:
        after = reader.get(Message, message_id)
        assert (after.delivery_status, after.delivery_attempts, after.delivery_error) == before_state
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 2
        assert len(_audits(reader, "message.retry_outcome", str(message_id))) == 1


def test_retry_outcome_is_persisted_atomically_with_delivery_finalization(
    migrated_db, monkeypatch
):
    calls = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-ok"

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Fallo atómico")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    from app.services import audit as audit_module

    real_record_audit = audit_module.record_audit

    def fail_outcome_audit(session, **kwargs):
        if kwargs.get("action") == "message.retry_outcome":
            raise RuntimeError("injected interruption before outcome commit")
        return real_record_audit(session, **kwargs)

    monkeypatch.setattr(audit_module, "record_audit", fail_outcome_audit)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        outcome = _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert outcome["status"] == "error"
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts, row.wamid, row.delivered_at) == (
            DeliveryStatus.SENDING, 1, None, None,
        )
        assert _audits(reader, "message.retry_outcome", str(message_id)) == []
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 1
    monkeypatch.setattr(audit_module, "record_audit", real_record_audit)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^recorded retry outcome is missing; manual reconciliation required$",
        ):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["failed", "unknown"])
def test_verifier_non_sent_finalization_rolls_back_atomically(migrated_db, monkeypatch, mode):
    calls = []

    def provider(phone, text):
        calls.append((phone, text))
        if mode == "failed":
            raise _provider_http_error()
        raise httpx.ReadTimeout(
            "timeout", request=httpx.Request("POST", "https://graph.facebook.com/test")
        )

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="rollback")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    from app.services import audit as audit_module

    real = audit_module.record_audit

    def fail_outcome(session, **kwargs):
        if kwargs.get("action") == "message.retry_outcome":
            raise RuntimeError("injected outcome interruption")
        return real(session, **kwargs)

    monkeypatch.setattr(audit_module, "record_audit", fail_outcome)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        outcome = _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert outcome["status"] == "error"
    assert "injected outcome interruption" in outcome["error"]
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts, row.wamid, row.delivered_at) == (
            DeliveryStatus.SENDING, 1, None, None,
        )
        for action in (
            "message.retry_outcome",
            "message.delivery_sent",
            "message.delivery_failed",
            "message.delivery_unknown",
        ):
            assert _audits(reader, action, str(message_id)) == []
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 1
    monkeypatch.setattr(audit_module, "record_audit", real)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^recorded retry outcome is missing; manual reconciliation required$",
        ):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    assert len(calls) == 1


def test_verifier_malformed_outcome_replay_is_explicit_without_attribution(
    migrated_db, monkeypatch
):
    calls = []

    def first(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", first)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="malformed")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_a = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first_a = _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert first_a["result"]["delivery_status"] == "failed"
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "UPDATE audit_log SET after = jsonb_set(after, '{result}', "
            "(after->'result') - 'delivery_status') "
            "WHERE entity_id=%s AND action='message.retry_outcome' AND after->>'request_id'=%s",
            (str(message_id), approval_a["operation_id"]),
        )

    def later(phone, text):
        calls.append((phone, text))
        return "wamid-b"

    monkeypatch.setattr("app.services.send.send_text", later)
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_b = _approve(session, "conversations.retry_message", arguments, actor=actor)
        first_b = _run(session, "conversations.retry_message", arguments, approval_b, actor=actor)
    assert (first_b["result"]["delivery_status"], first_b["result"]["delivery_attempts"]) == (
        "sent", 2,
    )
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^recorded retry outcome is missing; manual reconciliation required$",
        ):
            _run(session, "conversations.retry_message", arguments, approval_a, actor=actor)
    assert len(calls) == 2
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts) == (DeliveryStatus.SENT, 2)
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 2
        assert len(_audits(reader, "message.retry_outcome", str(message_id))) == 2


def test_verifier_handler_duplicate_not_created_raises_missing_outcome(
    migrated_db, monkeypatch
):
    from app.chat.assistant.tools.registry import _retry_conversation_message_tool

    calls = []

    def first(phone, text):
        calls.append((phone, text))
        raise _provider_http_error()

    monkeypatch.setattr("app.services.send.send_text", first)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="duplicate handler")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        _run(session, "conversations.retry_message", arguments, approval, actor=actor)
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "DELETE FROM audit_log WHERE entity_id=%s AND action='message.retry_outcome' "
            "AND after->>'request_id'=%s",
            (str(message_id), approval["operation_id"]),
        )
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(
            ToolValidationError,
            match="^recorded retry outcome is missing; manual reconciliation required$",
        ):
            _retry_conversation_message_tool(
                session,
                SimpleNamespace(conversation_id=conversation_id, message_id=message_id),
                actor=actor,
                operation_id=approval["operation_id"],
                request_id=approval["operation_id"],
                execution_context=approval["execution_context"],
            )
    assert len(calls) == 1


def test_verifier_mismatch_on_finalized_rolls_back_claim_transaction(migrated_db, monkeypatch):
    monkeypatch.setattr("app.services.send.send_text", lambda *a: pytest.fail("provider called"))
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        message = conversations.send_operator_message(
            seed, conversation.id, actor, "mismatch outcome", "verify-mm", commit=False
        )
        seed.commit()
        conversation_id, message_id = conversation.id, message.id
        approved_phone = conversation.wa_phone
    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000999"
        concurrent.commit()
    seen = []

    def cb(session, row):
        seen.append((row.delivery_status, row.delivery_attempts))
        raise RuntimeError("injected mismatch interruption")

    with pytest.raises(RuntimeError, match="injected mismatch interruption"):
        deliver_message(message_id, recipient=approved_phone, on_finalized=cb)
    assert seen == [(DeliveryStatus.FAILED, 0)]
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_error, row.delivery_attempts, row.wamid, row.delivered_at) == (
            DeliveryStatus.PENDING, None, 0, None, None,
        )
        assert _audits(reader, "message.delivery_failed", str(message_id)) == []


def test_concurrent_distinct_retry_is_rejected_while_claim_in_flight(
    migrated_db, monkeypatch
):
    import threading
    import app.services.send as send_module

    calls = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-race"

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Carrera de reintentos")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_a = _approve(session, "conversations.retry_message", arguments, actor=actor)
        approval_b = _approve(session, "conversations.retry_message", arguments, actor=actor)
        assert approval_a["operation_id"] != approval_b["operation_id"]

    real_deliver_attempt = send_module._deliver_claimed_attempt
    b_entered = Event()
    release_b = Event()

    def gated_deliver_attempt(message_id, *, attempt, **kwargs):
        if threading.current_thread().name == "retry-b":
            b_entered.set()
            assert release_b.wait(timeout=10)
        return real_deliver_attempt(message_id, attempt=attempt, **kwargs)

    monkeypatch.setattr(send_module, "_deliver_claimed_attempt", gated_deliver_attempt)
    results = {}

    def run_b():
        with SessionLocal() as session:
            results["b"] = _run(
                session, "conversations.retry_message", arguments, approval_b,
                actor=session.get(User, actor_id),
            )

    thread_b = Thread(target=run_b, name="retry-b", daemon=True)
    thread_b.start()
    try:
        assert b_entered.wait(timeout=10), "retry B did not reach its deliver call"
        with SessionLocal() as session:
            with pytest.raises(
                ToolValidationError,
                match="^El mensaje se está enviando\\. Esperá a que termine antes de reintentarlo\\.$",
            ):
                _run(
                    session, "conversations.retry_message", arguments, approval_a,
                    actor=session.get(User, actor_id),
                )
        assert calls == []
    finally:
        release_b.set()
        thread_b.join(timeout=10)
    assert not thread_b.is_alive()
    assert results["b"]["status"] == "completed"
    assert results["b"]["result"]["delivery_status"] == "sent"
    assert results["b"]["result"]["delivery_attempts"] == 1
    assert len(calls) == 1
    with SessionLocal() as reader:
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 1
        assert len(_audits(reader, "message.retry_outcome", str(message_id))) == 1
        assert len(_audits(reader, "message.delivery_sent", str(message_id))) == 1

    with SessionLocal() as session:
        replay_b = _run(
            session, "conversations.retry_message", arguments, approval_b,
            actor=session.get(User, actor_id),
        )
    assert replay_b["result"] == results["b"]["result"]
    assert len(calls) == 1
    with SessionLocal() as reader:
        assert len(_audits(reader, "message.retry_requested", str(message_id))) == 1
        assert len(_audits(reader, "message.retry_outcome", str(message_id))) == 1


@pytest.mark.parametrize(
    "status", [DeliveryStatus.SENT, DeliveryStatus.SENDING, DeliveryStatus.UNKNOWN]
)
def test_deliver_message_early_noop_invokes_finalized_callback(
    migrated_db, monkeypatch, status
):
    monkeypatch.setattr("app.services.send.send_text", lambda *a: pytest.fail("provider called"))
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        message = _seed_outbound(seed, conversation, delivery_status=status)
        seed.commit()
        message_id, approved_phone = message.id, conversation.wa_phone
    seen = []

    def cb(session, row):
        seen.append((row.delivery_status, row.delivery_attempts))
        raise RuntimeError("injected early callback failure")

    with pytest.raises(RuntimeError, match="injected early callback failure"):
        deliver_message(message_id, recipient=approved_phone, on_finalized=cb)
    assert seen == [(status, 0)]
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == status
        assert row.delivery_attempts == 0


def _seed_media_attempt(*, tmp_path=None, msg_type=MessageType.TEXT, **kwargs):
    with SessionLocal() as seed:
        _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        message = _seed_outbound(seed, conversation, msg_type=msg_type, **kwargs)
        if msg_type != MessageType.TEXT:
            assert tmp_path is not None
            media_path = tmp_path / f"verifier-media-{uuid4().hex}.jpg"
            media_path.write_bytes(b"jpeg-bytes")
            message.stored_path = str(media_path)
            message.content_type = "image/jpeg"
        seed.commit()
        return message.id, conversation.wa_phone


@pytest.mark.parametrize("status", [DeliveryStatus.SENT, DeliveryStatus.SENDING, DeliveryStatus.UNKNOWN])
def test_early_noop_notifies_finalized_once(migrated_db, monkeypatch, tmp_path, status):
    monkeypatch.setattr("app.services.send.send_text", lambda *a: pytest.fail("provider called"))
    message_id, phone = _seed_media_attempt(tmp_path=tmp_path, delivery_status=status)
    seen = []
    result = deliver_message(
        message_id, recipient=phone,
        on_finalized=lambda s, r: seen.append((r.id, r.delivery_status, r.delivery_attempts)),
    )
    assert seen == [(message_id, status, 0)]
    assert (result.id, result.delivery_status, result.delivery_attempts) == (message_id, status, 0)


def test_final_return_after_generation_fence_notifies_once(migrated_db, monkeypatch, tmp_path):
    target = []

    def provider(phone, text):
        with SessionLocal() as other:
            row = other.get(Message, target[0])
            row.delivery_attempts = 2
            row.delivery_status = DeliveryStatus.SENT
            row.wamid = "wamid-newer"
            other.commit()
        return "wamid-old"

    monkeypatch.setattr("app.services.send.send_text", provider)
    message_id, phone = _seed_media_attempt(tmp_path=tmp_path, delivery_status=DeliveryStatus.FAILED)
    target.append(message_id)
    seen = []
    result = deliver_message(
        message_id, recipient=phone,
        on_finalized=lambda s, r: seen.append((r.delivery_status, r.delivery_attempts)),
    )
    assert seen == [(DeliveryStatus.SENT, 2)]
    assert (result.delivery_status, result.delivery_attempts, result.wamid) == (
        DeliveryStatus.SENT, 2, "wamid-newer",
    )


def test_media_stale_success_notifies_once(migrated_db, monkeypatch, tmp_path):
    message_id, phone = _seed_media_attempt(
        tmp_path=tmp_path, msg_type=MessageType.IMAGE, delivery_status=DeliveryStatus.FAILED,
    )

    def upload(path, content_type):
        with SessionLocal() as other:
            row = other.get(Message, message_id)
            row.delivery_attempts, row.delivery_status = 3, DeliveryStatus.FAILED
            other.commit()
        return "media-1"

    monkeypatch.setattr("app.services.send.upload_media", upload)
    monkeypatch.setattr("app.services.send.send_media", lambda *a: pytest.fail("send_media called"))
    seen = []
    result = deliver_message(
        message_id, recipient=phone,
        on_finalized=lambda s, r: seen.append((r.delivery_status, r.delivery_attempts)),
    )
    assert seen == [(DeliveryStatus.FAILED, 3)]
    assert (result.delivery_status, result.delivery_attempts) == (DeliveryStatus.FAILED, 3)


def test_media_stale_callback_failure_propagates_once(migrated_db, monkeypatch, tmp_path):
    message_id, phone = _seed_media_attempt(
        tmp_path=tmp_path, msg_type=MessageType.IMAGE, delivery_status=DeliveryStatus.FAILED,
    )

    def upload(path, content_type):
        with SessionLocal() as other:
            row = other.get(Message, message_id)
            row.delivery_attempts, row.delivery_status = 3, DeliveryStatus.FAILED
            other.commit()
        return "media-1"

    monkeypatch.setattr("app.services.send.upload_media", upload)
    monkeypatch.setattr("app.services.send.send_media", lambda *a: pytest.fail("send_media called"))
    seen = []

    def bad_cb(session, row):
        seen.append((row.delivery_status, row.delivery_attempts))
        raise RuntimeError("injected media-stale callback failure")

    with pytest.raises(RuntimeError, match="injected media-stale callback failure"):
        deliver_message(message_id, recipient=phone, on_finalized=bad_cb)
    assert seen == [(DeliveryStatus.FAILED, 3)]
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts) == (DeliveryStatus.FAILED, 3)


def test_media_stale_callback_failure_keeps_state_without_false_unknown_log(
    migrated_db, monkeypatch, tmp_path, caplog,
):
    message_id, phone = _seed_media_attempt(
        tmp_path=tmp_path, msg_type=MessageType.IMAGE, delivery_status=DeliveryStatus.FAILED,
    )

    def upload(path, content_type):
        with SessionLocal() as other:
            row = other.get(Message, message_id)
            row.delivery_attempts = 3
            row.delivery_status = DeliveryStatus.FAILED
            row.delivery_error = "newer concurrent failure"
            row.meta_media_id = "media-concurrent"
            other.commit()
        return "media-uploaded"

    monkeypatch.setattr("app.services.send.upload_media", upload)
    monkeypatch.setattr("app.services.send.send_media", lambda *a: pytest.fail("send_media called"))
    seen = []

    def bad_cb(session, row):
        seen.append((row.delivery_status, row.delivery_attempts, row.delivery_error))
        raise RuntimeError("injected media-stale callback failure")

    caplog.clear()
    with pytest.raises(RuntimeError, match="^injected media-stale callback failure$"):
        deliver_message(message_id, recipient=phone, on_finalized=bad_cb)
    assert seen == [(DeliveryStatus.FAILED, 3, "newer concurrent failure")]
    assert not [
        r.getMessage() for r in caplog.records
        if "Meta response outcome is unknown" in r.getMessage()
        or "Meta transport outcome is unknown" in r.getMessage()
    ]
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (
            row.delivery_status, row.delivery_attempts, row.delivery_error,
            row.meta_media_id, row.wamid,
        ) == (
            DeliveryStatus.FAILED, 3, "newer concurrent failure",
            "media-concurrent", None,
        )
        for action in (
            "message.delivery_sent", "message.delivery_failed", "message.delivery_unknown",
        ):
            assert _audits(reader, action, str(message_id)) == []


@pytest.mark.parametrize("outcome", ["sent", "failed", "unknown"])
def test_finalization_callback_success_invoked_once(migrated_db, monkeypatch, tmp_path, outcome):
    def provider(phone, text):
        if outcome == "sent":
            return "wamid-ok"
        if outcome == "failed":
            raise _provider_http_error()
        raise httpx.ReadTimeout(
            "timeout", request=httpx.Request("POST", "https://graph.facebook.com/test")
        )

    monkeypatch.setattr("app.services.send.send_text", provider)
    message_id, phone = _seed_media_attempt(tmp_path=tmp_path, delivery_status=DeliveryStatus.PENDING)
    seen = []
    result = deliver_message(
        message_id, recipient=phone,
        on_finalized=lambda s, r: seen.append((r.delivery_status, r.delivery_attempts)),
    )
    expected_status = {
        "sent": DeliveryStatus.SENT,
        "failed": DeliveryStatus.FAILED,
        "unknown": DeliveryStatus.UNKNOWN,
    }[outcome]
    assert seen == [(expected_status, 1)]
    assert (result.delivery_status, result.delivery_attempts) == (expected_status, 1)
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts) == (expected_status, 1)


def test_retry_response_matches_recorded_outcome_when_later_attempt_changes_message(
    migrated_db, monkeypatch
):
    import threading
    from sqlalchemy import event
    from sqlalchemy.orm import Session as OrmSession

    calls = []
    provider_started = Event()

    def provider(phone, text):
        calls.append((threading.current_thread().name, phone, text))
        if threading.current_thread().name == "retry-a":
            provider_started.set()
            raise _provider_http_error()
        return "wamid-b"

    monkeypatch.setattr("app.services.send.send_text", provider)
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Carrera de reread")
        seed.commit()
        actor_id, conversation_id, message_id = actor.id, conversation.id, failed.id
    arguments = {"conversation_id": conversation_id, "message_id": message_id}
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        approval_a = _approve(session, "conversations.retry_message", arguments, actor=actor)
        approval_a_operation_id = approval_a["operation_id"]

    blocker_waiting = Event()
    blocker_release = Event()

    def block_after_a_finalization_commit(session):
        if threading.current_thread().name != "retry-a":
            return
        if not provider_started.is_set() or blocker_waiting.is_set():
            return
        blocker_waiting.set()
        assert blocker_release.wait(timeout=15)

    event.listen(OrmSession, "after_commit", block_after_a_finalization_commit)
    results = {}

    def run_a():
        try:
            with SessionLocal() as session:
                results["a"] = _run(
                    session, "conversations.retry_message", arguments, approval_a,
                    actor=session.get(User, actor_id),
                )
        except BaseException as exc:
            results["a_error"] = exc

    thread_a = Thread(target=run_a, name="retry-a", daemon=True)
    thread_a.start()
    try:
        assert blocker_waiting.wait(timeout=10), "retry A did not pause after finalization"
        # Attempt B is issued after A's failed attempt is recorded, so its approval binds to
        # attempt generation 1 instead of the stale generation 0 snapshot.
        with SessionLocal() as approval_session:
            actor = approval_session.get(User, actor_id)
            approval_b = _approve(
                approval_session, "conversations.retry_message", arguments, actor=actor
            )
        assert approval_b["operation_id"] != approval_a_operation_id
        with SessionLocal() as session:
            results["b"] = _run(
                session, "conversations.retry_message", arguments, approval_b,
                actor=session.get(User, actor_id),
            )
        assert results["b"]["result"]["delivery_status"] == "sent"
        assert results["b"]["result"]["delivery_attempts"] == 2
    finally:
        blocker_release.set()
        thread_a.join(timeout=15)
        event.remove(OrmSession, "after_commit", block_after_a_finalization_commit)
    assert not thread_a.is_alive()
    assert "a_error" not in results, results.get("a_error")
    assert len(calls) == 2

    assert results["a"]["result"]["delivery_status"] == "failed"
    assert results["a"]["result"]["delivery_attempts"] == 1
    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert (row.delivery_status, row.delivery_attempts) == (DeliveryStatus.SENT, 2)
        assert len(_audits(reader, "message.retry_outcome", str(message_id))) == 2

    with SessionLocal() as session:
        replay_a = _run(
            session, "conversations.retry_message", arguments, approval_a,
            actor=session.get(User, actor_id),
        )
    assert replay_a["result"] == results["a"]["result"]
    assert len(calls) == 2
