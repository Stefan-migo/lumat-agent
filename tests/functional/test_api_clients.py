"""Panel JSON API clients (B2/T2.2; PDW-API, PDW-API-3, PDW-AUTH-1, D1, D4).

The JSON surface wraps the existing customers service (search / ficha /
state transition / notes) with no new business logic: field names are the
service-layer snake_case keys, datetimes are ISO-8601, and responses are
plain dicts (no ORM leak — PDW-API). Error shape contract (PDW-API-3):
every 400/404 is JSON {"detail": "..."}, never an HTML page. Auth is the
JSON-401 dependency (D4): unauthenticated calls get 401, never a 302
(PDW-AUTH-1). No CORS headers (D1).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    CustomerNote,
    CustomerEquipment,
    CustomerState,
    MemoryType,
    Message,
    MessageDirection,
    MessageType,
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    User,
    UserRole,
)
from app.services import users as users_service


def _seed_customer(
    *,
    phone: str = "+56911112222",
    name: str = "Ana Martínez",
    state: CustomerState = CustomerState.NUEVO,
    messages: int = 2,
) -> int:
    """Create a customer with one conversation, `messages` messages and a case."""
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name=name, state=state)
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=phone, state=ConversationState.BOT,
            captured_data={"nombre": "  Ana Martínez ", "telefono": 9123, "urgencia": "alta"},
        )
        session.add(conversation)
        session.flush()
        for i in range(messages):
            direction = (
                MessageDirection.INBOUND if i % 2 == 0 else MessageDirection.OUTBOUND
            )
            session.add(
                Message(
                    conversation_id=conversation.id,
                    direction=direction,
                    msg_type=MessageType.TEXT,
                    text=f"message {i}",
                )
            )
        session.add(
            Case(
                conversation_id=conversation.id,
                customer_id=customer.id,
                service="calefont",
                status="escalado",
                summary="needs a technician",
            )
        )
        session.commit()
        return customer.id


def _login(client, username: str = "oper", password: str = "oper-pass") -> None:
    resp = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 200, f"api login must succeed: {resp.status_code} {resp.text}"


def _customer_row(customer_id: int) -> Customer:
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer is not None
        return customer


# ---------------------------------------------------------------------------
# PDW-AUTH-1 — unauthenticated: 401 JSON, no redirect
# ---------------------------------------------------------------------------


def test_clients_endpoints_require_login_401_json(client):
    """No session -> every clients endpoint answers 401 JSON, never a 302."""
    for method, path in [
        ("get", "/panel/api/clients"),
        ("get", "/panel/api/clients/1"),
        ("post", "/panel/api/clients/1/state"),
        ("post", "/panel/api/clients/1/notes"),
        ("patch", "/panel/api/clients/1/notes/1"),
        ("delete", "/panel/api/clients/1/notes/1"),
        ("post", "/panel/api/clients/1/archive"),
        ("post", "/panel/api/clients/1/unarchive"),
        ("post", "/panel/api/clients"),
        ("patch", "/panel/api/clients/1"),
        ("post", "/panel/api/clients/1/consent"),
        ("get", "/panel/api/clients/1/equipment"),
        ("post", "/panel/api/clients/1/equipment"),
        ("post", "/panel/api/clients/1/equipment/1/confirm"),
        ("post", "/panel/api/clients/1/equipment/1/link"),
        ("get", "/panel/api/clients/1/equipment/1/mentions"),
        ("patch", "/panel/api/clients/1/equipment/1"),
        ("delete", "/panel/api/clients/1/equipment/1"),
        ("get", "/panel/api/clients/1/merge-preview?with=2"),
        ("post", "/panel/api/clients/1/merge"),
    ]:
        resp = getattr(client, method)(path, follow_redirects=False)
        assert resp.status_code == 401, f"{method.upper()} {path} must be 401"
        assert "location" not in resp.headers, f"{path} must not redirect"
        assert resp.headers["content-type"].startswith("application/json"), (
            f"{path} error must be JSON (PDW-API-3)"
        )
        assert resp.json() == {"detail": "unauthorized"}
        assert "access-control-allow-origin" not in resp.headers, "no CORS (D1)"


def test_customer_merge_preview_is_read_only_and_merge_tombstones_loser(client, make_user):
    first_id = _seed_customer(phone="+56911112222", name="First", messages=0)
    second_id = _seed_customer(phone="+56922223333", name="Second", messages=2)
    with SessionLocal() as session:
        session.add(Conversation(customer_id=second_id, wa_phone="+56922223333"))
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    preview = client.get(f"/panel/api/clients/{first_id}/merge-preview", params={"with": second_id})
    assert preview.status_code == 200
    assert preview.json()["survivor_id"] == second_id
    assert preview.json()["loser_id"] == first_id
    assert preview.json()["moved"]["conversations"] == 1
    assert _customer_row(first_id).merged_into_customer_id is None

    merged = client.post(f"/panel/api/clients/{first_id}/merge", json={"other_id": second_id})
    assert merged.status_code == 200
    assert merged.json()["survivor"]["id"] == second_id
    assert merged.json()["moved"]["conversations"] == 1
    assert _customer_row(first_id).merged_into_customer_id == second_id
    assert _customer_row(first_id).archived_at is not None


def test_customer_merge_routes_map_guards_and_missing_to_400_and_404(client, make_user):
    first_id = _seed_customer(phone="+56911112222", messages=0)
    second_id = _seed_customer(phone="+56922223333", messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    self_merge = client.post(f"/panel/api/clients/{first_id}/merge", json={"other_id": first_id})
    tombstone_id = client.post(f"/panel/api/clients/{first_id}/merge", json={"other_id": second_id}).json()["survivor"]["id"]
    tombstone = client.post(f"/panel/api/clients/{second_id}/merge", json={"other_id": tombstone_id})
    missing = client.get("/panel/api/clients/999999/merge-preview", params={"with": second_id})

    assert self_merge.status_code == tombstone.status_code == 400
    assert missing.status_code == 404


def test_client_equipment_identity_confirmation_and_link_history(client, make_user):
    customer_id = _seed_customer(phone="+56907210001", messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        conversation = session.scalar(select(Conversation).where(Conversation.customer_id == customer_id))
        assert conversation is not None
        confirmed = CustomerEquipment(customer_id=customer_id, equipment_type="caldera", identification_status="confirmed")
        mention = CustomerEquipment(customer_id=customer_id, equipment_type="calefont", details="Mención de conversación", source_conversation_id=conversation.id, identification_status="pending")
        session.add_all([confirmed, mention])
        session.commit()
        confirmed_id, mention_id, conversation_id = confirmed.id, mention.id, conversation.id

    confirmed_response = client.post(f"/panel/api/clients/{customer_id}/equipment/{mention_id}/confirm")
    assert confirmed_response.status_code == 200
    assert confirmed_response.json()["equipment"]["identification_status"] == "confirmed"

    with SessionLocal() as session:
        mention = session.get(CustomerEquipment, mention_id)
        assert mention is not None
        mention.identification_status = "pending"
        session.commit()
    linked = client.post(
        f"/panel/api/clients/{customer_id}/equipment/{mention_id}/link",
        json={"target_id": confirmed_id},
    )
    assert linked.status_code == 200
    assert linked.json()["equipment"]["merged_into_id"] == confirmed_id
    active = client.get(f"/panel/api/clients/{customer_id}/equipment").json()["equipment"]
    assert [row["id"] for row in active] == [confirmed_id]
    history = client.get(f"/panel/api/clients/{customer_id}/equipment/{confirmed_id}/mentions")
    assert history.status_code == 200
    historical = history.json()["mentions"][0]
    assert historical["id"] == mention_id
    assert historical["source_conversation_id"] == conversation_id
    assert historical["merged_by"] == "oper"
    with SessionLocal() as session:
        target = session.get(CustomerEquipment, confirmed_id)
        mention = session.get(CustomerEquipment, mention_id)
        assert target is not None and target.details is None
        assert mention is not None and mention.details == "Mención de conversación"
    with SessionLocal() as session:
        mention = session.get(CustomerEquipment, mention_id)
        assert mention is not None
        assert mention.source_conversation_id == conversation_id
        assert mention.created_at is not None
        audits = session.scalars(select(AuditLog).where(
            AuditLog.action.in_(("customer.equipment_confirmed", "customer.equipment_linked"))
        )).all()
        assert {audit.action for audit in audits} == {"customer.equipment_confirmed", "customer.equipment_linked"}
        assert all(audit.actor == "oper" for audit in audits)


def test_chatbot_promotion_keeps_mention_pending_beside_confirmed_equipment():
    from app.services.customers import promote_captured_equipment

    customer_id = _seed_customer(phone="+56907210004", messages=0)
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        first_conversation = session.scalar(select(Conversation).where(Conversation.customer_id == customer_id))
        second_conversation = Conversation(customer_id=customer_id, wa_phone="+56907210004")
        session.add(second_conversation)
        session.flush()
        confirmed = CustomerEquipment(customer_id=customer_id, equipment_type="caldera", identification_status="confirmed")
        session.add(confirmed)
        session.flush()
        promoted = promote_captured_equipment(
            session, customer, second_conversation.id,
            {"equipment_type": "calefont", "equipment": "Bosch antiguo"},
        )
        session.flush()
        assert promoted is not None
        assert promoted.identification_status == "pending"
        assert promoted.source_conversation_id == second_conversation.id
        assert promoted.details == "Bosch antiguo"
        assert confirmed.equipment_type == "caldera"
        assert first_conversation is not None
        session.rollback()


def test_chatbot_promotion_stores_a_mention_beside_a_confirmed_row_in_the_same_conversation():
    from app.services.customers import promote_captured_equipment

    customer_id = _seed_customer(phone="+56907210005", messages=0)
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        conversation = session.scalar(select(Conversation).where(Conversation.customer_id == customer_id))
        assert customer is not None and conversation is not None
        confirmed = CustomerEquipment(
            customer_id=customer_id, equipment_type="calefont", details="Verificado por el técnico",
            source_conversation_id=conversation.id, identification_status="confirmed",
        )
        session.add(confirmed)
        session.flush()

        # The conversation already holds an operator-confirmed row: the new mention must still be
        # stored, beside it, instead of being dropped or written over the confirmed data.
        promoted = promote_captured_equipment(
            session, customer, conversation.id, {"equipment_type": "calefont", "equipment": "Splendid nuevo"},
        )
        session.flush()
        assert promoted is not None
        assert promoted.id != confirmed.id
        assert promoted.identification_status == "pending"
        assert promoted.details == "Splendid nuevo"
        assert promoted.source_conversation_id == conversation.id

        again = promote_captured_equipment(
            session, customer, conversation.id, {"equipment_type": "calefont", "equipment": "Splendid nuevo"},
        )
        session.flush()
        assert again.id == promoted.id
        pending_rows = session.scalars(
            select(CustomerEquipment).where(
                CustomerEquipment.source_conversation_id == conversation.id,
                CustomerEquipment.identification_status == "pending",
            )
        ).all()
        assert [row.id for row in pending_rows] == [promoted.id]
        assert confirmed.identification_status == "confirmed"
        assert confirmed.details == "Verificado por el técnico"
        session.rollback()


def test_equipment_link_rejects_cross_customer_self_and_cycle(client, make_user):
    first_id = _seed_customer(phone="+56907210002", messages=0)
    second_id = _seed_customer(phone="+56907210003", messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        first = CustomerEquipment(customer_id=first_id, identification_status="confirmed")
        pending = CustomerEquipment(customer_id=first_id, identification_status="pending")
        second = CustomerEquipment(customer_id=second_id, identification_status="confirmed")
        session.add_all([first, pending, second])
        session.commit()
        first_equipment_id, pending_id, second_equipment_id = first.id, pending.id, second.id

    cross_customer = client.post(
        f"/panel/api/clients/{first_id}/equipment/{pending_id}/link", json={"target_id": second_equipment_id}
    )
    self_link = client.post(
        f"/panel/api/clients/{first_id}/equipment/{pending_id}/link", json={"target_id": pending_id}
    )
    assert cross_customer.status_code == self_link.status_code == 400
    assert cross_customer.json() == {"detail": "equipment must belong to the same customer"}
    assert self_link.json() == {"detail": "equipment cannot be linked to itself"}

    with SessionLocal() as session:
        pending = session.get(CustomerEquipment, pending_id)
        pending.merged_into_id = pending_id
        session.commit()
    cycle = client.post(
        f"/panel/api/clients/{first_id}/equipment/{pending_id}/link", json={"target_id": first_equipment_id}
    )
    assert cycle.status_code == 400
    assert cycle.json() == {"detail": "equipment link would create a cycle"}


def test_client_equipment_crud_and_missing_resources(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    empty = client.get(f"/panel/api/clients/{customer_id}/equipment")
    created = client.post(
        f"/panel/api/clients/{customer_id}/equipment",
        json={"equipment_type": "calefont", "brand": "Bosch", "details": "Bosch 10L"},
    )
    equipment = created.json()["equipment"]
    updated = client.patch(
        f"/panel/api/clients/{customer_id}/equipment/{equipment['id']}",
        json={"model": "Therm 5600", "age": "5 años"},
    )
    removed = client.delete(
        f"/panel/api/clients/{customer_id}/equipment/{equipment['id']}"
    )
    missing_client = client.get("/panel/api/clients/999999/equipment")
    missing_equipment = client.patch(
        f"/panel/api/clients/{customer_id}/equipment/999999", json={"brand": "X"}
    )
    missing_delete = client.delete(
        f"/panel/api/clients/{customer_id}/equipment/999999"
    )

    assert empty.status_code == 200 and empty.json() == {"equipment": []}
    assert created.status_code == 201
    assert set(equipment) == {
        "id", "customer_id", "equipment_type", "brand", "model", "age",
        "details", "source_conversation_id", "identification_status", "merged_into_id",
        "merged_by", "created_at", "updated_at",
    }
    assert equipment["identification_status"] == "confirmed"
    assert equipment["details"] == "Bosch 10L"
    assert updated.status_code == 200
    assert updated.json()["equipment"]["model"] == "Therm 5600"
    assert updated.json()["equipment"]["age"] == "5 años"
    assert removed.status_code == 200 and removed.json() == {"ok": True}
    assert missing_client.status_code == 404
    assert missing_equipment.status_code == missing_delete.status_code == 404
    with SessionLocal() as session:
        assert session.get(CustomerEquipment, equipment["id"]) is None


def test_create_client_conflict_returns_existing_id_including_archived(client, make_user):
    from app.services import customers

    customer_id = _seed_customer(phone="+56912345678")
    archived_id = _seed_customer(phone="+56933334444")
    with SessionLocal() as session:
        customers.archive_customer(session, session.get(Customer, archived_id), actor="oper")
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    existing = client.post("/panel/api/clients", json={"phone": "912345678"})
    archived = client.post("/panel/api/clients", json={"phone": "56933334444"})

    assert existing.status_code == 409
    assert existing.json()["detail"]["code"] == "phone_exists"
    assert existing.json()["detail"]["customer_id"] == customer_id
    assert archived.status_code == 409
    assert archived.json()["detail"]["customer_id"] == archived_id


def test_create_client_validates_phone_and_returns_new_ficha(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    created = client.post("/panel/api/clients", json={"phone": "+56 9 1234 5678"})
    missing = client.post("/panel/api/clients", json={})
    invalid = client.post("/panel/api/clients", json={"phone": "  "})

    assert created.status_code == 201
    assert created.json()["customer"]["state"] == "nuevo"
    assert created.json()["customer"]["consent_status"] is False
    assert missing.status_code == invalid.status_code == 422


def test_update_client_profile_audits_changed_fields_and_preserves_phone(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.patch(
        f"/panel/api/clients/{customer_id}",
        json={"name": "Updated", "email": "a@example.com", "comuna": "Centro",
              "address": "Street 1", "phone": "+56999999999"},
    )
    empty = client.patch(f"/panel/api/clients/{customer_id}", json={"name": "  "})
    omitted = client.patch(f"/panel/api/clients/{customer_id}", json={"name": "Again"})

    assert response.status_code == 200
    ficha = response.json()["customer"]
    assert (ficha["name"], ficha["email"], ficha["comuna"], ficha["address"]) == (
        "Updated", "a@example.com", "Centro", "Street 1"
    )
    assert ficha["phone_e164"] == "+56911112222"
    assert empty.status_code == 400
    assert omitted.json()["customer"]["email"] == "a@example.com"
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.profile_updated")
        )
    assert audit.actor == "oper"
    assert audit.before == {"name": "Ana Martínez", "email": None, "comuna": None, "address": None}
    assert audit.after == {"name": "Updated", "email": "a@example.com", "comuna": "Centro", "address": "Street 1"}


def test_update_client_empty_patch_is_not_audited(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.patch(f"/panel/api/clients/{customer_id}", json={})

    assert response.status_code == 200
    with SessionLocal() as session:
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.profile_updated")
        ) is None


def test_client_consent_is_audited_once_and_idempotent(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    changed = client.post(f"/panel/api/clients/{customer_id}/consent", json={"consent": True})
    consent_at = changed.json()["customer"]["consent_at"]
    repeated = client.post(f"/panel/api/clients/{customer_id}/consent", json={"consent": True})

    assert changed.status_code == repeated.status_code == 200
    assert repeated.json()["customer"]["consent_at"] == consent_at
    with SessionLocal() as session:
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.consent_updated")
        ).all()
    assert len(audits) == 1
    assert audits[0].actor == "oper"
    assert audits[0].before == {"consent_status": False}
    assert audits[0].after == {"consent_status": True}


# ---------------------------------------------------------------------------
# PDW-API — GET /clients?q= wraps search_customers ({"clients", "query"})
# ---------------------------------------------------------------------------


def test_clients_list_returns_wrapped_search(client, make_user):
    _seed_customer(name="Ana Martínez", phone="+56911112222")
    _seed_customer(name="Pedro Soto", phone="+56933334444", state=CustomerState.AGENDADO)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/clients", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"clients", "query"}
    assert body["query"] == ""
    names = {c["name"] for c in body["clients"]}
    assert names == {"Ana Martínez", "Pedro Soto"}
    # serializer shape: snake_case service keys, state as string, no ORM leak
    pedro = next(c for c in body["clients"] if c["name"] == "Pedro Soto")
    assert pedro["state"] == "agendado"
    assert pedro["phone_e164"] == "+56933334444"
    datetime.fromisoformat(pedro["created_at"])  # ISO-8601, parseable


def test_clients_search_by_name_and_phone(client, make_user):
    _seed_customer(name="Ana Martínez", phone="+56911112222")
    _seed_customer(name="Pedro Soto", phone="+56933334444")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/clients", params={"q": "pedro"}, follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert body["query"] == "pedro"
    names = {c["name"] for c in body["clients"]}
    assert names == {"Pedro Soto"}

    # Partial digit match on the E.164 number (service behavior, AP-3).
    resp = client.get("/panel/api/clients", params={"q": "3333"}, follow_redirects=False)
    names = {c["name"] for c in resp.json()["clients"]}
    assert names == {"Pedro Soto"}


def test_clients_search_no_matches_returns_empty_list(client, make_user):
    """Empty result is real (service filtered) — companion to the non-empty test."""
    _seed_customer(name="Ana Martínez", phone="+56911112222")
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/clients", params={"q": "zzz-nobody"}, follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert body["clients"] == []
    assert body["query"] == "zzz-nobody"


def test_clients_list_consent_sort_and_validation(client, make_user):
    first_id = _seed_customer(name="Older")
    second_id = _seed_customer(name="Newer", phone="+56922223333")
    with SessionLocal() as session:
        session.get(Customer, first_id).consent_status = True
        session.get(Customer, second_id).consent_status = False
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    consent_yes = client.get("/panel/api/clients", params={"consent": "true"})
    consent_no = client.get("/panel/api/clients", params={"consent": "false"})
    ascending = client.get("/panel/api/clients", params={"sort": "created_asc"})
    default = client.get("/panel/api/clients")
    invalid = client.get("/panel/api/clients", params={"sort": "oldest"})

    assert [row["id"] for row in consent_yes.json()["clients"]] == [first_id]
    assert [row["id"] for row in consent_no.json()["clients"]] == [second_id]
    assert [row["id"] for row in ascending.json()["clients"]] == [first_id, second_id]
    assert [row["id"] for row in default.json()["clients"]] == [second_id, first_id]
    assert invalid.status_code == 422


def test_clients_list_includes_archived_only_when_requested(client, make_user):
    active_id = _seed_customer(name="Active")
    archived_id = _seed_customer(name="Archived", phone="+56933334444")
    with SessionLocal() as session:
        session.get(Customer, archived_id).archived_at = datetime.now().astimezone()
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    default = client.get("/panel/api/clients")
    included = client.get("/panel/api/clients", params={"include_archived": True})
    only_archived = client.get("/panel/api/clients", params={"only_archived": True})

    assert {row["id"] for row in default.json()["clients"]} == {active_id}
    archived = next(row for row in included.json()["clients"] if row["id"] == archived_id)
    assert datetime.fromisoformat(archived["archived_at"])
    assert [row["id"] for row in only_archived.json()["clients"]] == [archived_id]
    # F3 U9 / G.3: closing transitions are filtered out while open work exists
    # (the seeded customer has an open case and an active conversation).
    assert set(archived["allowed_transitions"]) == {
        "contactado", "pendiente", "agendado", "en_evaluacion"
    }
    assert "allowed_transitions" in next(
        row for row in default.json()["clients"] if row["id"] == active_id
    )


def test_archive_and_unarchive_routes_audit_actor_and_return_ficha(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    archived = client.post(f"/panel/api/clients/{customer_id}/archive")
    assert archived.status_code == 200
    assert archived.json()["customer"]["archived_at"] is not None
    with SessionLocal() as session:
        archive_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.archived")
        )
    assert archive_audit.actor == "oper"

    unarchived = client.post(f"/panel/api/clients/{customer_id}/unarchive")
    assert unarchived.status_code == 200
    assert unarchived.json()["customer"]["archived_at"] is None
    with SessionLocal() as session:
        unarchive_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.unarchived")
        )
    assert unarchive_audit.actor == "oper"


def test_archive_route_returns_impact_warning_and_never_blocks(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(f"/panel/api/clients/{customer_id}/archive")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["customer"]["archived_at"] is not None
    impact = body["impact"]
    assert set(impact) == {
        "open_cases",
        "future_visits",
        "active_conversations",
        "pending_commitments",
        "pending_notifications",
        "pending_automations",
    }
    assert impact["open_cases"] == 1
    assert impact["active_conversations"] == 1
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.archived_at is not None
        assert session.scalar(
            select(func.count(Case.id)).where(
                Case.customer_id == customer_id, Case.status == "escalado"
            )
        ) == 1
        conversation = session.scalar(
            select(Conversation).where(Conversation.customer_id == customer_id)
        )
        assert conversation.state is ConversationState.BOT


def test_client_ficha_filters_closing_transitions_when_open_work_exists(
    client, make_user
):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    with_open_work = client.get(f"/panel/api/clients/{customer_id}")
    assert with_open_work.status_code == 200
    assert set(with_open_work.json()["customer"]["allowed_transitions"]) == {
        "contactado",
        "pendiente",
        "agendado",
        "en_evaluacion",
    }

    with SessionLocal() as session:
        session.query(Case).filter_by(customer_id=customer_id).update(
            {"status": "cerrado"}
        )
        session.commit()

    without_open_work = client.get(f"/panel/api/clients/{customer_id}")
    assert without_open_work.status_code == 200
    allowed = set(
        without_open_work.json()["customer"]["allowed_transitions"]
    )
    assert "finalizado" in allowed
    assert "cancelado" in allowed


def test_archive_route_missing_customer_returns_404(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post("/panel/api/clients/999999/archive")

    assert response.status_code == 404
    assert response.json() == {"detail": "customer not found"}


def test_clients_list_caps_at_limit_100(client, make_user):
    """search_customers limit=100 honored by the API wrapper."""
    with SessionLocal() as session:
        for i in range(101):
            session.add(
                Customer(phone_e164=f"+569100000{i:03d}", name=f"Cliente {i}")
            )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/clients", follow_redirects=False)

    assert resp.status_code == 200
    assert len(resp.json()["clients"]) == 100, "list must be capped at 100"


# ---------------------------------------------------------------------------
# PDW-API — GET /clients/{id}: customer + history + notes + states
# ---------------------------------------------------------------------------


def test_client_ficha_returns_full_payload(client, make_user):
    customer_id = _seed_customer(messages=2)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/clients/{customer_id}", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"customer", "history", "notes", "memo", "states", "users"}
    # S4/U4: users is the assignable projection {id, username, name, role}.
    assert all(set(user) == {"id", "username", "name", "role"} for user in body["users"])
    assert {user["username"] for user in body["users"]} >= {"oper"}
    # customer: snake_case service keys, ISO-8601 datetimes, no ORM leak
    customer = body["customer"]
    assert customer["id"] == customer_id
    assert customer["name"] == "Ana Martínez"
    assert customer["phone_e164"] == "+56911112222"
    assert customer["state"] == "nuevo"
    datetime.fromisoformat(customer["created_at"])
    # history from the service dicts (conversations/cases/messages)
    history = body["history"]
    assert len(history["conversations"]) == 1
    assert len(history["cases"]) == 1
    case = history["cases"][0]
    assert case["service"] == "calefont"
    assert case["captured"] == {"name": "Ana Martínez", "phone": "9123"}
    assert set(case) == {
        "id", "conversation_id", "customer_id", "created_at", "service",
        "amount", "priority", "status", "summary", "emergency", "responsible_id",
        "escalated_at", "closed_at", "acknowledged_at", "ack_by", "archived_at", "is_open", "evaluation_started_at", "evaluation_started_by", "captured",
    }
    assert case["is_open"] is True
    assert [m["text"] for m in history["messages"]] == ["message 0", "message 1"]
    # states: full lifecycle as strings
    assert body["states"] == [
        "nuevo", "contactado", "pendiente", "agendado",
        "en_evaluacion", "finalizado", "cancelado", "postventa",
    ]


def test_client_ficha_limits_to_latest_messages_and_reports_total(client, make_user):
    customer_id = _seed_customer(messages=4)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    limited = client.get(
        f"/panel/api/clients/{customer_id}", params={"messages_limit": 2}
    )
    full = client.get(f"/panel/api/clients/{customer_id}")

    assert limited.status_code == 200
    history = limited.json()["history"]
    assert [message["text"] for message in history["messages"]] == [
        "message 2", "message 3"
    ]
    assert history["messages_total"] == 4
    assert [message["text"] for message in full.json()["history"]["messages"]] == [
        "message 0", "message 1", "message 2", "message 3"
    ]


def test_client_ficha_closed_case_is_not_open(client, make_user):
    from app.services.cases import set_case_status

    customer_id = _seed_customer()
    with SessionLocal() as session:
        case = session.scalar(select(Case).where(Case.customer_id == customer_id))
        set_case_status(case, "cerrado")
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    case_payload = response.json()["history"]["cases"][0]
    assert case_payload["is_open"] is False
    assert case_payload["closed_at"] is not None


def test_client_ficha_omits_visit_history_but_keeps_appointments(client, make_user):
    customer_id = _seed_customer(messages=0)
    technician = make_user("history-tech", "history-pass", role="operador")
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        case = session.scalar(select(Case).where(Case.customer_id == customer_id))
        appointment = Appointment(
            service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician, local_start=datetime(2026, 7, 15, 10),
            timezone="America/Santiago", starts_at=datetime.fromisoformat("2026-07-15T14:00:00+00:00"),
            ends_at=datetime.fromisoformat("2026-07-15T15:00:00+00:00"), duration_minutes=60,
        )
        session.add(appointment)
        session.flush()
        session.add_all([
            AppointmentHistory(appointment_id=appointment.id, actor="oper", action="booked",
                               to_status=AppointmentStatus.BOOKED, details={"source": "panel"}),
            AppointmentHistory(appointment_id=appointment.id, actor="oper", action="cancelled",
                               from_status=AppointmentStatus.BOOKED, to_status=AppointmentStatus.CANCELLED,
                               details={"reason": "customer request"}),
        ])
        session.commit()
    _login(client, "history-tech", "history-pass")

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    history = response.json()["history"]
    assert len(history["appointments"]) == 1
    assert "visit_history" not in history


def test_client_ficha_includes_notes(client, make_user):
    customer_id = _seed_customer()
    with SessionLocal() as session:
        session.add(
            CustomerNote(
                customer_id=customer_id, note="prefiere horario tarde", author="oper"
            )
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/clients/{customer_id}", follow_redirects=False)

    assert resp.status_code == 200
    notes = resp.json()["notes"]
    assert len(notes) == 1
    assert notes[0]["note"] == "prefiere horario tarde"
    assert notes[0]["author"] == "oper"
    assert notes[0]["customer_id"] == customer_id
    datetime.fromisoformat(notes[0]["created_at"])


def test_client_note_edit_audits_and_updates_ficha(client, make_user):
    customer_id = _seed_customer()
    with SessionLocal() as session:
        entry = CustomerNote(customer_id=customer_id, note="old note", author="oper")
        session.add(entry)
        session.commit()
        note_id = entry.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.patch(
        f"/panel/api/clients/{customer_id}/notes/{note_id}", json={"note": "  new note  "}
    )

    assert response.status_code == 200
    assert response.json()["note"]["note"] == "new note"
    ficha = client.get(f"/panel/api/clients/{customer_id}")
    assert ficha.status_code == 200
    assert [note["note"] for note in ficha.json()["notes"]] == ["new note"]
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.note_updated")
        )
        assert audit is not None


def test_client_note_delete_audits_and_removes_from_ficha(client, make_user):
    customer_id = _seed_customer()
    with SessionLocal() as session:
        entry = CustomerNote(customer_id=customer_id, note="remove me", author="oper")
        session.add(entry)
        session.commit()
        note_id = entry.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.delete(f"/panel/api/clients/{customer_id}/notes/{note_id}")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    ficha = client.get(f"/panel/api/clients/{customer_id}")
    assert ficha.status_code == 200
    assert ficha.json()["notes"] == []
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.note_deleted")
        )
        assert audit is not None


def test_client_note_patch_delete_missing_or_foreign_note_return_404(client, make_user):
    customer_id = _seed_customer()
    other_customer_id = _seed_customer(phone="+56933334444")
    with SessionLocal() as session:
        entry = CustomerNote(customer_id=other_customer_id, note="foreign", author="oper")
        session.add(entry)
        session.commit()
        foreign_note_id = entry.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    patch = client.patch(
        f"/panel/api/clients/{customer_id}/notes/{foreign_note_id}",
        json={"note": "updated"},
    )
    delete = client.delete(f"/panel/api/clients/{customer_id}/notes/{foreign_note_id}")

    assert patch.status_code == 404
    assert patch.json() == {"detail": "note not found"}
    assert delete.status_code == 404
    assert delete.json() == {"detail": "note not found"}


def test_client_note_patch_rejects_empty_text(client, make_user):
    customer_id = _seed_customer()
    with SessionLocal() as session:
        entry = CustomerNote(customer_id=customer_id, note="keep me", author="oper")
        session.add(entry)
        session.commit()
        note_id = entry.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.patch(
        f"/panel/api/clients/{customer_id}/notes/{note_id}", json={"note": "  \t "}
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "note cannot be empty"}


# ---------------------------------------------------------------------------
# CR-7 — ficha surfaces the living customer_memo distinct from staff notes
# ---------------------------------------------------------------------------


def test_client_ficha_shows_customer_memo(client, make_user):
    """CR-7: the latest customer_memo appears on the ficha, as a string."""
    from app.services import memory

    customer_id = _seed_customer()
    with SessionLocal() as session:
        memory.upsert(
            session,
            scope="customer",
            entity_id=str(customer_id),
            topic_key="customer_memo",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="customer_memo",
            contenido="acta del cierre: cliente pidio recalcular presupuesto",
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/clients/{customer_id}", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert body["memo"] == "acta del cierre: cliente pidio recalcular presupuesto"


def test_client_ficha_memo_empty_when_no_close(client, make_user):
    """CR-7: with no memo yet, the ficha surfaces an empty memo, no error."""
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/clients/{customer_id}", follow_redirects=False)

    assert resp.status_code == 200
    assert resp.json()["memo"] == ""


def test_client_ficha_memo_and_notes_coexist(client, make_user):
    """CR-7: auto memo and staff notes are distinct and both retained."""
    from app.services import memory

    customer_id = _seed_customer()
    with SessionLocal() as session:
        memory.upsert(
            session,
            scope="customer",
            entity_id=str(customer_id),
            topic_key="customer_memo",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="customer_memo",
            contenido="memo automatico del cierre",
        )
        session.add(
            CustomerNote(
                customer_id=customer_id, note="nota interna del operador", author="oper"
            )
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/clients/{customer_id}", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert body["memo"] == "memo automatico del cierre"
    notes = body["notes"]
    assert len(notes) == 1
    assert notes[0]["note"] == "nota interna del operador"


def test_client_ficha_missing_returns_404_json(client, make_user):
    """Missing customer -> 404 {"detail":"customer not found"} (PDW-API-3)."""
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/clients/999999", follow_redirects=False)

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "customer not found"}


def _seed_history_appointments(customer_id: int, starts: list[datetime], *, statuses=None):
    with SessionLocal() as session:
        case = session.scalar(select(Case).where(Case.customer_id == customer_id))
        technician_id = session.scalar(select(User.id).where(User.username == "oper"))
        rows = []
        for index, starts_at in enumerate(starts):
            appointment = Appointment(
                service=f"Visita {index}", customer_id=customer_id, case_id=case.id,
                technician_id=technician_id, local_start=starts_at.replace(tzinfo=None),
                timezone="UTC", starts_at=starts_at,
                # End by duration, not by wrapping the hour: at 23:xx `(hour + 1) % 24` kept the
                # date and produced an end 23 hours before the start, which `appointments_check`
                # rejects. A 60-minute visit that crosses midnight ends on the next day.
                ends_at=starts_at + timedelta(minutes=60),
                duration_minutes=60, status=(statuses or [AppointmentStatus.CANCELLED] * len(starts))[index],
            )
            session.add(appointment)
            rows.append(appointment)
        session.commit()
        return [row.id for row in rows]


def test_client_history_appointments_paginate_without_losses_or_mutation(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    starts = [datetime(2026, 1, 1, 10, tzinfo=timezone.utc) + timedelta(days=i) for i in range(12)]
    ids = _seed_history_appointments(customer_id, starts)

    pages = [client.get(f"/panel/api/clients/{customer_id}", params={"appointments_page": page, "appointments_page_size": 5}) for page in (1, 2, 3)]
    payloads = [response.json()["history"] for response in pages]
    returned_ids = [row["id"] for history in payloads for row in history["appointments"]]
    assert [response.status_code for response in pages] == [200, 200, 200]
    assert all(set(history) >= {"appointments", "appointments_total", "upcoming_appointments", "conversations_total"} for history in payloads)
    assert [len(history["appointments"]) for history in payloads] == [5, 5, 2]
    assert set(payloads[0]["appointments"][0]) == {
        "id", "case_id", "service", "technician_id", "local_start", "timezone", "starts_at", "ends_at", "status", "calendar_status", "calendar_error",
    }
    assert returned_ids == sorted(ids, key=lambda ident: starts[ids.index(ident)], reverse=True)
    assert len(returned_ids) == len(set(returned_ids)) == 12
    assert all(history["appointments_total"] == 12 for history in payloads)
    with SessionLocal() as session:
        stored = session.scalars(select(Appointment).where(Appointment.customer_id == customer_id)).all()
        assert [(row.id, row.status) for row in stored] == [(ident, AppointmentStatus.CANCELLED) for ident in ids]


def test_client_history_appointment_equal_start_ties_use_id_descending(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    same_start = datetime(2026, 7, 15, 10, tzinfo=timezone.utc)
    ids = _seed_history_appointments(customer_id, [same_start] * 3)

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    history = response.json()["history"]
    assert [row["id"] for row in history["appointments"]] == list(reversed(ids))
    assert history["appointments_total"] == 3
    with SessionLocal() as session:
        stored = session.scalars(select(Appointment).where(Appointment.customer_id == customer_id)).all()
        assert [(row.id, row.status) for row in stored] == [(ident, AppointmentStatus.CANCELLED) for ident in ids]


def test_client_history_empty_appointments_returns_empty_and_zero(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    history = response.json()["history"]
    assert set(history) >= {"appointments", "appointments_total", "upcoming_appointments", "conversations_total"}
    assert history["appointments"] == []
    assert history["appointments_total"] == 0
    assert history["upcoming_appointments"] == []
    with SessionLocal() as session:
        assert session.scalars(select(Appointment).where(Appointment.customer_id == customer_id)).all() == []


def test_upcoming_appointments_are_future_booked_ascending_without_reclassifying_history(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    now = datetime.now(timezone.utc)
    starts = [now - timedelta(days=365), now + timedelta(days=1), now + timedelta(days=2)]
    ids = _seed_history_appointments(customer_id, starts, statuses=[AppointmentStatus.BOOKED] * 3)
    with SessionLocal() as session:
        session.get(Appointment, ids[2]).status = AppointmentStatus.CANCELLED
        session.commit()

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    history = response.json()["history"]
    assert [row["id"] for row in history["upcoming_appointments"]] == [ids[1]]
    assert [row["status"] for row in history["upcoming_appointments"]] == ["booked"]
    past = next(row for row in history["appointments"] if row["id"] == ids[0])
    assert past["status"] == "booked"
    assert history["appointments_total"] == 3
    assert [row["id"] for row in history["appointments"]] == [ids[2], ids[1], ids[0]]
    with SessionLocal() as session:
        stored = session.scalars(select(Appointment).where(Appointment.customer_id == customer_id)).all()
        assert [(row.id, row.status) for row in stored] == [(ids[0], AppointmentStatus.BOOKED), (ids[1], AppointmentStatus.BOOKED), (ids[2], AppointmentStatus.CANCELLED)]


def test_client_history_conversations_paginate_newest_first(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        for index in range(30):
            session.add(Conversation(customer_id=customer_id, wa_phone="+56911112222", created_at=datetime(2026, 1, 1, 0, index)))
        session.commit()
        before = [(row.id, row.state, row.created_at) for row in session.scalars(select(Conversation).where(Conversation.customer_id == customer_id).order_by(Conversation.created_at.desc(), Conversation.id.desc())).all()]
        expected = [row[0] for row in before]

    responses = [client.get(f"/panel/api/clients/{customer_id}", params={"conversations_page": page, "conversations_page_size": 10}) for page in (1, 2, 3, 4)]
    histories = [response.json()["history"] for response in responses]
    returned = [row["id"] for history in histories for row in history["conversations"]]
    assert [response.status_code for response in responses] == [200, 200, 200, 200]
    assert returned == expected
    assert len(returned) == len(set(returned)) == 31
    assert all(history["conversations_total"] == 31 for history in histories)
    assert [len(history["conversations"]) for history in histories] == [10, 10, 10, 1]
    assert set(histories[0]["conversations"][0]) == {"id", "state", "summary", "created_at", "closed_at"}
    with SessionLocal() as session:
        after = [(row.id, row.state, row.created_at) for row in session.scalars(select(Conversation).where(Conversation.customer_id == customer_id).order_by(Conversation.created_at.desc(), Conversation.id.desc())).all()]
    assert [row[0] for row in after] == expected
    assert after == before


def test_client_history_rejects_invalid_pages_without_changing_rows(client, make_user):
    customer_id = _seed_customer(messages=0)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    ids = _seed_history_appointments(customer_id, [datetime(2026, 7, 15, 10, tzinfo=timezone.utc)])

    invalid = [client.get(f"/panel/api/clients/{customer_id}", params=params) for params in ({"appointments_page": 0}, {"appointments_page_size": 51})]

    assert [response.status_code for response in invalid] == [422, 422]
    assert all("detail" in response.json() for response in invalid)
    with SessionLocal() as session:
        stored = session.scalars(select(Appointment).where(Appointment.customer_id == customer_id)).all()
        assert [(row.id, row.status) for row in stored] == [(ident, AppointmentStatus.CANCELLED) for ident in ids]


# ---------------------------------------------------------------------------
# PDW-API — POST /clients/{id}/state (CR-3 transition, audited with actor)
# ---------------------------------------------------------------------------


def test_state_change_valid_transition_audited(client, make_user):
    customer_id = _seed_customer(state=CustomerState.NUEVO)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/clients/{customer_id}/state",
        json={"state": "agendado"},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "state": "agendado"}
    assert _customer_row(customer_id).state == CustomerState.AGENDADO
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        )
    assert audit is not None, "state change must be audited (SH-5)"
    assert audit.actor == "oper"
    assert audit.before == {"state": "nuevo"}
    assert audit.after == {"state": "agendado"}


def test_state_change_invalid_transition_400_json(client, make_user):
    customer_id = _seed_customer(state=CustomerState.NUEVO)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    # nuevo -> postventa is not a legal CR-3 transition.
    resp = client.post(
        f"/panel/api/clients/{customer_id}/state",
        json={"state": "postventa"},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/json"), (
        "error must be JSON (PDW-API-3)"
    )
    assert "invalid" in resp.json()["detail"].lower()
    assert _customer_row(customer_id).state == CustomerState.NUEVO, "state must not change"
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        )
    assert audit is None, "rejected transition must not be audited"


def test_state_change_unknown_state_400_json(client, make_user):
    customer_id = _seed_customer(state=CustomerState.NUEVO)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/clients/{customer_id}/state",
        json={"state": "not-a-state"},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/json")
    assert "detail" in resp.json()
    assert _customer_row(customer_id).state == CustomerState.NUEVO


def test_manual_finalization_with_open_case_is_rejected_without_state_or_audit_change(client, make_user):
    customer_id = _seed_customer(state=CustomerState.PENDIENTE)
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        conversation = Conversation(customer_id=customer_id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        session.add(Case(customer_id=customer_id, conversation_id=conversation.id, service="active", status="abierto"))
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(f"/panel/api/clients/{customer_id}/state", json={"state": "finalizado"})

    assert response.status_code == 400
    assert response.json() == {"detail": "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver."}
    assert _customer_row(customer_id).state is CustomerState.PENDIENTE
    with SessionLocal() as session:
        assert session.scalar(select(func.count(Case.id)).where(Case.customer_id == customer_id, Case.status == "abierto")) == 1
        assert session.scalar(select(AuditLog).where(AuditLog.action == "customer.state_change", AuditLog.entity_id == str(customer_id))) is None


def test_state_change_missing_customer_404_json(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/clients/999999/state",
        json={"state": "agendado"},
        follow_redirects=False,
    )

    assert resp.status_code == 404
    assert resp.json() == {"detail": "customer not found"}


# ---------------------------------------------------------------------------
# PDW-API — POST /clients/{id}/notes (audited with actor)
# ---------------------------------------------------------------------------


def test_add_note_returns_note_and_audits(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/clients/{customer_id}/notes",
        json={"note": "cliente prefiere horario tarde"},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"ok", "note"}
    assert body["ok"] is True
    assert body["note"]["note"] == "cliente prefiere horario tarde"
    assert body["note"]["author"] == "oper"
    assert body["note"]["customer_id"] == customer_id
    datetime.fromisoformat(body["note"]["created_at"])
    with SessionLocal() as session:
        stored = session.scalars(
            select(CustomerNote).where(CustomerNote.customer_id == customer_id)
        ).all()
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "customer.note_added")
        )
    assert len(stored) == 1
    assert stored[0].note == "cliente prefiere horario tarde"
    assert stored[0].author == "oper"
    assert audit is not None, "note must be audited (SH-5)"
    assert audit.actor == "oper"


def test_add_note_empty_rejected_400_json(client, make_user):
    customer_id = _seed_customer()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        f"/panel/api/clients/{customer_id}/notes",
        json={"note": "   "},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/json")
    assert "detail" in resp.json()
    with SessionLocal() as session:
        stored = session.scalars(
            select(CustomerNote).where(CustomerNote.customer_id == customer_id)
        ).all()
    assert stored == [], "empty note must not be stored"


def test_add_note_missing_customer_404_json(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.post(
        "/panel/api/clients/999999/notes",
        json={"note": "hola"},
        follow_redirects=False,
    )

    assert resp.status_code == 404
    assert resp.json() == {"detail": "customer not found"}


def test_client_ficha_case_rows_carry_the_evaluation_start(client, make_user):
    """The ficha's case rows must carry the evaluation start, or the panel re-offers the action."""
    customer_id = _seed_customer()
    with SessionLocal() as session:
        case_id = session.scalar(select(Case.id).where(Case.customer_id == customer_id))
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    assert client.post(f"/panel/api/cases/{case_id}/evaluation").status_code == 200

    case_row = client.get(f"/panel/api/clients/{customer_id}").json()["history"]["cases"][0]
    assert case_row["evaluation_started_at"] is not None
    assert case_row["evaluation_started_by"] == "oper"


