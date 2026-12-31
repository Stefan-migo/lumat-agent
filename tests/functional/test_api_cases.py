"""Panel JSON API cases (B3/T3.2; PDW-API, PDW-API-3, PDW-AUTH-1, D1, D4, D8).

Thin JSON wrappers over `app/services/cases.py` + `app/services/notify.py`:

- GET  /cases            -> {"cases": [...], "users": [{id,username}]}
                           open cases (escalated first) with the customer
                           embedded per case (D8 — no /users, no GET /cases/{id})
- POST /cases/{id}/update -> {"ok", "case"} (AP-5 status + nullable
                           responsible, audited with the actor)
- POST /cases/{id}/ack   -> {"ok", "case"} (EM-4 emergency ack, audited)

No new business logic; audits preserved (SH-5). All errors JSON
{"detail": ...} (PDW-API-3): 401 from the JSON-401 dep (D4, PDW-AUTH-1), 404
for a missing case. No redirects, no CORS (D1).
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event, select

from app.db import SessionLocal, engine  # noqa: E402
from app.chat.state import ConversationState as ChatConversationState  # noqa: E402
from app.errors import ErrorCode  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    CustomerState,
    DomainEvent,
    Message,
    MessageDirection,
    MessageType,
    User,
    UserRole,
)
from app.services import cases as cases_service  # noqa: E402
from app.services import notify  # noqa: E402
from app.services import users as users_service  # noqa: E402
from app.services.cases import create_handoff_case  # noqa: E402


def _seed_case(
    *,
    phone: str = "+56911112222",
    name: str = "Ana Martínez",
    emergency: bool = False,
    status: str = "escalado",
    escalated_at: datetime | None = None,
) -> int:
    """Create a customer + conversation + case (with one message)."""
    if escalated_at is None and status == "escalado":
        escalated_at = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name=name, state=CustomerState.AGENDADO)
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=phone, state=ConversationState.HUMAN
        )
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="calefont no enciende",
            )
        )
        case = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            service="calefont",
            status=status,
            summary="needs a technician",
            emergency=emergency,
            escalated_at=escalated_at,
        )
        session.add(case)
        session.flush()
        case_id = case.id
        session.commit()
        return case_id


def _login(client, username: str = "oper", password: str = "oper-pass") -> None:
    resp = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 200, f"api login must succeed: {resp.status_code} {resp.text}"


def _case_row(case_id: int) -> Case:
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case is not None
        return case


# ---------------------------------------------------------------------------
# PDW-AUTH-1 — unauthenticated: 401 JSON, no redirect (all three endpoints)
# ---------------------------------------------------------------------------


def test_cases_endpoints_require_login_401_json(client):
    """No session -> every cases endpoint answers 401 JSON, never a 302."""
    for method, path in [
        ("get", "/panel/api/cases"),
        ("post", "/panel/api/cases/1/update"),
        ("post", "/panel/api/cases/1/ack"),
    ]:
        resp = getattr(client, method)(path, follow_redirects=False)
        assert resp.status_code == 401, f"{method.upper()} {path} must be 401"
        assert "location" not in resp.headers, f"{path} must not redirect (PDW-AUTH-1)"
        assert resp.headers["content-type"].startswith("application/json"), (
            f"{path} error must be JSON (PDW-API-3)"
        )
        assert resp.json() == {"detail": "unauthorized"}
        assert "access-control-allow-origin" not in resp.headers, "no CORS (D1)"


# ---------------------------------------------------------------------------
# PDW-API — GET /cases: open cases escalated first, users embedded (D8)
# ---------------------------------------------------------------------------


def test_cases_list_returns_open_cases_with_embedded_customer_and_users(client, make_user):
    _seed_case(name="Ana Martínez", phone="+56911112222", status="escalado")
    _seed_case(name="Pedro Soto", phone="+56933334444", status="pendiente")
    make_user("oper", "oper-pass", role="operador")
    make_user("other", "other-pass", role="operador")
    admin_id = make_user("boss", "boss-pass", role="admin")
    _login(client)

    resp = client.get("/panel/api/cases", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"cases", "users"}
    # users embedded from the User table ({id, username} — D8, no /users endpoint)
    usernames = {u["username"] for u in body["users"]}
    assert usernames == {"oper", "other", "boss"}
    user_ids = [u["id"] for u in body["users"]]
    assert all(isinstance(i, int) for i in user_ids)
    assert admin_id in user_ids
    # open cases only, escalated first (escalado before pendiente)
    cases = body["cases"]
    assert len(cases) == 2
    assert cases[0]["status"] == "escalado"
    assert cases[1]["status"] == "pendiente"
    # customer embedded (D8) via to_customer_dict
    first = cases[0]
    assert first["customer"]["name"] in {"Ana Martínez", "Pedro Soto"}
    assert first["customer"]["phone_e164"].startswith("+569")
    assert first["customer"]["state"] == "agendado"
    # case serializer: snake_case service keys, ISO-8601, no ORM leak
    datetime.fromisoformat(first["created_at"])
    assert not first.get("escalated_at") or datetime.fromisoformat(first["escalated_at"])
    assert first["summary"] == "needs a technician"


def test_cases_list_skips_closed_cases(client, make_user):
    """closed_at set -> case excluded from the open list (HH-4)."""
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56955556666", name="Closed Client")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone="+56955556666")
        session.add(conversation)
        session.flush()
        session.add(
            Case(
                conversation_id=conversation.id,
                customer_id=customer.id,
                status="finalizado",
                summary="closed one",
                closed_at=datetime.now(timezone.utc),
            )
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/cases", follow_redirects=False)

    assert resp.status_code == 200
    assert resp.json()["cases"] == [], "closed case must not appear (HH-4)"


def test_case_update_closes_case_and_removes_it_from_open_list(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(f"/panel/api/cases/{case_id}/update", json={"status": "cerrado"})

    assert response.status_code == 200
    assert _case_row(case_id).closed_at is not None
    cases = client.get("/panel/api/cases").json()["cases"]
    assert all(case["id"] != case_id for case in cases)


def test_case_update_reopening_clears_close_time_and_restores_case(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    closed = client.post(f"/panel/api/cases/{case_id}/update", json={"status": "cerrado"})
    assert closed.status_code == 200
    closed_at = _case_row(case_id).closed_at
    assert closed_at is not None
    with SessionLocal() as session:
        customer_id = session.get(Case, case_id).customer_id
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO

    request_id = f"reopen-{uuid4().hex}"
    unconfirmed = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "abierto", "request_id": request_id},
    )

    assert unconfirmed.status_code == 409, unconfirmed.text
    assert unconfirmed.json()["detail"]["code"] == "new_cycle_confirmation_required"
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "cerrado"
        assert case.closed_at is not None
        assert len(session.scalars(select(Case).where(Case.customer_id == customer_id)).all()) == 1
        assert session.get(Customer, customer_id).state is CustomerState.FINALIZADO
        success_audits = [
            entry
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action == "case.updated")
            ).all()
            if (entry.after or {}).get("request")
        ]
        assert success_audits == []

    reopened = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "abierto", "request_id": request_id, "confirm_new_cycle": True},
    )

    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["case"]["id"] == case_id
    reopened_row = _case_row(case_id)
    assert reopened_row.status == "abierto"
    assert reopened_row.closed_at is None
    with SessionLocal() as session:
        cases_for_customer = session.scalars(
            select(Case).where(Case.customer_id == customer_id)
        ).all()
        assert [case.id for case in cases_for_customer] == [case_id]
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
    cases = client.get("/panel/api/cases").json()["cases"]
    assert any(case["id"] == case_id for case in cases)


def test_acknowledged_emergency_is_excluded_from_dashboard_urgent_cases(client, make_user):
    case_id = _seed_case(status="escalado", emergency=True)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    before = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert any(case["id"] == case_id for case in before["urgent_cases"])

    acked = client.post(f"/panel/api/cases/{case_id}/ack")
    assert acked.status_code == 200

    after = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert all(case["id"] != case_id for case in after["urgent_cases"])


def test_closed_case_is_excluded_from_dashboard_urgent_cases(client, make_user):
    case_id = _seed_case(status="escalado", emergency=True)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    response = client.post(f"/panel/api/cases/{case_id}/update", json={"status": "cancelado"})
    assert response.status_code == 200

    dashboard = client.get("/panel/api/dashboard/today?timezone=America/Santiago")

    assert dashboard.status_code == 200
    assert all(case["id"] != case_id for case in dashboard.json()["urgent_cases"])


def test_reescalating_closed_case_restores_it_to_open_list(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    closed = client.post(f"/panel/api/cases/{case_id}/update", json={"status": "cerrado"})
    assert closed.status_code == 200

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        state = ChatConversationState.from_db(session, case.conversation_id)
        reescalated = create_handoff_case(
            session, state, summary_text="The issue returned", reason="repeat_issue"
        )
        session.commit()
        assert reescalated.id == case_id
        assert reescalated.status == "escalado"
        assert reescalated.closed_at is None

    cases = client.get("/panel/api/cases").json()["cases"]
    assert any(case["id"] == case_id for case in cases)


def test_open_status_remains_listed_when_close_timestamp_is_set(client, make_user):
    case_id = _seed_case(status="escalado")
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        case.closed_at = datetime.now(timezone.utc)
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    cases = client.get("/panel/api/cases").json()["cases"]

    assert any(case["id"] == case_id for case in cases)


def test_manual_case_creation_returns_and_lists_open_case(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56988887777", name="Walk-in")
        session.add(customer)
        session.commit()
        customer_id = customer.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        "/panel/api/cases",
        json={"customer_id": customer_id, "service": "calefont", "summary": "No enciende"},
    )

    assert response.status_code == 200
    case_data = response.json()["case"]
    assert case_data["conversation_id"] is None
    assert case_data["service"] == "calefont"
    listed = client.get("/panel/api/cases").json()["cases"]
    assert any(item["id"] == case_data["id"] for item in listed)


def test_cases_list_orders_by_escalated_at_within_same_status(client, make_user):
    """Among escalated cases, the newest escalation comes first."""
    def _mk(name):
        with SessionLocal() as session:
            customer = Customer(phone_e164=f"+5697{name}", name=name)
            session.add(customer)
            session.flush()
            conversation = Conversation(customer_id=customer.id, wa_phone=f"+5697{name}")
            session.add(conversation)
            session.flush()
            case = Case(
                conversation_id=conversation.id,
                customer_id=customer.id,
                status="escalado",
                escalated_at=datetime.now(timezone.utc),
            )
            session.add(case)
            session.flush()
            cid = case.id
            session.commit()
        return cid

    older = _mk("older")
    with SessionLocal() as session:
        case = session.get(Case, older)
        case.escalated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        session.commit()
    newer = _mk("newer")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/cases", follow_redirects=False)

    assert resp.status_code == 200
    ids = [c["id"] for c in resp.json()["cases"]]
    assert ids == [newer, older], "newest escalation must come first"


# ---------------------------------------------------------------------------
# PDW-API — POST /cases/{id}/update (AP-5, nullable responsible, audited)
# ---------------------------------------------------------------------------


def test_case_update_changes_status_and_responsible_audited(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    with SessionLocal() as session:
        resp_user = User(username="boss", password_hash="x", role=UserRole.ADMIN, active=True)
        session.add(resp_user)
        session.flush()
        responsible_id = resp_user.id
        session.commit()
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "abierto", "responsible_id": responsible_id},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"ok", "case"}
    assert body["ok"] is True
    assert body["case"]["id"] == case_id
    assert body["case"]["status"] == "abierto"
    assert body["case"]["responsible_id"] == responsible_id
    # persisted + audited (AP-5, SH-5)
    assert _case_row(case_id).status == "abierto"
    assert _case_row(case_id).responsible_id == responsible_id
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.updated")
        )
    assert audit is not None
    assert audit.actor == "oper"
    assert audit.before == {"status": "escalado", "responsible_id": None, "amount": None}
    assert audit.after == {"status": "abierto", "responsible_id": responsible_id, "amount": None}


def test_case_update_clears_responsible_with_null(client, make_user):
    """responsible_id:null explicitly clears the assignment (service sentinel)."""
    case_id = _seed_case(status="escalado")
    with SessionLocal() as session:
        user = User(username="oldassign", password_hash="x", role=UserRole.OPERADOR, active=True)
        session.add(user)
        session.flush()
        case = session.get(Case, case_id)
        case.responsible_id = user.id
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "pendiente", "responsible_id": None},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    assert resp.json()["case"]["responsible_id"] is None
    assert _case_row(case_id).responsible_id is None, "null must clear assignment"
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.updated")
        )
    assert audit is not None
    assert audit.before["responsible_id"] is not None
    assert audit.after["responsible_id"] is None


def test_case_update_keeps_fields_when_omitted(client, make_user):
    """No status/responsible in body -> fields unchanged, still audited."""
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    case = resp.json()["case"]
    assert case["status"] == "escalado"
    assert case["responsible_id"] is None
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.updated")
        )
    assert audit is not None, "update without edits still audited (AP-5)"


def test_case_amount_round_trips_keeps_when_omitted_and_clears_with_null(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    updated = client.post(f"/panel/api/cases/{case_id}/update", json={"amount": 125000})
    assert updated.status_code == 200
    assert updated.json()["case"]["amount"] == 125000
    assert any(row["id"] == case_id and row["amount"] == 125000
               for row in client.get("/panel/api/cases").json()["cases"])
    case_row = _case_row(case_id)
    assert case_row.amount == 125000
    history = client.get(f"/panel/api/clients/{case_row.customer_id}").json()["history"]["cases"]
    assert next(row for row in history if row["id"] == case_id)["amount"] == 125000

    kept = client.post(f"/panel/api/cases/{case_id}/update", json={})
    assert kept.status_code == 200
    assert kept.json()["case"]["amount"] == 125000

    cleared = client.post(f"/panel/api/cases/{case_id}/update", json={"amount": None})
    assert cleared.status_code == 200
    assert cleared.json()["case"]["amount"] is None
    with SessionLocal() as session:
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "case.updated").order_by(AuditLog.id.desc()))
    assert audit is not None
    assert audit.actor == "oper"
    assert audit.before["amount"] == 125000
    assert audit.after["amount"] is None


def test_case_amount_serializes_large_clp_integer_exactly(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        f"/panel/api/cases/{case_id}/update", json={"amount": 9_999_999_999}
    )

    assert response.status_code == 200
    assert response.json()["case"]["amount"] == 9_999_999_999
    assert _case_row(case_id).amount == 9_999_999_999


def test_amount_only_updates_publish_events_with_each_new_amount(client, make_user):
    status = f"amount-event-test-{uuid4().hex}"
    case_id = _seed_case(status=status)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    first = client.post(f"/panel/api/cases/{case_id}/update", json={"amount": 125000})
    second = client.post(f"/panel/api/cases/{case_id}/update", json={"amount": 200000})
    assert first.status_code == second.status_code == 200

    with SessionLocal() as session:
        events = session.scalars(
            select(DomainEvent)
            .where(
                DomainEvent.event_type == "case.updated",
                DomainEvent.entity_id == str(case_id),
                DomainEvent.dedupe_key.contains(status),
            )
            .order_by(DomainEvent.id)
        ).all()
    assert len(events) == 2
    assert events[0].payload["amount"] == 125000
    assert events[1].payload["amount"] == 200000


def test_case_update_missing_404_json(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/cases/999999/update",
        json={"status": "en_atencion"},
        follow_redirects=False,
    )

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "case not found"}


# ---------------------------------------------------------------------------
# PDW-API — POST /cases/{id}/ack (EM-4 emergency ack, audited)
# ---------------------------------------------------------------------------


def test_case_ack_emergency_records_ack_and_audits(client, make_user):
    case_id = _seed_case(emergency=True, status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"ok", "acknowledged", "case"}
    assert body["ok"] is True
    assert body["acknowledged"] is True
    assert body["case"]["id"] == case_id
    assert body["case"]["acknowledged_at"] is not None
    assert body["case"]["ack_by"] == "oper"
    # persisted + audited (EM-4, SH-5)
    assert _case_row(case_id).acknowledged_at is not None
    assert _case_row(case_id).ack_by == "oper"
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        )
    assert audit is not None
    assert audit.actor == "oper"
    assert audit.after["channel"] == "panel"


def test_case_ack_non_emergency_is_noop(client, make_user):
    """ack on a non-emergency case: 200 ok, but nothing acked/audited."""
    case_id = _seed_case(emergency=False, status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert body["acknowledged"] is False
    assert body["case"]["acknowledged_at"] is None
    assert body["case"]["ack_by"] is None
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        )
    assert audit is None, "non-emergency ack must not be audited"


@pytest.mark.parametrize(
    "role,username,password",
    [("admin", "boss", "boss-pass"), ("operador", "oper", "oper-pass")],
)
def test_case_ack_by_admin_and_operador_clears_indicators_and_unlocks_content(
    client, make_user, role, username, password
):
    case_id = _seed_case(emergency=True, status="escalado")
    conversation_id = _case_row(case_id).conversation_id
    make_user(username, password, role=role)
    _login(client, username, password)

    response = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert response.status_code == 200
    body = response.json()
    assert body["acknowledged"] is True
    assert body["case"]["ack_by"] == username
    assert body["case"]["acknowledged_at"] is not None
    row = _case_row(case_id)
    assert row.ack_by == username
    assert row.acknowledged_at is not None
    dashboard = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert dashboard["urgent_cases_total"] == 0
    assert all(item["id"] != case_id for item in dashboard["urgent_cases"])
    listing = client.get("/panel/api/conversations").json()
    assert listing["counts"]["emergency"] == 0
    detail = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert detail["pending_emergencies"] == []
    assert detail["content_locked"] is False


def test_case_ack_requires_operator_role(client, make_user):
    case_id = _seed_case(emergency=True, status="escalado")
    make_user("tech", "tech-pass", role="tecnico")
    _login(client, "tech", "tech-pass")

    response = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert response.status_code == 403
    assert response.json() == {"detail": "panel role required"}
    row = _case_row(case_id)
    assert row.acknowledged_at is None
    assert row.ack_by is None
    with SessionLocal() as session:
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        ) is None


def test_case_ack_duplicate_keeps_first_identity_and_time(client, make_user):
    case_id = _seed_case(emergency=True, status="escalado")
    make_user("oper", "oper-pass", role="operador")
    make_user("boss", "boss-pass", role="admin")
    _login(client)
    first = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)
    assert first.status_code == 200
    first_case = first.json()["case"]
    assert first.json()["acknowledged"] is True
    assert first_case["ack_by"] == "oper"
    first_ack_at = first_case["acknowledged_at"]
    assert first_ack_at is not None

    client.post("/panel/api/logout")
    _login(client, "boss", "boss-pass")
    second = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert second.status_code == 200
    second_body = second.json()
    assert second_body["acknowledged"] is False
    assert second_body["case"]["ack_by"] == "oper"
    assert second_body["case"]["acknowledged_at"] == first_ack_at
    row = _case_row(case_id)
    assert row.ack_by == "oper"
    assert row.acknowledged_at.isoformat() == first_ack_at
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        ).all()
    assert len(audits) == 1
    assert audits[0].actor == "oper"


@pytest.mark.parametrize("status", ["cerrado", "finalizado", "cancelado"])
def test_case_ack_closed_or_cancelled_is_noop_and_never_urgent(
    client, make_user, status
):
    case_id = _seed_case(
        emergency=True, status=status, escalated_at=datetime.now(timezone.utc)
    )
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    before = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert before["urgent_cases_total"] == 0
    response = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert response.status_code == 200
    assert response.json()["acknowledged"] is False
    assert response.json()["case"]["acknowledged_at"] is None
    assert response.json()["case"]["ack_by"] is None
    after = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert after["urgent_cases_total"] == 0
    assert after["urgent_cases"] == []
    with SessionLocal() as session:
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        ) is None


def test_legacy_customer_reply_emergency_is_not_pending_but_team_can_claim(
    client, make_user
):
    case_id = _seed_case(emergency=True, status="escalado")
    legacy_ack_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        row = session.get(Case, case_id)
        row.acknowledged_at = legacy_ack_at
        row.ack_by = "customer_reply"
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    dashboard = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert dashboard["urgent_cases_total"] == 0
    listing = client.get("/panel/api/conversations").json()
    assert listing["counts"]["emergency"] == 0
    conversation_id = _case_row(case_id).conversation_id
    detail = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert detail["pending_emergencies"] == []
    assert detail["content_locked"] is False

    claimed = client.post(f"/panel/api/cases/{case_id}/ack", follow_redirects=False)

    assert claimed.status_code == 200
    assert claimed.json()["acknowledged"] is True
    assert claimed.json()["case"]["ack_by"] == "oper"
    assert claimed.json()["case"]["acknowledged_at"] != legacy_ack_at.isoformat()
    row = _case_row(case_id)
    assert row.ack_by == "oper"
    assert row.acknowledged_at > legacy_ack_at
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.acknowledged")
        )
    assert audit is not None
    assert audit.actor == "oper"


def test_customer_reply_receipt_keeps_emergency_pending_and_audits_without_content(
    client, make_user
):
    case_id = _seed_case(emergency=True, status="escalado")
    conversation_id = _case_row(case_id).conversation_id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    with SessionLocal() as session:
        recorded = notify.record_customer_receipt_if_ack(
            session, conversation_id, "ok gracias"
        )
        session.commit()

    assert recorded is True
    row = _case_row(case_id)
    assert row.acknowledged_at is None
    assert row.ack_by is None
    dashboard = client.get("/panel/api/dashboard/today?timezone=America/Santiago").json()
    assert dashboard["urgent_cases_total"] == 1
    assert [item["id"] for item in dashboard["urgent_cases"]] == [case_id]
    listing = client.get("/panel/api/conversations").json()
    assert listing["counts"]["emergency"] == 1
    emergency_rows = client.get("/panel/api/conversations?emergency=true").json()
    assert [row["id"] for row in emergency_rows["items"]] == [conversation_id]
    detail = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert detail["content_locked"] is True
    assert detail["messages"] == []
    assert detail["messages_total"] == 0
    assert [item["id"] for item in detail["pending_emergencies"]] == [case_id]
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "case.customer_receipt")
        ).all()
    assert len(audits) == 1
    audit = audits[0]
    assert audit.actor == "system"
    assert audit.entity == "case"
    assert audit.entity_id == str(case_id)
    assert audit.after == {
        "conversation_id": conversation_id,
        "pending_case_ids": [case_id],
        "source": "customer_reply",
        "ack_words": True,
    }
    assert "ok gracias" not in str(audit.after)


def test_case_ack_missing_404_json(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post("/panel/api/cases/999999/ack", follow_redirects=False)

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "case not found"}


def test_case_archive_requires_closed_case_and_is_reversible(client, make_user):
    open_id = _seed_case(status="escalado")
    closed_id = _seed_case(status="cerrado", phone="+56912121212")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    rejected = client.post(f"/panel/api/cases/{open_id}/archive")
    archived = client.post(f"/panel/api/cases/{closed_id}/archive")
    restored = client.post(f"/panel/api/cases/{closed_id}/unarchive")

    assert rejected.status_code == 409
    assert rejected.json() == {"detail": "only closed cases can be archived"}
    assert archived.status_code == restored.status_code == 200
    assert archived.json()["case"]["archived_at"] is not None
    assert restored.json()["case"]["archived_at"] is None
    with SessionLocal() as session:
        audits = session.scalars(select(AuditLog).where(AuditLog.entity_id == str(closed_id))).all()
    assert [(audit.action, audit.actor) for audit in audits] == [
        ("case.archived", "oper"), ("case.unarchived", "oper")
    ]


def test_case_archive_routes_require_operator(client, make_user):
    case_id = _seed_case(status="cerrado")
    assert client.post(f"/panel/api/cases/{case_id}/archive").status_code == 401
    make_user("tech", "tech-pass", role="tecnico")
    _login(client, "tech", "tech-pass")
    assert client.post(f"/panel/api/cases/{case_id}/archive").status_code == 403
    client.post("/panel/api/logout")
    make_user("boss", "boss-pass", role="admin")
    _login(client, "boss", "boss-pass")
    assert client.post(f"/panel/api/cases/{case_id}/archive").status_code == 200


def test_client_ficha_hides_archived_cases_unless_requested(client, make_user):
    case_id = _seed_case(status="cerrado")
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        customer_id = case.customer_id
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    assert client.post(f"/panel/api/cases/{case_id}/archive").status_code == 200

    hidden = client.get(f"/panel/api/clients/{customer_id}").json()["history"]["cases"]
    included = client.get(
        f"/panel/api/clients/{customer_id}?include_archived_cases=true"
    ).json()["history"]["cases"]
    assert all(row["id"] != case_id for row in hidden)
    assert any(row["id"] == case_id and row["archived_at"] for row in included)


def test_start_evaluation_is_operator_only_idempotent_audited_and_recalculates_customer(client, make_user):
    case_id = _seed_case(status="escalado")
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        customer_id = case.customer_id
    assert client.post(f"/panel/api/cases/{case_id}/evaluation").status_code == 401
    make_user("tech", "tech-pass", role="tecnico")
    _login(client, "tech", "tech-pass")
    forbidden = client.post(f"/panel/api/cases/{case_id}/evaluation")
    assert forbidden.status_code == 403
    client.post("/panel/api/logout")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    first = client.post(f"/panel/api/cases/{case_id}/evaluation")
    assert first.status_code == 200
    first_case = first.json()["case"]
    assert first_case["evaluation_started_by"] == "oper"
    assert first_case["evaluation_started_at"]
    second = client.post(f"/panel/api/cases/{case_id}/evaluation")
    assert second.status_code == 200
    assert second.json()["case"]["evaluation_started_at"] == first_case["evaluation_started_at"]
    assert second.json()["case"]["evaluation_started_by"] == "oper"

    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.state == CustomerState.EN_EVALUACION
        assert session.scalar(select(AuditLog).where(
            AuditLog.action == "case.evaluation_started", AuditLog.entity_id == str(case_id)
        )) is not None
        assert session.scalar(select(AuditLog).where(
            AuditLog.action == "customer.state_derived", AuditLog.entity_id == str(customer_id)
        )) is not None
        assert session.query(AuditLog).filter_by(
            action="case.evaluation_started", entity_id=str(case_id)
        ).count() == 1
        assert session.query(Case).filter_by(id=case_id).one().closed_at is None


def test_panel_update_rejects_a_status_outside_the_canonical_vocabulary(
    client, make_user
):
    """F3 U1 (P-13): the panel writes the same canonical vocabulary as the domain.

    This replaces the pre-U1 pin that accepted `en_atencion` over HTTP: the
    legacy vocabulary is readable on historical rows but no longer writable.
    """
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "en_atencion"},
        follow_redirects=False,
    )

    assert resp.status_code == 422
    body = resp.json()
    assert body["detail"] == (
        "status must be one of: abierto, cancelado, cerrado, closed, "
        "en_evaluacion, escalado, finalizado, pendiente"
    )
    assert body["error"] == {
        "code": "INVALID_CASE_STATUS",
        "message": "invalid case status",
        "category": "validation",
        "retryable": False,
        "retry_class": "after_input",
    }
    assert _case_row(case_id).status == "escalado"
    with SessionLocal() as session:
        assert session.scalar(select(AuditLog).where(AuditLog.action == "case.updated")) is None


@pytest.mark.parametrize("value", ["en_atencion", " EN_ATENCION ", "estado_falso"])
def test_panel_update_rejects_every_non_canonical_status(client, make_user, value):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update", json={"status": value}, follow_redirects=False
    )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_CASE_STATUS"
    assert _case_row(case_id).status == "escalado"


@pytest.mark.parametrize("value", ["normal", "Normal", "NORMAL", "critica", ""])
def test_panel_update_rejects_normal_and_other_non_canonical_priorities(
    client, make_user, value
):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update", json={"priority": value}, follow_redirects=False
    )

    assert resp.status_code == 422
    body = resp.json()
    assert body["detail"] == "priority must be one of: alta, baja, media, urgente"
    assert body["error"]["code"] == "INVALID_CASE_PRIORITY"
    assert _case_row(case_id).priority is None


@pytest.mark.parametrize("value", [-1, 1500.5, 1.0, True, "1500", 9007199254740992])
def test_panel_update_rejects_invalid_amounts_with_422(client, make_user, value):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update", json={"amount": value}, follow_redirects=False
    )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_AMOUNT"
    assert _case_row(case_id).amount is None


def test_panel_update_accepts_null_and_zero_amount(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    zero = client.post(
        f"/panel/api/cases/{case_id}/update", json={"amount": 0}, follow_redirects=False
    )
    assert zero.status_code == 200
    assert zero.json()["case"]["amount"] == 0
    assert float(_case_row(case_id).amount) == 0.0

    cleared = client.post(
        f"/panel/api/cases/{case_id}/update", json={"amount": None}, follow_redirects=False
    )
    assert cleared.status_code == 200
    assert cleared.json()["case"]["amount"] is None
    assert _case_row(case_id).amount is None


def test_panel_update_normalizes_status_and_priority_syntactically(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": " ABIERTO ", "priority": " MEDIA "},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    assert resp.json()["case"]["status"] == "abierto"
    assert resp.json()["case"]["priority"] == "media"
    row = _case_row(case_id)
    assert row.status == "abierto"
    assert row.priority == "media"
    with SessionLocal() as session:
        audits = session.scalars(select(AuditLog).where(AuditLog.action == "case.updated")).all()
    assert [entry.after.get("status") for entry in audits if "status" in entry.after] == ["abierto"]
    assert [entry.after.get("priority") for entry in audits if "priority" in entry.after] == ["media"]


def test_panel_update_persists_nothing_when_one_field_is_invalid(client, make_user):
    """A mixed update is one transaction: no partial write, no audit, no event."""
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "abierto", "amount": -1},
        follow_redirects=False,
    )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_AMOUNT"
    row = _case_row(case_id)
    assert row.status == "escalado"
    assert row.amount is None
    with SessionLocal() as session:
        assert session.scalar(select(AuditLog).where(AuditLog.action == "case.updated")) is None
        assert session.scalar(
            select(DomainEvent).where(DomainEvent.event_type == "case.updated")
        ) is None


def test_panel_update_keeps_a_historical_status_outside_the_vocabulary_when_untouched(
    client, make_user
):
    case_id = _seed_case(status="escalado")
    with SessionLocal() as session:
        row = session.get(Case, case_id)
        row.status = "en_atencion"
        row.priority = "critica"
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/cases/{case_id}/update", json={"amount": 1500}, follow_redirects=False
    )

    assert resp.status_code == 200
    row = _case_row(case_id)
    assert row.status == "en_atencion"
    assert row.priority == "critica"
    assert float(row.amount) == 1500.0


@pytest.mark.parametrize("service", ["", "   ", "a" * 101])
def test_panel_create_rejects_a_blank_or_overlong_service_with_422(
    client, make_user, service
):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56988887766", name="Walk-in")
        session.add(customer)
        session.commit()
        customer_id = customer.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/cases",
        json={"customer_id": customer_id, "service": service, "summary": "No enciende"},
    )

    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "INVALID_SERVICE"
    # detail carries the static domain message: no user input is interpolated.
    assert body["detail"] == (
        "service must not exceed 100 characters"
        if len(service) > 100
        else "service must not be empty"
    )
    with SessionLocal() as session:
        assert session.query(Case).filter_by(customer_id=customer_id).count() == 0


def test_panel_update_replays_a_pre_u1_float_amount_idempotency_record(client, make_user):
    """F1 compatibility: pre-U1 panel hashed a JSON integer amount as float (1500.0)."""
    from app.services import idempotency as idempotency_service

    case_id = _seed_case(status="abierto")
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    legacy_digest = idempotency_service.success_args_digest({
        "customer_id": _case_row(case_id).customer_id, "case_id": case_id, "status": None,
        "responsible_id": "unchanged", "amount": 1500.0, "priority": "unchanged",
        "confirm_new_cycle": False,
    })
    with SessionLocal() as session:
        operator = session.scalar(select(User).where(User.username == "oper"))
        session.add(AuditLog(
            actor="oper", action="case.updated", entity="case", entity_id=str(case_id),
            before={"status": "abierto", "responsible_id": None, "amount": None},
            after={"status": "abierto", "responsible_id": None, "amount": 1500.0, "request":
                   idempotency_service.request_metadata(
                       actor_id=operator.id, actor="oper", operation="panel.cases.update",
                       request_id="legacy-float-1", args_digest=legacy_digest)},
        ))
        session.commit()

    replay = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"amount": 1500, "request_id": "legacy-float-1"}, follow_redirects=False,
    )

    assert replay.status_code == 200
    assert replay.json()["case"]["id"] == case_id
    with SessionLocal() as session:
        audits = session.scalars(select(AuditLog).where(
            AuditLog.action == "case.updated", AuditLog.entity_id == str(case_id)
        )).all()
    assert len(audits) == 1


def test_panel_priority_idempotent_replay_matches_normalized_value(client, make_user):
    """U1 + F1: `" MEDIA "` and `"media"` are the same request for idempotency."""
    case_id = _seed_case(status="abierto")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    first = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"priority": " MEDIA ", "request_id": "u1-prio-norm"},
        follow_redirects=False,
    )
    assert first.status_code == 200
    assert _case_row(case_id).priority == "media"

    replay = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"priority": "media", "request_id": "u1-prio-norm"},
        follow_redirects=False,
    )
    assert replay.status_code == 200
    assert replay.json()["case"]["priority"] == "media"
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "case.updated", AuditLog.entity_id == str(case_id)
            )
        ).all()
    assert [entry.after.get("priority") for entry in audits if "priority" in (entry.after or {})] == [
        "media"
    ]


def test_panel_and_assistant_trim_service_before_length_check(client, make_user):
    """Both channels apply the same service contract: trim first, then 100 chars."""
    from app.chat.assistant.tools.registry import CaseCreateArgs

    raw = "  " + "a" * 99
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56988887744", name="Svc")
        session.add(customer)
        session.commit()
        customer_id = customer.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/cases",
        json={"customer_id": customer_id, "service": raw},
    )

    assert resp.status_code == 200
    assert resp.json()["case"]["service"] == "a" * 99
    assert CaseCreateArgs(customer_id=customer_id, service=raw).service == "a" * 99


def test_panel_create_trims_the_service_text(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56988887755", name="Walk-in")
        session.add(customer)
        session.commit()
        customer_id = customer.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/cases",
        json={"customer_id": customer_id, "service": "  calefont  ", "summary": "No enciende"},
    )

    assert resp.status_code == 200
    assert resp.json()["case"]["service"] == "calefont"


def test_panel_priority_update_writes_one_audit_and_clears_with_null(client, make_user):
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    changed = client.post(
        f"/panel/api/cases/{case_id}/update", json={"priority": "urgente"}, follow_redirects=False
    )
    assert changed.status_code == 200
    assert changed.json()["case"]["priority"] == "urgente"
    with SessionLocal() as session:
        audits = session.scalars(select(AuditLog).where(AuditLog.action == "case.updated")).all()
    assert len(audits) == 1
    assert audits[0].actor == "oper"
    assert audits[0].before == {"priority": None}
    assert audits[0].after == {"priority": "urgente"}

    cleared = client.post(
        f"/panel/api/cases/{case_id}/update", json={"priority": None}, follow_redirects=False
    )
    assert cleared.status_code == 200
    assert cleared.json()["case"]["priority"] is None
    assert _case_row(case_id).priority is None


def test_cases_list_users_projection_matches_assignable_cases_domain(
    client, make_user
):
    """S4/U4: users is exactly the active case-assignable projection."""
    make_user("actor", "actor-pass", role="operador")
    with SessionLocal() as session:
        session.add_all([
            User(
                username="admin_two", password_hash="unused", role=UserRole.ADMIN,
                active=True, name="Admin Two",
            ),
            User(
                username="tech_two", password_hash="unused", role=UserRole.TECNICO,
                active=True, name=None,
            ),
            User(
                username="off_admin", password_hash="unused", role=UserRole.ADMIN,
                active=False, name="Off Admin",
            ),
            User(
                username="off_oper", password_hash="unused", role=UserRole.OPERADOR,
                active=False, name="Off Oper",
            ),
        ])
        session.commit()
    _seed_case(status="escalado")
    _login(client, "actor", "actor-pass")

    response = client.get("/panel/api/cases")

    assert response.status_code == 200
    body = response.json()
    with SessionLocal() as session:
        actor = session.scalar(select(User).where(User.username == "actor"))
        expected = [
            {"id": user.id, "username": user.username, "name": user.name, "role": user.role.value}
            for user in users_service.list_assignable_users(
                session, domain="cases", actor=actor
            )
        ]
    assert body["users"] == expected
    assert all(set(user) == {"id", "username", "name", "role"} for user in body["users"])
    usernames = {user["username"] for user in body["users"]}
    assert {"actor", "admin_two", "tech_two"} <= usernames
    assert usernames.isdisjoint({"off_admin", "off_oper"})


def test_cases_list_users_projection_is_not_truncated_past_twenty(
    client, make_user
):
    """A2: the assignable projection contains every eligible user, not just 20."""
    make_user("bulk-cases-actor", "actor-pass", role="operador")
    with SessionLocal() as session:
        session.add_all([
            User(
                username=f"bulk-cases-{index:02d}",
                password_hash="unused",
                role=UserRole.OPERADOR if index % 2 else UserRole.TECNICO,
                active=True,
            )
            for index in range(21)
        ])
        session.add(User(
            username="bulk-cases-inactive",
            password_hash="unused",
            role=UserRole.ADMIN,
            active=False,
        ))
        session.commit()
    _seed_case(status="escalado")
    _login(client, "bulk-cases-actor", "actor-pass")

    response = client.get("/panel/api/cases")

    assert response.status_code == 200
    usernames = {row["username"] for row in response.json()["users"]}
    expected = {f"bulk-cases-{index:02d}" for index in range(21)} | {"bulk-cases-actor"}
    assert usernames == expected
    assert "bulk-cases-inactive" not in usernames
    assert len(response.json()["users"]) == len(expected)


def test_panel_update_rejects_ineligible_responsible_without_persisting(
    client, make_user
):
    """S4/U4: update validates responsible and rejects ineligible targets 422."""
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    with SessionLocal() as session:
        current = User(
            username="current", password_hash="unused", role=UserRole.OPERADOR,
            active=True,
        )
        inactive_admin = User(
            username="off_admin", password_hash="unused", role=UserRole.ADMIN,
            active=False,
        )
        inactive_tech = User(
            username="off_tech", password_hash="unused", role=UserRole.TECNICO,
            active=False,
        )
        session.add_all([current, inactive_admin, inactive_tech])
        session.flush()
        case = session.get(Case, case_id)
        case.responsible_id = current.id
        session.commit()
        current_id, inactive_admin_id, inactive_tech_id = (
            current.id, inactive_admin.id, inactive_tech.id,
        )
    _login(client)

    for target in (inactive_admin_id, inactive_tech_id, 999999):
        response = client.post(
            f"/panel/api/cases/{case_id}/update",
            json={"responsible_id": target},
            follow_redirects=False,
        )
        assert response.status_code == 422
        body = response.json()
        assert body["detail"] == "responsible user is not eligible for cases"
        assert body["error"]["code"] == "INELIGIBLE_RESPONSIBLE"
        assert body["error"]["category"] == "validation"
        assert body["error"]["retryable"] is False
        assert body["error"]["retry_class"] == "after_input"
        assert body["error"]["message"] == "ineligible responsible"
        assert _case_row(case_id).responsible_id == current_id
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "case.updated")
        ).all()
        assert audits == []
        events = session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "case.updated")
        ).all()
        assert events == []


def test_technician_cannot_update_case_responsible(client, make_user):
    """Panel actor permissions stay enforced before destination eligibility."""
    case_id = _seed_case(status="escalado")
    make_user("tech", "tech-pass", role="tecnico")
    make_user("target", "target-pass", role="operador")
    with SessionLocal() as session:
        target_id = session.scalar(
            select(User.id).where(User.username == "target")
        )
    _login(client, "tech", "tech-pass")

    response = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"responsible_id": target_id},
        follow_redirects=False,
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "panel role required"}
    assert _case_row(case_id).responsible_id is None
    with SessionLocal() as session:
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "case.updated")
        ).all() == []


def test_historical_ineligible_case_responsible_is_readable_and_preserved(
    client, make_user
):
    """S4/U4: historical attribution stays readable; other updates do not reassign."""
    case_id = _seed_case(status="escalado")
    make_user("oper", "oper-pass", role="operador")
    with SessionLocal() as session:
        former = User(
            username="former-tech", password_hash="unused", role=UserRole.TECNICO,
            active=True,
        )
        session.add(former)
        session.flush()
        case = session.get(Case, case_id)
        case.responsible_id = former.id
        session.commit()
        former_id = former.id
        former.active = False
        session.commit()
    _login(client)

    listing = client.get("/panel/api/cases")
    assert listing.status_code == 200
    payload = listing.json()
    listed_case = next(item for item in payload["cases"] if item["id"] == case_id)
    assert listed_case["responsible_id"] == former_id
    assert "former-tech" not in {user["username"] for user in payload["users"]}

    updated = client.post(
        f"/panel/api/cases/{case_id}/update",
        json={"status": "pendiente"},
        follow_redirects=False,
    )
    assert updated.status_code == 200
    assert updated.json()["case"]["responsible_id"] == former_id
    assert _case_row(case_id).responsible_id == former_id
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "case.updated")
        )
        assert audit.after["responsible_id"] == former_id


def _for_update_tables(statements: list[str]) -> list[str]:
    tables: list[str] = []
    for statement in statements:
        low = statement.lower()
        for table in ("customers", "cases", "users"):
            if f"from {table}" in low and table not in tables:
                tables.append(table)
    return tables


def test_create_manual_case_locks_customer_then_user_and_rejects_ineligible():
    """S4/U4: create_manual_case reuses the User lock and refuses inactive targets."""
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56933334444", name="Lock Order")
        technician = User(
            username="create-tech", password_hash="unused", role=UserRole.TECNICO,
            active=True,
        )
        inactive = User(
            username="create-off", password_hash="unused", role=UserRole.TECNICO,
            active=False,
        )
        session.add_all([customer, technician, inactive])
        session.flush()
        customer_id, technician_id, inactive_id = customer.id, technician.id, inactive.id
        session.commit()

    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "for update" in statement.lower():
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with SessionLocal() as session:
            case = cases_service.create_manual_case(
                session, customer_id, "reparacion",
                responsible_id=technician_id, actor="oper",
            )
            session.commit()
            assert case.responsible_id == technician_id
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert _for_update_tables(statements) == ["customers", "users"]

    with SessionLocal() as session:
        before_case_ids = set(
            session.scalars(select(Case.id).where(Case.customer_id == customer_id)).all()
        )
        with pytest.raises(cases_service.CaseValidationError) as exc:
            cases_service.create_manual_case(
                session, customer_id, "reparacion",
                responsible_id=inactive_id, actor="oper",
            )
        assert exc.value.code == ErrorCode.INELIGIBLE_RESPONSIBLE
        session.rollback()
        after_case_ids = set(
            session.scalars(select(Case.id).where(Case.customer_id == customer_id)).all()
        )
        assert after_case_ids == before_case_ids
