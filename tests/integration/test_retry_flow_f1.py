"""F1/U4 (S9, S19-S23) — atomic retry claim flow with real PostgreSQL concurrency.

Covers concurrent operators, same request_id replay, panel vs assistant contention,
recorded replay outcomes, recipient/window/archived/merged refusals and audit privacy.
All concurrency synchronization uses threading.Event, never sleep-only timing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    AuditLog,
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
from app.services import conversations
from app.services.conversations import (
    RetryRejectedError,
    claim_operator_retry,
    record_retry_outcome,
    retry_eligibility_for_message,
)
from app.services.send import deliver_message
from app.services.users import hash_password


def _seed(
    *,
    phone: str | None = None,
    state: ConversationState = ConversationState.HUMAN,
    inbound_age: timedelta | None = timedelta(minutes=5),
    archived: bool = False,
    merged: bool = False,
    msg_type: MessageType = MessageType.TEXT,
    recipient_phone: str | None = None,
    delivery_status: DeliveryStatus = DeliveryStatus.FAILED,
    stored_path: str | None = None,
) -> dict:
    phone = phone or f"+569{str(uuid4().int)[:8]}"
    with SessionLocal() as session:
        actor = User(
            username=f"retry-flow-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role=UserRole.OPERADOR,
        )
        session.add(actor)
        customer = Customer(phone_e164=phone, name="Cliente Retry Flow")
        if archived:
            customer.archived_at = datetime.now(timezone.utc)
        session.add(customer)
        session.flush()
        if merged:
            survivor = Customer(phone_e164=f"+568{str(uuid4().int)[:8]}", name="Cliente Survivor")
            session.add(survivor)
            session.flush()
            customer.merged_into_customer_id = survivor.id
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=phone,
            state=state,
            last_message_at=datetime.now(timezone.utc),
        )
        session.add(conversation)
        session.flush()
        inbound = None
        if inbound_age is not None:
            inbound = Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="hola",
                status=MessageStatus.PROCESSED,
                created_at=datetime.now(timezone.utc) - inbound_age,
            )
            session.add(inbound)
            session.flush()
        message = Message(
            conversation_id=conversation.id,
            author_id=actor.id,
            request_id=f"origin-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=msg_type,
            text="Hola",
            status=MessageStatus.PROCESSED,
            delivery_status=delivery_status,
            delivery_error="Meta rejected delivery" if delivery_status == DeliveryStatus.FAILED else None,
            recipient_phone=phone if recipient_phone is None else recipient_phone,
            stored_path=stored_path,
        )
        session.add(message)
        session.commit()
        return {
            "actor_id": actor.id,
            "conversation_id": conversation.id,
            "message_id": message.id,
            "phone": phone,
            "inbound_id": inbound.id if inbound is not None else None,
        }


def _audits(action: str, message_id: int) -> list[AuditLog]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.entity_id == str(message_id))
                .order_by(AuditLog.id)
            )
        )


def _actor(actor_id: int) -> User:
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        assert actor is not None
        session.expunge(actor)
        return actor


def _http_status_error() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://graph.facebook.com/test")
    response = httpx.Response(400, request=request, json={"error": {"message": "rejected"}})
    return httpx.HTTPStatusError("provider rejected", request=request, response=response)


def _claim_and_deliver(
    seed: dict,
    request_id: str,
    *,
    consumer: str = "panel",
    recipient: str | None = None,
    precondition_check=None,
    expected_attempt: int = 1,
) -> Message:
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        claim = claim_operator_retry(
            session,
            seed["conversation_id"],
            seed["message_id"],
            actor,
            request_id,
            "failed",
            consumer=consumer,
            recipient=recipient,
            precondition_check=precondition_check,
        )
    assert claim.created is True
    assert claim.attempt == expected_attempt
    assert claim.recipient == seed["phone"]
    return deliver_message(
        seed["message_id"],
        recipient=claim.recipient,
        preclaimed_attempt=claim.attempt,
        on_finalized=lambda outcome_session, row: record_retry_outcome(
            outcome_session, row, request_id
        ),
    )


def _assert_no_phone_in_retry_audits(message_id: int, phone: str) -> None:
    for action in ("message.retry_requested", "message.retry_outcome"):
        for entry in _audits(action, message_id):
            payload = entry.after or {}
            serialized = str(payload)
            assert phone not in serialized
            assert "recipient_phone" not in serialized


def test_two_operators_different_request_ids_one_provider_call_loser_409_no_audit(
    migrated_db, monkeypatch,
):
    seed = _seed()
    entered = Event()
    release = Event()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        entered.set()
        assert release.wait(timeout=10)
        return "wamid-one"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run(request_id: str, consumer: str = "panel"):
        actor = _actor(seed["actor_id"])
        try:
            with SessionLocal() as session:
                claim = claim_operator_retry(
                    session,
                    seed["conversation_id"],
                    seed["message_id"],
                    actor,
                    request_id,
                    "failed",
                    consumer=consumer,
                )
            results[request_id] = deliver_message(
                seed["message_id"],
                recipient=claim.recipient,
                preclaimed_attempt=claim.attempt,
                on_finalized=lambda outcome_session, row: record_retry_outcome(
                    outcome_session, row, request_id
                ),
            )
        except RetryRejectedError as exc:
            results[request_id] = exc

    winner = Thread(target=run, args=("op-one",), daemon=True)
    winner.start()
    assert entered.wait(timeout=10), "provider never started for first operator"
    loser = Thread(target=run, args=("op-two",), daemon=True)
    loser.start()
    loser.join(timeout=10)
    assert not loser.is_alive()
    release.set()
    winner.join(timeout=10)
    assert not winner.is_alive()

    assert isinstance(results["op-two"], RetryRejectedError)
    assert results["op-two"].code == "message_in_progress"
    assert results["op-two"].status == 409
    assert results["op-one"].delivery_status == DeliveryStatus.SENT
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1
    assert _audits("message.retry_requested", seed["message_id"])[0].after["request_id"] == "op-one"
    _assert_no_phone_in_retry_audits(seed["message_id"], seed["phone"])
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1


def test_same_request_id_concurrent_one_provider_call_then_replay_recorded_outcome(
    migrated_db, monkeypatch,
):
    seed = _seed()
    entered = Event()
    release = Event()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        entered.set()
        assert release.wait(timeout=10)
        return "wamid-same"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run():
        results["first"] = _claim_and_deliver(seed, "same-request")

    winner = Thread(target=run, daemon=True)
    winner.start()
    assert entered.wait(timeout=10)
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as concurrent:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "same-request",
                "failed",
            )
    assert concurrent.value.code == "message_in_progress"
    assert concurrent.value.status == 409
    release.set()
    winner.join(timeout=10)
    assert not winner.is_alive()
    assert results["first"].delivery_status == DeliveryStatus.SENT
    assert len(calls) == 1

    with SessionLocal() as session:
        replay = claim_operator_retry(
            session,
            seed["conversation_id"],
            seed["message_id"],
            actor,
            "same-request",
            "failed",
        )
    assert replay.created is False
    assert replay.outcome is not None
    assert replay.outcome["delivery_status"] == "sent"
    assert replay.outcome["delivery_attempts"] == 1
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1


def test_panel_vs_assistant_competing_one_provider_call(migrated_db, monkeypatch):
    seed = _seed()
    entered = Event()
    release = Event()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        entered.set()
        assert release.wait(timeout=10)
        return "wamid-panel"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run_panel():
        results["panel"] = _claim_and_deliver(seed, "panel-request", consumer="panel")

    def run_assistant():
        try:
            results["assistant"] = _claim_and_deliver(
                seed,
                "assistant-request",
                consumer="assistant",
                recipient=seed["phone"],
            )
        except RetryRejectedError as exc:
            results["assistant"] = exc

    panel = Thread(target=run_panel, daemon=True)
    panel.start()
    assert entered.wait(timeout=10)
    assistant = Thread(target=run_assistant, daemon=True)
    assistant.start()
    assistant.join(timeout=10)
    assert not assistant.is_alive()
    release.set()
    panel.join(timeout=10)
    assert not panel.is_alive()

    assert isinstance(results["assistant"], RetryRejectedError)
    assert results["assistant"].code == "message_in_progress"
    assert results["panel"].delivery_status == DeliveryStatus.SENT
    assert len(calls) == 1
    requested = _audits("message.retry_requested", seed["message_id"])
    outcomes = _audits("message.retry_outcome", seed["message_id"])
    assert [entry.after["request_id"] for entry in requested] == ["panel-request"]
    assert [entry.after["request_id"] for entry in outcomes] == ["panel-request"]
    _assert_no_phone_in_retry_audits(seed["message_id"], seed["phone"])


@pytest.mark.parametrize("outcome", ["sent", "failed", "unknown"])
def test_replay_after_each_outcome_returns_recorded_projection_without_new_call(
    migrated_db, monkeypatch, outcome,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        if outcome == "sent":
            return "wamid-outcome"
        if outcome == "failed":
            raise _http_status_error()
        raise httpx.ReadTimeout(
            "timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")
        )

    monkeypatch.setattr("app.services.send.send_text", provider)
    expected_status = {
        "sent": DeliveryStatus.SENT,
        "failed": DeliveryStatus.FAILED,
        "unknown": DeliveryStatus.UNKNOWN,
    }[outcome]
    delivered = _claim_and_deliver(seed, "outcome-request")
    assert delivered.delivery_status == expected_status
    assert len(calls) == 1

    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        replay = claim_operator_retry(
            session,
            seed["conversation_id"],
            seed["message_id"],
            actor,
            "outcome-request",
            "failed",
        )
    assert replay.created is False
    assert replay.outcome is not None
    assert replay.outcome["delivery_status"] == outcome
    assert replay.outcome["delivery_attempts"] == 1
    assert set(replay.outcome) == set(conversations.MESSAGE_WRITE_FIELDS)
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1


def test_new_retry_after_confirmed_failed_works_and_old_replay_keeps_recorded_state(
    migrated_db, monkeypatch,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []
    mode = {"fail": True}

    def provider(phone, text):
        calls.append((phone, text))
        if mode["fail"]:
            raise _http_status_error()
        return "wamid-second"

    monkeypatch.setattr("app.services.send.send_text", provider)
    first = _claim_and_deliver(seed, "attempt-one")
    assert first.delivery_status == DeliveryStatus.FAILED
    assert first.delivery_attempts == 1

    mode["fail"] = False
    second = _claim_and_deliver(seed, "attempt-two", expected_attempt=2)
    assert second.delivery_status == DeliveryStatus.SENT
    assert second.delivery_attempts == 2
    assert len(calls) == 2

    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        replay_first = claim_operator_retry(
            session,
            seed["conversation_id"],
            seed["message_id"],
            actor,
            "attempt-one",
            "failed",
        )
    assert replay_first.created is False
    assert replay_first.outcome["delivery_status"] == "failed"
    assert replay_first.outcome["delivery_attempts"] == 1
    assert len(calls) == 2
    requested = _audits("message.retry_requested", seed["message_id"])
    outcomes = _audits("message.retry_outcome", seed["message_id"])
    assert [entry.after["request_id"] for entry in requested] == ["attempt-one", "attempt-two"]
    assert [entry.after["request_id"] for entry in outcomes] == ["attempt-one", "attempt-two"]


def test_request_id_reused_for_another_message_is_refused_without_effects(
    migrated_db, monkeypatch,
):
    seed = _seed()
    with SessionLocal() as session:
        other = Message(
            conversation_id=seed["conversation_id"],
            author_id=seed["actor_id"],
            request_id=f"other-{uuid4().hex[:8]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Otro",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="fallo",
            recipient_phone=seed["phone"],
        )
        session.add(other)
        session.commit()
        other_id = other.id
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-reuse")[1],
    )
    _claim_and_deliver(seed, "shared-request")
    assert len(calls) == 1

    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                other_id,
                actor,
                "shared-request",
                "failed",
            )
    assert rejected.value.code == "request_id_reused"
    assert rejected.value.status == 409
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, other_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert _audits("message.retry_requested", other_id) == []


def test_recipient_changed_between_send_and_retry_rejects_with_zero_provider_calls(
    migrated_db, monkeypatch,
):
    original = f"+569{str(uuid4().int)[:8]}"
    seed = _seed(phone=original, recipient_phone=original)
    changed = f"+568{str(uuid4().int)[:8]}"
    with SessionLocal() as session:
        conversation = session.get(Conversation, seed["conversation_id"])
        conversation.wa_phone = changed
        session.commit()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-never")[1],
    )
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "recipient-change",
                "failed",
            )
    assert rejected.value.code == "recipient_changed"
    assert rejected.value.status == 409
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert row.recipient_phone == original
        assert _audits("message.retry_requested", seed["message_id"]) == []


def test_window_expiring_between_validation_and_claim_rejects_without_provider(
    migrated_db, monkeypatch,
):
    seed = _seed(inbound_age=timedelta(minutes=1))
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-never")[1],
    )
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        conversation = session.get(Conversation, seed["conversation_id"])
        message = session.get(Message, seed["message_id"])
        verdict = retry_eligibility_for_message(
            session, message, conversation, consumer="panel"
        )
        assert verdict.eligible is True
    with SessionLocal() as session:
        inbound = session.get(Message, seed["inbound_id"])
        inbound.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
        session.commit()
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "window-race",
                "failed",
            )
    assert rejected.value.code == "reply_window_expired"
    assert rejected.value.status == 422
    assert calls == []
    assert _audits("message.retry_requested", seed["message_id"]) == []


@pytest.mark.parametrize(
    ("archived", "merged", "code", "status"),
    [
        (True, False, "customer_archived", 409),
        (False, True, "customer_merged", 409),
    ],
)
def test_archived_and_merged_customers_reject_retry_without_effects(
    migrated_db, monkeypatch, archived, merged, code, status,
):
    seed = _seed(archived=archived, merged=merged)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-never")[1],
    )
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "customer-state",
                "failed",
            )
    assert rejected.value.code == code
    assert rejected.value.status == status
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert _audits("message.retry_requested", seed["message_id"]) == []


def test_expected_status_mismatch_rejects_before_claim(migrated_db):
    seed = _seed()
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "wrong-expected",
                "sent",
            )
    assert rejected.value.code == "expected_status_mismatch"
    assert rejected.value.status == 409
    assert _audits("message.retry_requested", seed["message_id"]) ==[]


def test_replay_without_recorded_outcome_never_returns_later_live_state(migrated_db):
    seed = _seed()
    actor = _actor(seed["actor_id"])
    with SessionLocal() as session:
        conversations.record_audit(
            session,
            actor=actor.username,
            action="message.retry_requested",
            entity="message",
            entity_id=str(seed["message_id"]),
            after={
                "request_id": "lost-outcome",
                "conversation_id": seed["conversation_id"],
            },
        )
        session.get(Message, seed["message_id"]).delivery_status = DeliveryStatus.SENDING
        session.get(Message, seed["message_id"]).delivery_attempts = 1
        session.commit()
    with SessionLocal() as session:
        with pytest.raises(RetryRejectedError) as rejected:
            claim_operator_retry(
                session,
                seed["conversation_id"],
                seed["message_id"],
                actor,
                "lost-outcome",
                "failed",
            )
    assert rejected.value.code == "message_in_progress"
    assert rejected.value.status == 409
