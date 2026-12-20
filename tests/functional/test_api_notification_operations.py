from datetime import datetime, timedelta, timezone

from app.db import SessionLocal
from app.models import AuditLog, NotificationAttempt, NotificationOperation, Settings

AUTHORIZED_RECIPIENTS_URL = "/panel/api/notification-operations/authorized-recipients"
TEST_SEND_URL = "/panel/api/notification-operations/test"


def _authorize(client, *entries: dict) -> None:
    response = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": list(entries)})
    assert response.status_code == 200, response.text


def _notification_side_effects() -> tuple[int, int, int]:
    with SessionLocal() as session:
        operations = session.query(NotificationOperation).count()
        attempts = session.query(NotificationAttempt).count()
        audits = session.query(AuditLog).filter(
            AuditLog.action.in_(
                [
                    "notification.test_send_requested",
                    "notification.operation_sent",
                    "notification.attempt_failed",
                ]
            )
        ).count()
    return operations, attempts, audits


def _login(client, make_user, username, password, role):
    make_user(username, password, role=role)
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def test_notification_operations_and_retry_are_admin_only(client, make_user):
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911112222", channel="whatsapp", content="Visit reminder",
            source_entity="appointment", source_id="42", idempotency_key=f"test:operation:{datetime.now().timestamp()}",
            status="retryable", attempts=1, error="provider unavailable",
            next_attempt_at=datetime.now(timezone.utc),
        )
        session.add(operation)
        session.commit()
        operation_id = operation.id

    operations_url = "/panel/api/notification-operations"
    retry_url = f"{operations_url}/{operation_id}/retry"
    assert client.get(operations_url).status_code == 401

    for role in ("operador", "tecnico"):
        username = f"notification-{role}"
        password = f"notification-{role}-pass"
        make_user(username, password, role=role)
        assert client.post("/panel/api/login", json={"username": username, "password": password}).status_code == 200
        assert client.get(operations_url).status_code == 403
        assert client.post(retry_url).status_code == 403
        client.post("/panel/api/logout")

    make_user("notification-admin", "notification-admin-pass", role="admin")
    assert client.post("/panel/api/login", json={"username": "notification-admin", "password": "notification-admin-pass"}).status_code == 200
    response = client.get(operations_url)
    assert response.status_code == 200
    item = next(row for row in response.json()["operations"] if row["id"] == operation_id)
    assert item["status"] == "retryable"
    assert item["action"] == "retry"
    retried = client.post(retry_url)
    assert retried.status_code == 200
    assert retried.json()["operation"]["status"] == "pending"


def test_notification_operations_expose_provider_status_and_error(client, make_user):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        delivered = NotificationOperation(
            recipient="+56911111111", channel="whatsapp", content="Visit reminder",
            source_entity="appointment", source_id="1", idempotency_key="provider-api:1",
            status="sent", attempts=1, next_attempt_at=now, delivered_at=now,
            provider_status="delivered", provider_status_at=now,
        )
        failed = NotificationOperation(
            recipient="+56911111111", channel="whatsapp", content="Visit reminder",
            source_entity="appointment", source_id="2", idempotency_key="provider-api:2",
            status="sent", attempts=1, next_attempt_at=now, delivered_at=now,
            provider_status="failed", provider_error="131053: Media upload error",
            provider_status_at=now,
        )
        session.add_all([delivered, failed])
        session.commit()
        delivered_id, failed_id = delivered.id, failed.id

    make_user("provider-status-admin", "provider-status-pass", role="admin")
    assert client.post(
        "/panel/api/login",
        json={"username": "provider-status-admin", "password": "provider-status-pass"},
    ).status_code == 200
    response = client.get("/panel/api/notification-operations")
    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()["operations"]}
    assert rows[delivered_id]["provider_status"] == "delivered"
    assert rows[delivered_id]["provider_error"] is None
    assert rows[failed_id]["provider_status"] == "failed"
    assert rows[failed_id]["provider_error"] == "131053: Media upload error"


def test_notification_operations_pagination_and_stable_order(client, make_user):
    with SessionLocal() as session:
        for index in range(51):
            session.add(NotificationOperation(
                recipient="ops", channel="email", content=f"Operation {index}",
                source_entity="appointment", source_id=str(index),
                idempotency_key=f"page:{index}", status="sent",
                next_attempt_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            ))
        session.commit()
        expected = session.query(NotificationOperation.id).order_by(
            NotificationOperation.created_at.desc(), NotificationOperation.id.desc()
        ).all()
        expected_ids = [row[0] for row in expected]

    make_user("pagination-admin", "pagination-pass", role="admin")
    assert client.post("/panel/api/login", json={"username": "pagination-admin", "password": "pagination-pass"}).status_code == 200
    default_page = client.get("/panel/api/notification-operations")
    assert default_page.status_code == 200
    default_ids = [row["id"] for row in default_page.json()["operations"]]
    assert len(default_ids) == 50
    assert default_ids == expected_ids[:50]
    assert client.get("/panel/api/notification-operations?limit=201").status_code == 422
    page = client.get("/panel/api/notification-operations?limit=10&offset=10")
    assert page.status_code == 200
    assert [row["id"] for row in page.json()["operations"]] == expected_ids[10:20]


