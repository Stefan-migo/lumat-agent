"""F1/T10 (S9, S23) — retry interruption matrix, idempotency scopes and audit causes.

Real PostgreSQL with independent sessions and deterministic `threading.Event`
synchronization; providers are simulated by monkeypatching `send.py` entry points.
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
    delivery_outcome_http_error,
    recorded_retry_outcome,
    retry_eligibility_for_message,
)
from app.services.send import (
    APPROVED_RECIPIENT_CHANGED_ERROR,
    deliver_message,
    deliver_retry_message,
)
from app.services.users import hash_password

_PHONE_SENTINEL = "__phone__"


def _seed(
    *,
    actor_role: UserRole = UserRole.OPERADOR,
    actor_active: bool = True,
    username: str | None = None,
    phone: str | None = None,
    state: ConversationState = ConversationState.HUMAN,
    inbound_age: timedelta | None = timedelta(minutes=5),
    archived: bool = False,
    merged: bool = False,
    msg_type: MessageType = MessageType.TEXT,
    recipient_phone: str | None | object = _PHONE_SENTINEL,
    delivery_status: DeliveryStatus = DeliveryStatus.FAILED,
    delivery_attempts: int = 0,
    stored_path: str | None = None,
    meta_media_id: str | None = None,
    delivery_error: str | None = "Meta rejected delivery",
) -> dict:
    phone = phone or f"+569{str(uuid4().int)[:8]}"
    with SessionLocal() as session:
        actor = User(
            username=username or f"retry-int-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role=actor_role,
            active=actor_active,
        )
        session.add(actor)
        customer = Customer(phone_e164=phone, name="Cliente Retry Int")
        if archived:
            customer.archived_at = datetime.now(timezone.utc)
        session.add(customer)
        session.flush()
        if merged:
            survivor = Customer(
                phone_e164=f"+568{str(uuid4().int)[:8]}", name="Cliente Survivor"
            )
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
        recorded_recipient = (
            phone if recipient_phone is _PHONE_SENTINEL else recipient_phone
        )
        message = Message(
            conversation_id=conversation.id,
            author_id=actor.id,
            request_id=f"origin-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=msg_type,
            text="Hola",
            status=MessageStatus.PROCESSED,
            delivery_status=delivery_status,
            delivery_error=delivery_error if delivery_status != DeliveryStatus.SENT else None,
            delivery_attempts=delivery_attempts,
            recipient_phone=recorded_recipient,
            stored_path=stored_path,
            meta_media_id=meta_media_id,
        )
        session.add(message)
        session.commit()
        return {
            "actor_id": actor.id,
            "actor_username": actor.username,
            "customer_id": customer.id,
            "conversation_id": conversation.id,
            "message_id": message.id,
            "phone": phone,
            "inbound_id": inbound.id if inbound is not None else None,
        }


def _add_actor(*, role: UserRole = UserRole.OPERADOR) -> dict:
    with SessionLocal() as session:
        actor = User(
            username=f"retry-int-{uuid4().hex[:10]}",
            password_hash=hash_password("pass"),
            role=role,
        )
        session.add(actor)
        session.commit()
        return {"actor_id": actor.id, "actor_username": actor.username}


def _add_message(
    seed: dict,
    *,
    actor_id: int | None = None,
    text: str = "Otro",
    msg_type: MessageType = MessageType.TEXT,
    stored_path: str | None = None,
    meta_media_id: str | None = None,
    recipient_phone: str | None | object = _PHONE_SENTINEL,
    delivery_status: DeliveryStatus = DeliveryStatus.FAILED,
    delivery_error: str | None = "Meta rejected delivery",
) -> int:
    with SessionLocal() as session:
        recorded_recipient = (
            seed["phone"] if recipient_phone is _PHONE_SENTINEL else recipient_phone
        )
        message = Message(
            conversation_id=seed["conversation_id"],
            author_id=seed["actor_id"] if actor_id is None else actor_id,
            request_id=f"other-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=msg_type,
            text=text,
            status=MessageStatus.PROCESSED,
            delivery_status=delivery_status,
            delivery_error=delivery_error if delivery_status != DeliveryStatus.SENT else None,
            recipient_phone=recorded_recipient,
            stored_path=stored_path,
            meta_media_id=meta_media_id,
        )
        session.add(message)
        session.commit()
        return message.id


def _audits(
    action: str, message_id: int | None = None, *, request_id: str | None = None
) -> list[AuditLog]:
    with SessionLocal() as session:
        statement = select(AuditLog).where(AuditLog.action == action)
        if message_id is not None:
            statement = statement.where(AuditLog.entity_id == str(message_id))
        if request_id is not None:
            statement = statement.where(
                AuditLog.after["request_id"].astext == request_id
            )
        return list(session.scalars(statement.order_by(AuditLog.id)))


def _http_status_error() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://graph.facebook.com/test")
    response = httpx.Response(400, request=request, json={"error": {"message": "rejected"}})
    return httpx.HTTPStatusError("provider rejected", request=request, response=response)


def _timeout_error() -> httpx.ReadTimeout:
    return httpx.ReadTimeout(
        "timed out", request=httpx.Request("POST", "https://graph.facebook.com/test")
    )


def _retry(seed: dict, request_id: str, **kwargs):
    return deliver_retry_message(
        kwargs.pop("message_id", seed["message_id"]),
        conversation_id=kwargs.pop("conversation_id", seed["conversation_id"]),
        request_id=request_id,
        actor_id=kwargs.pop("actor_id", seed["actor_id"]),
        expected_status=kwargs.pop("expected_status", "failed"),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Interruptions before claim, after claim and after provider acceptance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "code", "status"),
    [
        ("expired_window", "reply_window_expired", 422),
        ("archived", "customer_archived", 409),
    ],
)
def test_interruption_before_claim_leaves_row_failed_and_later_retry_succeeds(
    migrated_db, monkeypatch, case, code, status,
):
    seed = _seed()
    with SessionLocal() as session:
        conversation = session.get(Conversation, seed["conversation_id"])
        message = session.get(Message, seed["message_id"])
        assert retry_eligibility_for_message(
            session, message, conversation, consumer="panel"
        ).eligible is True

    with SessionLocal() as mutation:
        if case == "expired_window":
            mutation.get(Message, seed["inbound_id"]).created_at = (
                datetime.now(timezone.utc) - timedelta(hours=25)
            )
        else:
            mutation.get(Customer, seed["customer_id"]).archived_at = (
                datetime.now(timezone.utc)
            )
        mutation.commit()

    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-later"

    monkeypatch.setattr("app.services.send.send_text", provider)

    with pytest.raises(RetryRejectedError) as rejected:
        _retry(seed, "before-claim-1")

    assert rejected.value.code == code
    assert rejected.value.status == status
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert row.recipient_phone == seed["phone"]
        assert _audits("message.retry_requested", seed["message_id"]) == []
        assert _audits("message.retry_outcome", seed["message_id"]) == []

    with SessionLocal() as restore:
        if case == "expired_window":
            restore.get(Message, seed["inbound_id"]).created_at = (
                datetime.now(timezone.utc) - timedelta(minutes=5)
            )
        else:
            restore.get(Customer, seed["customer_id"]).archived_at = None
        restore.commit()

    result = _retry(seed, "before-claim-2")
    assert result.created is True
    assert result.message.delivery_status == DeliveryStatus.SENT
    assert result.message.delivery_attempts == 1
    assert calls == [(seed["phone"], "Hola")]
    requested = _audits("message.retry_requested", seed["message_id"])
    assert [entry.after["request_id"] for entry in requested] == ["before-claim-2"]
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1


def test_crash_after_claim_before_provider_blocks_replay_and_new_request(
    migrated_db, monkeypatch,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-never"

    def boom(*args, **kwargs):
        raise RuntimeError("simulated crash before provider IO")

    monkeypatch.setattr("app.services.send.send_text", provider)
    monkeypatch.setattr("app.services.send._deliver_claimed_attempt", boom)

    with pytest.raises(RuntimeError, match="simulated crash before provider IO"):
        _retry(seed, "crash-claim")

    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1
        assert row.wamid is None
        assert row.delivered_at is None
        requested = _audits("message.retry_requested", seed["message_id"])
        assert len(requested) == 1
        assert requested[0].after["request_id"] == "crash-claim"
        assert _audits("message.retry_outcome", seed["message_id"]) == []
        for action in (
            "message.delivery_sent",
            "message.delivery_failed",
            "message.delivery_unknown",
        ):
            assert _audits(action, seed["message_id"]) == []

    with pytest.raises(RetryRejectedError) as replay:
        _retry(seed, "crash-claim")
    assert replay.value.code == "message_in_progress"
    assert replay.value.status == 409
    with pytest.raises(RetryRejectedError) as new_request:
        _retry(seed, "crash-claim-new")
    assert new_request.value.code == "message_in_progress"
    assert new_request.value.status == 409
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert _audits("message.retry_outcome", seed["message_id"]) == []


def test_timeout_unknown_records_outcome_and_blocks_replay_and_new_request(
    migrated_db, monkeypatch,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        raise _timeout_error()

    monkeypatch.setattr("app.services.send.send_text", provider)

    result = _retry(seed, "timeout-request")
    assert result.created is True
    assert result.message.delivery_status == DeliveryStatus.UNKNOWN
    assert result.message.delivery_attempts == 1
    assert result.message.delivery_error == "Meta transport outcome is unknown"
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    outcomes = _audits("message.retry_outcome", seed["message_id"])
    assert len(outcomes) == 1
    assert outcomes[0].after["result"]["delivery_status"] == "unknown"
    unknown_audit = _audits("message.delivery_unknown", seed["message_id"])
    assert [entry.after["cause"] for entry in unknown_audit] == [
        "Meta transport outcome is unknown"
    ]

    replay = _retry(seed, "timeout-request")
    assert replay.created is False
    assert replay.outcome is not None
    assert replay.outcome["delivery_status"] == "unknown"
    assert set(replay.outcome) == set(conversations.MESSAGE_WRITE_FIELDS)
    mapped = delivery_outcome_http_error(replay.outcome["delivery_status"])
    assert mapped is not None
    assert mapped.status_code == 409
    assert mapped.detail["code"] == "message_outcome_unknown"

    with pytest.raises(RetryRejectedError) as new_request:
        _retry(seed, "timeout-new-request")
    assert new_request.value.code == "message_outcome_unknown"
    assert new_request.value.status == 409
    assert len(calls) == 1


def test_provider_accepts_but_interruption_before_outcome_persist_stays_sending(
    migrated_db, monkeypatch,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-accepted"

    def fail_outcome(session, message, request_id, *, actor=None):
        raise RuntimeError("simulated crash before outcome persist")

    monkeypatch.setattr("app.services.send.send_text", provider)
    monkeypatch.setattr(
        "app.services.conversations.record_retry_outcome", fail_outcome
    )

    with pytest.raises(RuntimeError, match="simulated crash before outcome persist"):
        _retry(seed, "persist-crash")

    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1
        assert row.wamid is None
        assert row.delivered_at is None
        assert _audits("message.retry_outcome", seed["message_id"]) == []
        assert _audits("message.delivery_sent", seed["message_id"]) == []
        assert len(_audits("message.retry_requested", seed["message_id"])) == 1

    with pytest.raises(RetryRejectedError) as replay:
        _retry(seed, "persist-crash")
    assert replay.value.code == "message_in_progress"
    assert replay.value.status == 409
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENDING
        assert row.delivery_attempts == 1
    assert _audits("message.retry_outcome", seed["message_id"]) == []


def test_replay_after_lost_http_response_returns_recorded_sent_outcome(
    migrated_db, monkeypatch,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-lost-response"

    monkeypatch.setattr("app.services.send.send_text", provider)

    first = _retry(seed, "lost-response")
    assert first.created is True
    assert first.message.delivery_status == DeliveryStatus.SENT
    assert first.message.wamid == "wamid-lost-response"
    assert len(calls) == 1

    replay = _retry(seed, "lost-response")
    assert replay.created is False
    assert replay.outcome is not None
    assert replay.outcome["delivery_status"] == "sent"
    assert replay.outcome["delivery_attempts"] == 1
    assert replay.outcome["delivered_at"] is not None
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1
    assert len(_audits("message.delivery_sent", seed["message_id"])) == 1


# ---------------------------------------------------------------------------
# Idempotency scopes: request_id reuse and actor isolation
# ---------------------------------------------------------------------------


def test_same_actor_same_request_id_different_messages_sequential_refused(
    migrated_db, monkeypatch,
):
    seed = _seed()
    other_id = _add_message(seed)
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-seq"

    monkeypatch.setattr("app.services.send.send_text", provider)

    first = _retry(seed, "reuse-seq")
    assert first.created is True
    assert first.message.delivery_status == DeliveryStatus.SENT

    with pytest.raises(RetryRejectedError) as rejected:
        _retry(seed, "reuse-seq", message_id=other_id)
    assert rejected.value.code == "request_id_reused"
    assert rejected.value.status == 409
    assert calls == [(seed["phone"], "Hola")]
    with SessionLocal() as reader:
        row = reader.get(Message, other_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
    assert _audits("message.retry_requested", other_id) == []
    assert _audits("message.retry_outcome", other_id) == []
    assert len(_audits("message.retry_requested", request_id="reuse-seq")) == 1


def test_same_actor_same_request_id_different_messages_concurrent_one_wins(
    migrated_db, monkeypatch,
):
    seed = _seed()
    other_id = _add_message(seed)
    entered = Event()
    release = Event()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        entered.set()
        assert release.wait(timeout=10)
        return "wamid-conc"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run_first():
        results["first"] = _retry(seed, "reuse-conc")

    def run_second():
        try:
            results["second"] = _retry(seed, "reuse-conc", message_id=other_id)
        except RetryRejectedError as exc:
            results["second"] = exc

    first_thread = Thread(target=run_first, daemon=True)
    first_thread.start()
    try:
        assert entered.wait(timeout=10)
        second_thread = Thread(target=run_second, daemon=True)
        second_thread.start()
        second_thread.join(timeout=10)
        assert not second_thread.is_alive()
    finally:
        release.set()
        first_thread.join(timeout=10)
    assert not first_thread.is_alive()

    assert results["first"].created is True
    assert results["first"].message.delivery_status == DeliveryStatus.SENT
    assert isinstance(results["second"], RetryRejectedError)
    assert results["second"].code == "request_id_reused"
    assert results["second"].status == 409
    assert len(calls) == 1
    with SessionLocal() as reader:
        row = reader.get(Message, other_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
    assert _audits("message.retry_requested", other_id) == []
    assert _audits("message.retry_outcome", other_id) == []
    assert len(_audits("message.retry_requested", request_id="reuse-conc")) == 1


def test_different_actors_same_request_id_independent_scopes_no_outcome_leak(
    migrated_db, monkeypatch,
):
    seed = _seed()
    actor_b = _add_actor()
    other_id = _add_message(seed, actor_id=actor_b["actor_id"])
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return f"wamid-{len(calls)}"

    monkeypatch.setattr("app.services.send.send_text", provider)

    first = _retry(seed, "shared-scope")
    second = _retry(seed, "shared-scope", message_id=other_id, actor_id=actor_b["actor_id"])
    assert first.created is True
    assert first.message.delivery_status == DeliveryStatus.SENT
    assert second.created is True
    assert second.message.delivery_status == DeliveryStatus.SENT
    assert len(calls) == 2

    requested = _audits("message.retry_requested", request_id="shared-scope")
    assert len(requested) == 2
    assert {entry.actor for entry in requested} == {
        seed["actor_username"],
        actor_b["actor_username"],
    }
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_requested", other_id)) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", other_id)) == 1

    with SessionLocal() as session:
        leaked, recorded = recorded_retry_outcome(
            session,
            seed["message_id"],
            "shared-scope",
            conversation_id=seed["conversation_id"],
            actor=actor_b["actor_username"],
        )
        assert (leaked, recorded) == (False, None)
        own, own_recorded = recorded_retry_outcome(
            session,
            seed["message_id"],
            "shared-scope",
            conversation_id=seed["conversation_id"],
            actor=seed["actor_username"],
        )
        assert own is True
        assert own_recorded["delivery_status"] == "sent"
        other_own, other_recorded = recorded_retry_outcome(
            session,
            other_id,
            "shared-scope",
            conversation_id=seed["conversation_id"],
            actor=actor_b["actor_username"],
        )
        assert other_own is True
        assert other_recorded["delivery_status"] == "sent"


def test_same_actor_same_request_id_same_message_concurrently_exactly_one_send(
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
        return "wamid-same-message"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run(key: str):
        try:
            results[key] = _retry(seed, "same-msg-req")
        except RetryRejectedError as exc:
            results[key] = exc

    winner = Thread(target=run, args=("first",), daemon=True)
    winner.start()
    try:
        assert entered.wait(timeout=10)
        loser = Thread(target=run, args=("second",), daemon=True)
        loser.start()
        loser.join(timeout=10)
        assert not loser.is_alive()
    finally:
        release.set()
        winner.join(timeout=10)
    assert not winner.is_alive()

    assert results["first"].created is True
    assert results["first"].message.delivery_status == DeliveryStatus.SENT
    second = results["second"]
    if isinstance(second, RetryRejectedError):
        assert second.code == "message_in_progress"
        assert second.status == 409
    else:
        assert second.created is False
        assert second.outcome["delivery_status"] == "sent"
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1
    assert len(_audits("message.delivery_sent", seed["message_id"])) == 1


def test_different_request_ids_same_message_concurrently_loser_in_progress(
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
        return "wamid-different-ids"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run_first():
        results["first"] = _retry(seed, "req-one")

    def run_second():
        try:
            results["second"] = _retry(seed, "req-two")
        except RetryRejectedError as exc:
            results["second"] = exc

    first_thread = Thread(target=run_first, daemon=True)
    first_thread.start()
    try:
        assert entered.wait(timeout=10)
        second_thread = Thread(target=run_second, daemon=True)
        second_thread.start()
        second_thread.join(timeout=10)
        assert not second_thread.is_alive()
    finally:
        release.set()
        first_thread.join(timeout=10)
    assert not first_thread.is_alive()

    assert results["first"].message.delivery_status == DeliveryStatus.SENT
    assert isinstance(results["second"], RetryRejectedError)
    assert results["second"].code == "message_in_progress"
    assert results["second"].status == 409
    assert len(calls) == 1
    assert _audits("message.retry_requested", request_id="req-two") == []
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1


def test_panel_and_assistant_competing_for_same_message_one_provider_call(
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
        return "wamid-compete"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run_panel():
        results["panel"] = _retry(seed, "panel-compete", consumer="panel")

    def run_assistant():
        try:
            results["assistant"] = _retry(
                seed,
                "assistant-compete",
                consumer="assistant",
                recipient=seed["phone"],
            )
        except RetryRejectedError as exc:
            results["assistant"] = exc

    panel = Thread(target=run_panel, daemon=True)
    panel.start()
    try:
        assert entered.wait(timeout=10)
        assistant = Thread(target=run_assistant, daemon=True)
        assistant.start()
        assistant.join(timeout=10)
        assert not assistant.is_alive()
    finally:
        release.set()
        panel.join(timeout=10)
    assert not panel.is_alive()

    assert results["panel"].message.delivery_status == DeliveryStatus.SENT
    assert isinstance(results["assistant"], RetryRejectedError)
    assert results["assistant"].code == "message_in_progress"
    assert len(calls) == 1
    requested = _audits("message.retry_requested", seed["message_id"])
    assert [entry.after["request_id"] for entry in requested] == ["panel-compete"]
    outcomes = _audits("message.retry_outcome", seed["message_id"])
    assert [entry.after["request_id"] for entry in outcomes] == ["panel-compete"]


# ---------------------------------------------------------------------------
# Authorization, recipient privacy and pre-claim revalidation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mutation", ["deactivated", "tecnico"])
def test_replay_authorization_rejects_inactive_and_non_operator_actor(
    migrated_db, monkeypatch, mutation,
):
    seed = _seed()
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        return "wamid-auth"

    monkeypatch.setattr("app.services.send.send_text", provider)
    first = _retry(seed, "auth-replay")
    assert first.created is True
    assert len(calls) == 1

    with SessionLocal() as mutation_session:
        actor = mutation_session.get(User, seed["actor_id"])
        if mutation == "deactivated":
            actor.active = False
        else:
            actor.role = UserRole.TECNICO
        mutation_session.commit()

    with pytest.raises(HTTPException) as rejected:
        _retry(seed, "auth-replay")
    assert rejected.value.status_code == 403
    assert rejected.value.detail == "panel role required"
    assert len(calls) == 1
    assert len(_audits("message.retry_requested", seed["message_id"])) == 1
    assert len(_audits("message.retry_outcome", seed["message_id"])) == 1


def test_retry_never_backfills_recipient_phone(migrated_db, monkeypatch):
    seed = _seed(recipient_phone=None)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-never")[1],
    )

    with pytest.raises(RetryRejectedError) as rejected:
        _retry(seed, "null-recipient")
    assert rejected.value.code == "original_recipient_unknown"
    assert rejected.value.status == 422
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.recipient_phone is None
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
    assert _audits("message.retry_requested", seed["message_id"]) == []
    assert _audits("message.retry_outcome", seed["message_id"]) == []


@pytest.mark.parametrize(
    ("case", "code", "status"),
    [
        ("recipient_changed", "recipient_changed", 409),
        ("window_expired", "reply_window_expired", 422),
        ("human_to_bot", "conversation_not_human", 422),
        ("archived", "customer_archived", 409),
        ("merged", "customer_merged", 409),
    ],
)
def test_state_changes_after_validation_are_refused_before_claim(
    migrated_db, monkeypatch, case, code, status,
):
    seed = _seed()
    with SessionLocal() as session:
        conversation = session.get(Conversation, seed["conversation_id"])
        message = session.get(Message, seed["message_id"])
        assert retry_eligibility_for_message(
            session, message, conversation, consumer="panel"
        ).eligible is True

    with SessionLocal() as mutation:
        if case == "recipient_changed":
            mutation.get(Conversation, seed["conversation_id"]).wa_phone = (
                f"+568{str(uuid4().int)[:8]}"
            )
        elif case == "window_expired":
            mutation.get(Message, seed["inbound_id"]).created_at = (
                datetime.now(timezone.utc) - timedelta(hours=25)
            )
        elif case == "human_to_bot":
            mutation.get(Conversation, seed["conversation_id"]).state = (
                ConversationState.BOT
            )
        elif case == "archived":
            mutation.get(Customer, seed["customer_id"]).archived_at = (
                datetime.now(timezone.utc)
            )
        else:
            survivor = Customer(
                phone_e164=f"+568{str(uuid4().int)[:8]}", name="Cliente Survivor"
            )
            mutation.add(survivor)
            mutation.flush()
            mutation.get(Customer, seed["customer_id"]).merged_into_customer_id = (
                survivor.id
            )
        mutation.commit()

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (calls.append((phone, text)), "wamid-never")[1],
    )

    with pytest.raises(RetryRejectedError) as rejected:
        _retry(seed, f"race-{case}")
    assert rejected.value.code == code
    assert rejected.value.status == status
    assert calls == []
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert row.recipient_phone == seed["phone"]
    assert _audits("message.retry_requested", seed["message_id"]) == []
    assert _audits("message.retry_outcome", seed["message_id"]) == []


# ---------------------------------------------------------------------------
# Attempt fencing
# ---------------------------------------------------------------------------


def test_late_finalization_of_older_attempt_does_not_overwrite_newer_attempt(
    migrated_db, monkeypatch,
):
    seed = _seed()
    attempt1_entered = Event()
    release_attempt1 = Event()
    calls: list[str] = []

    def provider(phone, text):
        calls.append(text)
        if len(calls) == 1:
            attempt1_entered.set()
            assert release_attempt1.wait(timeout=10)
            raise _http_status_error()
        return "wamid-attempt-2"

    monkeypatch.setattr("app.services.send.send_text", provider)
    results: dict = {}

    def run_attempt1():
        try:
            results["attempt1"] = _retry(seed, "late-attempt-1")
        except BaseException as exc:  # pragma: no cover - debugging aid
            results["attempt1_error"] = exc

    thread = Thread(target=run_attempt1, daemon=True)
    thread.start()
    try:
        assert attempt1_entered.wait(timeout=10)
        with SessionLocal() as reader:
            row = reader.get(Message, seed["message_id"])
            assert row.delivery_status == DeliveryStatus.SENDING
            assert row.delivery_attempts == 1
        with SessionLocal() as reconciling:
            row = reconciling.get(Message, seed["message_id"])
            row.delivery_status = DeliveryStatus.FAILED
            row.delivery_error = "attempt 1 interrupted"
            reconciling.commit()
        second = _retry(seed, "late-attempt-2")
    finally:
        release_attempt1.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert "attempt1_error" not in results, results.get("attempt1_error")

    assert second.created is True
    assert second.message.delivery_status == DeliveryStatus.SENT
    assert second.message.delivery_attempts == 2
    assert second.message.wamid == "wamid-attempt-2"
    with SessionLocal() as reader:
        row = reader.get(Message, seed["message_id"])
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 2
        assert row.wamid == "wamid-attempt-2"
        assert row.delivery_error is None
        assert len(_audits("message.delivery_sent", seed["message_id"])) == 1
        assert _audits("message.delivery_failed", seed["message_id"]) == []
        assert _audits("message.delivery_unknown", seed["message_id"]) == []
        outcomes = _audits("message.retry_outcome", seed["message_id"])
        assert [entry.after["request_id"] for entry in outcomes] == ["late-attempt-2"]
    assert len(calls) == 2
    with pytest.raises(RetryRejectedError) as replay:
        _retry(seed, "late-attempt-1")
    assert replay.value.code == "retry_outcome_unavailable"


# ---------------------------------------------------------------------------
# Local and provider audit causes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "expected_cause"),
    [
        ("archived", "local precondition: customer archived"),
        ("recipient_changed", "local precondition: recipient changed"),
        ("media_missing", "local precondition: media unavailable"),
    ],
)
def test_direct_claim_rejections_record_local_precondition_cause(
    migrated_db, monkeypatch, tmp_path, case, expected_cause,
):
    calls: list[tuple] = []
    monkeypatch.setattr(
        "app.services.send.send_text", lambda *a, **k: calls.append(a)
    )
    monkeypatch.setattr(
        "app.services.send.upload_media", lambda *a, **k: calls.append(a)
    )
    monkeypatch.setattr(
        "app.services.send.send_media", lambda *a, **k: calls.append(a)
    )
    if case == "archived":
        seed = _seed(
            archived=True,
            delivery_status=DeliveryStatus.PENDING,
            delivery_error=None,
        )
        recipient = seed["phone"]
    elif case == "recipient_changed":
        seed = _seed(
            delivery_status=DeliveryStatus.PENDING,
            delivery_error=None,
        )
        recipient = f"+568{str(uuid4().int)[:8]}"
    else:
        seed = _seed(
            msg_type=MessageType.IMAGE,
            stored_path=str(tmp_path / "missing.png"),
            delivery_status=DeliveryStatus.PENDING,
            delivery_error=None,
        )
        recipient = seed["phone"]

    delivered = deliver_message(seed["message_id"], recipient=recipient)

    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_attempts == 0
    assert delivered.delivery_error
    if case == "recipient_changed":
        assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert calls == []
    failed = _audits("message.delivery_failed", seed["message_id"])
    assert len(failed) == 1
    cause = failed[0].after["cause"]
    assert cause == expected_cause
    assert cause.startswith("local precondition:")
    assert cause != "Meta rejected delivery"
    assert _audits("message.delivery_sent", seed["message_id"]) == []
    assert _audits("message.delivery_unknown", seed["message_id"]) == []


@pytest.mark.parametrize(
    ("error_kind", "expected_status", "expected_action", "expected_cause"),
    [
        (
            "http_status",
            DeliveryStatus.FAILED,
            "message.delivery_failed",
            "Meta rejected delivery",
        ),
        (
            "connect",
            DeliveryStatus.FAILED,
            "message.delivery_failed",
            "Meta transport failed before delivery",
        ),
        (
            "timeout",
            DeliveryStatus.UNKNOWN,
            "message.delivery_unknown",
            "Meta transport outcome is unknown",
        ),
    ],
)
def test_provider_error_audit_causes_are_classified(
    migrated_db, monkeypatch, error_kind, expected_status, expected_action, expected_cause,
):
    seed = _seed(
        delivery_status=DeliveryStatus.PENDING, delivery_error=None
    )
    calls: list[tuple[str, str]] = []

    def provider(phone, text):
        calls.append((phone, text))
        if error_kind == "http_status":
            raise _http_status_error()
        if error_kind == "connect":
            raise httpx.ConnectError(
                "refused",
                request=httpx.Request("POST", "https://graph.facebook.com/test"),
            )
        raise _timeout_error()

    monkeypatch.setattr("app.services.send.send_text", provider)

    delivered = deliver_message(seed["message_id"], recipient=seed["phone"])

    assert delivered.delivery_status == expected_status
    assert delivered.delivery_attempts == 1
    assert calls == [(seed["phone"], "Hola")]
    audits = _audits(expected_action, seed["message_id"])
    assert len(audits) == 1
    assert audits[0].after["cause"] == expected_cause
    if expected_status == DeliveryStatus.FAILED:
        assert delivered.delivery_error
    if error_kind == "connect":
        assert delivered.delivery_error == "Meta transport failed before delivery"
    if error_kind == "timeout":
        assert delivered.delivery_error == "Meta transport outcome is unknown"
