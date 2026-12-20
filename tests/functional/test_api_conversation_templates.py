"""Panel operator WhatsApp template send (F6a / S1, S2, S6).

The operator picks an approved local WhatsApp template, sends it from the
conversation even outside the 24 h customer-service window, and the window
stays independent of the conversation state: only a fresh customer inbound
reopens it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select
from _testdb import admin_database_url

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
)
from app.services import conversations, notify
from app.services.send import APPROVED_RECIPIENT_CHANGED_ERROR
from app.services.settings import set_setting
from app.services.templates import publish
from tests.functional.test_api_conversations import _login

CONFIRMATION_EVENT = "appointment.confirmation"
NO_SHOW_EVENT = "appointment.no_show"
MAINTENANCE_EVENT = "customer.maintenance"
CASE_EVENT = "case.new_request"
ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_template_registry(clean_db):
    """The shared functional truncate list omits the local template registry."""
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE notification_template_versions RESTART IDENTITY CASCADE")
    yield


def _seed_conversation(
    *,
    phone: str = "+56911110001",
    name: str = "Cliente Plantilla",
    state: ConversationState = ConversationState.HUMAN,
    inbound_age: timedelta = timedelta(minutes=5),
) -> int:
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name=name)
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=phone,
            state=state,
            summary="necesita visita",
        )
        session.add(conversation)
        session.flush()
        if inbound_age is not None:
            session.add(
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text="hola",
                    status=MessageStatus.RECEIVED,
                    created_at=datetime.now(timezone.utc) - inbound_age,
                )
            )
        session.commit()
        return conversation.id


def _publish_template(
    session,
    event: str,
    content: str,
    required_variables: list[str],
    *,
    approved: bool = True,
):
    return publish(
        session,
        event=event,
        channel="whatsapp",
        locale="es",
        content=content,
        required_variables=required_variables,
        approved=approved,
        actor="test",
        smtp_allowed=True,
    )


def _mock_send_template(monkeypatch, *, result: str = "wamid.template.1", error: Exception | None = None):
    calls: list[dict] = []

    def fake_send_template(phone_e164: str, body_params: list[str], *, template_name: str = ""):
        calls.append(
            {
                "phone": phone_e164,
                "parameters": list(body_params),
                "template_name": template_name,
            }
        )
        if error is not None:
            raise error
        return result

    monkeypatch.setattr(notify, "send_template", fake_send_template)
    return calls


def _audits(action: str, entity_id: str | None = None) -> list[AuditLog]:
    with SessionLocal() as session:
        statement = select(AuditLog).where(AuditLog.action == action)
        if entity_id is not None:
            statement = statement.where(AuditLog.entity_id == entity_id)
        return list(session.scalars(statement.order_by(AuditLog.id)))


def _outbound_rows(conversation_id: int | None = None) -> list[Message]:
    with SessionLocal() as session:
        statement = select(Message).where(Message.direction == MessageDirection.OUTBOUND)
        if conversation_id is not None:
            statement = statement.where(Message.conversation_id == conversation_id)
        return list(session.scalars(statement.order_by(Message.id)))


# ---------------------------------------------------------------------------
# Auth: both routes demand an operator session (401 without, 403 tecnico)
# ---------------------------------------------------------------------------


def test_template_routes_require_operator_session(client, make_user):
    conversation_id = _seed_conversation()
    templates_path = f"/panel/api/conversations/{conversation_id}/templates"
    send_path = f"/panel/api/conversations/{conversation_id}/messages/template"
    body = {
        "event": CONFIRMATION_EVENT,
        "variables": {"fecha": "28/12/2026", "hora": "10:00"},
        "request_id": "auth-template-1",
    }

    anonymous_get = client.get(templates_path, follow_redirects=False)
    anonymous_post = client.post(send_path, json=body, follow_redirects=False)

    assert anonymous_get.status_code == 401
    assert anonymous_get.json() == {"detail": "unauthorized"}
    assert anonymous_post.status_code == 401
    assert anonymous_post.json() == {"detail": "unauthorized"}

    make_user("tech", "tech-pass", role="tecnico")
    _login(client, "tech", "tech-pass")

    forbidden_get = client.get(templates_path, follow_redirects=False)
    forbidden_post = client.post(send_path, json=body, follow_redirects=False)

    assert forbidden_get.status_code == 403
    assert forbidden_get.json() == {"detail": "panel role required"}
    assert forbidden_post.status_code == 403
    assert forbidden_post.json() == {"detail": "panel role required"}


# ---------------------------------------------------------------------------
# GET /templates — approved local registry entries in catalog order
# ---------------------------------------------------------------------------


def test_list_templates_returns_only_approved_renderer_bindings_in_catalog_order(client, make_user):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    with SessionLocal() as session:
        set_setting(
            session,
            "notify.confirmation_template_name",
            "confirmacion_clinica",
            actor="test",
        )
        # Older unapproved row is superseded by the approved latest one.
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Versión antigua {fecha} {hora}",
            ["fecha", "hora"],
            approved=False,
        )
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, confirmamos tu visita el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        # Latest row is unapproved, so the event must be excluded.
        _publish_template(
            session,
            MAINTENANCE_EVENT,
            "Mantención aprobada el {nombre}",
            ["nombre"],
            approved=True,
        )
        _publish_template(
            session,
            MAINTENANCE_EVENT,
            "Mantención sin aprobar de {nombre}",
            ["nombre"],
            approved=False,
        )
        _publish_template(
            session,
            NO_SHOW_EVENT,
            "Hola {nombre}, no pudimos atender tu visita del {fecha} a las {hora}.",
            ["nombre", "fecha", "hora"],
        )
        _publish_template(
            session,
            CASE_EVENT,
            "Recibimos tu solicitud de {nombre} al {telefono}.",
            ["nombre", "telefono"],
        )
        # Approved but no catalog binding: excluded.
        _publish_template(
            session,
            "unbound.event",
            "Evento sin binding {nombre}",
            ["nombre"],
        )
        session.commit()

    response = client.get(f"/panel/api/conversations/{conversation_id}/templates")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "templates": [
            {
                "event": CONFIRMATION_EVENT,
                "name": "confirmacion_clinica",
                "language": "es",
                "parameters": ["fecha", "hora"],
                "content": "Hola, confirmamos tu visita el {fecha} a las {hora}.",
            },
            {
                "event": NO_SHOW_EVENT,
                "name": "appointment_no_show",
                "language": "es",
                "parameters": ["nombre", "fecha", "hora"],
                "content": "Hola {nombre}, no pudimos atender tu visita del {fecha} a las {hora}.",
            },
            {
                "event": CASE_EVENT,
                "name": "case_new_request",
                "language": "es",
                "parameters": ["nombre", "telefono"],
                "content": "Recibimos tu solicitud de {nombre} al {telefono}.",
            },
        ],
    }


def test_template_routes_return_404_for_missing_conversation(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    body = {
        "event": CONFIRMATION_EVENT,
        "variables": {"fecha": "28/12/2026", "hora": "10:00"},
        "request_id": "missing-conv-template",
    }

    listed = client.get("/panel/api/conversations/999999/templates")
    sent = client.post("/panel/api/conversations/999999/messages/template", json=body)

    assert listed.status_code == 404
    assert listed.json() == {"detail": "conversation not found"}
    assert sent.status_code == 404
    assert sent.json() == {"detail": "conversation not found"}


# ---------------------------------------------------------------------------
# POST /messages/template — outside the 24 h window, persistence and audits
# ---------------------------------------------------------------------------


def test_template_send_outside_window_persists_delivers_and_reopens_only_on_inbound(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation(inbound_age=timedelta(hours=25))
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        set_setting(
            session,
            "notify.confirmation_template_name",
            "confirmacion_clinica",
            actor="test",
        )
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()

    assert client.get(f"/panel/api/conversations/{conversation_id}").json()["conversation"]["reply_window_open"] is False

    calls = _mock_send_template(monkeypatch, result="wamid.template.ok")
    before_sent = datetime.now(timezone.utc)
    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "template-ok-1",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    message_payload = body["message"]
    assert message_payload["conversation_id"] == conversation_id
    assert message_payload["author_id"] == operator_id
    assert message_payload["request_id"] == "template-ok-1"
    assert message_payload["direction"] == "outbound"
    assert message_payload["msg_type"] == "text"
    assert message_payload["text"] == "Hola, tu visita es el 28/12/2026 a las 10:00."
    assert message_payload["delivery_status"] == "sent"
    assert message_payload["delivery_error"] is None
    assert message_payload["delivered_at"] is not None
    assert calls == [
        {
            "phone": "+56911110001",
            "parameters": ["28/12/2026", "10:00"],
            "template_name": "confirmacion_clinica",
        }
    ]

    with SessionLocal() as session:
        row = session.get(Message, message_payload["id"])
        assert row.direction == MessageDirection.OUTBOUND
        assert row.msg_type == MessageType.TEXT
        assert row.text == "Hola, tu visita es el 28/12/2026 a las 10:00."
        assert row.author_id == operator_id
        assert row.request_id == "template-ok-1"
        assert row.status == MessageStatus.PROCESSED
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.wamid == "wamid.template.ok"
        assert row.delivery_error is None
        assert row.delivered_at is not None
        assert row.last_attempt_at is not None
        assert row.payload == {
            "template": {
                "event": CONFIRMATION_EVENT,
                "name": "confirmacion_clinica",
                "language": "es",
                "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            }
        }
        conversation = session.get(Conversation, conversation_id)
        assert conversation.last_message_at is not None
        assert conversation.last_message_at >= before_sent
        assert conversation.state == ConversationState.HUMAN

    requested = _audits("message.send_requested", str(message_payload["id"]))
    assert len(requested) == 1
    assert requested[0].actor == "oper"
    assert requested[0].after == {
        "request_id": "template-ok-1",
        "conversation_id": conversation_id,
        "template": {
            "event": CONFIRMATION_EVENT,
            "name": "confirmacion_clinica",
            "language": "es",
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
        },
    }
    sent = _audits("message.delivery_sent", str(message_payload["id"]))
    assert len(sent) == 1
    assert sent[0].actor == "oper"
    assert sent[0].after == {
        "conversation_id": conversation_id,
        "request_id": "template-ok-1",
        "status": "sent",
        "error": None,
        "cause": "template",
        "wamid": "wamid.template.ok",
    }

    # A template send is not a customer inbound: the WhatsApp window stays closed.
    after_send = client.get(f"/panel/api/conversations/{conversation_id}")
    assert after_send.status_code == 200
    assert after_send.json()["conversation"]["reply_window_open"] is False

    with SessionLocal() as session:
        session.add(
            Message(
                conversation_id=conversation_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="gracias, confirmo",
                status=MessageStatus.RECEIVED,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.commit()

    reopened = client.get(f"/panel/api/conversations/{conversation_id}")
    assert reopened.status_code == 200
    assert reopened.json()["conversation"]["reply_window_open"] is True


# ---------------------------------------------------------------------------
# Eligibility and template gate rejections are audited and non-mutating
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", [ConversationState.BOT, ConversationState.CLOSED])
def test_template_send_requires_human_state_audited_and_non_mutating(client, make_user, state):
    conversation_id = _seed_conversation(state=state)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()
    before = _outbound_rows(conversation_id)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": f"nonhuman-{state.value}",
        },
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "operator messages require human conversation"}
    assert _outbound_rows(conversation_id) == before
    rejected = _audits("message.send_rejected")
    assert len(rejected) == 1
    assert rejected[0].entity_id == str(conversation_id)
    assert rejected[0].after["request_id"] == f"nonhuman-{state.value}"
    assert rejected[0].after["detail"] == "operator messages require human conversation"


def test_template_send_rejects_event_without_catalog_binding(client, make_user):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    before = _outbound_rows(conversation_id)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": "not.in.catalog",
            "variables": {},
            "request_id": "unknown-template-1",
        },
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "unknown template"}
    assert _outbound_rows(conversation_id) == before
    rejected = _audits("message.send_rejected")
    assert len(rejected) == 1
    assert rejected[0].after["request_id"] == "unknown-template-1"
    assert rejected[0].after["detail"] == "unknown template"


def test_template_send_reuses_notification_template_policy_errors(client, make_user):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    missing = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "unpublished-template-1",
        },
    )
    assert missing.status_code == 422
    assert missing.json() == {
        "detail": f"{CONFIRMATION_EVENT} WhatsApp template is not published"
    }

    with SessionLocal() as session:
        _publish_template(
            session,
            MAINTENANCE_EVENT,
            "Mantención aprobada de {nombre}",
            ["nombre"],
            approved=True,
        )
        _publish_template(
            session,
            MAINTENANCE_EVENT,
            "Mantención sin aprobar de {nombre}",
            ["nombre"],
            approved=False,
        )
        session.commit()

    unapproved = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": MAINTENANCE_EVENT,
            "variables": {"nombre": "Ana"},
            "request_id": "unapproved-template-1",
        },
    )

    assert unapproved.status_code == 422
    assert unapproved.json() == {"detail": "WhatsApp template must be approved"}
    assert _outbound_rows(conversation_id) == []
    rejected = _audits("message.send_rejected")
    assert [row.after["detail"] for row in rejected] == [
        f"{CONFIRMATION_EVENT} WhatsApp template is not published",
        "WhatsApp template must be approved",
    ]
    assert [row.after["request_id"] for row in rejected] == [
        "unpublished-template-1",
        "unapproved-template-1",
    ]


def test_template_send_validates_unknown_missing_and_blank_variables(client, make_user):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()

    path = f"/panel/api/conversations/{conversation_id}/messages/template"
    cases = [
        (
            {"fecha": "28/12/2026", "hora": "10:00", "extra": "x"},
            "unknown template variable: extra",
            "vars-unknown",
        ),
        ({"fecha": "28/12/2026"}, "missing template variable: hora", "vars-missing-hora"),
        ({"fecha": "28/12/2026", "hora": "   "}, "missing template variable: hora", "vars-blank-hora"),
        ({}, "missing template variable: fecha", "vars-missing-fecha"),
    ]
    for variables, detail, request_id in cases:
        response = client.post(
            path,
            json={
                "event": CONFIRMATION_EVENT,
                "variables": variables,
                "request_id": request_id,
            },
        )
        assert response.status_code == 422
        assert response.json() == {"detail": detail}

    assert _outbound_rows(conversation_id) == []
    rejected = _audits("message.send_rejected")
    assert [row.after["detail"] for row in rejected] == [detail for _, detail, _ in cases]
    assert [row.after["request_id"] for row in rejected] == [
        request_id for _, _, request_id in cases
    ]


# ---------------------------------------------------------------------------
# Provider failure, idempotency and request_id conflicts
# ---------------------------------------------------------------------------


def test_template_provider_failure_is_recorded_audited_and_maps_to_502(client, make_user, monkeypatch):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()
    calls = _mock_send_template(monkeypatch, error=RuntimeError("provider down"))
    body = {
        "event": CONFIRMATION_EVENT,
        "variables": {"fecha": "28/12/2026", "hora": "10:00"},
        "request_id": "template-fail-1",
    }

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json=body,
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "message delivery failed"}
    assert len(calls) == 1
    rows = _outbound_rows(conversation_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.request_id == "template-fail-1"
    assert row.text == "Hola, tu visita es el 28/12/2026 a las 10:00."
    assert row.delivery_status == DeliveryStatus.FAILED
    assert row.delivery_error == "provider down"
    assert row.last_attempt_at is not None
    assert row.wamid is None
    assert row.delivered_at is None
    assert len(_audits("message.send_requested", str(row.id))) == 1
    failed = _audits("message.delivery_failed", str(row.id))
    assert len(failed) == 1
    assert failed[0].actor == "oper"
    assert failed[0].after == {
        "conversation_id": conversation_id,
        "request_id": "template-fail-1",
        "status": "failed",
        "error": "provider down",
        "cause": "template",
    }
    assert _audits("message.delivery_sent") == []

    replay = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json=body,
    )
    assert replay.status_code == 502
    assert replay.json() == {"detail": "message delivery failed"}
    assert len(calls) == 1
    assert len(_outbound_rows(conversation_id)) == 1


def test_template_send_is_idempotent_and_rejects_request_id_reuse(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation()
    other_conversation_id = _seed_conversation(phone="+56911110002")
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        _publish_template(
            session,
            NO_SHOW_EVENT,
            "Hola {nombre}, no pudimos atender tu visita del {fecha} a las {hora}.",
            ["nombre", "fecha", "hora"],
        )
        session.commit()
    calls = _mock_send_template(monkeypatch, result="wamid.idem")
    path = f"/panel/api/conversations/{conversation_id}/messages/template"
    body = {
        "event": CONFIRMATION_EVENT,
        "variables": {"hora": "10:00", "fecha": "28/12/2026"},
        "request_id": "idem-template-1",
    }

    first = client.post(path, json=body)
    replay = client.post(path, json=body)

    assert first.status_code == replay.status_code == 200
    assert replay.json() == first.json()
    assert len(calls) == 1
    assert len(_outbound_rows()) == 1
    assert len(_audits("message.send_requested")) == 1
    assert len(_audits("message.delivery_sent")) == 1

    changed_variables = client.post(
        path,
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "29/12/2026", "hora": "10:00"},
            "request_id": "idem-template-1",
        },
    )
    changed_event = client.post(
        path,
        json={
            "event": NO_SHOW_EVENT,
            "variables": {"nombre": "Ana", "fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "idem-template-1",
        },
    )
    other_conversation = client.post(
        f"/panel/api/conversations/{other_conversation_id}/messages/template",
        json=body,
    )

    for response in (changed_variables, changed_event, other_conversation):
        assert response.status_code == 409
        assert response.json() == {"detail": "request_id already used for another message"}
    assert len(calls) == 1
    assert len(_outbound_rows()) == 1
    rejected = _audits("message.send_rejected")
    assert len(rejected) == 3
    assert all(
        row.after["detail"] == "request_id already used for another message"
        and row.after["request_id"] == "idem-template-1"
        for row in rejected
    )


@pytest.mark.parametrize("delivery_status", [DeliveryStatus.PENDING, DeliveryStatus.SENDING])
def test_template_idempotent_replay_with_in_progress_message_is_409(
    client, make_user, monkeypatch, delivery_status
):
    conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    payload = {
        "template": {
            "event": CONFIRMATION_EVENT,
            "name": "appointment_confirmation",
            "language": "es",
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
        }
    }
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.add(
            Message(
                conversation_id=conversation_id,
                direction=MessageDirection.OUTBOUND,
                msg_type=MessageType.TEXT,
                text="Hola, tu visita es el 28/12/2026 a las 10:00.",
                request_id="in-progress-template",
                status=MessageStatus.PROCESSED,
                delivery_status=delivery_status,
                payload=payload,
            )
        )
        session.commit()
    calls = _mock_send_template(monkeypatch)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "in-progress-template",
        },
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "message delivery in progress"}
    assert calls == []
    assert len(_outbound_rows(conversation_id)) == 1


# ---------------------------------------------------------------------------
# POST /messages/{id}/retry — a stored template is retried as a template
# ---------------------------------------------------------------------------


def _mock_send_template_sequence(monkeypatch, outcomes: list):
    calls: list[dict] = []

    def fake_send_template(phone_e164: str, body_params: list[str], *, template_name: str = ""):
        calls.append(
            {
                "phone": phone_e164,
                "parameters": list(body_params),
                "template_name": template_name,
            }
        )
        if len(calls) > len(outcomes):
            raise AssertionError("unexpected extra template send")
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(notify, "send_template", fake_send_template)
    return calls


def _forbid_free_text(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("template retry must not use free-text delivery")

    monkeypatch.setattr("app.services.send.send_text", forbidden)
    monkeypatch.setattr("app.services.conversations.deliver_message", forbidden)


def _send_template_request(client, conversation_id: int, variables: dict, request_id: str):
    return client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": variables,
            "request_id": request_id,
        },
    )


def _retry_request(client, conversation_id: int, message_id: int, request_id: str):
    return client.post(
        f"/panel/api/conversations/{conversation_id}/messages/{message_id}/retry",
        json={"request_id": request_id, "expected_status": "failed"},
    )


def test_template_retry_inside_window_delivers_template_preserves_history_and_audits(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation(inbound_age=timedelta(minutes=5))
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        set_setting(
            session,
            "notify.confirmation_template_name",
            "confirmacion_clinica",
            actor="test",
        )
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()

    calls = _mock_send_template_sequence(
        monkeypatch, [RuntimeError("provider down"), "wamid.template.retry"]
    )
    variables = {"hora": "10:00", "fecha": "28/12/2026"}
    first = _send_template_request(client, conversation_id, variables, "template-origin-1")
    assert first.status_code == 502
    row = _outbound_rows(conversation_id)[0]
    history = {
        "id": row.id,
        "text": row.text,
        "payload": row.payload,
        "request_id": row.request_id,
        "author_id": row.author_id,
        "msg_type": row.msg_type,
        "created_at": row.created_at,
    }
    assert history["author_id"] == operator_id

    # The stored template name/event/variables are authoritative; a later setting
    # change must not rewrite the retried template.
    with SessionLocal() as session:
        set_setting(
            session,
            "notify.confirmation_template_name",
            "otro_nombre",
            actor="test",
        )
        session.commit()

    _forbid_free_text(monkeypatch)
    retry = _retry_request(client, conversation_id, row.id, "template-retry-inside-1")

    assert retry.status_code == 200
    retried = retry.json()["message"]
    assert retried["id"] == history["id"]
    assert retried["delivery_status"] == "sent"
    assert retried["delivery_attempts"] == 2
    assert retried["delivery_error"] is None
    assert retried["delivered_at"] is not None
    assert retried["text"] == history["text"]
    assert retried["request_id"] == history["request_id"]
    assert calls == [
        {
            "phone": "+56911110001",
            "parameters": ["28/12/2026", "10:00"],
            "template_name": "confirmacion_clinica",
        },
        {
            "phone": "+56911110001",
            "parameters": ["28/12/2026", "10:00"],
            "template_name": "confirmacion_clinica",
        },
    ]

    rows = _outbound_rows(conversation_id)
    assert len(rows) == 1
    stored = rows[0]
    assert stored.id == history["id"]
    assert stored.text == history["text"]
    assert stored.payload == history["payload"]
    assert stored.request_id == history["request_id"]
    assert stored.author_id == history["author_id"]
    assert stored.msg_type == history["msg_type"]
    assert stored.created_at == history["created_at"]
    assert stored.delivery_status == DeliveryStatus.SENT
    assert stored.wamid == "wamid.template.retry"
    assert stored.delivery_attempts == 2
    assert stored.last_attempt_at is not None
    assert stored.delivered_at is not None
    assert stored.delivery_error is None

    requested = _audits("message.send_requested", str(stored.id))
    assert len(requested) == 1
    assert requested[0].after["request_id"] == "template-origin-1"
    retry_audits = _audits("message.retry_requested", str(stored.id))
    assert len(retry_audits) == 1
    assert retry_audits[0].actor == "oper"
    assert retry_audits[0].after == {
        "request_id": "template-retry-inside-1",
        "conversation_id": conversation_id,
    }
    failed = _audits("message.delivery_failed", str(stored.id))
    assert len(failed) == 1
    assert failed[0].after["cause"] == "template"
    assert failed[0].after["error"] == "provider down"
    sent = _audits("message.delivery_sent", str(stored.id))
    assert len(sent) == 1
    assert sent[0].after == {
        "conversation_id": conversation_id,
        "request_id": stored.request_id,
        "status": "sent",
        "error": None,
        "cause": "template",
        "wamid": "wamid.template.retry",
    }


def test_template_retry_outside_window_uses_template_without_free_text(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation(inbound_age=timedelta(hours=25))
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()
    assert client.get(f"/panel/api/conversations/{conversation_id}").json()["conversation"]["reply_window_open"] is False

    calls = _mock_send_template_sequence(
        monkeypatch, [RuntimeError("provider down"), "wamid.template.outside"]
    )
    variables = {"fecha": "28/12/2026", "hora": "10:00"}
    first = _send_template_request(client, conversation_id, variables, "template-outside-origin")
    assert first.status_code == 502
    row = _outbound_rows(conversation_id)[0]

    _forbid_free_text(monkeypatch)
    retry = _retry_request(client, conversation_id, row.id, "template-retry-outside-1")

    assert retry.status_code == 200
    assert retry.json()["message"]["delivery_status"] == "sent"
    assert calls == [
        {
            "phone": "+56911110001",
            "parameters": ["28/12/2026", "10:00"],
            "template_name": "appointment_confirmation",
        },
        {
            "phone": "+56911110001",
            "parameters": ["28/12/2026", "10:00"],
            "template_name": "appointment_confirmation",
        },
    ]
    after = client.get(f"/panel/api/conversations/{conversation_id}").json()["conversation"]
    assert after["reply_window_open"] is False
    assert after["state"] == "human"


def test_template_retry_provider_failure_keeps_failed_state_and_next_retry_succeeds(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation(inbound_age=timedelta(minutes=5))
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()
    calls = _mock_send_template_sequence(
        monkeypatch,
        [
            RuntimeError("initial provider down"),
            RuntimeError("retry provider down"),
            "wamid.template.third",
        ],
    )
    variables = {"fecha": "28/12/2026", "hora": "10:00"}
    assert _send_template_request(client, conversation_id, variables, "template-fail-origin").status_code == 502
    row = _outbound_rows(conversation_id)[0]

    _forbid_free_text(monkeypatch)
    first_retry = _retry_request(client, conversation_id, row.id, "template-retry-fail-1")
    assert first_retry.status_code == 502
    assert first_retry.json() == {"detail": "message delivery failed"}
    row = _outbound_rows(conversation_id)[0]
    assert row.delivery_status == DeliveryStatus.FAILED
    assert row.delivery_error == "retry provider down"
    assert row.delivery_attempts == 2
    assert row.wamid is None
    assert row.delivered_at is None
    assert len(_audits("message.retry_requested", str(row.id))) == 1
    assert len(_audits("message.delivery_failed", str(row.id))) == 2
    assert _audits("message.delivery_sent", str(row.id)) == []

    second_retry = _retry_request(client, conversation_id, row.id, "template-retry-fail-2")
    assert second_retry.status_code == 200
    body = second_retry.json()["message"]
    assert body["delivery_status"] == "sent"
    assert body["delivery_attempts"] == 3
    assert len(calls) == 3
    assert [call["template_name"] for call in calls] == ["appointment_confirmation"] * 3
    assert [call["parameters"] for call in calls] == [["28/12/2026", "10:00"]] * 3
    assert len(_audits("message.retry_requested", str(row.id))) == 2
    assert len(_audits("message.delivery_failed", str(row.id))) == 2
    assert len(_audits("message.delivery_sent", str(row.id))) == 1


def test_template_retry_duplicate_request_id_does_not_resend(client, make_user, monkeypatch):
    conversation_id = _seed_conversation(inbound_age=timedelta(hours=25))
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()
    calls = _mock_send_template_sequence(
        monkeypatch, [RuntimeError("provider down"), "wamid.template.idempotent"]
    )
    variables = {"fecha": "28/12/2026", "hora": "10:00"}
    assert _send_template_request(client, conversation_id, variables, "template-idem-origin").status_code == 502
    row = _outbound_rows(conversation_id)[0]

    _forbid_free_text(monkeypatch)
    first = _retry_request(client, conversation_id, row.id, "template-retry-idem-1")
    duplicate = _retry_request(client, conversation_id, row.id, "template-retry-idem-1")

    assert first.status_code == duplicate.status_code == 200
    assert duplicate.json() == first.json()
    assert len(calls) == 2
    assert len(_outbound_rows(conversation_id)) == 1
    assert _outbound_rows(conversation_id)[0].delivery_attempts == 2
    assert len(_audits("message.retry_requested", str(row.id))) == 1
    assert len(_audits("message.delivery_sent", str(row.id))) == 1


@pytest.mark.parametrize(
    "case,payload,setup,detail",
    [
        (
            "template-not-object",
            {"template": "not-an-object"},
            "publish",
            "stored template message is malformed",
        ),
        (
            "missing-name",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "language": "es",
                    "variables": {"fecha": "28/12/2026", "hora": "10:00"},
                }
            },
            "publish",
            "stored template message is malformed",
        ),
        (
            "variables-not-object",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": [],
                }
            },
            "publish",
            "stored template message is malformed",
        ),
        (
            "unknown-event",
            {
                "template": {
                    "event": "not.in.catalog",
                    "name": "unknown_template",
                    "language": "es",
                    "variables": {},
                }
            },
            None,
            "unknown template",
        ),
        (
            "unpublished",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": {"fecha": "28/12/2026", "hora": "10:00"},
                }
            },
            None,
            f"{CONFIRMATION_EVENT} WhatsApp template is not published",
        ),
        (
            "unapproved",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": {"fecha": "28/12/2026", "hora": "10:00"},
                }
            },
            "unapproved",
            "WhatsApp template must be approved",
        ),
        (
            "missing-variable",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": {"fecha": "28/12/2026"},
                }
            },
            "publish",
            "missing template variable: hora",
        ),
        (
            "unknown-variable",
            {
                "template": {
                    "event": CONFIRMATION_EVENT,
                    "name": "appointment_confirmation",
                    "language": "es",
                    "variables": {
                        "fecha": "28/12/2026",
                        "hora": "10:00",
                        "extra": "x",
                    },
                }
            },
            "publish",
            "unknown template variable: extra",
        ),
    ],
)
def test_template_retry_rejects_unresolvable_template_without_free_text(
    client, make_user, monkeypatch, case, payload, setup, detail
):
    conversation_id = _seed_conversation(inbound_age=timedelta(minutes=5))
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        if setup == "publish":
            _publish_template(
                session,
                CONFIRMATION_EVENT,
                "Hola, tu visita es el {fecha} a las {hora}.",
                ["fecha", "hora"],
            )
        elif setup == "unapproved":
            _publish_template(
                session,
                CONFIRMATION_EVENT,
                "Hola, tu visita es el {fecha} a las {hora}.",
                ["fecha", "hora"],
                approved=True,
            )
            _publish_template(
                session,
                CONFIRMATION_EVENT,
                "Hola, visita {fecha} {hora}.",
                ["fecha", "hora"],
                approved=False,
            )
        failed = Message(
            conversation_id=conversation_id,
            author_id=operator_id,
            request_id=f"failed-{case}",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Hola, tu visita es el 28/12/2026 a las 10:00.",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="provider down",
            delivery_attempts=1,
            payload=payload,
        )
        session.add(failed)
        session.commit()
        failed_id = failed.id

    _forbid_free_text(monkeypatch)

    def forbidden_template(*args, **kwargs):
        raise AssertionError("unresolved template must not be sent")

    monkeypatch.setattr(notify, "send_template", forbidden_template)
    response = _retry_request(client, conversation_id, failed_id, f"retry-{case}")

    assert response.status_code == 422
    assert response.json() == {"detail": detail}
    rows = _outbound_rows(conversation_id)
    assert len(rows) == 1
    stored = rows[0]
    assert stored.id == failed_id
    assert stored.delivery_status == DeliveryStatus.FAILED
    assert stored.delivery_error == "provider down"
    assert stored.delivery_attempts == 1
    assert stored.wamid is None
    assert stored.delivered_at is None
    assert stored.payload == payload
    assert stored.text == "Hola, tu visita es el 28/12/2026 a las 10:00."
    assert _audits("message.retry_requested", str(failed_id)) == []
    assert _audits("message.delivery_sent", str(failed_id)) == []


def test_template_retry_with_approved_recipient_rejects_conversation_phone_mismatch(
    client, make_user, monkeypatch
):
    conversation_id = _seed_conversation(inbound_age=timedelta(minutes=5))
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        _publish_template(
            session,
            CONFIRMATION_EVENT,
            "Hola, tu visita es el {fecha} a las {hora}.",
            ["fecha", "hora"],
        )
        session.commit()

    calls = _mock_send_template(monkeypatch, error=RuntimeError("provider down"))
    variables = {"fecha": "28/12/2026", "hora": "10:00"}
    assert client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": variables,
            "request_id": "template-mismatch-origin",
        },
    ).status_code == 502
    row = _outbound_rows(conversation_id)[0]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        conversation.wa_phone = "+56999990001"
        session.commit()

    calls.clear()
    _forbid_free_text(monkeypatch)
    provider_calls = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: provider_calls.append((args, kwargs)) or "wamid.wrong",
    )
    with SessionLocal() as session:
        actor = session.get(User, operator_id)
        conversations.retry_operator_message(
            session,
            conversation_id,
            row.id,
            actor,
            "template-retry-mismatch",
            "failed",
            recipient="+56911110001",
        )

    assert calls == []
    assert provider_calls == []
    with SessionLocal() as session:
        stored = session.get(Message, row.id)
        assert stored.delivery_status == DeliveryStatus.FAILED
        assert stored.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
        assert stored.delivery_attempts == 1