def test_push_subscription_for_same_user_updates_existing_keys(client, make_user):
    make_user("push-same-owner", "push-same-pass", role="tecnico")
    assert client.post("/panel/api/login", json={"username": "push-same-owner", "password": "push-same-pass"}).status_code == 200
    body = {"endpoint": "https://push.example.test/same-owner", "p256dh": "first", "auth": "first"}
    assert client.post("/panel/api/push-subscription", json=body).status_code == 200
    response = client.post("/panel/api/push-subscription", json={**body, "p256dh": "updated", "auth": "updated"})
    assert response.status_code == 200
    with SessionLocal() as session:
        from app.models import PushSubscription
        rows = session.query(PushSubscription).filter_by(endpoint=body["endpoint"]).all()
        assert len(rows) == 1
        assert rows[0].p256dh == "updated"
        assert rows[0].auth == "updated"
        assert rows[0].active is True


def test_push_subscription_endpoint_cannot_be_claimed_from_another_user(client, make_user):
    make_user("push-original", "push-original-pass", role="tecnico")
    make_user("push-claimant", "push-claimant-pass", role="operador")
    with SessionLocal() as session:
        from app.models import PushSubscription, User
        owner = session.query(User).filter_by(username="push-original").one()
        session.add(PushSubscription(
            user_id=owner.id, endpoint="https://push.example.test/owned", p256dh="old-key", auth="old-auth"
        ))
        session.commit()
        original_user_id = owner.id

    assert client.post("/panel/api/login", json={"username": "push-claimant", "password": "push-claimant-pass"}).status_code == 200
    response = client.post("/panel/api/push-subscription", json={
        "endpoint": "https://push.example.test/owned", "p256dh": "new-key", "auth": "new-auth"
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "push_subscription_owned_by_another_user"
    with SessionLocal() as session:
        from app.models import PushSubscription
        row = session.query(PushSubscription).filter_by(endpoint="https://push.example.test/owned").one()
        assert row.user_id == original_user_id


def test_test_send_requires_admin_and_admin_gets_200(client, make_user, monkeypatch):
    from app.services import notifications

    monkeypatch.setattr(notifications, "send_whatsapp", lambda recipient, content: "wamid-role-gate")
    url = "/panel/api/notification-operations/test"
    body = {"channel": "whatsapp", "recipient": "+56911112222", "message": "Prueba"}
    assert client.post(url, json=body).status_code == 401

    for role in ("operador", "tecnico"):
        username = f"test-send-{role}"
        password = f"test-send-{role}-pass"
        _login(client, make_user, username, password, role)
        assert client.post(url, json=body).status_code == 403
        client.post("/panel/api/logout")

    _login(client, make_user, "test-send-admin", "test-send-admin-pass", "admin")
    _authorize(client, {"name": "Prueba", "channel": "whatsapp", "recipient": "+56911112222"})
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["operation"]["source_entity"] == "test"
    assert payload["operation"]["status"] == "sent"


def test_test_send_whatsapp_happy_path_persists_operation_attempt_and_audits(client, make_user, monkeypatch):
    from app.services import notifications

    calls = []

    def fake_send_whatsapp(recipient, content):
        calls.append((recipient, content))
        return "wamid-wa-test-1"

    monkeypatch.setattr(notifications, "send_whatsapp", fake_send_whatsapp)
    _login(client, make_user, "test-send-wa-admin", "test-send-wa-pass", "admin")
    _authorize(client, {"name": "Guardia", "channel": "whatsapp", "recipient": "+56 9 1234 5678"})

    response = client.post(
        "/panel/api/notification-operations/test",
        json={
            "channel": "whatsapp",
            "recipient": "+56 9 1234 5678",
            "message": "  Hola prueba  ",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    operation = payload["operation"]
    assert operation["source_entity"] == "test"
    assert operation["source_id"] == "test"
    assert operation["channel"] == "whatsapp"
    assert operation["recipient"] == "+56912345678"
    assert operation["content"] == "Hola prueba"
    assert operation["status"] == "sent"
    assert operation["attempts"] == 1
    assert operation["max_attempts"] == 3
    assert operation["action"] is None
    assert operation["created_at"] is not None
    assert len(operation["attempts_log"]) == 1
    attempt = operation["attempts_log"][0]
    assert attempt["attempt_number"] == 1
    assert attempt["status"] == "sent"
    assert attempt["external_id"] == "wamid-wa-test-1"
    assert attempt["error"] is None
    assert calls == [("+56912345678", "Hola prueba")]

    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None
        assert stored.status == "sent"
        assert stored.source_entity == "test"
        assert stored.source_id == "test"
        assert stored.attempts == 1
        assert stored.max_attempts == 3
        attempts = session.query(NotificationAttempt).filter_by(operation_id=stored.id).all()
        assert len(attempts) == 1
        assert attempts[0].status == "sent"
        assert attempts[0].external_id == "wamid-wa-test-1"
        requested = session.query(AuditLog).filter_by(
            action="notification.test_send_requested"
        ).one()
        assert requested.actor == "test-send-wa-admin"
        assert requested.entity == "notification_operation"
        assert requested.entity_id == str(stored.id)
        assert requested.after == {"channel": "whatsapp", "recipient": "+56912345678"}
        sent = session.query(AuditLog).filter_by(action="notification.operation_sent").one()
        assert sent.entity == "notification_operation"
        assert sent.entity_id == str(stored.id)


def test_test_send_email_happy_path_uses_fixed_subject(client, make_user, monkeypatch):
    from app.services import notify

    calls = []

    def fake_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))

    monkeypatch.setattr(notify, "send_email", fake_send_email)
    _login(client, make_user, "test-send-email-admin", "test-send-email-pass", "admin")
    _authorize(client, {"name": "Operaciones", "channel": "email", "recipient": "Ops@Example.COM"})

    response = client.post(
        "/panel/api/notification-operations/test",
        json={
            "channel": "email",
            "recipient": " Ops@Example.COM ",
            "message": "Correo de prueba",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    operation = payload["operation"]
    assert operation["channel"] == "email"
    assert operation["recipient"] == "ops@example.com"
    assert operation["content"] == "Correo de prueba"
    assert operation["status"] == "sent"
    assert operation["attempts"] == 1
    assert operation["attempts_log"][0]["status"] == "sent"
    assert calls == [
        ("ops@example.com", "Prueba de notificación — Lumat", "Correo de prueba", None)
    ]

    with SessionLocal() as session:
        requested = session.query(AuditLog).filter_by(
            action="notification.test_send_requested"
        ).one()
        assert requested.after == {"channel": "email", "recipient": "ops@example.com"}
        sent = session.query(AuditLog).filter_by(action="notification.operation_sent").one()
        assert sent.entity_id == str(operation["id"])


def test_test_send_email_fixed_subject_survives_retry_and_sweep(client, make_user, monkeypatch):
    from app.services import notifications, notify

    calls = []

    def flaky_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))
        if len(calls) == 1:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr(notify, "send_email", flaky_send_email)
    _login(client, make_user, "test-send-sweep-admin", "test-send-sweep-pass", "admin")
    _authorize(client, {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"})

    response = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": "ops@example.com", "message": "Correo de prueba"},
    )
    assert response.status_code == 200, response.text
    operation = response.json()["operation"]
    assert operation["status"] == "retryable"
    assert operation["attempts"] == 1
    assert operation["action"] == "retry"

    retried = client.post(f"/panel/api/notification-operations/{operation['id']}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["operation"]["status"] == "pending"

    assert notifications.sweep_due_operations(limit=10) == 1
    assert calls == [
        ("ops@example.com", "Prueba de notificación — Lumat", "Correo de prueba", None),
        ("ops@example.com", "Prueba de notificación — Lumat", "Correo de prueba", None),
    ]
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None
        assert stored.status == "sent"
        assert stored.attempts == 2
        attempts = session.query(NotificationAttempt).filter_by(
            operation_id=stored.id
        ).order_by(NotificationAttempt.attempt_number).all()
        assert [(attempt.attempt_number, attempt.status) for attempt in attempts] == [
            (1, "failed"),
            (2, "sent"),
        ]


def test_notification_operations_list_eager_loads_attempts_log_without_n_plus_one(client, make_user):
    from sqlalchemy import event as sqlalchemy_event

    from app.db import engine

    with SessionLocal() as session:
        for index in range(5):
            operation = NotificationOperation(
                recipient="+56911112222",
                channel="whatsapp",
                content=f"Operation {index}",
                source_entity="appointment",
                source_id=str(index),
                idempotency_key=f"n-plus-one:{index}",
                status="sent",
                next_attempt_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            session.add(operation)
            session.flush()
            for attempt_number in (1, 2):
                session.add(
                    NotificationAttempt(
                        operation_id=operation.id,
                        attempt_number=attempt_number,
                        status="failed" if attempt_number == 1 else "sent",
                    )
                )
        session.commit()

    _login(client, make_user, "n-plus-one-admin", "n-plus-one-pass", "admin")
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sqlalchemy_event.listen(engine, "before_cursor_execute", capture)
    try:
        response = client.get("/panel/api/notification-operations")
    finally:
        sqlalchemy_event.remove(engine, "before_cursor_execute", capture)

    assert response.status_code == 200, response.text
    operations = response.json()["operations"]
    assert len(operations) == 5
    assert all(
        [attempt["attempt_number"] for attempt in operation["attempts_log"]] == [1, 2]
        for operation in operations
    )
    attempt_selects = [
        statement
        for statement in statements
        if "notification_attempts" in statement and statement.lstrip().upper().startswith("SELECT")
    ]
    assert len(attempt_selects) == 1, attempt_selects


def test_test_send_provider_failure_returns_200_honest_state_and_is_retryable(client, make_user, monkeypatch):
    from app.services import notifications

    def failing_send(recipient, content):
        raise RuntimeError("provider down")

    monkeypatch.setattr(notifications, "send_whatsapp", failing_send)
    _login(client, make_user, "test-send-fail-admin", "test-send-fail-pass", "admin")
    _authorize(client, {"name": "Guardia", "channel": "whatsapp", "recipient": "+56911112222"})

    response = client.post(
        "/panel/api/notification-operations/test",
        json={"channel": "whatsapp", "recipient": "+56911112222", "message": "Falla"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    operation = payload["operation"]
    assert operation["status"] == "retryable"
    assert operation["error"] == "provider down"
    assert operation["action"] == "retry"
    assert operation["attempts"] == 1
    assert len(operation["attempts_log"]) == 1
    assert operation["attempts_log"][0]["status"] == "failed"
    assert operation["attempts_log"][0]["error"] == "provider down"

    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None and stored.status == "retryable"
        assert stored.error == "provider down"
        failed = session.query(AuditLog).filter_by(action="notification.attempt_failed").one()
        assert failed.entity_id == str(stored.id)
        assert failed.after["error"] == "provider down"

    retried = client.post(f"/panel/api/notification-operations/{operation['id']}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["operation"]["status"] == "pending"


def test_test_send_validation_errors_are_exact_and_leave_no_rows(client, make_user, monkeypatch):
    from app.services import notifications, notify

    provider_calls = []
    monkeypatch.setattr(notifications, "send_whatsapp", lambda *args: provider_calls.append(args))
    monkeypatch.setattr(notify, "send_email", lambda *args, **kwargs: provider_calls.append(args))
    _login(client, make_user, "test-send-validation-admin", "test-send-validation-pass", "admin")

    cases = [
        (
            {"channel": "sms", "recipient": "+56911112222", "message": "Hola"},
            "invalid channel",
        ),
        (
            {"channel": 123, "recipient": "+56911112222", "message": "Hola"},
            "invalid channel",
        ),
        (
            {"recipient": "+56911112222", "message": "Hola"},
            "invalid channel",
        ),
        (
            {"channel": "whatsapp", "recipient": "abc", "message": "Hola"},
            "invalid recipient",
        ),
        (
            {"channel": "email", "recipient": "not-an-email", "message": "Hola"},
            "invalid recipient",
        ),
        (
            {"channel": "email", "recipient": 123, "message": "Hola"},
            "invalid recipient",
        ),
        (
            {"channel": "email", "message": "Hola"},
            "invalid recipient",
        ),
        (
            {"channel": "whatsapp", "recipient": "+56911112222", "message": ""},
            "message must be between 1 and 1000 characters",
        ),
        (
            {"channel": "whatsapp", "recipient": "+56911112222", "message": "   "},
            "message must be between 1 and 1000 characters",
        ),
        (
            {"channel": "email", "recipient": "ops@example.com", "message": "x" * 1001},
            "message must be between 1 and 1000 characters",
        ),
        (
            {"channel": "email", "recipient": "ops@example.com", "message": 123},
            "message must be between 1 and 1000 characters",
        ),
        (
            {"channel": "email", "recipient": "ops@example.com"},
            "message must be between 1 and 1000 characters",
        ),
        ([], "invalid request body"),
        ("hola", "invalid request body"),
    ]
    for body, detail in cases:
        response = client.post("/panel/api/notification-operations/test", json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json()["detail"] == detail, (body, response.text)

    assert provider_calls == []
    with SessionLocal() as session:
        assert session.query(NotificationOperation).count() == 0
        assert session.query(NotificationAttempt).count() == 0
        notification_audits = session.query(AuditLog).filter(
            AuditLog.action.in_(
                [
                    "notification.test_send_requested",
                    "notification.operation_sent",
                    "notification.attempt_failed",
                ]
            )
        ).all()
        assert notification_audits == []


def test_test_send_request_body_exposes_typed_openapi_contract(client):
    from app.main import app

    schema = app.openapi()
    operation = schema["paths"]["/panel/api/notification-operations/test"]["post"]
    body_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body_schema == {"$ref": "#/components/schemas/TestNotificationBody"}
    model = schema["components"]["schemas"]["TestNotificationBody"]
    assert set(model["properties"]) == {"channel", "recipient", "message"}
    assert set(model["required"]) == {"channel", "recipient", "message"}
    assert model["properties"]["channel"]["enum"] == ["whatsapp", "email"]


def test_test_send_source_marker_is_shared_constant_across_route_retry_and_sweep(
    client, make_user, monkeypatch
):
    from app.services import notifications, notify

    marker = "test-send-constant-marker"
    monkeypatch.setattr(notifications, "TEST_SEND_SOURCE_ENTITY", marker)
    calls = []

    def flaky_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))
        if len(calls) == 1:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr(notify, "send_email", flaky_send_email)
    _login(client, make_user, "test-send-marker-admin", "test-send-marker-pass", "admin")
    _authorize(client, {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"})

    response = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": "ops@example.com", "message": "Correo de prueba"},
    )
    assert response.status_code == 200, response.text
    operation = response.json()["operation"]
    assert operation["source_entity"] == marker
    assert operation["source_id"] == marker
    assert operation["status"] == "retryable"
    assert calls == [("ops@example.com", notifications.TEST_SEND_EMAIL_SUBJECT, "Correo de prueba", None)]

    retried = client.post(f"/panel/api/notification-operations/{operation['id']}/retry")
    assert retried.status_code == 200, retried.text
    assert notifications.sweep_due_operations(limit=10) == 1
    assert calls == [
        ("ops@example.com", notifications.TEST_SEND_EMAIL_SUBJECT, "Correo de prueba", None),
        ("ops@example.com", notifications.TEST_SEND_EMAIL_SUBJECT, "Correo de prueba", None),
    ]


def test_notification_history_exposes_new_fields_and_preserves_existing(client, make_user):
    created_at = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    provider_at = datetime(2026, 5, 1, 12, 5, tzinfo=timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911112222",
            channel="whatsapp",
            content="Mensaje de prueba",
            source_entity="appointment",
            source_id="77",
            idempotency_key="history:new-fields",
            status="sent",
            attempts=2,
            max_attempts=4,
            next_attempt_at=created_at,
            last_attempt_at=provider_at,
            delivered_at=provider_at,
            created_at=created_at,
            provider_status="delivered",
            provider_error=None,
            provider_status_at=provider_at,
        )
        session.add(operation)
        session.flush()
        second = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=2,
            status="failed",
            error="timeout",
            provider_status="failed",
            provider_error="500",
            provider_status_at=created_at,
        )
        first = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=1,
            status="sent",
            external_id="wamid-1",
            provider_status="delivered",
            provider_status_at=provider_at,
        )
        session.add_all([second, first])
        session.commit()
        operation_id = operation.id

    _login(client, make_user, "history-fields-admin", "history-fields-pass", "admin")
    response = client.get("/panel/api/notification-operations")
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["operations"] if item["id"] == operation_id)
    existing_keys = {
        "id",
        "recipient",
        "channel",
        "source_entity",
        "source_id",
        "status",
        "attempts",
        "error",
        "next_attempt_at",
        "last_attempt_at",
        "delivered_at",
        "provider_status",
        "provider_error",
        "action",
    }
    new_keys = {"created_at", "content", "max_attempts", "provider_status_at", "attempts_log"}
    assert set(row) == existing_keys | new_keys
    assert row["created_at"] == created_at.isoformat()
    assert row["content"] == "Mensaje de prueba"
    assert row["max_attempts"] == 4
    assert row["provider_status_at"] == provider_at.isoformat()
    assert row["action"] is None
    assert [entry["attempt_number"] for entry in row["attempts_log"]] == [1, 2]
    attempt_keys = {
        "attempt_number",
        "status",
        "error",
        "external_id",
        "provider_status",
        "provider_error",
        "provider_status_at",
        "created_at",
    }
    assert all(set(entry) == attempt_keys for entry in row["attempts_log"])
    first_entry, second_entry = row["attempts_log"]
    assert first_entry["status"] == "sent"
    assert first_entry["external_id"] == "wamid-1"
    assert first_entry["provider_status"] == "delivered"
    assert first_entry["provider_status_at"] == provider_at.isoformat()
    assert second_entry["status"] == "failed"
    assert second_entry["error"] == "timeout"
    assert second_entry["provider_error"] == "500"
    assert second_entry["provider_status_at"] == created_at.isoformat()


def test_notification_action_is_retry_only_for_retryable_and_failed(client, make_user):
    now = datetime.now(timezone.utc)
    statuses = ["retryable", "failed", "permanently_failed", "sent", "pending", "cancelled"]
    with SessionLocal() as session:
        for index, status in enumerate(statuses):
            session.add(
                NotificationOperation(
                    recipient="+56911112222",
                    channel="whatsapp",
                    content=f"Action {status}",
                    source_entity="appointment",
                    source_id=str(index),
                    idempotency_key=f"action:{status}",
                    status=status,
                    next_attempt_at=now,
                )
            )
        session.commit()

    _login(client, make_user, "action-pin-admin", "action-pin-pass", "admin")
    response = client.get("/panel/api/notification-operations")
    assert response.status_code == 200, response.text
    actions = {row["status"]: row["action"] for row in response.json()["operations"]}
    assert actions["retryable"] == "retry"
    assert actions["failed"] == "retry"
    assert actions["permanently_failed"] is None
    assert actions["sent"] is None
    assert actions["pending"] is None
    assert actions["cancelled"] is None


def test_authorized_recipients_endpoints_are_admin_only_normalized_and_audited(client, make_user):
    payload = {
        "recipients": [
            {"name": "  Guardia  ", "channel": "whatsapp", "recipient": " +56 9 1234 5678 "},
            {"name": "Operaciones", "channel": "email", "recipient": " Ops@Example.COM "},
        ]
    }
    expected = [
        {"name": "Guardia", "channel": "whatsapp", "recipient": "+56912345678"},
        {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"},
    ]
    assert client.get(AUTHORIZED_RECIPIENTS_URL).status_code == 401
    assert client.put(AUTHORIZED_RECIPIENTS_URL, json=payload).status_code == 401

    for role in ("operador", "tecnico"):
        username = f"authorized-{role}"
        password = f"authorized-{role}-pass"
        make_user(username, password, role=role)
        assert client.post("/panel/api/login", json={"username": username, "password": password}).status_code == 200
        assert client.get(AUTHORIZED_RECIPIENTS_URL).status_code == 403
        assert client.put(AUTHORIZED_RECIPIENTS_URL, json=payload).status_code == 403
        client.post("/panel/api/logout")

    with SessionLocal() as session:
        assert session.query(Settings).filter_by(key="notify.test_authorized_recipients").count() == 0

    _login(client, make_user, "authorized-admin", "authorized-admin-pass", "admin")
    assert client.get(AUTHORIZED_RECIPIENTS_URL).json() == {"recipients": []}

    saved = client.put(AUTHORIZED_RECIPIENTS_URL, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"recipients": expected}
    assert client.get(AUTHORIZED_RECIPIENTS_URL).json() == {"recipients": expected}

    with SessionLocal() as session:
        row = session.get(Settings, "notify.test_authorized_recipients")
        assert row is not None and row.value == expected
        audits = session.query(AuditLog).filter_by(
            action="settings.change",
            entity="settings",
            entity_id="notify.test_authorized_recipients",
        ).all()
        assert len(audits) == 1
        assert audits[0].actor == "authorized-admin"
        assert audits[0].after == {"value": expected}


def test_authorized_recipients_config_rejects_invalid_and_duplicate_without_saving(client, make_user):
    _login(client, make_user, "authorized-invalid-admin", "authorized-invalid-pass", "admin")
    baseline = [{"name": "Guardia", "channel": "whatsapp", "recipient": "+56912345678"}]
    _authorize(client, *baseline)

    invalid_payloads = [
        {"recipients": "not-a-list"},
        {"recipients": ["not-an-object"]},
        {"recipients": [{"channel": "whatsapp", "recipient": "+56912345678"}]},
        {"recipients": [{"name": "A", "channel": "whatsapp"}]},
        {"recipients": [{"name": "A", "channel": "whatsapp", "recipient": "+56912345678", "extra": 1}]},
        {"recipients": [{"name": "   ", "channel": "whatsapp", "recipient": "+56912345678"}]},
        {"recipients": [{"name": "A", "channel": "sms", "recipient": "+56912345678"}]},
        {"recipients": [{"name": "A", "channel": "whatsapp", "recipient": "abc"}]},
        {"recipients": [{"name": "A", "channel": "email", "recipient": "not-an-email"}]},
        {"recipients": [{"name": "A", "channel": "email", "recipient": "a@b..c"}]},
        {
            "recipients": [
                {"name": "A", "channel": "whatsapp", "recipient": "+56912345678"},
                {"name": "B", "channel": "whatsapp", "recipient": "+56 9 1234 5678"},
            ]
        },
        {
            "recipients": [
                {"name": "A", "channel": "email", "recipient": "ops@example.com"},
                {"name": "B", "channel": "email", "recipient": " OPS@Example.COM "},
            ]
        },
    ]
    for payload in invalid_payloads:
        response = client.put(AUTHORIZED_RECIPIENTS_URL, json=payload)
        assert response.status_code == 422, (payload, response.text)

    assert client.get(AUTHORIZED_RECIPIENTS_URL).json() == {"recipients": baseline}
    with SessionLocal() as session:
        row = session.get(Settings, "notify.test_authorized_recipients")
        assert row is not None and row.value == baseline
        audits = session.query(AuditLog).filter_by(
            action="settings.change",
            entity="settings",
            entity_id="notify.test_authorized_recipients",
        ).all()
        assert len(audits) == 1


def test_authorized_recipients_get_fails_closed_without_rewriting_legacy_malformed_row(
    client, make_user
):
    legacy = [{"name": "Legacy", "channel": "email", "recipient": "a@b..c"}]
    with SessionLocal() as session:
        session.add(Settings(key="notify.test_authorized_recipients", value=legacy))
        session.commit()
        row = session.get(Settings, "notify.test_authorized_recipients")
        stored_before = row.value
        updated_at_before = row.updated_at

    _login(client, make_user, "legacy-row-admin", "legacy-row-pass", "admin")
    listed = client.get(AUTHORIZED_RECIPIENTS_URL)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"recipients": []}

    with SessionLocal() as session:
        row = session.get(Settings, "notify.test_authorized_recipients")
        assert row.value == stored_before == legacy
        assert row.updated_at == updated_at_before
        assert session.query(AuditLog).filter_by(
            action="settings.change",
            entity="settings",
            entity_id="notify.test_authorized_recipients",
        ).count() == 0

    valid = [{"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"}]
    saved = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": valid})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"recipients": valid}
    assert client.get(AUTHORIZED_RECIPIENTS_URL).json() == {"recipients": valid}
    with SessionLocal() as session:
        row = session.get(Settings, "notify.test_authorized_recipients")
        assert row.value == valid
        assert session.query(AuditLog).filter_by(
            action="settings.change",
            entity="settings",
            entity_id="notify.test_authorized_recipients",
        ).count() == 1


def test_test_send_blocks_when_authorized_list_is_empty(client, make_user, monkeypatch):
    from app.services import notifications, notify

    calls = []
    monkeypatch.setattr(notifications, "send_whatsapp", lambda *args: calls.append(args))
    monkeypatch.setattr(notify, "send_email", lambda *args, **kwargs: calls.append(args))
    _login(client, make_user, "empty-list-admin", "empty-list-pass", "admin")

    for channel, recipient in (("whatsapp", "+56911112222"), ("email", "ops@example.com")):
        response = client.post(
            TEST_SEND_URL,
            json={"channel": channel, "recipient": recipient, "message": "Hola"},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "no authorized test recipients configured"

    saved_empty = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": []})
    assert saved_empty.status_code == 200, saved_empty.text
    assert saved_empty.json() == {"recipients": []}
    blocked = client.post(
        TEST_SEND_URL,
        json={"channel": "whatsapp", "recipient": "+56911112222", "message": "Hola"},
    )
    assert blocked.status_code == 422
    assert blocked.json()["detail"] == "no authorized test recipients configured"
    assert calls == []
    assert _notification_side_effects() == (0, 0, 0)


def test_test_send_rejects_unauthorized_recipient_and_accepts_authorized_ones(client, make_user, monkeypatch):
    from app.services import notifications, notify

    whatsapp_calls = []
    email_calls = []
    monkeypatch.setattr(
        notifications,
        "send_whatsapp",
        lambda recipient, content: whatsapp_calls.append((recipient, content)) or "wamid-authorized-wa",
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, recipient, subject, body, *, from_name="unset": email_calls.append(
            (recipient, subject, body, from_name)
        ),
    )
    _login(client, make_user, "authorized-send-admin", "authorized-send-pass", "admin")
    _authorize(
        client,
        {"name": "Guardia", "channel": "whatsapp", "recipient": "+56 9 1234 5678"},
        {"name": "Operaciones", "channel": "email", "recipient": "Ops@Example.COM"},
    )

    for channel, recipient in (("whatsapp", "+56999999999"), ("email", "other@example.com")):
        rejected = client.post(
            TEST_SEND_URL,
            json={"channel": channel, "recipient": recipient, "message": "Hola"},
        )
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"] == "recipient is not authorized"
        assert _notification_side_effects() == (0, 0, 0)

    sent_whatsapp = client.post(
        TEST_SEND_URL,
        json={"channel": "whatsapp", "recipient": "+56912345678", "message": "Prueba WA"},
    )
    assert sent_whatsapp.status_code == 200, sent_whatsapp.text
    assert sent_whatsapp.json()["operation"]["recipient"] == "+56912345678"
    assert sent_whatsapp.json()["operation"]["status"] == "sent"

    sent_email = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": " OPS@Example.COM ", "message": "Prueba email"},
    )
    assert sent_email.status_code == 200, sent_email.text
    assert sent_email.json()["operation"]["recipient"] == "ops@example.com"
    assert sent_email.json()["operation"]["status"] == "sent"

    assert whatsapp_calls == [("+56912345678", "Prueba WA")]
    assert email_calls == [
        ("ops@example.com", "Prueba de notificación — Lumat", "Prueba email", None)
    ]
    assert _notification_side_effects() == (2, 2, 4)


def test_test_send_sweep_blocks_after_allowlist_cleared(client, make_user, monkeypatch):
    from app.services import notifications, notify

    calls = []

    def flaky_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))
        if len(calls) == 1:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr(notify, "send_email", flaky_send_email)
    _login(client, make_user, "sweep-cleared-admin", "sweep-cleared-pass", "admin")
    _authorize(client, {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"})
    response = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": "ops@example.com", "message": "Correo de prueba"},
    )
    assert response.status_code == 200, response.text
    operation = response.json()["operation"]
    assert operation["status"] == "retryable"
    assert len(calls) == 1

    cleared = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": []})
    assert cleared.status_code == 200, cleared.text

    future = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert notifications.sweep_due_operations(limit=10, now=future) == 0
    assert calls == [
        ("ops@example.com", "Prueba de notificación — Lumat", "Correo de prueba", None)
    ]
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None
        assert stored.status == "cancelled"
        assert stored.error == "no authorized test recipients configured"
        assert stored.attempts == 1
        attempts = session.query(NotificationAttempt).filter_by(operation_id=stored.id).all()
        assert len(attempts) == 1
        blocked = session.query(AuditLog).filter_by(action="notification.test_send_blocked").one()
        assert blocked.entity == "notification_operation"
        assert blocked.entity_id == str(stored.id)
        assert blocked.after == {
            "channel": "email",
            "recipient": "ops@example.com",
            "reason": "no authorized test recipients configured",
        }


def test_test_send_retry_route_blocks_after_allowlist_cleared(client, make_user, monkeypatch):
    from app.services import notify

    calls = []

    def flaky_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))
        if len(calls) == 1:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr(notify, "send_email", flaky_send_email)
    _login(client, make_user, "retry-cleared-admin", "retry-cleared-pass", "admin")
    _authorize(client, {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"})
    response = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": "ops@example.com", "message": "Correo de prueba"},
    )
    assert response.status_code == 200, response.text
    operation = response.json()["operation"]
    assert operation["status"] == "retryable"

    cleared = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": []})
    assert cleared.status_code == 200, cleared.text

    retried = client.post(f"/panel/api/notification-operations/{operation['id']}/retry")
    assert retried.status_code == 409, retried.text
    assert retried.json()["detail"] == {
        "code": "notification_not_retryable",
        "message": "no authorized test recipients configured",
    }
    assert len(calls) == 1
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None
        assert stored.status == "retryable"
        assert stored.error == "smtp unavailable"
        assert stored.attempts == 1
        attempts = session.query(NotificationAttempt).filter_by(operation_id=stored.id).all()
        assert len(attempts) == 1
        retry_audits = session.query(AuditLog).filter_by(action="notification.retry_requested").all()
        assert retry_audits == []


def test_test_send_blocks_after_recipient_removed_from_allowlist(client, make_user, monkeypatch):
    from app.services import notifications, notify

    calls = []

    def flaky_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))
        if len(calls) == 1:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr(notify, "send_email", flaky_send_email)
    _login(client, make_user, "retry-removed-admin", "retry-removed-pass", "admin")
    _authorize(
        client,
        {"name": "Operaciones", "channel": "email", "recipient": "ops@example.com"},
        {"name": "Guardia", "channel": "whatsapp", "recipient": "+56912345678"},
    )
    response = client.post(
        TEST_SEND_URL,
        json={"channel": "email", "recipient": "ops@example.com", "message": "Correo de prueba"},
    )
    assert response.status_code == 200, response.text
    operation = response.json()["operation"]
    assert operation["status"] == "retryable"

    remaining = client.put(
        AUTHORIZED_RECIPIENTS_URL,
        json={"recipients": [{"name": "Guardia", "channel": "whatsapp", "recipient": "+56912345678"}]},
    )
    assert remaining.status_code == 200, remaining.text

    retried = client.post(f"/panel/api/notification-operations/{operation['id']}/retry")
    assert retried.status_code == 409, retried.text
    assert retried.json()["detail"] == {
        "code": "notification_not_retryable",
        "message": "recipient is not authorized",
    }
    assert len(calls) == 1

    future = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert notifications.sweep_due_operations(limit=10, now=future) == 0
    assert len(calls) == 1
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation["id"])
        assert stored is not None
        assert stored.status == "cancelled"
        assert stored.error == "recipient is not authorized"
        assert stored.attempts == 1
        attempts = session.query(NotificationAttempt).filter_by(operation_id=stored.id).all()
        assert len(attempts) == 1
        blocked = session.query(AuditLog).filter_by(action="notification.test_send_blocked").one()
        assert blocked.entity_id == str(stored.id)
        assert blocked.after == {
            "channel": "email",
            "recipient": "ops@example.com",
            "reason": "recipient is not authorized",
        }


