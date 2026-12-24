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
import threading
import time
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
from app.webhook.ingest import _delivery_error, apply_delivery_statuses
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


def _operation_with_two_attempts(wamid_one: str, wamid_two: str) -> tuple[int, int, int]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911111111",
            channel="whatsapp",
            content="Visit reminder",
            source_entity="appointment",
            source_id="42",
            idempotency_key=f"provider-status:{wamid_one}",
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
            external_id=wamid_one,
        )
        second = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=2,
            status="sent",
            external_id=wamid_two,
        )
        session.add_all([first, second])
        session.commit()
        return operation.id, first.id, second.id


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


def test_failed_status_records_all_codes_with_separator_text(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-multi-code")
    failed = {
        "id": "wamid.op-multi-code",
        "status": "failed",
        "timestamp": "1723000000",
        "errors": [
            {
                "code": 131053,
                "title": "Media: upload — error",
                "error_data": {"details": "bad file; 132000: not a code — literal"},
            },
            {
                "code": 132000,
                "title": "Second",
                "message": "also failed; 999: text",
            },
        ],
    }
    assert _post(client, _statuses_payload([failed])).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert attempt.provider_error == operation.provider_error
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["error_code"] == "131053,132000"


def test_failed_attempt_replay_recovers_all_codes_from_stored_provider_error(
    client, monkeypatch
):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-lag-multi-code")
    stored_error, stored_code = _delivery_error({
        "errors": [
            {
                "code": 131053,
                "title": "Media: upload — error",
                "error_data": {"details": "bad file; 132000: not a code — literal"},
            },
            {"code": 132000, "title": "Second", "message": "also failed; 999: text"},
        ]
    })
    assert stored_code == "131053,132000"
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        attempt.provider_status = "failed"
        attempt.provider_error = stored_error
        attempt.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
        operation.provider_status = "sent"
        session.commit()

    assert _post(
        client,
        _statuses_payload(
            [
                {
                    "id": "wamid.op-lag-multi-code",
                    "status": "delivered",
                    "timestamp": "1723000100",
                }
            ]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert operation.provider_error == stored_error
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["status"] == "failed"
        assert audits[0].after["error_code"] == "131053,132000"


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


def test_lower_status_on_another_attempt_records_on_attempt_without_operation_audit(
    client, monkeypatch
):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, first_id, second_id = _operation_with_two_attempts(
        "wamid.att-1", "wamid.att-2"
    )
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.att-1", "status": "delivered", "timestamp": "1723000060"}]),
    ).status_code == 200
    audits_before = _audit_count()
    assert audits_before == 1

    # A lower state on a different attempt of the same operation is recorded on
    # that attempt only: the operation already confirmed `delivered`.
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.att-2", "status": "sent", "timestamp": "1723000100"}]),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        first = session.get(NotificationAttempt, first_id)
        second = session.get(NotificationAttempt, second_id)
        assert first.provider_status == "delivered"
        assert second.provider_status == "sent"
        assert operation.provider_status == "delivered"
    assert _audit_count() == audits_before

    late_failed = {
        "id": "wamid.att-2",
        "status": "failed",
        "timestamp": "1723000200",
        "errors": [{"code": 131053, "title": "Media upload error", "message": "late"}],
    }
    assert _post(client, _statuses_payload([late_failed])).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        second = session.get(NotificationAttempt, second_id)
        assert second.provider_status == "failed"
        assert second.provider_error == "131053: Media upload error — late"
        assert operation.provider_status == "delivered"
        assert operation.provider_error is None
    assert _audit_count() == audits_before


def test_replayed_status_repairs_lagging_operation_mirror(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-repair")
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        attempt.provider_status = "delivered"
        attempt.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
        operation.provider_status = "sent"
        session.commit()
    assert _audit_count() == 0

    # The attempt already holds `delivered`; replaying it must repair the stale
    # operation mirror instead of returning early.
    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-repair", "status": "delivered", "timestamp": "1723000060"}]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert operation.provider_status == "delivered"
        assert operation.provider_status_at == datetime.fromtimestamp(1723000060, timezone.utc)
        assert attempt.provider_status == "delivered"
    assert _audit_count() == 1

    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-repair", "status": "delivered", "timestamp": "1723000060"}]
        ),
    ).status_code == 200
    assert _audit_count() == 1


def test_concurrent_callbacks_serialize_on_the_operation_lock(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, _first_id, second_id = _operation_with_two_attempts(
        "wamid.race-1", "wamid.race-2"
    )
    locked = threading.Event()
    release = threading.Event()
    callback_done = threading.Event()
    errors: list[BaseException] = []

    def holder() -> None:
        try:
            with SessionLocal() as session:
                operation = session.scalar(
                    select(NotificationOperation)
                    .where(NotificationOperation.id == operation_id)
                    .with_for_update()
                )
                operation.provider_status = "delivered"
                operation.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
                session.flush()
                locked.set()
                release.wait(timeout=10)
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
        finally:
            locked.set()

    def callback() -> None:
        try:
            apply_delivery_statuses(
                [{"id": "wamid.race-2", "status": "sent", "timestamp": "1723000100"}]
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
        finally:
            callback_done.set()

    hold_thread = threading.Thread(target=holder)
    hold_thread.start()
    assert locked.wait(timeout=10)
    assert not errors, errors
    callback_thread = threading.Thread(target=callback)
    callback_thread.start()
    observed_lock_wait = False
    try:
        with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not callback_done.is_set():
                row = conn.execute(
                    """
                    SELECT count(*) FROM pg_stat_activity
                    WHERE datname = current_database()
                      AND pid <> pg_backend_pid()
                      AND state = 'active'
                      AND wait_event_type = 'Lock'
                      AND query ILIKE '%notification_operations%'
                      AND query ILIKE '%FOR UPDATE%'
                    """
                ).fetchone()
                if row and row[0] > 0:
                    observed_lock_wait = True
                    break
                time.sleep(0.02)
        assert observed_lock_wait, "callback never blocked waiting on the operation row lock"
        assert not callback_done.is_set()
    finally:
        release.set()
        hold_thread.join(timeout=10)
        callback_thread.join(timeout=10)
    assert not errors, errors
    assert not hold_thread.is_alive()
    assert not callback_thread.is_alive()
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        second = session.get(NotificationAttempt, second_id)
        assert second.provider_status == "sent"
        assert operation.provider_status == "delivered"
    assert _audit_count() == 0


def test_message_delivered_without_timestamp_is_ignored(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    message_id = _outbound_message("wamid.msg-no-ts")
    assert _post(
        client,
        _statuses_payload([{"id": "wamid.msg-no-ts", "status": "delivered"}]),
    ).status_code == 200
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        assert message.delivered_at is None
        assert message.delivery_status == DeliveryStatus.SENT


def test_message_delivered_with_invalid_timestamp_is_ignored(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    message_id = _outbound_message("wamid.msg-bad-ts")
    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.msg-bad-ts", "status": "delivered", "timestamp": "not-a-number"}]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        assert message.delivered_at is None
        assert message.delivery_status == DeliveryStatus.SENT


def test_late_failed_on_lagging_mirror_repairs_to_delivered_not_failed(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-lag-fail")
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        attempt.provider_status = "delivered"
        attempt.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
        operation.provider_status = "sent"
        session.commit()

    # The attempt already confirmed `delivered`; the late `failed` callback is
    # rejected for the attempt, so it must repair the lagging mirror to
    # `delivered` instead of walking the operation to terminal `failed`.
    late_failed = {
        "id": "wamid.op-lag-fail",
        "status": "failed",
        "timestamp": "1723000200",
        "errors": [{"code": 131053, "title": "Media upload error", "message": "late"}],
    }
    assert _post(client, _statuses_payload([late_failed])).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "delivered"
        assert operation.provider_status == "delivered"
        assert operation.provider_error is None
        assert operation.provider_status_at == datetime.fromtimestamp(1723000060, timezone.utc)
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["status"] == "delivered"
        assert audits[0].after["error_code"] is None


def test_failed_attempt_repairs_lagging_mirror_with_stored_error(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-lag-failed-attempt")
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        attempt.provider_status = "failed"
        attempt.provider_error = "131053: Media upload error — Audio rejected"
        attempt.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
        operation.provider_status = "sent"
        session.commit()

    # The terminal `failed` attempt rejects `delivered`; the operation mirror
    # must follow the attempt's stored state, error and timestamp.
    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-lag-failed-attempt", "status": "delivered", "timestamp": "1723000100"}]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert operation.provider_error == "131053: Media upload error — Audio rejected"
        assert operation.provider_status_at == datetime.fromtimestamp(1723000060, timezone.utc)
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["status"] == "failed"
        assert audits[0].after["error_code"] == "131053"


def test_failed_without_code_numeric_text_never_invents_code_initial_or_replay(
    client, monkeypatch
):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-numeric-text")
    failed = {
        "id": "wamid.op-numeric-text",
        "status": "failed",
        "timestamp": "1723000000",
        "errors": [{"title": "404", "message": "500"}],
    }
    assert _post(client, _statuses_payload([failed])).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        stored_error = attempt.provider_error
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert operation.provider_error == stored_error
        assert stored_error is not None and "404" in stored_error and "500" in stored_error
        audits = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "notification.provider_status")
            .order_by(AuditLog.id)
        ).all()
        assert len(audits) == 1
        assert audits[0].after["error_code"] is None

    # A replay against a lagging mirror recovers the stored failed state; it
    # must not invent a code from the text-only error either.
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        operation.provider_status = "sent"
        session.commit()
    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-numeric-text", "status": "delivered", "timestamp": "1723000100"}]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "failed"
        assert operation.provider_status == "failed"
        assert operation.provider_error == stored_error
        audits = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "notification.provider_status")
            .order_by(AuditLog.id)
        ).all()
        assert len(audits) == 2
        assert audits[1].after["error_code"] is None


def test_replayed_failed_repairs_lagging_mirror_from_attempt_error(client, monkeypatch):
    from app.webhook import router as router_module

    monkeypatch.setattr(router_module, "sweep_received", lambda limit=50: 0)
    operation_id, attempt_id = _operation_with_attempt("wamid.op-lag-failed-replay")
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        attempt.provider_status = "failed"
        attempt.provider_error = "131053: Media upload error — Audio rejected"
        attempt.provider_status_at = datetime.fromtimestamp(1723000060, timezone.utc)
        operation.provider_status = "sent"
        session.commit()

    assert _post(
        client,
        _statuses_payload(
            [{"id": "wamid.op-lag-failed-replay", "status": "failed", "timestamp": "1723000100"}]
        ),
    ).status_code == 200
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert operation.provider_status == "failed"
        assert operation.provider_error == "131053: Media upload error — Audio rejected"
        assert operation.provider_status_at == datetime.fromtimestamp(1723000060, timezone.utc)
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.provider_status")
        ).all()
        assert len(audits) == 1
        assert audits[0].after["status"] == "failed"
        assert audits[0].after["error_code"] == "131053"


def _fallback_primary_for_provider_callback(wamid: str) -> tuple[int, int, int]:
    from app.models import NotificationTemplateVersion
    from app.services import notifications
    from app.services.automation import evaluate_event
    from app.services.automation_installations import install, set_enabled
    from app.services.events import publish_event

    with SessionLocal() as session:
        session.add(
            NotificationTemplateVersion(
                event="case.new_request",
                channel="whatsapp",
                locale="es",
                version=1,
                content="Template",
                required_variables=[],
                approved=True,
                smtp_allowed=True,
                created_by="test",
            )
        )
        session.flush()
        installation = install(
            session,
            "case_new_request",
            {
                "send_modality": "fallback",
                "channels": ["whatsapp", "email"],
                "primary_channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111"],
                "recipient_emails": ["backup@example.com"],
                "recipient_alternates": [
                    {"primary": "+56911111111", "alternate": "alt@example.com"}
                ],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        from app.models import AutomationRule

        rule = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == installation.id)
        )
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="provider-fallback-case",
            payload={"content": "Nueva solicitud"},
            dedupe_key=f"provider-fallback:{wamid}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(NotificationOperation.event_id == event.id)
        )
        primary_id = primary.id
        event_id = event.id
        session.commit()

    original = notifications._TEMPLATE_RENDERERS["case.new_request"]
    notifications._TEMPLATE_RENDERERS["case.new_request"] = (
        lambda session, operation: wamid
    )
    try:
        with SessionLocal() as session:
            assert notifications.process_operation(session, primary_id, now=datetime.now(timezone.utc)) is True
            session.commit()
            primary = session.get(NotificationOperation, primary_id)
            assert (primary.status, primary.channel, primary.recipient) == (
                "sent",
                "whatsapp",
                "+56911111111",
            )
    finally:
        notifications._TEMPLATE_RENDERERS["case.new_request"] = original
    return primary_id, event_id, rule.id


