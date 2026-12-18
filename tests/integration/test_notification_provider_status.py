"""F4 — provider delivery states correlated to notification operations.

Meta status callbacks (sent/delivered/read/failed) used to match only an
outbound `Message.wamid`. A template notification has no `Message` row: the
operation's attempt keeps the provider wamid in `NotificationAttempt.external_id`
and nothing read it. These tests pin the correlation, the provider-status axis on
`NotificationOperation`/`NotificationAttempt`, and the idempotency/ordering rules.
"""

import hashlib
import hmac
import json
from datetime import datetime, timezone

import psycopg
import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationAttempt,
    NotificationOperation,
)
from _testdb import admin_database_url

WEBHOOK_URL = "/webhook/whatsapp"
SECRET = "test-app-secret"
ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_provider_status_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_attempts, notification_operations, audit_log, messages, "
            "conversations, customers RESTART IDENTITY CASCADE"
        )
    yield


def _post(client, payload: dict):
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        WEBHOOK_URL, content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"}
    )


def _statuses_payload(statuses: list[dict]) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {"statuses": statuses}}]}],
    }


def _operation_with_attempt(wamid: str) -> tuple[int, int]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911111111",
            channel="whatsapp",
            content="Visit reminder",
            source_entity="appointment",
            source_id="42",
            idempotency_key=f"provider-status:{wamid}",
            status="sent",
            attempts=1,
            next_attempt_at=now,
            delivered_at=now,
        )
        session.add(operation)
        session.flush()
        attempt = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=1,
            status="sent",
            external_id=wamid,
        )
        session.add(attempt)
        session.commit()
        return operation.id, attempt.id


def _outbound_message(wamid: str) -> int:
    with SessionLocal() as session:
        customer = Customer(phone_e164=f"+5691234{len(wamid):04d}")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        message = Message(
            wamid=wamid,
            conversation_id=conversation.id,
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="mensaje",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.SENT,
        )
        session.add(message)
        session.commit()
        return message.id


def _audit_count() -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count(AuditLog.id)))


def test_provider_status_callbacks_advance_operation_and_attempt(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-advance")

    for state, timestamp in (("sent", 1723000000), ("delivered", 1723000060), ("read", 1723000120)):
        response = _post(
            client,
            _statuses_payload(
                [{"id": "wamid.op-advance", "status": state, "timestamp": str(timestamp)}]
            ),
        )
        assert response.status_code == 200
        with SessionLocal() as session:
            operation = session.get(NotificationOperation, operation_id)
            attempt = session.get(NotificationAttempt, attempt_id)
            assert attempt.provider_status == state
            assert operation.provider_status == state
            expected_at = datetime.fromtimestamp(timestamp, timezone.utc)
            assert attempt.provider_status_at == expected_at
            assert operation.provider_status_at == expected_at
            # The operation's own state machine is untouched by provider callbacks.
            assert operation.status == "sent"
            assert attempt.status == "sent"

    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "notification.provider_status")
            .order_by(AuditLog.id)
        ).all()
        assert len(audits) == 3
        assert [audit.after["status"] for audit in audits] == ["sent", "delivered", "read"]
        assert {audit.entity for audit in audits} == {"notification_operation"}
        assert {audit.entity_id for audit in audits} == {str(operation_id)}
        assert {audit.after["attempt_id"] for audit in audits} == {attempt_id}
        assert {audit.after["wamid"] for audit in audits} == {"wamid.op-advance"}
        assert {audit.actor for audit in audits} == {"system"}


def test_duplicate_and_regressive_statuses_are_total_noops(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-dupe")
    _post(
        client,
        _statuses_payload([{"id": "wamid.op-dupe", "status": "read", "timestamp": "1723000120"}]),
    )
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        read_at = attempt.provider_status_at
        snapshot = (operation.provider_status, operation.provider_status_at, read_at)
    audits_before = _audit_count()

    for state, timestamp in (
        ("read", "1723000120"),
        ("delivered", "1723000200"),
        ("sent", "1723000300"),
    ):
        _post(
            client,
            _statuses_payload(
                [{"id": "wamid.op-dupe", "status": state, "timestamp": timestamp}]
            ),
        )

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert (operation.provider_status, operation.provider_status_at, attempt.provider_status_at) == snapshot
        assert attempt.provider_status == "read"
    assert _audit_count() == audits_before


def test_late_failed_after_delivery_does_not_override(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-late-fail")
    _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-late-fail", "status": "delivered", "timestamp": "1723000060"}]
        ),
    )
    audits_before = _audit_count()
    _post(
        client,
        _statuses_payload(
            [
                {
                    "id": "wamid.op-late-fail",
                    "status": "failed",
                    "timestamp": "1723000061",
                    "errors": [{"code": 131053, "title": "Media upload error", "message": "late"}],
                }
            ]
        ),
    )
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "delivered"
        assert operation.provider_status == "delivered"
        assert attempt.provider_error is None
        assert operation.provider_error is None
    assert _audit_count() == audits_before


