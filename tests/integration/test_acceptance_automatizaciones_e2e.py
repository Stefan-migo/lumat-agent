"""F7 T2/S2 — local E2E acceptance for Automatizaciones F0–F6.

Exercises the real local pipeline with every external provider mocked
(DeepSeek via ``mock_openai_chat``, Meta Graph via respx/``mock_meta_send``,
embeddings via the integration ``fake_embedder``) and no real sends:

- test 1 — panel setup, Meta template sync + register-local, signed WhatsApp
  webhook trigger, worker cycle, real sweep delivery, signed provider-status
  callback (F4) and panel operations + admin test-send (F5).
- test 2 — operator approved template outside the 24 h window and later
  inbound reopening the window with a free-text send (F6a), plus >=24 h
  inactivity reset keeping history/customer data/memory and closed-thread
  linking (F6b/S4).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationEvent,
    ConversationState,
    Customer,
    DomainEvent,
    Memory,
    MemoryType,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationAttempt,
    NotificationOperation,
    NotificationTemplateVersion,
)
from app.ops import sweep, worker
from app.services import memory as memory_service
from app.services import meta_templates, templates
from app.services.recipes import get_recipe
from tests.webhook_helpers import post_message, signature_for


@pytest.fixture
def make_user():
    """Create a panel user row directly (mirrors the functional conftest)."""

    def _make(username: str, password: str, role: str = "operador") -> int:
        from app.models import User, UserRole
        from app.services.users import hash_password

        with SessionLocal() as session:
            user = User(
                username=username,
                password_hash=hash_password(password),
                role=UserRole(role),
                active=True,
            )
            session.add(user)
            session.flush()
            user_id = user.id
            session.commit()
            return user_id

    return _make


def _instrument_meta_router(router) -> list[dict]:
    """Replace the mock_meta_send response with distinct, recorded wamids."""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        kind = body.get("type", "text")
        wamid = f"wamid.e2e.{kind}.{len(calls) + 1}"
        calls.append({"body": body, "wamid": wamid})
        return httpx.Response(
            200,
            json={"messaging_product": "whatsapp", "messages": [{"id": wamid}]},
        )

    router.routes[0].mock(side_effect=handler)
    return calls


def _meta_template(name: str, body: str) -> dict:
    return {
        "id": f"meta-{name}",
        "name": name,
        "status": "APPROVED",
        "language": "es",
        "category": "UTILITY",
        "components": [{"type": "BODY", "text": body}],
    }


def _statuses_payload(wamid: str, status: str, timestamp: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "statuses": [
                                {"id": wamid, "status": status, "timestamp": timestamp}
                            ]
                        },
                    }
                ]
            }
        ],
    }


def _login(client, username: str, password: str) -> None:
    """Sign the panel session with the throwaway test credentials."""
    resp = client.post("/panel/api/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"api login must succeed: {resp.status_code} {resp.text}"


def test_automation_delivery_e2e_f0_to_f5(
    client, make_user, mock_openai_chat, mock_meta_send, monkeypatch
):
    meta_calls = _instrument_meta_router(mock_meta_send)
    make_user("e2e-admin", "e2e-admin-pass", role="admin")
    _login(client, "e2e-admin", "e2e-admin-pass")

    # F1/F2 — admin installs the recipe with recipient + channel, then enables it.
    installed = client.post(
        "/panel/api/automation-installations",
        json={
            "recipe_id": "case_new_request",
            "parameters": {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111"],
            },
        },
    )
    assert installed.status_code == 201, installed.text
    installation_payload = installed.json()["installation"]
    assert installation_payload["enabled"] is False
    installation_id = installation_payload["id"]

    enabled = client.post(f"/panel/api/automation-installations/{installation_id}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["installation"]["enabled"] is True

    # F3 — Meta template sync (Graph mocked) + local approved registry row via panel.
    monkeypatch.setattr(
        meta_templates,
        "get_settings",
        lambda: SimpleNamespace(
            meta_waba_id="waba-e2e", meta_templates_access_token="token-e2e"
        ),
    )
    mock_meta_send.get(meta_templates.templates_url("waba-e2e")).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    _meta_template("case_new_request", "Solicitud {{1}} {{2}}")
                ]
            },
        )
    )
    synced = client.post("/panel/api/meta-templates/sync")
    assert synced.status_code == 200, synced.text
    synced_entry = next(
        entry
        for entry in synced.json()["templates"]
        if entry["name"] == "case_new_request"
    )
    assert synced_entry["missing"] is False
    assert synced_entry["status"] == "APPROVED"

    registered = client.post(
        "/panel/api/meta-templates/case_new_request/register-local"
    )
    assert registered.status_code == 200, registered.text
    template_payload = registered.json()["template"]
    assert template_payload["event"] == "case.new_request"
    assert template_payload["approved"] is True
    assert template_payload["content"] == "Solicitud {nombre} {telefono}"
    assert template_payload["required_variables"] == ["nombre", "telefono"]
    with SessionLocal() as session:
        template_row = session.scalar(
            select(NotificationTemplateVersion).where(
                NotificationTemplateVersion.event == "case.new_request"
            )
        )
        assert template_row is not None and template_row.approved is True
        assert (
            session.scalar(
                select(AuditLog).where(AuditLog.action == "meta_templates.synced")
            )
            is not None
        )

    # F2 — real signed WhatsApp webhook creates customer/conversation/case + event.
    inbound = post_message(
        client,
        "wamid.e2e.case.in",
        "hola, tengo un calefont que no calienta",
        sender="56977770001",
    )
    assert inbound.status_code == 200
    with SessionLocal() as session:
        case_event = session.scalar(
            select(DomainEvent).where(DomainEvent.event_type == "case.created")
        )
        assert case_event is not None
        case_event_id = case_event.id
        case_entity_id = case_event.entity_id
        assert (
            session.scalar(
                select(Customer).where(Customer.phone_e164 == "+56977770001")
            )
            is not None
        )

    processed = worker.run_cycle(owner="e2e-f7")
    assert processed >= 1
    with SessionLocal() as session:
        operation = session.scalar(select(NotificationOperation))
        assert operation is not None
        operation_id = operation.id
        assert operation.status == "pending"
        assert operation.recipient == "+56911111111"
        assert operation.channel == "whatsapp"
        assert operation.source_entity == "case"
        assert operation.source_id == case_entity_id
        assert operation.content == get_recipe("case_new_request").content
        completed_event = session.get(DomainEvent, case_event_id)
        assert completed_event.status == "completed"

    # F0/F2/F4 — real sweep delivers with Meta mocked and persists attempt + audits.
    delivered = sweep.run(limit=10)
    assert delivered == 1
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert operation.status == "sent"
        assert operation.attempts == 1
        assert operation.delivered_at is not None
        assert operation.error is None
        attempt = session.scalar(
            select(NotificationAttempt).where(
                NotificationAttempt.operation_id == operation_id
            )
        )
        assert attempt is not None
        assert attempt.status == "sent"
        assert attempt.external_id is not None
        wamid = attempt.external_id
        attempt_id = attempt.id
        assert (
            session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "notification.operation_sent",
                    AuditLog.entity_id == str(operation_id),
                )
            )
            is not None
        )

    template_call = meta_calls[-1]
    assert template_call["wamid"] == wamid
    assert template_call["body"]["type"] == "template"
    assert template_call["body"]["to"] == "+56911111111"
    assert template_call["body"]["template"]["name"] == "case_new_request"
    assert [
        param["text"]
        for param in template_call["body"]["template"]["components"][0]["parameters"]
    ] == ["sin nombre", "+56977770001"]

    # F4 — signed provider-status callback through the real webhook route.
    status_body = json.dumps(
        _statuses_payload(wamid, "delivered", "1723000060")
    ).encode()
    status_response = client.post(
        "/webhook/whatsapp",
        content=status_body,
        headers={"X-Hub-Signature-256": signature_for(status_body)},
    )
    assert status_response.status_code == 200
    expected_provider_at = datetime.fromtimestamp(1723000060, timezone.utc)
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        attempt = session.get(NotificationAttempt, attempt_id)
        assert attempt.provider_status == "delivered"
        assert operation.provider_status == "delivered"
        assert operation.provider_error is None
        assert attempt.provider_status_at == expected_provider_at
        assert operation.provider_status_at == expected_provider_at
        assert operation.status == "sent"
        assert attempt.status == "sent"
        provider_audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.provider_status"
            )
        )
        assert provider_audit is not None
        assert provider_audit.entity_id == str(operation_id)
        assert provider_audit.after["status"] == "delivered"
        assert provider_audit.after["attempt_id"] == attempt_id
        assert provider_audit.after["wamid"] == wamid

    # F5 — panel operations list exposes operation + attempt + provider fields.
    listed = client.get("/panel/api/notification-operations")
    assert listed.status_code == 200, listed.text
    row = next(
        item for item in listed.json()["operations"] if item["id"] == operation_id
    )
    assert row["status"] == "sent"
    assert row["attempts"] == 1
    assert row["provider_status"] == "delivered"
    assert row["provider_error"] is None
    assert row["provider_status_at"] is not None
    assert row["source_entity"] == "case"
    assert row["source_id"] == case_entity_id
    assert len(row["attempts_log"]) == 1
    attempt_row = row["attempts_log"][0]
    assert attempt_row["attempt_number"] == 1
    assert attempt_row["status"] == "sent"
    assert attempt_row["external_id"] == wamid
    assert attempt_row["provider_status"] == "delivered"

    # F5 — admin test-send with mocked provider returns the honest persisted state.
    # F8/S1: the recipient must be in the dedicated admin-managed allowlist.
    allowlist = client.put(
        "/panel/api/notification-operations/authorized-recipients",
        json={
            "recipients": [
                {
                    "name": "Equipo E2E",
                    "channel": "whatsapp",
                    "recipient": "+56 9 5555 0000",
                }
            ]
        },
    )
    assert allowlist.status_code == 200, allowlist.text
    assert allowlist.json()["recipients"] == [
        {
            "name": "Equipo E2E",
            "channel": "whatsapp",
            "recipient": "+56955550000",
        }
    ]
    test_send = client.post(
        "/panel/api/notification-operations/test",
        json={
            "channel": "whatsapp",
            "recipient": "+56 9 5555 0000",
            "message": " Prueba E2E ",
        },
    )
    assert test_send.status_code == 200, test_send.text
    test_payload = test_send.json()
    assert test_payload["ok"] is True
    test_operation = test_payload["operation"]
    assert test_operation["source_entity"] == "test"
    assert test_operation["channel"] == "whatsapp"
    assert test_operation["recipient"] == "+56955550000"
    assert test_operation["content"] == "Prueba E2E"
    assert test_operation["status"] == "sent"
    assert test_operation["attempts"] == 1
    assert test_operation["attempts_log"][0]["status"] == "sent"
    assert test_operation["attempts_log"][0]["external_id"] == meta_calls[-1]["wamid"]
    assert meta_calls[-1]["body"]["type"] == "text"
    assert meta_calls[-1]["body"]["to"] == "+56955550000"
    assert meta_calls[-1]["body"]["text"]["body"] == "Prueba E2E"
    with SessionLocal() as session:
        stored = session.get(NotificationOperation, test_operation["id"])
        assert stored is not None and stored.status == "sent"
        assert (
            session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "notification.test_send_requested",
                    AuditLog.entity_id == str(stored.id),
                )
            )
            is not None
        )
        assert (
            session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "notification.operation_sent",
                    AuditLog.entity_id == str(stored.id),
                )
            )
            is not None
        )


def test_operator_and_chat_continuity_e2e_f6(
    client, make_user, mock_openai_chat, mock_meta_send
):
    meta_calls = _instrument_meta_router(mock_meta_send)
    operator_id = make_user("e2e-oper", "e2e-oper-pass", role="operador")
    _login(client, "e2e-oper", "e2e-oper-pass")

    # F6a — real signed webhook creates the customer/conversation, then panel moves it to human.
    assert (
        post_message(
            client, "wamid.e2e.f6a.1", "hola", sender="56911110001"
        ).status_code
        == 200
    )
    with SessionLocal() as session:
        conversation = session.scalar(
            select(Conversation)
            .join(Customer, Customer.id == Conversation.customer_id)
            .where(Customer.phone_e164 == "+56911110001")
            .order_by(Conversation.id.desc())
        )
        assert conversation is not None
        conversation_id = conversation.id

    human = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "e2e-f6a-human"},
    )
    assert human.status_code == 200, human.text
    assert human.json()["conversation"]["state"] == "human"
    assert human.json()["conversation"]["responsible_id"] == operator_id

    old_inbound = datetime.now(timezone.utc) - timedelta(hours=25)
    with SessionLocal() as session:
        for message in session.scalars(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.direction == MessageDirection.INBOUND,
            )
        ):
            message.created_at = old_inbound
        session.commit()
    thread = client.get(f"/panel/api/conversations/{conversation_id}")
    assert thread.status_code == 200
    assert thread.json()["conversation"]["reply_window_open"] is False

    with SessionLocal() as session:
        templates.publish(
            session,
            event="appointment.confirmation",
            channel="whatsapp",
            locale="es",
            content="Hola, tu visita es el {fecha} a las {hora}.",
            required_variables=["fecha", "hora"],
            approved=True,
            actor="e2e-oper",
            smtp_allowed=True,
        )
        session.commit()

    listed_templates = client.get(
        f"/panel/api/conversations/{conversation_id}/templates"
    )
    assert listed_templates.status_code == 200, listed_templates.text
    assert [
        template["event"] for template in listed_templates.json()["templates"]
    ] == ["appointment.confirmation"]

    template_send = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": "appointment.confirmation",
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "e2e-f6a-template-1",
        },
    )
    assert template_send.status_code == 200, template_send.text
    template_payload = template_send.json()
    assert template_payload["ok"] is True
    sent_message = template_payload["message"]
    assert sent_message["direction"] == "outbound"
    assert sent_message["text"] == "Hola, tu visita es el 28/12/2026 a las 10:00."
    assert sent_message["delivery_status"] == "sent"
    template_wamid = meta_calls[-1]["wamid"]
    assert meta_calls[-1]["body"]["type"] == "template"
    assert meta_calls[-1]["body"]["to"] == "+56911110001"
    assert meta_calls[-1]["body"]["template"]["name"] == "appointment_confirmation"
    assert [
        param["text"]
        for param in meta_calls[-1]["body"]["template"]["components"][0]["parameters"]
    ] == ["28/12/2026", "10:00"]
    with SessionLocal() as session:
        stored_message = session.get(Message, sent_message["id"])
        assert stored_message is not None
        assert stored_message.wamid == template_wamid
        assert stored_message.author_id == operator_id
        assert stored_message.request_id == "e2e-f6a-template-1"
        assert stored_message.delivery_status.value == "sent"
        requested = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "message.send_requested",
                AuditLog.entity_id == str(stored_message.id),
            )
        )
        assert requested is not None and requested.actor == "e2e-oper"
        sent_audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "message.delivery_sent",
                AuditLog.entity_id == str(stored_message.id),
            )
        )
        assert sent_audit is not None and sent_audit.actor == "e2e-oper"
        assert sent_audit.after["wamid"] == template_wamid
        assert sent_audit.after["cause"] == "template"

    after_template = client.get(f"/panel/api/conversations/{conversation_id}")
    assert after_template.json()["conversation"]["reply_window_open"] is False
    assert after_template.json()["conversation"]["state"] == "human"

    # F6a — a later signed inbound reopens the window; a free-text send succeeds.
    assert (
        post_message(
            client, "wamid.e2e.f6a.2", "gracias, confirmo", sender="56911110001"
        ).status_code
        == 200
    )
    reopened = client.get(f"/panel/api/conversations/{conversation_id}")
    assert reopened.status_code == 200
    assert reopened.json()["conversation"]["reply_window_open"] is True
    free_send = client.post(
        f"/panel/api/conversations/{conversation_id}/messages",
        json={"text": "Perfecto, te esperamos.", "request_id": "e2e-f6a-free-1"},
    )
    assert free_send.status_code == 200, free_send.text
    free_payload = free_send.json()
    assert free_payload["ok"] is True
    free_message = free_payload["message"]
    assert free_message["direction"] == "outbound"
    assert free_message["text"] == "Perfecto, te esperamos."
    assert free_message["delivery_status"] == "sent"
    free_wamid = meta_calls[-1]["wamid"]
    assert meta_calls[-1]["body"]["type"] == "text"
    assert meta_calls[-1]["body"]["to"] == "+56911110001"
    assert meta_calls[-1]["body"]["text"]["body"] == "Perfecto, te esperamos."
    with SessionLocal() as session:
        stored_free = session.get(Message, free_message["id"])
        assert stored_free is not None and stored_free.wamid == free_wamid
        assert (
            session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "message.delivery_sent",
                    AuditLog.entity_id == str(stored_free.id),
                )
            )
            is not None
        )

    # F6b — >=24 h inactivity resets the bot flow, keeping history/customer data/memory.
    f6b_phone = "+56911110002"
    assert (
        post_message(client, "wamid.e2e.f6b.1", "hola", sender="56911110002").status_code
        == 200
    )
    old_activity = datetime.now(timezone.utc) - timedelta(hours=25)
    captured = {
        "name": "Ana Pérez",
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "_skipped": ["email"],
        "_pending": ["address"],
    }
    with SessionLocal() as session:
        customer_b = session.scalar(
            select(Customer).where(Customer.phone_e164 == f6b_phone)
        )
        conversation_b = session.scalar(
            select(Conversation)
            .where(Conversation.customer_id == customer_b.id)
            .order_by(Conversation.id.desc())
        )
        assert conversation_b.state == ConversationState.BOT
        conversation_b_id = conversation_b.id
        conversation_b.captured_data = captured
        conversation_b.turn_count = 3
        customer_b.name = "Ana Pérez"
        customer_b_id = customer_b.id
        for message in session.scalars(
            select(Message).where(Message.conversation_id == conversation_b_id)
        ):
            message.created_at = old_activity
        memory_service.upsert(
            session,
            scope="customer",
            entity_id=str(customer_b_id),
            topic_key="customer_memo",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="customer_memo",
            contenido="Cliente prefiere atención en la tarde.",
        )
        session.commit()
        history_ids = list(
            session.scalars(
                select(Message.id)
                .where(Message.conversation_id == conversation_b_id)
                .order_by(Message.id)
            )
        )
        previous_max_id = max(history_ids)

    assert (
        post_message(client, "wamid.e2e.f6b.2", "hola", sender="56911110002").status_code
        == 200
    )
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_b_id)
        assert conversation.turn_count == 1
        assert conversation.captured_data == {
            "name": "Ana Pérez",
            "failure": "no enciende",
            "equipment": "calefont",
            "comuna": "Ñuñoa",
            "_skipped": ["email"],
        }
        assert "_pending" not in conversation.captured_data
        reset_event = session.scalar(
            select(ConversationEvent).where(
                ConversationEvent.conversation_id == conversation_b_id,
                ConversationEvent.event == "inactivity_reset",
            )
        )
        assert reset_event is not None
        assert "inactivity" in (reset_event.cause or "")
        preserved_customer = session.get(Customer, customer_b_id)
        assert preserved_customer.name == "Ana Pérez"
        assert preserved_customer.phone_e164 == f6b_phone
        for message_id in history_ids:
            assert session.get(Message, message_id) is not None
        memo = session.scalar(
            select(Memory).where(
                Memory.scope == "customer",
                Memory.entity_id == str(customer_b_id),
                Memory.tipo == MemoryType.CUSTOMER_MEMO,
            )
        )
        assert memo is not None and "tarde" in memo.contenido
        outbound_after = session.scalar(
            select(Message).where(
                Message.conversation_id == conversation_b_id,
                Message.direction == MessageDirection.OUTBOUND,
                Message.id > previous_max_id,
            )
        )
        assert outbound_after is not None

    # Optional F6b/S4 — a closed thread opens a new linked conversation untouched.
    closed_phone = "+56911110003"
    with SessionLocal() as session:
        closed_customer = Customer(phone_e164=closed_phone, name="Cerrado")
        session.add(closed_customer)
        session.flush()
        closed = Conversation(
            customer_id=closed_customer.id,
            wa_phone=closed_phone,
            state=ConversationState.CLOSED,
            closed_at=datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc),
            summary="Resumen previo",
        )
        session.add(closed)
        session.flush()
        closed_id = closed.id
        closed_customer_id = closed_customer.id
        session.add(
            Message(
                wamid="wamid.e2e.closed.old",
                conversation_id=closed.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="mensaje antiguo",
                status=MessageStatus.RECEIVED,
                created_at=datetime(2026, 1, 2, 11, 0, tzinfo=timezone.utc),
            )
        )
        session.commit()

    assert (
        post_message(
            client, "wamid.e2e.f6.closed-new", "hola de nuevo", sender="56911110003"
        ).status_code
        == 200
    )
    with SessionLocal() as session:
        old = session.get(Conversation, closed_id)
        assert old.state == ConversationState.CLOSED
        assert old.summary == "Resumen previo"
        new = session.scalar(
            select(Conversation).where(
                Conversation.customer_id == closed_customer_id,
                Conversation.id != closed_id,
            )
        )
        assert new is not None
        assert new.previous_conversation_id == closed_id
        assert new.state == ConversationState.BOT
        old_message = session.scalar(
            select(Message).where(Message.wamid == "wamid.e2e.closed.old")
        )
        assert old_message is not None and old_message.text == "mensaje antiguo"