def test_provider_failed_callback_activates_fallback_once_and_late_callbacks_never_duplicate(
    migrated_db,
):
    primary_id, event_id, rule_id = _fallback_primary_for_provider_callback(
        "wamid.fallback-op-failed"
    )
    failed = {
        "id": "wamid.fallback-op-failed",
        "status": "failed",
        "timestamp": "1723000100",
        "errors": [{"code": 131053, "title": "Media upload error", "message": "rejected"}],
    }
    apply_delivery_statuses([failed])
    apply_delivery_statuses([failed])
    # Late statuses after a definitive failure must never reopen or duplicate.
    apply_delivery_statuses(
        [{"id": "wamid.fallback-op-failed", "status": "delivered", "timestamp": "1723000200"}]
    )
    apply_delivery_statuses(
        [{"id": "wamid.fallback-op-failed", "status": "sent", "timestamp": "1723000300"}]
    )

    with SessionLocal() as session:
        primary = session.get(NotificationOperation, primary_id)
        assert primary.status == "sent"
        assert primary.provider_status == "failed"
        fallbacks = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event_id,
                NotificationOperation.channel == "email",
            )
        ).all()
        assert [(op.recipient, op.idempotency_key) for op in fallbacks] == [
            ("alt@example.com", f"automation:{rule_id}:event:{event_id}:email:alt@example.com")
        ]
        activations = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ).all()
        assert len(activations) == 1
        assert activations[0].after["reason"] == "provider_failed"
        assert activations[0].after["primary_operation_id"] == primary_id
        from app.models import AutomationExecution

        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallbacks[0].id
            )
        )
        assert execution.reason == "fallback:provider_failed"
        assert primary.attempts == 1