def test_failed_status_records_error_once_and_is_terminal(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-failed")
    failed = {
        "id": "wamid.op-failed",
        "status": "failed",
        "timestamp": "1723000000",
        "errors": [{"code": 131053, "title": "Media upload error", "message": "Audio rejected"}],
    }
    assert _post(client, _statuses_payload([failed])).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert attempt.provider_error == "131053: Media upload error — Audio rejected"
        assert operation.provider_error == "131053: Media upload error — Audio rejected"
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["error_code"] == "131053"
    audits_before = _audit_count()

    for state in ("failed", "delivered", "read", "sent"):
        _post(
            client,
            _statuses_payload([{"id": "wamid.op-failed", "status": state, "timestamp": "1723000200"}]),
        )

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert attempt.provider_error == "131053: Media upload error — Audio rejected"
    assert _audit_count() == audits_before


def test_unknown_wamid_and_unknown_status_leave_notifications_untouched(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-known")

    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.no-such", "status": "failed", "errors": [{"code": 1}]}]
        ),
    ).status_code == 200
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.op-known", "status": "deleted", "timestamp": "1723000000"}]),
    ).status_code == 200

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert operation.provider_status is None
        assert operation.provider_error is None
        assert operation.provider_status_at is None
        assert attempt.provider_status is None
        assert attempt.provider_error is None
        assert attempt.provider_status_at is None
    assert _audit_count() == 0


def test_invalid_timestamp_skips_the_transition(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-bad-ts")
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.op-bad-ts", "status": "read", "timestamp": "not-a-number"}]),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert operation.provider_status is None
        assert attempt.provider_status is None
        assert attempt.provider_status_at is None
    assert _audit_count() == 0


def test_message_and_operation_with_the_same_wamid_both_update(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    message_id = _outbound_message("wamid.shared")
    operation_id, attempt_id = _operation_with_attempt("wamid.shared")
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.shared", "status": "delivered", "timestamp": "1723000060"}]),
    ).status_code == 200
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert message.delivered_at == datetime.fromtimestamp(1723000060, timezone.utc)
        assert attempt.provider_status == "delivered"
        assert operation.provider_status == "delivered"


def test_missing_timestamp_uses_arrival_time(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-no-ts")
    before = datetime.now(timezone.utc)
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.op-no-ts", "status": "delivered"}]),
    ).status_code == 200
    after = datetime.now(timezone.utc)

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "delivered"
        assert operation.provider_status == "delivered"
        assert attempt.provider_status_at is not None
        assert before <= attempt.provider_status_at <= after
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1


def test_failed_without_errors_uses_fallback_reason(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-failed-no-errors")
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.op-failed-no-errors", "status": "failed"}]),
    ).status_code == 200

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_error == "Meta no informó el motivo"
        assert operation.provider_error == "Meta no informó el motivo"


def test_multiple_attempts_with_same_wamid_pick_latest_attempt(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    now = datetime.now(timezone.utc)
    wamid = "wamid.op-two-attempts"
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911111111",
            channel="whatsapp",
            content="Visit reminder",
            source_entity="appointment",
            source_id="42",
            idempotency_key=f"provider-status:{wamid}",
            status="sent",
            attempts=2,
            next_attempt_at=now,
            delivered_at=now,
        )
        session.add(operation)
        session.flush()
        first = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=1,
            status="sent",
            external_id=wamid,
        )
        second = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=2,
            status="sent",
            external_id=wamid,
        )
        session.add_all([first, second])
        session.commit()
        operation_id, first_id, second_id = operation.id, first.id, second.id

    assert _post(
        client,
        _statuses_payload([{"id": wamid, "status": "delivered", "timestamp": "1723000060"}]),
    ).status_code == 200

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        latest = session.get(NotificationAttempt, second_id)
        earlier = session.get(NotificationAttempt, first_id)
        assert latest.provider_status == "delivered"
        assert latest.provider_status_at is not None
        assert earlier.provider_status is None
        assert earlier.provider_status_at is None
        assert operation.provider_status == "delivered"
