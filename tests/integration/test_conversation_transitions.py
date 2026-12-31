"""U7 integration — one transition gateway for panel, assistant, and chat nodes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.nodes import emergency as emergency_node
from app.chat.nodes.closure_gate import closure_gate
from app.chat.state import ConversationState as GraphConversationState
from app.db import SessionLocal
from app.errors import DomainError, ErrorCode
from app.models import (
    AuditLog,
    Case,
    Conversation,
    ConversationEvent,
    ConversationState as ConvState,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import conversations
from app.services.customers import get_or_create_customer
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()
PHONE = "+56912345678"


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_attempts, panel_notifications, notification_operations, "
            "settings, audit_log, conversation_events, cases, messages, "
            "conversations, customer_notes, customers, users RESTART IDENTITY CASCADE"
        )
    yield


def _seed(state: ConvState = ConvState.BOT, *, closed_at: datetime | None = None) -> tuple[int, int]:
    with SessionLocal() as session:
        customer = get_or_create_customer(session, PHONE)
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=PHONE,
            state=state,
            closed_at=closed_at,
        )
        session.add(conversation)
        session.commit()
        return conversation.id, customer.id


def _user(session, *, username: str, role: UserRole = UserRole.OPERADOR) -> User:
    user = User(
        username=username,
        password_hash="unused",
        role=role,
        active=True,
    )
    session.add(user)
    session.flush()
    return user


def _audits(session, action: str, conversation_id: int) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action == action,
                AuditLog.entity_id == str(conversation_id),
            )
            .order_by(AuditLog.id)
        )
    )


def _state_events(session, conversation_id: int) -> list[ConversationEvent]:
    return list(
        session.scalars(
            select(ConversationEvent)
            .where(
                ConversationEvent.conversation_id == conversation_id,
                ConversationEvent.event == "state_change",
            )
            .order_by(ConversationEvent.id)
        )
    )


def _assert_state_audit(
    audit: AuditLog,
    *,
    cause: str,
    actor: str,
    from_state: str,
    to_state: str,
) -> None:
    assert audit.after["cause"] == cause
    assert audit.after["actor"] == actor
    assert audit.after["from"] == from_state
    assert audit.after["to"] == to_state


def test_closure_gate_farewell_close_emits_state_changed_audit_and_bumps_version():
    conversation_id, customer_id = _seed()
    state = GraphConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=PHONE,
        window=[{"direction": "inbound", "msg_type": "text", "text": "chau"}],
    )

    result = closure_gate(state)

    assert result["replies"]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.CLOSED
        assert conversation.closed_at is not None
        assert conversation.version == 1
        events = _state_events(session, conversation_id)
        assert [(event.cause, event.actor) for event in events] == [
            ("bot->closed: farewell", "bot")
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        assert audits[0].actor == "bot"
        _assert_state_audit(
            audits[0],
            cause="farewell",
            actor="bot",
            from_state="bot",
            to_state="closed",
        )


def test_handoff_node_emits_one_state_changed_audit_and_bumps_version(mock_openai_chat):
    conversation_id, _ = _seed()
    with SessionLocal() as session:
        session.add(
            Message(
                wamid="wamid.u7.handoff",
                conversation_id=conversation_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="quiero hablar con una persona",
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        message = session.scalars(
            select(Message).where(Message.wamid == "wamid.u7.handoff")
        ).one()
        run_conversation(session, message)
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.HUMAN
        assert conversation.version == 1
        events = _state_events(session, conversation_id)
        assert [(event.cause, event.actor) for event in events] == [
            ("bot->human: handoff:persona", "rule")
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        assert audits[0].actor == "rule"
        _assert_state_audit(
            audits[0],
            cause="handoff:persona",
            actor="rule",
            from_state="bot",
            to_state="human",
        )


def test_reopen_closed_conversation_clears_closed_at_and_audits_once():
    closed_at = datetime.now(timezone.utc)
    conversation_id, _ = _seed(ConvState.CLOSED, closed_at=closed_at)
    with SessionLocal() as session:
        operator = _user(session, username="reopener")
        session.commit()
        conversations.change_state(
            session,
            conversation_id,
            operator,
            ConvState.BOT,
            0,
            "reopen-1",
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.BOT
        assert conversation.closed_at is None
        assert conversation.version == 1
        events = _state_events(session, conversation_id)
        assert [(event.cause, event.actor) for event in events] == [
            ("closed->bot: panel:reopen-1", "reopener")
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        assert audits[0].actor == "reopener"
        _assert_state_audit(
            audits[0],
            cause="panel:reopen-1",
            actor="reopener",
            from_state="closed",
            to_state="bot",
        )
        assert audits[0].after["request_id"] == "reopen-1"


def test_bot_to_closed_is_legal_through_panel_change_state_with_audit_and_event():
    conversation_id, _ = _seed()
    with SessionLocal() as session:
        operator = _user(session, username="closer")
        session.commit()
        conversations.change_state(
            session,
            conversation_id,
            operator,
            ConvState.CLOSED,
            0,
            "close-bot",
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.CLOSED
        assert conversation.closed_at is not None
        assert conversation.version == 1
        events = _state_events(session, conversation_id)
        assert [(event.cause, event.actor) for event in events] == [
            ("bot->closed: panel:close-bot", "closer")
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        _assert_state_audit(
            audits[0],
            cause="panel:close-bot",
            actor="closer",
            from_state="bot",
            to_state="closed",
        )


def test_assignment_on_closed_conversation_is_rejected_with_409_domain_error_and_audit():
    conversation_id, _ = _seed(
        ConvState.CLOSED, closed_at=datetime.now(timezone.utc)
    )
    with SessionLocal() as session:
        admin = _user(session, username="admin", role=UserRole.ADMIN)
        target = _user(session, username="target")
        session.commit()

        with pytest.raises(DomainError) as exc:
            conversations.assign(
                session,
                conversation_id,
                admin,
                target.id,
                0,
                "assign-closed",
            )

        assert exc.value.code is ErrorCode.CONVERSATION_CLOSED
        assert exc.value.status_code == 409
        assert str(exc.value) == "conversation is closed"

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.CLOSED
        assert conversation.responsible_id is None
        assert conversation.version == 0
        rejected = _audits(session, "conversation.assignment_rejected", conversation_id)
        assert len(rejected) == 1
        assert rejected[0].after["request_id"] == "assign-closed"
        assert _audits(session, "conversation.assignment_changed", conversation_id) == []


@pytest.mark.parametrize("start_state", [ConvState.BOT, ConvState.CLOSED])
def test_emergency_reaches_human_with_cause_audit_and_coherent_timestamps(
    monkeypatch, start_state
):
    notified = []
    monkeypatch.setattr(
        emergency_node, "send_emergency_notification", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        emergency_node, "notify_admins", lambda *args, **kwargs: notified.append(kwargs)
    )
    closed_at = (
        datetime.now(timezone.utc) if start_state == ConvState.CLOSED else None
    )
    conversation_id, customer_id = _seed(start_state, closed_at=closed_at)
    state = GraphConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=PHONE,
        window=[
            {"direction": "inbound", "msg_type": "text", "text": "hay fuga de gas"}
        ],
    )

    result = emergency_node.emergency(state)

    assert result["replies"]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.HUMAN
        assert conversation.closed_at is None
        assert conversation.version == 1
        events = _state_events(session, conversation_id)
        assert [(event.cause, event.actor) for event in events] == [
            (f"{start_state.value}->human: emergency_strong_hit", "system")
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        assert audits[0].actor == "system"
        _assert_state_audit(
            audits[0],
            cause="emergency_strong_hit",
            actor="system",
            from_state=start_state.value,
            to_state="human",
        )
        assert len(_audits(session, "conversation.emergency_detected", conversation_id)) == 1
        emergency_events = list(
            session.scalars(
                select(ConversationEvent).where(
                    ConversationEvent.conversation_id == conversation_id,
                    ConversationEvent.event == "emergency",
                )
            )
        )
        assert len(emergency_events) == 1
        assert session.scalar(
            select(Case.id).where(Case.conversation_id == conversation_id)
        ) is not None
    assert len(notified) == 1


def test_same_state_transition_is_a_noop_without_version_audit_or_event():
    conversation_id, _ = _seed(ConvState.HUMAN)
    with SessionLocal() as session:
        conversations.apply_transition(
            session,
            conversation_id,
            ConvState.HUMAN,
            cause="emergency_strong_hit",
            actor="system",
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.HUMAN
        assert conversation.version == 0
        assert _audits(session, "conversation.state_changed", conversation_id) == []
        assert _state_events(session, conversation_id) == []


def test_two_concurrent_transitions_serialize_on_the_conversation_row():
    conversation_id, _ = _seed()
    first_ready = Event()
    release_first = Event()
    second_started = Event()
    second_done = Event()

    def first():
        with SessionLocal() as session:
            conversations.apply_transition(
                session,
                conversation_id,
                ConvState.HUMAN,
                cause="race-first",
                actor="rule",
            )
            first_ready.set()
            assert release_first.wait(5)
            session.commit()
        return "ok"

    def second():
        second_started.set()
        with SessionLocal() as session:
            conversations.apply_transition(
                session,
                conversation_id,
                ConvState.CLOSED,
                cause="race-second",
                actor="bot",
            )
            session.commit()
        second_done.set()
        return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(first)
        assert first_ready.wait(5)
        second_future = pool.submit(second)
        assert second_started.wait(5)
        assert not second_done.wait(0.5)
        release_first.set()
        assert first_future.result(5) == "ok"
        assert second_future.result(5) == "ok"

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConvState.CLOSED
        assert conversation.version == 2
        events = _state_events(session, conversation_id)
        assert [event.cause for event in events] == [
            "bot->human: race-first",
            "human->closed: race-second",
        ]
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 2
        assert [
            (audit.after["from"], audit.after["to"], audit.after["cause"])
            for audit in audits
        ] == [
            ("bot", "human", "race-first"),
            ("human", "closed", "race-second"),
        ]


def test_stale_instance_cannot_bypass_matrix_or_rewrite_closure():
    conversation_id, _ = _seed()
    with SessionLocal() as stale_session:
        stale = stale_session.get(Conversation, conversation_id)
        with SessionLocal() as closer:
            conversations.apply_transition(closer, conversation_id, ConvState.CLOSED, cause="farewell", actor="bot")
            closer.commit()
        assert stale.state == ConvState.BOT
        result = conversations.apply_transition(stale_session, conversation_id, ConvState.HUMAN, cause="handoff:persona", actor="rule")
        assert (result.state, result.version) == (ConvState.CLOSED, 1)
        closed_at = result.closed_at
        stale_session.commit()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert (conversation.state, conversation.version, conversation.closed_at) == (ConvState.CLOSED, 1, closed_at)
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1 and audits[0].after["cause"] == "farewell"
        assert _state_events(session, conversation_id)[0].cause == "bot->closed: farewell"


def test_concurrent_emergency_with_stale_identity_map_applies_once():
    conversation_id, _ = _seed()
    first_ready, release_first, second_loaded = Event(), Event(), Event()

    def first():
        with SessionLocal() as session:
            assert session.get(Conversation, conversation_id).state == ConvState.BOT
            result = conversations.apply_transition(session, conversation_id, ConvState.HUMAN, cause="emergency_strong_hit", actor="system")
            assert (result.state, result.version, result.closed_at) == (ConvState.HUMAN, 1, None)
            first_ready.set()
            assert release_first.wait(5)
            session.commit()

    def second():
        assert first_ready.wait(5)
        with SessionLocal() as session:
            assert session.get(Conversation, conversation_id).state == ConvState.BOT
            second_loaded.set()
            result = conversations.apply_transition(session, conversation_id, ConvState.HUMAN, cause="emergency_strong_hit", actor="system")
            assert (result.state, result.version, result.closed_at) == (ConvState.HUMAN, 1, None)
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(first)
        assert first_ready.wait(5)
        second_future = pool.submit(second)
        assert second_loaded.wait(5)
        assert not second_future.done()
        release_first.set()
        first_future.result(5)
        second_future.result(5)

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert (conversation.state, conversation.version, conversation.closed_at) == (ConvState.HUMAN, 1, None)
        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1 and audits[0].after["cause"] == "emergency_strong_hit"


def test_emergency_from_stale_after_close_clears_closed_at_and_same_state_is_a_noop():
    conversation_id, _ = _seed()
    with SessionLocal() as stale_session:
        assert stale_session.get(Conversation, conversation_id).state == ConvState.BOT
        with SessionLocal() as closer:
            conversations.apply_transition(closer, conversation_id, ConvState.CLOSED, cause="farewell", actor="bot")
            closer.commit()
        result = conversations.apply_transition(stale_session, conversation_id, ConvState.HUMAN, cause="emergency_strong_hit", actor="system")
        assert (result.state, result.version, result.closed_at) == (ConvState.HUMAN, 2, None)
        stale_session.commit()
    with SessionLocal() as session:
        conversations.apply_transition(session, conversation_id, ConvState.CLOSED, cause="farewell", actor="bot")
        before = session.get(Conversation, conversation_id)
        version = before.version
        again = conversations.apply_transition(session, conversation_id, ConvState.CLOSED, cause="farewell", actor="bot")
        assert (again.state, again.version) == (ConvState.CLOSED, version)
        session.commit()
    assert conversation_id