def test_delivered_or_read_provider_status_never_activates_fallback(migrated_db):
    primary_id, event_id, _rule_id = _fallback_primary_for_provider_callback(
        "wamid.fallback-op-delivered"
    )
    apply_delivery_statuses(
        [{"id": "wamid.fallback-op-delivered", "status": "delivered", "timestamp": "1723000100"}]
    )
    apply_delivery_statuses(
        [{"id": "wamid.fallback-op-delivered", "status": "read", "timestamp": "1723000200"}]
    )
    with SessionLocal() as session:
        primary = session.get(NotificationOperation, primary_id)
        assert primary.provider_status == "read"
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event_id,
                NotificationOperation.channel == "email",
            )
        ).all() == []
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ) is None


def _reminder_primary_for_provider_callback(wamid: str) -> tuple[int, int, int]:
    from datetime import timedelta
    from uuid import uuid4

    from app.models import (
        Appointment,
        AppointmentStatus,
        AutomationRule,
        Case,
        NotificationTemplateVersion,
        User,
        UserRole,
    )
    from app.services import notifications
    from app.services.automation import evaluate_event
    from app.services.automation_installations import install, set_enabled
    from app.services.events import publish_event

    with SessionLocal() as session:
        suffix = uuid4().int % 10**8
        customer = Customer(
            phone_e164=f"+569{suffix:08d}",
            name="Ana",
            email="Customer@Example.com",
            consent_status=True,
        )
        technician = User(
            username=f"provider-tech-{uuid4().hex[:8]}",
            password_hash="x",
            role=UserRole.TECNICO,
        )
        session.add_all([customer, technician])
        session.flush()
        case = Case(customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        starts_at = datetime.now(timezone.utc) + timedelta(days=3)
        appointment = Appointment(
            service="calefont",
            customer_id=customer.id,
            case_id=case.id,
            technician_id=technician.id,
            local_start=starts_at.astimezone(timezone.utc).replace(tzinfo=None),
            timezone="UTC",
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=1),
            duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        session.add(appointment)
        session.add(
            NotificationTemplateVersion(
                event="appointment.reminder.24h",
                channel="whatsapp",
                locale="es",
                version=1,
                content="Visita {date} {time}",
                required_variables=["date", "time"],
                approved=True,
                smtp_allowed=True,
                created_by="test",
            )
        )
        session.flush()
        installation = install(
            session, "appointment_reminder", {"channel": "whatsapp"}, actor="admin"
        )
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(
            select(AutomationRule).where(
                AutomationRule.installation_id == installation.id
            )
        )
        event = publish_event(
            session,
            event_type="appointment.reminder_due",
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
            },
            dedupe_key=f"provider-reminder:{wamid}:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary_id = primary.id
        event_id = event.id
        rule_id = rule.id
        session.commit()

    original = notifications._TEMPLATE_RENDERERS["appointment.reminder.24h"]
    notifications._TEMPLATE_RENDERERS["appointment.reminder.24h"] = (
        lambda session, operation: wamid
    )
    try:
        with SessionLocal() as session:
            assert notifications.process_operation(
                session, primary_id, now=datetime.now(timezone.utc)
            ) is True
            session.commit()
            primary = session.get(NotificationOperation, primary_id)
            assert (primary.status, primary.channel) == ("sent", "whatsapp")
    finally:
        notifications._TEMPLATE_RENDERERS["appointment.reminder.24h"] = original
    return primary_id, event_id, rule_id


def test_reminder_provider_failed_callback_activates_customer_email_backup_once(
    migrated_db, monkeypatch
):
    from app.services import notifications, notify

    sent = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    primary_id, event_id, rule_id = _reminder_primary_for_provider_callback(
        "wamid.reminder-provider-failed"
    )
    failed = {
        "id": "wamid.reminder-provider-failed",
        "status": "failed",
        "timestamp": "1723000100",
        "errors": [{"code": 131053, "title": "Media error", "message": "rejected"}],
    }
    apply_delivery_statuses([failed])
    apply_delivery_statuses([failed])

    from app.models import AutomationExecution

    with SessionLocal() as session:
        primary = session.get(NotificationOperation, primary_id)
        assert primary.status == "sent"
        assert primary.provider_status == "failed"
        assert primary.attempts == 1
        fallbacks = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event_id,
                NotificationOperation.channel == "email",
                NotificationOperation.source_entity != "operational_alert",
            )
        ).all()
        assert [(op.recipient, op.status) for op in fallbacks] == [
            ("customer@example.com", "pending")
        ]
        assert fallbacks[0].idempotency_key == (
            f"automation:{rule_id}:event:{event_id}:email:customer@example.com"
        )
        activations = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_activated"
            )
        ).all()
        assert len(activations) == 1
        assert activations[0].after["reason"] == "provider_failed"
        assert activations[0].after["primary_operation_id"] == primary_id
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallbacks[0].id
            )
        )
        assert execution.reason == "fallback:provider_failed"
        assert notifications.process_operation(
            session, fallbacks[0].id, now=fallbacks[0].next_attempt_at
        ) is True
        assert sent == ["customer@example.com"]
        assert notifications.process_operation(
            session, fallbacks[0].id, now=datetime.now(timezone.utc)
        ) is False
        assert sent == ["customer@example.com"]
        session.commit()


def test_reminder_delivered_or_read_provider_status_never_activates_email_backup(
    migrated_db,
):
    primary_id, event_id, _rule_id = _reminder_primary_for_provider_callback(
        "wamid.reminder-provider-delivered"
    )
    apply_delivery_statuses(
        [
            {
                "id": "wamid.reminder-provider-delivered",
                "status": "delivered",
                "timestamp": "1723000100",
            }
        ]
    )
    apply_delivery_statuses(
        [
            {
                "id": "wamid.reminder-provider-delivered",
                "status": "read",
                "timestamp": "1723000200",
            }
        ]
    )
    with SessionLocal() as session:
        primary = session.get(NotificationOperation, primary_id)
        assert primary.provider_status == "read"
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event_id,
                NotificationOperation.channel == "email",
            )
        ).all() == []
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ) is None
