"""Regressions found by the independent verifier for ISSUES-F3 (S3, S5).

- S5: the dashboard urgent total, the emergency queue list and the emergency queue
  counter must agree for a pending emergency living in a closed conversation.
- S3: a team actor literally named `customer_reply` can never produce the legacy
  customer-receipt marker, so a first team acknowledgement stays immutable.
"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, Case, Conversation, ConversationState, Customer


def _seed(conv_state=ConversationState.HUMAN, phone="+56990000111"):
    with SessionLocal() as s:
        customer = Customer(phone_e164=phone, name="Regression")
        s.add(customer)
        s.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=phone, state=conv_state)
        s.add(conversation)
        s.flush()
        case = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            service="calefont",
            summary="x",
            status="abierto",
            emergency=True,
            escalated_at=datetime.now(timezone.utc),
        )
        s.add(case)
        s.flush()
        ids = case.id, conversation.id
        s.commit()
        return ids


def _login(client, username, password):
    assert (
        client.post(
            "/panel/api/login", json={"username": username, "password": password}, follow_redirects=False
        ).status_code
        == 200
    )


def test_closed_conversation_pending_emergency_counts_consistent(client, make_user):
    _case_id, _conv_id = _seed(ConversationState.CLOSED)
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    dashboard = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    listing = client.get("/panel/api/conversations?emergency=true").json()

    assert dashboard["urgent_cases_total"] == len(listing["items"]) == 1
    assert listing["counts"]["emergency"] == 1


def test_user_named_customer_reply_cannot_impersonate_the_customer_marker(client, make_user):
    case_id, _ = _seed()
    make_user("boss", "boss-pass", role="admin")
    make_user("oper", "oper-pass", role="operador")
    _login(client, "boss", "boss-pass")
    created = client.post(
        "/panel/api/users",
        json={"username": "customer_reply", "password": "pass-1234", "role": "operador"},
    )
    assert created.status_code == 201
    client.post("/panel/api/logout")
    _login(client, "customer_reply", "pass-1234")

    refused = client.post(f"/panel/api/cases/{case_id}/ack")
    assert refused.status_code == 422

    client.post("/panel/api/logout")
    _login(client, "oper", "oper-pass")
    first = client.post(f"/panel/api/cases/{case_id}/ack").json()
    assert first["acknowledged"] is True
    assert first["case"]["ack_by"] == "oper"
    first_at = first["case"]["acknowledged_at"]

    second = client.post(f"/panel/api/cases/{case_id}/ack").json()
    assert second["acknowledged"] is False
    assert second["case"]["ack_by"] == "oper"
    assert second["case"]["acknowledged_at"] == first_at
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "case.acknowledged", AuditLog.entity_id == str(case_id)
            )
        ).all()
        assert len(audits) == 1


def test_locked_detail_redacts_conversational_content_until_acknowledged(client, make_user):
    case_id, conv_id = _seed()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        conversation.summary = "El cliente contó un problema privado"
        conversation.captured_data = {"address": "Calle Privada 123", "problem": "detalle"}
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")

    locked = client.get(f"/panel/api/conversations/{conv_id}").json()
    assert locked["content_locked"] is True
    assert locked["messages"] == []
    conversation = locked["conversation"]
    assert conversation["summary"] is None
    assert conversation["captured_data"] is None
    assert conversation["wa_phone"] is None
    assert conversation["customer"] == {"id": conversation["customer"]["id"], "name": "Regression"}
    assert locked["pending_emergencies"][0]["summary"] == "x"

    acked = client.post(f"/panel/api/cases/{case_id}/ack").json()
    assert acked["acknowledged"] is True
    unlocked = client.get(f"/panel/api/conversations/{conv_id}").json()
    assert unlocked["content_locked"] is False
    assert unlocked["conversation"]["summary"] == "El cliente contó un problema privado"
    assert unlocked["conversation"]["captured_data"]["address"] == "Calle Privada 123"