def test_client_ficha_users_projection_matches_assignable_cases_domain(
    client, make_user
):
    """S4/U4: users is exactly the active case-assignable projection."""
    customer_id = _seed_customer()
    make_user("actor", "actor-pass", role="operador")
    with SessionLocal() as session:
        rows = [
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
            User(
                username="off_tech", password_hash="unused", role=UserRole.TECNICO,
                active=False, name="Off Tech",
            ),
        ]
        session.add_all(rows)
        session.commit()
    _login(client, "actor", "actor-pass")

    response = client.get(f"/panel/api/clients/{customer_id}")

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
    assert usernames.isdisjoint({"off_admin", "off_oper", "off_tech"})


def test_client_ficha_users_projection_is_not_truncated_past_twenty(
    client, make_user
):
    """A2: the assignable projection contains every eligible user, not just 20."""
    customer_id = _seed_customer()
    make_user("bulk-clients-actor", "actor-pass", role="operador")
    with SessionLocal() as session:
        session.add_all([
            User(
                username=f"bulk-clients-{index:02d}",
                password_hash="unused",
                role=UserRole.OPERADOR if index % 2 else UserRole.TECNICO,
                active=True,
            )
            for index in range(21)
        ])
        session.add(User(
            username="bulk-clients-inactive",
            password_hash="unused",
            role=UserRole.TECNICO,
            active=False,
        ))
        session.commit()
    _login(client, "bulk-clients-actor", "actor-pass")

    response = client.get(f"/panel/api/clients/{customer_id}")

    assert response.status_code == 200
    usernames = {row["username"] for row in response.json()["users"]}
    expected = {f"bulk-clients-{index:02d}" for index in range(21)} | {"bulk-clients-actor"}
    assert usernames == expected
    assert "bulk-clients-inactive" not in usernames
    assert len(response.json()["users"]) == len(expected)


