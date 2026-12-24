from datetime import datetime, timezone
from uuid import uuid4

from app.db import SessionLocal
from app.models import AuditLog, DomainEvent, NotificationOperation


def _login_admin(client, make_user):
    make_user("history-admin", "history-admin-pass", role="admin")
    response = client.post(
        "/panel/api/login",
        json={"username": "history-admin", "password": "history-admin-pass"},
    )
    assert response.status_code == 200


def _event(session) -> DomainEvent:
    event = DomainEvent(
        event_type="case.created",
        entity_type="case",
        entity_id="90",
        dedupe_key=f"history:{uuid4().hex}",
    )
    session.add(event)
    session.flush()
    return event


def _operation(
    session,
    event: DomainEvent,
    *,
    recipient: str,
    channel: str,
    status: str,
    provider_status: str | None = None,
    error: str | None = None,
    provider_error: str | None = None,
    key: str | None = None,
) -> NotificationOperation:
    now = datetime.now(timezone.utc)
    operation = NotificationOperation(
        recipient=recipient,
        channel=channel,
        content="Nueva solicitud de un cliente",
        source_entity="case",
        source_id=event.entity_id,
        idempotency_key=key or f"history:{uuid4().hex}",
        event_id=event.id,
        status=status,
        attempts=1,
        next_attempt_at=now,
        delivered_at=now if status == "sent" else None,
        error=error,
        provider_status=provider_status,
        provider_error=provider_error,
        provider_status_at=now if provider_status else None,
    )
    session.add(operation)
    session.flush()
    return operation


def _link_fallback(session, primary: NotificationOperation, fallback: NotificationOperation) -> None:
    session.add(
        AuditLog(
            actor="system",
            action="notification.fallback_activated",
            entity="notification_operation",
            entity_id=str(fallback.id),
            after={
                "primary_operation_id": primary.id,
                "reason": "provider_failed",
                "channel": fallback.channel,
                "recipient": fallback.recipient,
                "source": "backup_list",
                "primary_channel": primary.channel,
                "primary_recipient": primary.recipient,
                "event_id": primary.event_id,
            },
        )
    )


def _groups_by_event(client) -> dict[int, dict]:
    response = client.get("/panel/api/notification-operations")
    assert response.status_code == 200, response.text
    return {group["event_id"]: group for group in response.json()["groups"]}


def test_grouped_history_complete_only_when_every_part_was_delivered(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="sent", provider_status="delivered",
        )
        _operation(
            session, event, recipient="ops@example.com", channel="email",
            status="sent", provider_status="read",
        )
        event_id = event.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] == "complete"
    assert group["total"] == 2
    assert group["sent"] == 2
    assert group["failed"] == 0
    assert group["recovered"] == 0
    assert group["failures"] == []


def test_grouped_history_marks_late_provider_failure_recovered_through_fallback(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        primary = _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="sent", provider_status="failed",
            provider_error="131053: Media upload error",
        )
        fallback = _operation(
            session, event, recipient="backup@example.com", channel="email",
            status="sent", provider_status="delivered",
        )
        _link_fallback(session, primary, fallback)
        event_id = event.id
        primary_id, fallback_id = primary.id, fallback.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] != "complete"
    assert group["status"] == "partial"
    assert group["total"] == 2
    assert group["sent"] == 1
    assert group["failed"] == 1
    assert group["recovered"] == 1
    assert group["failures"] == [
        {
            "operation_id": primary_id,
            "channel": "whatsapp",
            "recipient": "+56911112222",
            "status": "sent",
            "provider_status": "failed",
            "error": "131053: Media upload error",
            "recovered": True,
            "recovery": {
                "operation_id": fallback_id,
                "channel": "email",
                "recipient": "backup@example.com",
            },
        }
    ]


def test_grouped_history_does_not_call_late_provider_failure_recovered_without_fallback(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        delivered = _operation(
            session, event, recipient="ops@example.com", channel="email",
            status="sent", provider_status="delivered",
        )
        late_failure = _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="sent", provider_status="failed",
            provider_error="131053: Media upload error",
        )
        event_id = event.id
        delivered_id, failed_id = delivered.id, late_failure.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] == "partial"
    assert group["sent"] == 1
    assert group["failed"] == 1
    assert group["recovered"] == 0
    assert [failure["operation_id"] for failure in group["failures"]] == [failed_id]
    failure = group["failures"][0]
    assert failure["recovered"] is False
    assert failure["recovery"] is None
    assert failure["provider_status"] == "failed"
    assert set(group["operation_ids"]) == {delivered_id, failed_id}


def test_grouped_history_failed_primary_is_not_recovered_when_fallback_also_failed(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        primary = _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="permanently_failed", provider_status="failed",
            error="provider rejected",
        )
        fallback = _operation(
            session, event, recipient="backup@example.com", channel="email",
            status="permanently_failed", provider_status="failed",
            error="mailbox unavailable",
        )
        _link_fallback(session, primary, fallback)
        event_id = event.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] == "failed"
    assert group["sent"] == 0
    assert group["failed"] == 2
    assert group["recovered"] == 0
    assert all(failure["recovered"] is False for failure in group["failures"])
    assert all(failure["recovery"] is None for failure in group["failures"])


def test_grouped_history_keeps_pending_and_retryable_deliveries_out_of_complete(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="sent", provider_status="delivered",
        )
        _operation(
            session, event, recipient="backup@example.com", channel="email",
            status="retryable",
        )
        event_id = event.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] == "in_progress"
    assert group["sent"] == 1
    assert group["failed"] == 0
    assert group["recovered"] == 0

    with SessionLocal() as session:
        pending_event = _event(session)
        _operation(
            session, pending_event, recipient="+56933334444", channel="whatsapp",
            status="pending",
        )
        _operation(
            session, pending_event, recipient="ops@example.com", channel="email",
            status="sending",
        )
        pending_event_id = pending_event.id
        session.commit()

    pending_group = _groups_by_event(client)[pending_event_id]
    assert pending_group["status"] == "in_progress"
    assert pending_group["sent"] == 0
    assert pending_group["failed"] == 0


def test_grouped_history_reports_mixed_partial_across_recipients(client, make_user):
    with SessionLocal() as session:
        event = _event(session)
        _operation(
            session, event, recipient="+56911112222", channel="whatsapp",
            status="sent", provider_status="delivered",
        )
        _operation(
            session, event, recipient="ops@example.com", channel="email",
            status="failed", provider_status="failed", error="smtp rejected",
        )
        _operation(
            session, event, recipient="supervisor@example.com", channel="email",
            status="pending",
        )
        event_id = event.id
        session.commit()

    _login_admin(client, make_user)
    group = _groups_by_event(client)[event_id]
    assert group["status"] == "partial"
    assert group["total"] == 3
    assert group["sent"] == 1
    assert group["failed"] == 1
    assert group["failures"][0]["recipient"] == "ops@example.com"
    assert group["failures"][0]["recovered"] is False