def test_non_test_email_operation_retry_and_sweep_ignore_allowlist(client, make_user, monkeypatch):
    from app.services import notifications, notify

    calls = []

    def fake_send_email(session, recipient, subject, body, *, from_name="unset"):
        calls.append((recipient, subject, body, from_name))

    monkeypatch.setattr(notify, "send_email", fake_send_email)
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="dest@example.com",
            channel="email",
            content="Generic email body",
            source_entity="appointment",
            source_id="77",
            idempotency_key="non-test-email-allowlist",
            status="retryable",
            attempts=1,
            error="smtp unavailable",
            next_attempt_at=now,
        )
        session.add(operation)
        session.commit()
        operation_id = operation.id

    _login(client, make_user, "non-test-email-admin", "non-test-email-pass", "admin")
    cleared = client.put(AUTHORIZED_RECIPIENTS_URL, json={"recipients": []})
    assert cleared.status_code == 200, cleared.text

    retried = client.post(f"/panel/api/notification-operations/{operation_id}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["operation"]["status"] == "pending"

    assert notifications.sweep_due_operations(limit=10, now=datetime.now(timezone.utc) + timedelta(minutes=1)) == 1
    assert calls == [("dest@example.com", "Notificación Lumat", "Generic email body", None)]
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, operation_id)
        assert stored is not None
        assert stored.status == "sent"
        assert stored.attempts == 2
        assert session.query(AuditLog).filter_by(action="notification.test_send_blocked").count() == 0