def test_clients_list_resolves_allowed_transitions_without_per_row_queries(
    client, make_user
):
    """R4-client-list-per-row-query: the list resolves open work for the whole
    page in a constant number of statements, and keeps the transition contract."""
    from sqlalchemy import event

    from app.db import engine

    make_user("bulk-transitions-actor", "actor-pass", role="operador")
    with SessionLocal() as session:
        with_case = []
        without_case = []
        for index in range(4):
            customer = Customer(
                phone_e164=f"+5691600{index:04d}",
                name=f"Cliente {chr(ord('A') + index)}",
                state=CustomerState.NUEVO,
            )
            session.add(customer)
            session.flush()
            (with_case if index % 2 == 0 else without_case).append(customer.id)
        conversation = Conversation(
            customer_id=with_case[0], wa_phone="+56916000000", state=ConversationState.BOT
        )
        session.add(conversation)
        session.flush()
        for customer_id in with_case:
            session.add(
                Case(
                    conversation_id=conversation.id,
                    customer_id=customer_id,
                    service="calefont",
                    status="escalado",
                    summary="open work",
                )
            )
        session.commit()
    _login(client, "bulk-transitions-actor", "actor-pass")

    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        small = client.get("/panel/api/clients?q=Cliente A")
        small_count = len(statements)
        statements.clear()
        large = client.get("/panel/api/clients")
        large_count = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert small.status_code == 200, small.text
    assert large.status_code == 200, large.text
    assert len(small.json()["clients"]) == 1
    assert len(large.json()["clients"]) == 4
    assert large_count == small_count, (small_count, large_count, statements)

    rows = {row["id"]: row for row in large.json()["clients"]}
    for customer_id in with_case:
        assert "finalizado" not in rows[customer_id]["allowed_transitions"]
    for customer_id in without_case:
        assert "finalizado" in rows[customer_id]["allowed_transitions"]
