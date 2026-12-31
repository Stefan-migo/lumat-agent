"""F3 U3 — shared impact endpoint and domain service (P-05).

The endpoint is read-only and informational: it aggregates operational
commitments (open cases, future visits, active conversations, pending
commitments/notifications/automations) for one authorized entity, never writes,
never blocks, never cancels or reassigns. Unauthorized actors get 401/403 and
never learn whether a resource exists.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Commitment,
    Conversation,
    ConversationState,
    Customer,
    DomainEvent,
    NotificationOperation,
    PanelNotification,
)


IMPACT_KEYS = (
    "open_cases",
    "future_visits",
    "active_conversations",
    "pending_commitments",
    "pending_notifications",
    "pending_automations",
)
FUTURE = datetime(2030, 6, 1, 15, 0, tzinfo=timezone.utc)
PAST = datetime(2020, 6, 1, 15, 0, tzinfo=timezone.utc)


def _impact(**overrides: int) -> dict[str, int]:
    body = {key: 0 for key in IMPACT_KEYS}
    body.update(overrides)
    return body


def _login(client, make_user, username: str, password: str, role: str) -> int:
    user_id = make_user(username, password, role=role)
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200
    return user_id


def _seed_customer(phone: str = "+56911112222", name: str = "Ana") -> int:
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name=name)
        session.add(customer)
        session.commit()
        return customer.id


def _seed_conversation(
    customer_id: int,
    *,
    state: ConversationState = ConversationState.BOT,
    responsible_id: int | None = None,
    simulated: bool = False,
) -> int:
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        conversation = Conversation(
            customer_id=customer_id,
            wa_phone=customer.phone_e164,
            state=state,
            responsible_id=responsible_id,
            simulated=simulated,
        )
        session.add(conversation)
        session.commit()
        return conversation.id


def _seed_case(
    customer_id: int,
    *,
    status: str | None = "abierto",
    conversation_id: int | None = None,
    responsible_id: int | None = None,
    simulated: bool = False,
) -> int:
    with SessionLocal() as session:
        case = Case(
            customer_id=customer_id,
            conversation_id=conversation_id,
            status=status,
            service="calefont",
            responsible_id=responsible_id,
            simulated=simulated,
        )
        session.add(case)
        session.commit()
        return case.id


def _seed_appointment(
    customer_id: int,
    case_id: int,
    technician_id: int,
    *,
    starts_at: datetime = FUTURE,
    status: AppointmentStatus = AppointmentStatus.BOOKED,
    key: str | None = None,
) -> int:
    with SessionLocal() as session:
        appointment = Appointment(
            service="calefont",
            customer_id=customer_id,
            case_id=case_id,
            technician_id=technician_id,
            local_start=starts_at.replace(tzinfo=None),
            timezone="America/Santiago",
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=1),
            duration_minutes=60,
            status=status,
        )
        session.add(appointment)
        session.commit()
        return appointment.id


def _seed_commitment(
    customer_id: int,
    conversation_id: int | None,
    *,
    status: str = "pendiente",
    text: str = "te envio el detalle",
) -> int:
    with SessionLocal() as session:
        commitment = Commitment(
            customer_id=customer_id,
            conversation_id=conversation_id,
            promise_text=text,
            actor="operador",
            status=status,
        )
        session.add(commitment)
        session.commit()
        return commitment.id


def _seed_operation(
    key: str,
    *,
    source_entity: str,
    source_id: str,
    status: str = "pending",
    event_id: int | None = None,
    user_id: int | None = None,
) -> int:
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911112222",
            channel="whatsapp",
            content="notice",
            source_entity=source_entity,
            source_id=source_id,
            idempotency_key=key,
            status=status,
            next_attempt_at=datetime.now(timezone.utc),
            event_id=event_id,
            user_id=user_id,
        )
        session.add(operation)
        session.commit()
        return operation.id


def _seed_event(
    key: str,
    *,
    entity_type: str,
    entity_id: str,
    status: str = "pending",
    payload: dict | None = None,
) -> int:
    with SessionLocal() as session:
        event = DomainEvent(
            event_type="probe.event",
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload or {},
            dedupe_key=key,
            status=status,
        )
        session.add(event)
        session.commit()
        return event.id


def _seed_panel_notification(user_id: int, operation_id: int, key: str) -> None:
    with SessionLocal() as session:
        session.add(
            PanelNotification(
                user_id=user_id,
                operation_id=operation_id,
                title=key,
                content="notice",
                source="panel",
                status="pending",
            )
        )
        session.commit()


def _table_counts() -> dict[str, int]:
    with SessionLocal() as session:
        return {
            "audit": session.scalar(select(func.count(AuditLog.id))) or 0,
            "cases": session.scalar(select(func.count(Case.id))) or 0,
            "appointments": session.scalar(select(func.count(Appointment.id))) or 0,
            "conversations": session.scalar(select(func.count(Conversation.id))) or 0,
            "commitments": session.scalar(select(func.count(Commitment.id))) or 0,
            "operations": session.scalar(select(func.count(NotificationOperation.id))) or 0,
            "events": session.scalar(select(func.count(DomainEvent.id))) or 0,
        }


# ---------------------------------------------------------------------------
# Auth, authorization and error contract
# ---------------------------------------------------------------------------


def test_impact_endpoint_requires_login_with_legacy_401_json(client):
    response = client.get(
        "/panel/api/impact?entity=customer&id=1", follow_redirects=False
    )

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/json")
    assert "location" not in response.headers
    assert response.json() == {"detail": "unauthorized"}


def test_impact_authorization_is_role_and_entity_scoped(client, make_user):
    customer_id = _seed_customer()
    conversation_id = _seed_conversation(customer_id)
    admin_id = _login(client, make_user, "impact-admin", "admin-pass", "admin")

    # Operador: customers and conversations yes, user lifecycle no.
    _login(client, make_user, "impact-oper", "oper-pass", "operador")
    for entity, entity_id in (("customer", customer_id), ("conversation", conversation_id)):
        response = client.get(f"/panel/api/impact?entity={entity}&id={entity_id}")
        assert response.status_code == 200
    forbidden = client.get(f"/panel/api/impact?entity=user&id={admin_id}")
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"] == "admin role required"
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"
    assert client.post("/panel/api/logout").status_code == 200

    # Admin: all three entities.
    _login(client, make_user, "impact-admin-2", "admin-pass", "admin")
    assert client.get(f"/panel/api/impact?entity=user&id={admin_id}").status_code == 200
    assert client.post("/panel/api/logout").status_code == 200

    # Tecnico: no impact entity at all.
    _login(client, make_user, "impact-tech", "tech-pass", "tecnico")
    for entity, entity_id in (
        ("customer", customer_id),
        ("conversation", conversation_id),
        ("user", admin_id),
    ):
        response = client.get(f"/panel/api/impact?entity={entity}&id={entity_id}")
        assert response.status_code == 403
        assert response.json()["detail"] == "panel role required"
        assert response.json()["error"]["code"] == "FORBIDDEN"


def test_unknown_entity_returns_422_with_the_u0_error_channel(client, make_user):
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    response = client.get("/panel/api/impact?entity=project&id=1")

    assert response.status_code == 422
    assert response.json() == {
        "detail": "entity must be one of: customer, user, conversation",
        "error": {
            "code": "INVALID_PAYLOAD",
            "message": "invalid payload",
            "category": "validation",
            "retryable": False,
            "retry_class": "after_input",
        },
    }


def test_missing_entities_return_404_without_side_effects(client, make_user):
    _login(client, make_user, "impact-admin", "admin-pass", "admin")
    before = _table_counts()

    expected = {
        "customer": "customer not found",
        "user": "user not found",
        "conversation": "conversation not found",
    }
    for entity, detail in expected.items():
        response = client.get(f"/panel/api/impact?entity={entity}&id=999999")
        assert response.status_code == 404
        assert response.json() == {
            "detail": detail,
            "error": {
                "code": "NOT_FOUND",
                "message": "not found",
                "category": "not_found",
                "retryable": False,
                "retry_class": "after_input",
            },
        }

    assert _table_counts() == before


def test_impact_operator_cannot_probe_whether_a_user_exists(client, make_user):
    _login(client, make_user, "impact-oper", "oper-pass", "operador")
    before = _table_counts()

    existing = client.get("/panel/api/impact?entity=user&id=1")
    missing = client.get("/panel/api/impact?entity=user&id=999999")

    assert existing.status_code == missing.status_code == 403
    assert existing.json() == missing.json()
    assert _table_counts() == before


# ---------------------------------------------------------------------------
# Empty and populated impact per entity
# ---------------------------------------------------------------------------


def test_customer_with_no_work_returns_exact_zero_counts(client, make_user):
    customer_id = _seed_customer()
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    response = client.get(f"/panel/api/impact?entity=customer&id={customer_id}")

    assert response.status_code == 200
    assert response.json() == _impact()


def test_customer_impact_counts_match_domain_predicates_and_exclude_simulated(
    client, make_user
):
    _login(client, make_user, "impact-tech", "tech-pass", "tecnico")
    technician_id = make_user("impact-tech-target", "tech-pass", role="tecnico")
    client.post("/panel/api/logout")
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    customer_id = _seed_customer("+56911110001", "Main")
    other_id = _seed_customer("+56911110002", "Other")
    active_conversation = _seed_conversation(customer_id, state=ConversationState.BOT)
    closed_conversation = _seed_conversation(customer_id, state=ConversationState.CLOSED)
    simulated_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, simulated=True
    )
    _seed_conversation(other_id, state=ConversationState.BOT)

    open_case = _seed_case(
        customer_id, status="abierto", conversation_id=active_conversation
    )
    null_status_case = _seed_case(
        customer_id, status=None, conversation_id=closed_conversation
    )
    _seed_case(customer_id, status="cerrado", conversation_id=active_conversation)
    simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=simulated_conversation,
        simulated=True,
    )
    other_case = _seed_case(other_id, status="abierto")

    future_appointment = _seed_appointment(customer_id, open_case, technician_id)
    _seed_appointment(customer_id, open_case, technician_id, starts_at=PAST)
    _seed_appointment(
        customer_id, open_case, technician_id, status=AppointmentStatus.CANCELLED
    )
    _seed_appointment(
        customer_id, simulated_case, technician_id, starts_at=FUTURE + timedelta(hours=1)
    )
    _seed_appointment(
        other_id, other_case, technician_id, starts_at=FUTURE + timedelta(hours=2)
    )

    _seed_commitment(customer_id, active_conversation)
    _seed_commitment(customer_id, simulated_conversation)
    _seed_commitment(customer_id, active_conversation, status="cumplido", text="done")
    _seed_commitment(other_id, None)

    event_for_customer = _seed_event(
        "impact-customer-event",
        entity_type="customer",
        entity_id=str(customer_id),
        payload={"customer_id": str(customer_id)},
    )
    _seed_event(
        "impact-customer-event-case",
        entity_type="case",
        entity_id=str(open_case),
    )
    _seed_event(
        "impact-customer-event-appt",
        entity_type="appointment",
        entity_id=str(future_appointment),
    )
    _seed_event(
        "impact-customer-event-other",
        entity_type="case",
        entity_id=str(other_case),
    )
    _seed_event(
        "impact-customer-event-processed",
        entity_type="customer",
        entity_id=str(customer_id),
        status="processed",
    )

    _seed_operation(
        "impact-customer-op-customer", source_entity="customer", source_id=str(customer_id)
    )
    _seed_operation(
        "impact-customer-op-case",
        source_entity="case",
        source_id=str(open_case),
        status="retryable",
    )
    _seed_operation(
        "impact-customer-op-appt",
        source_entity="appointment",
        source_id=str(future_appointment),
    )
    _seed_operation(
        "impact-customer-op-event",
        source_entity="panel",
        source_id="panel:1",
        event_id=event_for_customer,
    )
    _seed_operation(
        "impact-customer-op-sent",
        source_entity="customer",
        source_id=str(customer_id),
        status="sent",
    )
    _seed_operation(
        "impact-customer-op-other", source_entity="customer", source_id=str(other_id)
    )

    response = client.get(f"/panel/api/impact?entity=customer&id={customer_id}")

    assert response.status_code == 200
    assert response.json() == _impact(
        open_cases=2,
        future_visits=1,
        active_conversations=1,
        pending_commitments=1,
        pending_notifications=4,
        pending_automations=3,
    )
    # null-status and historical open rows are counted; other rows are not.
    assert null_status_case != open_case


def test_user_impact_counts_assigned_work_and_isolation(client, make_user):
    _login(client, make_user, "impact-admin", "admin-pass", "admin")
    target_id = make_user("target-user", "target-pass", role="tecnico")
    other_id = make_user("other-user", "other-pass", role="operador")
    customer_id = _seed_customer("+56911110003", "User customer")

    target_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, responsible_id=target_id
    )
    target_human = _seed_conversation(
        customer_id, state=ConversationState.HUMAN, responsible_id=target_id
    )
    _seed_conversation(
        customer_id, state=ConversationState.CLOSED, responsible_id=target_id
    )
    _seed_conversation(
        customer_id, state=ConversationState.BOT, responsible_id=target_id, simulated=True
    )
    other_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, responsible_id=other_id
    )

    target_open_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=target_conversation,
        responsible_id=target_id,
    )
    _seed_case(
        customer_id,
        status=None,
        conversation_id=target_human,
        responsible_id=target_id,
    )
    _seed_case(
        customer_id,
        status="cerrado",
        conversation_id=target_conversation,
        responsible_id=target_id,
    )
    _seed_case(
        customer_id,
        status="abierto",
        conversation_id=other_conversation,
        responsible_id=other_id,
    )
    target_simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=target_conversation,
        responsible_id=target_id,
        simulated=True,
    )

    target_appointment = _seed_appointment(
        customer_id, target_open_case, target_id
    )
    _seed_appointment(customer_id, target_open_case, target_id, starts_at=PAST)
    _seed_appointment(
        customer_id,
        target_open_case,
        target_id,
        status=AppointmentStatus.CANCELLED,
    )
    _seed_appointment(
        customer_id,
        target_simulated_case,
        target_id,
        starts_at=FUTURE + timedelta(hours=1),
    )
    _seed_appointment(
        customer_id,
        target_open_case,
        other_id,
        starts_at=FUTURE + timedelta(hours=2),
    )

    _seed_commitment(customer_id, target_conversation)
    _seed_commitment(customer_id, other_conversation)
    _seed_commitment(customer_id, target_conversation, status="cumplido", text="done")

    _seed_operation(
        "impact-user-op-direct", source_entity="case", source_id="1", user_id=target_id
    )
    _seed_operation(
        "impact-user-op-retry",
        source_entity="case",
        source_id="2",
        status="retryable",
        user_id=target_id,
    )
    _seed_operation(
        "impact-user-op-sent",
        source_entity="case",
        source_id="3",
        status="sent",
        user_id=target_id,
    )
    _seed_operation(
        "impact-user-op-other", source_entity="case", source_id="4", user_id=other_id
    )
    panel_operation = _seed_operation(
        "impact-user-op-panel", source_entity="panel", source_id="panel:2"
    )
    _seed_panel_notification(target_id, panel_operation, "impact-panel-notice")

    _seed_event(
        "impact-user-event-case",
        entity_type="case",
        entity_id=str(target_open_case),
    )
    _seed_event(
        "impact-user-event-appt",
        entity_type="appointment",
        entity_id=str(target_appointment),
    )
    _seed_event(
        "impact-user-event-conv",
        entity_type="conversation",
        entity_id=str(target_conversation),
    )
    _seed_event(
        "impact-user-event-other",
        entity_type="conversation",
        entity_id=str(other_conversation),
    )
    _seed_event(
        "impact-user-event-processed",
        entity_type="case",
        entity_id=str(target_open_case),
        status="processed",
    )

    response = client.get(f"/panel/api/impact?entity=user&id={target_id}")

    assert response.status_code == 200
    assert response.json() == _impact(
        open_cases=2,
        future_visits=1,
        active_conversations=2,
        pending_commitments=1,
        pending_notifications=3,
        pending_automations=3,
    )
    assert target_appointment > 0


def test_conversation_impact_counts_its_work_and_isolation(client, make_user):
    _login(client, make_user, "impact-tech", "tech-pass", "tecnico")
    technician_id = make_user("impact-tech-target", "tech-pass", role="tecnico")
    client.post("/panel/api/logout")
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    customer_id = _seed_customer("+56911110004", "Conversation customer")
    conversation_id = _seed_conversation(customer_id, state=ConversationState.HUMAN)
    other_conversation_id = _seed_conversation(customer_id, state=ConversationState.BOT)

    open_case = _seed_case(
        customer_id, status="abierto", conversation_id=conversation_id
    )
    _seed_case(customer_id, status="cerrado", conversation_id=conversation_id)
    simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=conversation_id,
        simulated=True,
    )
    other_case = _seed_case(
        customer_id, status="abierto", conversation_id=other_conversation_id
    )

    _seed_appointment(customer_id, open_case, technician_id)
    _seed_appointment(customer_id, open_case, technician_id, starts_at=PAST)
    _seed_appointment(
        customer_id, open_case, technician_id, status=AppointmentStatus.CANCELLED
    )
    _seed_appointment(
        customer_id, simulated_case, technician_id, starts_at=FUTURE + timedelta(hours=1)
    )
    _seed_appointment(
        customer_id, other_case, technician_id, starts_at=FUTURE + timedelta(hours=2)
    )

    _seed_commitment(customer_id, conversation_id)
    _seed_commitment(customer_id, conversation_id, status="cumplido", text="done")
    _seed_commitment(customer_id, other_conversation_id)

    event_for_conversation = _seed_event(
        "impact-conv-event",
        entity_type="conversation",
        entity_id=str(conversation_id),
        payload={"conversation_id": str(conversation_id)},
    )
    _seed_event(
        "impact-conv-event-case",
        entity_type="case",
        entity_id=str(open_case),
    )
    _seed_event(
        "impact-conv-event-other",
        entity_type="case",
        entity_id=str(other_case),
    )
    _seed_event(
        "impact-conv-event-processed",
        entity_type="conversation",
        entity_id=str(conversation_id),
        status="processed",
    )

    _seed_operation(
        "impact-conv-op-conv",
        source_entity="conversation",
        source_id=str(conversation_id),
    )
    _seed_operation(
        "impact-conv-op-case",
        source_entity="case",
        source_id=str(open_case),
        status="retryable",
    )
    _seed_operation(
        "impact-conv-op-event",
        source_entity="panel",
        source_id="panel:3",
        event_id=event_for_conversation,
    )
    _seed_operation(
        "impact-conv-op-sent",
        source_entity="conversation",
        source_id=str(conversation_id),
        status="sent",
    )
    _seed_operation(
        "impact-conv-op-other",
        source_entity="conversation",
        source_id=str(other_conversation_id),
    )

    response = client.get(f"/panel/api/impact?entity=conversation&id={conversation_id}")

    assert response.status_code == 200
    assert response.json() == _impact(
        open_cases=1,
        future_visits=1,
        active_conversations=1,
        pending_commitments=1,
        pending_notifications=3,
        pending_automations=2,
    )


def test_closed_conversation_reports_zero_active_conversations_and_empty_impact(
    client, make_user
):
    customer_id = _seed_customer("+56911110005", "Closed conversation")
    conversation_id = _seed_conversation(customer_id, state=ConversationState.CLOSED)
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    response = client.get(f"/panel/api/impact?entity=conversation&id={conversation_id}")

    assert response.status_code == 200
    assert response.json() == _impact(active_conversations=0)


def test_simulated_conversation_is_not_visible_to_impact(client, make_user):
    customer_id = _seed_customer("+56911110006", "Simulated")
    simulated_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, simulated=True
    )
    _seed_case(
        customer_id,
        status="abierto",
        conversation_id=simulated_conversation,
        simulated=True,
    )
    _login(client, make_user, "impact-oper", "oper-pass", "operador")

    response = client.get(
        f"/panel/api/impact?entity=conversation&id={simulated_conversation}"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "conversation not found"
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_impact_query_is_read_only_and_writes_nothing(client, make_user):
    _login(client, make_user, "impact-admin", "admin-pass", "admin")
    target_id = make_user("impact-target", "target-pass", role="tecnico")
    customer_id = _seed_customer("+56911110007", "Read only")
    conversation_id = _seed_conversation(
        customer_id, state=ConversationState.BOT, responsible_id=target_id
    )
    case_id = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=conversation_id,
        responsible_id=target_id,
    )
    appointment_id = _seed_appointment(customer_id, case_id, target_id)
    _seed_commitment(customer_id, conversation_id)
    _seed_operation(
        "impact-readonly-op", source_entity="case", source_id=str(case_id)
    )
    _seed_event(
        "impact-readonly-event", entity_type="case", entity_id=str(case_id)
    )

    before_counts = _table_counts()
    with SessionLocal() as session:
        before_state = (
            session.get(Case, case_id).status,
            session.get(Appointment, appointment_id).status,
            session.get(Conversation, conversation_id).state,
            session.get(Conversation, conversation_id).version,
        )

    for entity, entity_id in (
        ("customer", customer_id),
        ("conversation", conversation_id),
        ("user", target_id),
    ):
        response = client.get(f"/panel/api/impact?entity={entity}&id={entity_id}")
        assert response.status_code == 200
        assert set(response.json()) == set(IMPACT_KEYS)

    assert _table_counts() == before_counts
    with SessionLocal() as session:
        after_state = (
            session.get(Case, case_id).status,
            session.get(Appointment, appointment_id).status,
            session.get(Conversation, conversation_id).state,
            session.get(Conversation, conversation_id).version,
        )
    assert after_state == before_state


def test_impact_service_injects_now_for_the_future_visit_boundary(client, make_user):
    target_id = make_user("impact-tech", "tech-pass", role="tecnico")
    customer_id = _seed_customer("+56911110008", "Boundary")
    conversation_id = _seed_conversation(customer_id)
    case_id = _seed_case(customer_id, conversation_id=conversation_id)
    _seed_appointment(customer_id, case_id, target_id, starts_at=FUTURE)

    from app.services import impact

    with SessionLocal() as session:
        assert impact.impact_for_customer(
            session, customer_id, now=FUTURE - timedelta(seconds=1)
        )["future_visits"] == 1
        assert impact.impact_for_customer(
            session, customer_id, now=FUTURE
        )["future_visits"] == 1
        assert impact.impact_for_customer(
            session, customer_id, now=FUTURE + timedelta(seconds=1)
        )["future_visits"] == 0


def test_simulated_children_do_not_leak_into_linked_notifications_or_automations(
    client, make_user
):
    """R3-001: linkage subqueries must apply the canonical simulated filter too."""
    _login(client, make_user, "impact-leak-admin", "admin-pass", "admin")
    technician_id = make_user("impact-leak-tech", "tech-pass", role="tecnico")
    customer_id = _seed_customer("+56911117777", "Leak")
    real_conversation = _seed_conversation(customer_id, state=ConversationState.BOT)
    simulated_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, simulated=True
    )
    simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=simulated_conversation,
        simulated=True,
    )
    simulated_case_on_real_conversation = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=real_conversation,
        responsible_id=technician_id,
        simulated=True,
    )
    simulated_event = _seed_event(
        "impact-leak-event",
        entity_type="case",
        entity_id=str(simulated_case),
    )
    _seed_event(
        "impact-leak-event-real-conversation",
        entity_type="case",
        entity_id=str(simulated_case_on_real_conversation),
    )
    _seed_operation(
        "impact-leak-op",
        source_entity="case",
        source_id=str(simulated_case),
        event_id=simulated_event,
    )
    _seed_operation(
        "impact-leak-op-real-conversation",
        source_entity="case",
        source_id=str(simulated_case_on_real_conversation),
    )

    customer_body = client.get(f"/panel/api/impact?entity=customer&id={customer_id}").json()
    assert customer_body["pending_notifications"] == 0
    assert customer_body["pending_automations"] == 0

    conversation_body = client.get(
        f"/panel/api/impact?entity=conversation&id={real_conversation}"
    ).json()
    assert conversation_body["pending_notifications"] == 0
    assert conversation_body["pending_automations"] == 0

    user_body = client.get(f"/panel/api/impact?entity=user&id={technician_id}").json()
    assert user_body["pending_notifications"] == 0
    assert user_body["pending_automations"] == 0


def test_simulated_child_payload_events_do_not_leak_into_customer_impact(
    client, make_user
):
    """A1: a child event cannot link to a customer through payload when simulated."""
    _login(client, make_user, "impact-a1-admin", "admin-pass", "admin")
    technician_id = make_user("impact-a1-tech", "tech-pass", role="tecnico")
    customer_id = _seed_customer("+56911118881", "A1 Customer")
    simulated_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, simulated=True
    )
    simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=simulated_conversation,
        simulated=True,
    )
    simulated_appointment = _seed_appointment(
        customer_id, simulated_case, technician_id
    )
    leaked_events = [
        _seed_event(
            "impact-a1-customer-case",
            entity_type="case",
            entity_id=str(simulated_case),
            payload={"customer_id": str(customer_id)},
        ),
        _seed_event(
            "impact-a1-customer-appt",
            entity_type="appointment",
            entity_id=str(simulated_appointment),
            payload={"customer_id": str(customer_id)},
        ),
        _seed_event(
            "impact-a1-customer-conv",
            entity_type="conversation",
            entity_id=str(simulated_conversation),
            payload={"customer_id": str(customer_id)},
        ),
    ]
    for index, event_id in enumerate(leaked_events):
        _seed_operation(
            f"impact-a1-customer-leak-{index}",
            source_entity="panel",
            source_id=f"panel:a1:{index}",
            event_id=event_id,
        )
    legitimate_event = _seed_event(
        "impact-a1-customer-nonchild",
        entity_type="customer",
        entity_id="999999",
        payload={"customer_id": str(customer_id)},
    )
    _seed_operation(
        "impact-a1-customer-nonchild-op",
        source_entity="panel",
        source_id="panel:a1:legit",
        event_id=legitimate_event,
    )

    response = client.get(f"/panel/api/impact?entity=customer&id={customer_id}")

    assert response.status_code == 200
    assert response.json() == _impact(
        pending_notifications=1,
        pending_automations=1,
    )


def test_simulated_child_payload_events_do_not_leak_into_conversation_impact(
    client, make_user
):
    """A1: a child event cannot link to a conversation through payload when simulated."""
    _login(client, make_user, "impact-a1-conv-admin", "admin-pass", "admin")
    technician_id = make_user("impact-a1-conv-tech", "tech-pass", role="tecnico")
    customer_id = _seed_customer("+56911118882", "A1 Conversation")
    conversation_id = _seed_conversation(customer_id, state=ConversationState.BOT)
    simulated_conversation = _seed_conversation(
        customer_id, state=ConversationState.BOT, simulated=True
    )
    simulated_case = _seed_case(
        customer_id,
        status="abierto",
        conversation_id=conversation_id,
        simulated=True,
    )
    simulated_appointment = _seed_appointment(
        customer_id, simulated_case, technician_id
    )
    leaked_events = [
        _seed_event(
            "impact-a1-conv-case",
            entity_type="case",
            entity_id=str(simulated_case),
            payload={"conversation_id": str(conversation_id)},
        ),
        _seed_event(
            "impact-a1-conv-appt",
            entity_type="appointment",
            entity_id=str(simulated_appointment),
            payload={"conversation_id": str(conversation_id)},
        ),
        _seed_event(
            "impact-a1-conv-simconv",
            entity_type="conversation",
            entity_id=str(simulated_conversation),
            payload={"conversation_id": str(conversation_id)},
        ),
    ]
    for index, event_id in enumerate(leaked_events):
        _seed_operation(
            f"impact-a1-conv-leak-{index}",
            source_entity="panel",
            source_id=f"panel:a1-conv:{index}",
            event_id=event_id,
        )
    legitimate_event = _seed_event(
        "impact-a1-conv-nonchild",
        entity_type="customer",
        entity_id=str(customer_id),
        payload={"conversation_id": str(conversation_id)},
    )
    _seed_operation(
        "impact-a1-conv-nonchild-op",
        source_entity="panel",
        source_id="panel:a1-conv:legit",
        event_id=legitimate_event,
    )

    response = client.get(
        f"/panel/api/impact?entity=conversation&id={conversation_id}"
    )

    assert response.status_code == 200
    assert response.json() == _impact(
        active_conversations=1,
        pending_notifications=1,
        pending_automations=1,
    )
