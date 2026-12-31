from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentCalendarSync,
    AppointmentHistory,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    Customer,
    DomainEvent,
    TechnicianAvailability,
    TechnicianVisitState,
    User,
    UserRole,
)


def test_appointment_mutations_require_authentication(client):
    response = client.post("/panel/api/appointments", json={})

    assert response.status_code == 401
    with SessionLocal() as session:
        assert session.query(AuditLog).count() == 0


def test_operator_can_book_and_conflict_is_actionable(client, make_user):
    operator_id = make_user("oper", "oper-pass", role="operador")
    technician_id = make_user("book-tech", "book-tech-pass", role="tecnico")
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56912345678")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        # F3 U5 (S4): only an active configured TECNICO is bookable; the operator
        # actor is no longer a valid technician target.
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=datetime(2026, 7, 15, 13, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 15, 17, tzinfo=timezone.utc),
        ))
        session.commit()
        customer_id, case_id = customer.id, case.id

    login = client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"})
    assert login.status_code == 200
    body = {"service": "calefont", "customer_id": customer_id, "case_id": case_id,
            "technician_id": technician_id, "local_date": "2026-07-15", "local_time": "10:00",
            "timezone": "America/Santiago", "duration_minutes": 60}
    ineligible = client.post(
        "/panel/api/appointments",
        json={**body, "technician_id": operator_id},
    )
    assert ineligible.status_code == 422
    assert ineligible.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"
    response = client.post("/panel/api/appointments", json=body)
    assert response.status_code == 200, response.text
    conflict = client.post("/panel/api/appointments", json=body)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "appointment_conflict"


def test_operator_can_read_replace_and_validate_technician_schedule(client, make_user):
    technician_id = make_user("schedule-tech", "schedule-pass", role="tecnico")
    make_user("schedule-oper", "schedule-oper-pass", role="operador")
    assert client.post("/panel/api/login", json={
        "username": "schedule-oper", "password": "schedule-oper-pass"
    }).status_code == 200

    url = f"/panel/api/technicians/{technician_id}/schedule"
    assert client.get(url).json() == {"technician_id": technician_id, "schedule": []}
    response = client.put(url, json={"schedule": [
        {"weekday": 2, "opens_at": "09:00", "closes_at": "17:00"},
    ]})
    assert response.status_code == 200
    assert response.json() == {"technician_id": technician_id, "schedule": [
        {"weekday": 2, "opens_at": "09:00:00", "closes_at": "17:00:00"},
    ]}
    assert client.get(url).json() == response.json()

    invalid = client.put(url, json={"schedule": [
        {"weekday": 8, "opens_at": "09:00", "closes_at": "17:00"},
    ]})
    assert invalid.status_code == 400
    assert invalid.json()["detail"]["code"] == "invalid_schedule"


def test_operator_cannot_book_with_an_invalid_timezone(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    technician_id = make_user("tz-tech", "tz-tech-pass", role="tecnico")
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56912345679")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=datetime(2026, 7, 15, 13, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 15, 17, tzinfo=timezone.utc),
        ))
        session.commit()
        customer_id, case_id = customer.id, case.id

    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200
    response = client.post(
        "/panel/api/appointments",
        json={"service": "calefont", "customer_id": customer_id, "case_id": case_id,
              "technician_id": technician_id, "local_date": "2026-07-15", "local_time": "10:00",
              "timezone": "Not/AZone", "duration_minutes": 60},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_timezone"


def _agenda_rows(session):
    technician = User(username="tech", password_hash="unused")
    customer = Customer(phone_e164="+56911111111", name="Ana Customer", address="Calle Uno 123", comuna="Providencia")
    session.add_all([technician, customer])
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    appointments = [
        Appointment(
            service="late", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
            local_start=datetime(2026, 7, 15, 10), timezone="America/Santiago",
            starts_at=datetime(2026, 7, 15, 14, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 15, 15, tzinfo=timezone.utc), duration_minutes=60,
        ),
        Appointment(
            service="early", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
            local_start=datetime(2026, 7, 15, 9), timezone="America/Santiago",
            starts_at=datetime(2026, 7, 15, 13, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 15, 14, tzinfo=timezone.utc), duration_minutes=60,
            status=AppointmentStatus.CANCELLED,
        ),
        Appointment(
            service="failed", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
            local_start=datetime(2026, 7, 16, 9), timezone="America/Santiago",
            starts_at=datetime(2026, 7, 16, 13, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 16, 14, tzinfo=timezone.utc), duration_minutes=60,
            status=AppointmentStatus.COMPLETED,
        ),
    ]
    session.add_all(appointments)
    session.flush()
    session.add(AppointmentCalendarSync(
        appointment_id=appointments[0].id, provider="ics", uid="uid-1", idempotency_key="key-1", status="synced",
        timezone="America/Santiago",
    ))
    session.add(AppointmentCalendarSync(
        appointment_id=appointments[2].id, provider="ics", uid="uid-2", idempotency_key="key-2", status="failed",
        timezone="America/Santiago", error="provider unavailable",
    ))
    session.commit()


def test_appointments_range_requires_authentication_and_does_not_mutate(client):
    response = client.get("/panel/api/appointments?from=2026-07-15&to=2026-07-15&timezone=America/Santiago")

    assert response.status_code == 401
    with SessionLocal() as session:
        assert session.query(AuditLog).count() == 0


def test_appointments_range_joins_orders_and_keeps_lifecycle_and_sync_independent(client, make_user):
    make_user("oper", "oper-pass")
    with SessionLocal() as session:
        _agenda_rows(session)

    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200
    response = client.get("/panel/api/appointments?from=2026-07-15&to=2026-07-16&timezone=America/Santiago")

    assert response.status_code == 200
    rows = response.json()["appointments"]
    assert [row["service"] for row in rows] == ["early", "late", "failed"]
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["sync"] == {"status": "pending", "error": None, "retry": True}
    assert rows[1]["customer_name"] == "Ana Customer"
    assert rows[1]["customer_address"] == "Calle Uno 123"
    assert rows[1]["customer_comuna"] == "Providencia"
    assert rows[1]["technician_name"] == "tech"
    assert rows[1]["starts_at"] == "2026-07-15T14:00:00+00:00"
    assert rows[1]["local_start"] == "2026-07-15T10:00:00-04:00"
    assert rows[2]["sync"] == {"status": "failed", "error": "provider unavailable", "retry": True}


def test_appointments_range_carries_the_technician_field_state(client, make_user):
    """S9: the office board reads the field visit state off the agenda list, so
    it can show what the technician marked and how long ago."""
    make_user("oper", "oper-pass")
    with SessionLocal() as session:
        _agenda_rows(session)
        late = session.query(Appointment).filter_by(service="late").one()
        late.technician_state = TechnicianVisitState.EN_ROUTE
        late.technician_state_at = datetime(2026, 7, 15, 13, 45, tzinfo=timezone.utc)
        session.commit()

    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200
    response = client.get("/panel/api/appointments?from=2026-07-15&to=2026-07-16&timezone=America/Santiago")

    assert response.status_code == 200
    rows = {row["service"]: row for row in response.json()["appointments"]}
    assert rows["late"]["technician_state"] == "en_route"
    assert rows["late"]["technician_state_at"] == "2026-07-15T13:45:00+00:00"
    # A visit the technician has not touched carries a null state, not a missing key.
    assert rows["failed"]["technician_state"] is None
    assert rows["failed"]["technician_state_at"] is None


def test_appointments_range_rejects_timezone_and_bounds_without_mutation(client, make_user):
    make_user("oper", "oper-pass")
    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200
    with SessionLocal() as session:
        audit_count = session.query(AuditLog).count()

    for query, code in (
        ("from=2026-07-15&to=2026-07-15&timezone=Not/AZone", "invalid_timezone"),
        ("from=2026-07-16&to=2026-07-15&timezone=UTC", "invalid_range"),
        ("from=2026-07-01&to=2026-08-01&timezone=UTC", "invalid_range"),
    ):
        response = client.get(f"/panel/api/appointments?{query}")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == code

    with SessionLocal() as session:
        assert session.query(AuditLog).count() == audit_count


def test_appointments_range_uses_dst_aware_local_bounds(client, make_user):
    make_user("oper", "oper-pass")
    with SessionLocal() as session:
        technician = User(username="dst-tech", password_hash="unused")
        customer = Customer(phone_e164="+56922222222", name="DST Customer")
        session.add_all([technician, customer])
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        case = Case(conversation_id=conversation.id, customer_id=customer.id)
        session.add(case)
        session.flush()
        session.add(Appointment(
            service="dst", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
            local_start=datetime(2026, 3, 8, 3, 30), timezone="America/New_York",
            starts_at=datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc),
            ends_at=datetime(2026, 3, 8, 8, 30, tzinfo=timezone.utc), duration_minutes=60,
        ))
        session.commit()

    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200
    response = client.get("/panel/api/appointments?from=2026-03-08&to=2026-03-08&timezone=America/New_York")

    assert response.status_code == 200
    row = response.json()["appointments"][0]
    assert row["local_start"] == "2026-03-08T03:30:00-04:00"
    assert row["starts_at"] == "2026-03-08T07:30:00+00:00"


def _appointment_detail_rows(session, *, with_conversation=True, summary="Conversation summary"):
    technician = User(username="detail-tech", password_hash="unused", role=UserRole.TECNICO)
    customer = Customer(phone_e164="+56933333333", name="Detail Customer", address="Pasaje Dos 45", comuna="Ñuñoa")
    session.add_all([technician, customer])
    session.flush()
    # F3 U5 (S4): reschedule validates an active configured technician; the block
    # on the 16th preserves the conflict case and the wide future block the
    # successful reschedule date, while the 18th remains explicitly unavailable.
    session.add_all([
        TechnicianAvailability(
            technician_id=technician.id,
            starts_at=datetime(2026, 7, 16, 0, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 17, 0, tzinfo=timezone.utc),
        ),
        TechnicianAvailability(
            technician_id=technician.id,
            starts_at=datetime(2034, 1, 1, tzinfo=timezone.utc),
            ends_at=datetime(2036, 1, 1, tzinfo=timezone.utc),
        ),
    ])
    conversation = None
    if with_conversation:
        conversation = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, summary=summary,
            captured_data={"nombre": "  Ana  ", "direccion": "Calle Uno", "urgencia": "alta"},
        )
        session.add(conversation)
        session.flush()
    case = Case(
        customer_id=customer.id,
        conversation_id=conversation.id if conversation else None,
        service="calefont",
    )
    session.add(case)
    session.flush()
    appointment = Appointment(
        service="calefont", customer_id=customer.id, case_id=case.id,
        technician_id=technician.id,
        local_start=datetime(2026, 7, 15, 10), timezone="America/Santiago",
        starts_at=datetime(2026, 7, 15, 14, tzinfo=timezone.utc),
        ends_at=datetime(2026, 7, 15, 15, tzinfo=timezone.utc), duration_minutes=60,
    )
    session.add(appointment)
    session.commit()
    return appointment.id, customer.id, customer.name, case.id, case.conversation_id


def _get_appointment_detail(client, make_user, appointment_setup):
    make_user("detail-oper", "detail-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *expected = appointment_setup(session)
    assert client.post(
        "/panel/api/login", json={"username": "detail-oper", "password": "detail-pass"}
    ).status_code == 200
    return client.get(f"/panel/api/appointments/{appointment_id}"), expected


def test_appointment_detail_embeds_conversation_summary_and_related_records(client, make_user):
    response, expected = _get_appointment_detail(
        client, make_user, lambda session: _appointment_detail_rows(session)
    )

    assert response.status_code == 200
    payload = response.json()
    customer_id, customer_name, case_id, conversation_id = expected
    assert payload["conversation_summary"] == "Conversation summary"
    assert payload["conversation_captured"] == {"name": "Ana", "address": "Calle Uno"}
    assert payload["customer"] == {"id": customer_id, "name": customer_name, "address": "Pasaje Dos 45", "comuna": "Ñuñoa"}
    assert payload["case"] == {"id": case_id, "conversation_id": conversation_id}
    assert conversation_id is not None
    assert set(payload["appointment"]) == {
        "id", "service", "customer_id", "case_id", "technician_id", "local_start",
        "timezone", "starts_at", "ends_at", "duration_minutes", "status", "history",
        "technician_state", "technician_state_at",
    }


def test_appointment_detail_manual_case_has_no_conversation_summary(client, make_user):
    response, expected = _get_appointment_detail(
        client, make_user,
        lambda session: _appointment_detail_rows(session, with_conversation=False),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["conversation_summary"] is None
    assert payload["conversation_captured"] is None
    assert payload["case"]["conversation_id"] is None
    assert payload["customer"]["id"] == expected[0]


def test_appointment_detail_conversation_without_summary_is_successful(client, make_user):
    response, expected = _get_appointment_detail(
        client, make_user,
        lambda session: _appointment_detail_rows(session, summary=None),
    )

    assert response.status_code == 200
    assert response.json()["conversation_summary"] is None
    assert response.json()["case"]["conversation_id"] == expected[3]


def test_appointment_detail_unknown_id_is_not_found(client, make_user):
    make_user("detail-oper", "detail-pass", role="operador")
    assert client.post(
        "/panel/api/login", json={"username": "detail-oper", "password": "detail-pass"}
    ).status_code == 200

    response = client.get("/panel/api/appointments/999999999")

    assert response.status_code == 404
    assert response.json()["detail"] == "appointment not found"


@pytest.mark.parametrize("outcome", ["completed", "no_show"])
def test_operator_can_close_booked_appointment_and_unknown_outcome_is_rejected(client, make_user, outcome):
    make_user("close-oper", "close-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *_ = _appointment_detail_rows(session)
    assert client.post("/panel/api/login", json={"username": "close-oper", "password": "close-pass"}).status_code == 200

    response = client.post(f"/panel/api/appointments/{appointment_id}/close", json={"outcome": outcome, "reason": "finished"})
    assert response.status_code == 200
    assert response.json()["appointment"]["status"] == outcome
    assert client.post(f"/panel/api/appointments/{appointment_id}/close", json={"outcome": "unknown"}).status_code == 422
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        history = session.query(AppointmentHistory).filter_by(appointment_id=appointment_id).order_by(AppointmentHistory.id).all()
        assert [entry.action for entry in history] == [outcome]
        assert session.query(AuditLog).filter_by(action=f"appointment.{outcome}", entity_id=str(appointment_id)).count() == 1


def test_close_rejects_non_booked_and_unknown_appointments(client, make_user):
    make_user("close-oper", "close-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *_ = _appointment_detail_rows(session)
        session.query(Appointment).filter_by(id=appointment_id).update({"status": AppointmentStatus.CANCELLED})
        session.commit()
    assert client.post("/panel/api/login", json={"username": "close-oper", "password": "close-pass"}).status_code == 200

    refused = client.post(f"/panel/api/appointments/{appointment_id}/close", json={"outcome": "no_show"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "invalid_lifecycle", "message": "only booked appointments can be closed"}
    missing = client.post("/panel/api/appointments/999999999/close", json={"outcome": "completed"})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "appointment not found"


def _overdue_test_rows(session):
    technician = User(username="overdue-tech", password_hash="unused")
    session.add(technician)
    session.flush()
    now = datetime.now(timezone.utc)
    rows = []
    for index, (offset_days, status) in enumerate((
        (5, AppointmentStatus.BOOKED),
        (2, AppointmentStatus.BOOKED),
        (-2, AppointmentStatus.BOOKED),
        (8, AppointmentStatus.COMPLETED),
        (7, AppointmentStatus.CANCELLED),
        (6, AppointmentStatus.NO_SHOW),
    )):
        customer = Customer(phone_e164=f"+569800000{index:03d}", name=f"Customer {index}")
        session.add(customer)
        session.flush()
        case = Case(customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        starts_at = now - timedelta(days=offset_days)
        appointment = Appointment(
            service=f"overdue-{index}", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_start=starts_at.replace(tzinfo=None),
            timezone="UTC", starts_at=starts_at, ends_at=starts_at + timedelta(hours=1),
            duration_minutes=60, status=status,
        )
        session.add(appointment)
        rows.append(appointment)
    session.commit()
    return [row.id for row in rows]


def test_overdue_appointments_only_lists_past_booked_oldest_first(client, make_user):
    make_user("overdue-oper", "overdue-pass", role="operador")
    with SessionLocal() as session:
        ids = _overdue_test_rows(session)
    assert client.post("/panel/api/login", json={
        "username": "overdue-oper", "password": "overdue-pass"
    }).status_code == 200

    response = client.get("/panel/api/appointments/overdue")

    assert response.status_code == 200
    assert [row["id"] for row in response.json()["appointments"]] == [ids[0], ids[1]]
    assert [row["service"] for row in response.json()["appointments"]] == ["overdue-0", "overdue-1"]
    assert response.json()["appointments"][0].get("customer_name") == "Customer 0"


def test_bulk_close_reports_database_failure_and_continues(client, make_user, monkeypatch):
    from app.services import scheduling

    make_user("bulk-oper", "bulk-pass", role="operador")
    with SessionLocal() as session:
        ids = _overdue_test_rows(session)[:2]
    assert client.post("/panel/api/login", json={
        "username": "bulk-oper", "password": "bulk-pass"
    }).status_code == 200

    close = scheduling.close

    def close_with_one_failure(session, appointment, *, outcome, actor, reason=None):
        if appointment.id == ids[0]:
            raise SQLAlchemyError("injected database failure")
        return close(session, appointment, outcome=outcome, actor=actor, reason=reason)

    monkeypatch.setattr(scheduling, "close", close_with_one_failure)
    client._transport.raise_server_exceptions = False

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": ids, "outcome": "completed",
    })

    assert response.status_code == 200
    assert response.json() == {
        "closed": 1, "failed": 1,
        "results": [
            {"id": ids[0], "ok": False, "outcome": "completed", "error": "database error while closing appointment"},
            {"id": ids[1], "ok": True, "outcome": "completed", "error": None},
        ],
    }
    with SessionLocal() as session:
        assert session.get(Appointment, ids[0]).status is AppointmentStatus.BOOKED
        assert session.get(Appointment, ids[1]).status is AppointmentStatus.COMPLETED


@pytest.mark.parametrize("outcome", ["completed", "no_show"])
def test_bulk_close_closes_each_row_with_history_and_audit(client, make_user, outcome):
    make_user("bulk-oper", "bulk-pass", role="operador")
    with SessionLocal() as session:
        ids = _overdue_test_rows(session)[:2]
    assert client.post("/panel/api/login", json={
        "username": "bulk-oper", "password": "bulk-pass"
    }).status_code == 200

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": ids, "outcome": outcome,
    })

    assert response.status_code == 200
    assert response.json() == {
        "closed": 2, "failed": 0,
        "results": [{"id": item_id, "ok": True, "outcome": outcome, "error": None} for item_id in ids],
    }
    with SessionLocal() as session:
        for item_id in ids:
            appointment = session.get(Appointment, item_id)
            history = session.query(AppointmentHistory).filter_by(appointment_id=item_id).one()
            audit = session.query(AuditLog).filter_by(
                action=f"appointment.{outcome}", entity_id=str(item_id)
            ).one()
            event = session.query(DomainEvent).filter_by(
                event_type=f"appointment.{outcome}", entity_id=str(item_id)
            ).one()
            assert appointment.status.value == outcome
            assert history.action == outcome and history.actor == "bulk-oper"
            assert audit.actor == "bulk-oper"
            assert event.event_type == f"appointment.{outcome}"


def test_bulk_close_reports_closed_row_and_continues_other_rows(client, make_user):
    make_user("bulk-oper", "bulk-pass", role="operador")
    with SessionLocal() as session:
        ids = _overdue_test_rows(session)[:3]
        session.query(Appointment).filter_by(id=ids[1]).update({"status": AppointmentStatus.COMPLETED})
        session.commit()
    assert client.post("/panel/api/login", json={
        "username": "bulk-oper", "password": "bulk-pass"
    }).status_code == 200

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": ids, "outcome": "no_show",
    })

    assert response.status_code == 200
    payload = response.json()
    assert (payload["closed"], payload["failed"]) == (2, 1)
    assert [result["ok"] for result in payload["results"]] == [True, False, True]
    assert payload["results"][1]["id"] == ids[1]
    assert payload["results"][1]["error"] == "only booked appointments can be closed"
    with SessionLocal() as session:
        assert [session.get(Appointment, item_id).status.value for item_id in ids] == [
            "no_show", "completed", "no_show"
        ]


def test_bulk_close_rejects_invalid_outcome_without_mutation(client, make_user):
    make_user("bulk-oper", "bulk-pass", role="operador")
    with SessionLocal() as session:
        ids = _overdue_test_rows(session)[:2]
    assert client.post("/panel/api/login", json={
        "username": "bulk-oper", "password": "bulk-pass"
    }).status_code == 200
    with SessionLocal() as session:
        audit_count = session.query(AuditLog).count()

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": ids, "outcome": "guess",
    })

    assert response.status_code == 422
    with SessionLocal() as session:
        assert [session.get(Appointment, item_id).status for item_id in ids] == [
            AppointmentStatus.BOOKED, AppointmentStatus.BOOKED
        ]
        assert session.query(AuditLog).count() == audit_count


@pytest.mark.parametrize("ids", [[], list(range(1, 102))])
def test_bulk_close_rejects_empty_and_oversized_batches(client, make_user, ids):
    make_user("bulk-oper", "bulk-pass", role="operador")
    assert client.post("/panel/api/login", json={
        "username": "bulk-oper", "password": "bulk-pass"
    }).status_code == 200

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": ids, "outcome": "completed",
    })

    assert response.status_code == 422


def test_bulk_close_is_operator_only(client, make_user):
    make_user("bulk-tech", "bulk-tech-pass", role="tecnico")
    assert client.post("/panel/api/login", json={
        "username": "bulk-tech", "password": "bulk-tech-pass"
    }).status_code == 200

    response = client.post("/panel/api/appointments/bulk-close", json={
        "appointment_ids": [1], "outcome": "completed",
    })

    assert response.status_code == 403


def test_appointment_detail_and_single_close_behaviour_remains_available(client, make_user):
    make_user("preserve-oper", "preserve-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *_ = _appointment_detail_rows(session)
    assert client.post("/panel/api/login", json={
        "username": "preserve-oper", "password": "preserve-pass"
    }).status_code == 200

    detail = client.get(f"/panel/api/appointments/{appointment_id}")
    assert detail.status_code == 200
    assert detail.json()["appointment"]["id"] == appointment_id
    closed = client.post(f"/panel/api/appointments/{appointment_id}/close", json={
        "outcome": "completed",
    })
    assert closed.status_code == 200
    assert closed.json()["appointment"]["status"] == "completed"


def test_operator_can_reschedule_appointment_through_patch(client, make_user):
    make_user("reschedule-oper", "reschedule-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *_ = _appointment_detail_rows(session)
        technician_id = session.get(Appointment, appointment_id).technician_id
    assert client.post("/panel/api/login", json={"username": "reschedule-oper", "password": "reschedule-pass"}).status_code == 200

    response = client.patch(f"/panel/api/appointments/{appointment_id}", json={
        "local_date": "2035-12-15", "local_time": "10:30", "timezone": "America/Santiago",
        "duration_minutes": 90, "technician_id": technician_id,
    })

    assert response.status_code == 200
    assert response.json()["appointment"]["local_start"].startswith("2035-12-15T10:30:00")


def _reschedule_setup(client, make_user):
    make_user("reschedule-oper", "reschedule-pass", role="operador")
    with SessionLocal() as session:
        appointment_id, *_ = _appointment_detail_rows(session)
        technician_id = session.get(Appointment, appointment_id).technician_id
    assert client.post("/panel/api/login", json={"username": "reschedule-oper", "password": "reschedule-pass"}).status_code == 200
    return appointment_id, technician_id


def _reschedule_body(technician_id, **overrides):
    body = {"local_date": "2026-07-16", "local_time": "11:00", "timezone": "America/Santiago", "duration_minutes": 60, "technician_id": technician_id}
    body.update(overrides)
    return body


def test_reschedule_rejects_terminal_and_unknown_appointments(client, make_user):
    appointment_id, technician_id = _reschedule_setup(client, make_user)
    with SessionLocal() as session:
        session.query(Appointment).filter_by(id=appointment_id).update({"status": AppointmentStatus.CANCELLED})
        session.commit()

    refused = client.patch(f"/panel/api/appointments/{appointment_id}", json=_reschedule_body(technician_id))
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "invalid_lifecycle", "message": "only booked appointments can be rescheduled"}

    missing = client.patch("/panel/api/appointments/999999999", json=_reschedule_body(technician_id))
    assert missing.status_code == 404
    assert missing.json()["detail"] == "appointment not found"


def test_reschedule_maps_slot_errors_to_actionable_codes(client, make_user):
    appointment_id, technician_id = _reschedule_setup(client, make_user)
    url = f"/panel/api/appointments/{appointment_id}"

    for moment in ({"local_date": "2026-09-06", "local_time": "00:30"}, {"local_date": "2026-04-04", "local_time": "23:30"}):
        response = client.patch(url, json=_reschedule_body(technician_id, **moment))
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_local_time"

    unknown_zone = client.patch(url, json=_reschedule_body(technician_id, timezone="not/a-zone"))
    assert unknown_zone.status_code == 400
    assert unknown_zone.json()["detail"]["code"] == "invalid_timezone"

    assert client.patch(url, json=_reschedule_body(technician_id, duration_minutes=0)).status_code == 422


def test_reschedule_reports_conflict_and_unavailable_slots(client, make_user):
    appointment_id, technician_id = _reschedule_setup(client, make_user)
    url = f"/panel/api/appointments/{appointment_id}"
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56900000009", name="Otra Cliente")
        session.add(customer)
        session.flush()
        case = Case(customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        session.add(Appointment(
            service="calefont", customer_id=customer.id, case_id=case.id, technician_id=technician_id,
            local_start=datetime(2026, 7, 16, 10, 30), timezone="America/Santiago",
            starts_at=datetime(2026, 7, 16, 14, 30, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 16, 15, 30, tzinfo=timezone.utc), duration_minutes=60,
        ))
        session.commit()

    conflict = client.patch(url, json=_reschedule_body(technician_id))
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "appointment_conflict"

    with SessionLocal() as session:
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=datetime(2026, 7, 20, 8, tzinfo=timezone.utc),
            ends_at=datetime(2026, 7, 20, 12, tzinfo=timezone.utc),
        ))
        session.commit()

    unavailable = client.patch(url, json=_reschedule_body(technician_id, local_date="2026-07-18", local_time="10:00"))
    assert unavailable.status_code == 409
    assert unavailable.json()["detail"]["code"] == "technician_unavailable"


# ---------------------------------------------------------------------------
# F3 U5 (S4, S16/D-3) — technician eligibility and manual configuration exception
# ---------------------------------------------------------------------------


def _linked_booking_rows(phone="+56912340001"):
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone)
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
        session.add(case)
        session.commit()
        return customer.id, case.id


def _booking_body(customer_id, case_id, technician_id, **overrides):
    body = {
        "service": "calefont",
        "customer_id": customer_id,
        "case_id": case_id,
        "technician_id": technician_id,
        "local_date": "2030-07-15",
        "local_time": "10:00",
        "timezone": "UTC",
        "duration_minutes": 60,
    }
    body.update(overrides)
    return body


def _login_as(client, make_user, username, password, role):
    user_id = make_user(username, password, role=role)
    assert client.post("/panel/api/login", json={"username": username, "password": password}).status_code == 200
    return user_id


def _snapshot_booking_state():
    with SessionLocal() as session:
        return {
            "appointments": session.query(Appointment).count(),
            "booked_audits": session.query(AuditLog).filter_by(action="appointment.booked").count(),
            "exception_audits": session.query(AuditLog).filter_by(
                action="appointment.manual_configuration_exception"
            ).count(),
        }


def test_booking_rejects_an_active_operator_as_technician(client, make_user):
    operator_id = _login_as(client, make_user, "elig-oper", "elig-pass", "operador")
    customer_id, case_id = _linked_booking_rows()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(customer_id, case_id, operator_id),
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"
    assert _snapshot_booking_state() == {
        "appointments": 0, "booked_audits": 0, "exception_audits": 0,
    }


def test_booking_rejects_an_unconfigured_technician_without_exception(client, make_user):
    make_user("elig-oper", "elig-pass", role="operador")
    technician_id = make_user("unconfigured-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    assert client.post("/panel/api/login", json={"username": "elig-oper", "password": "elig-pass"}).status_code == 200

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(customer_id, case_id, technician_id),
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "TECHNICIAN_NOT_CONFIGURED"
    assert _snapshot_booking_state() == {
        "appointments": 0, "booked_audits": 0, "exception_audits": 0,
    }


def test_booking_accepts_a_configured_active_technician_normally(client, make_user):
    make_user("elig-oper", "elig-pass", role="operador")
    technician_id = make_user("configured-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    with SessionLocal() as session:
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=datetime(2030, 7, 15, 9, tzinfo=timezone.utc),
            ends_at=datetime(2030, 7, 15, 12, tzinfo=timezone.utc),
        ))
        session.commit()
    assert client.post("/panel/api/login", json={"username": "elig-oper", "password": "elig-pass"}).status_code == 200

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(customer_id, case_id, technician_id),
    )

    assert response.status_code == 200, response.text
    assert _snapshot_booking_state()["exception_audits"] == 0


def test_manual_configuration_exception_allows_unconfigured_technician_and_audits(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("exception-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(
            customer_id, case_id, technician_id,
            allow_unconfigured_technician=True,
            reason="técnico nuevo sin horario cargado",
        ),
    )

    assert response.status_code == 200, response.text
    appointment_id = response.json()["appointment"]["id"]
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert appointment.technician_id == technician_id
        audit = session.query(AuditLog).filter_by(
            action="appointment.manual_configuration_exception",
            entity_id=str(appointment_id),
        ).one()
        assert audit.actor == "elig-admin"
        assert audit.after["technician_id"] == technician_id
        assert audit.after["appointment_id"] == appointment_id
        assert audit.after["reason"] == "técnico nuevo sin horario cargado"


def test_manual_configuration_exception_requires_a_non_empty_reason(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("exception-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()

    for reason in (None, "", "   "):
        body = _booking_body(
            customer_id, case_id, technician_id,
            allow_unconfigured_technician=True,
        )
        if reason is not None:
            body["reason"] = reason
        response = client.post("/panel/api/appointments", json=body)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "INVALID_PAYLOAD"

    assert _snapshot_booking_state() == {
        "appointments": 0, "booked_audits": 0, "exception_audits": 0,
    }


def test_manual_configuration_exception_never_applies_to_inactive_technician(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("inactive-tech", "tech-pass", role="tecnico")
    with SessionLocal() as session:
        session.get(User, technician_id).active = False
        session.commit()
    customer_id, case_id = _linked_booking_rows()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(
            customer_id, case_id, technician_id,
            allow_unconfigured_technician=True,
            reason="intento sobre desactivado",
        ),
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"
    assert _snapshot_booking_state() == {
        "appointments": 0, "booked_audits": 0, "exception_audits": 0,
    }


def test_manual_configuration_exception_never_overrides_configured_unavailability(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("blocked-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    with SessionLocal() as session:
        session.add(TechnicianAvailability(
            technician_id=technician_id,
            starts_at=datetime(2030, 7, 15, 9, tzinfo=timezone.utc),
            ends_at=datetime(2030, 7, 15, 11, tzinfo=timezone.utc),
        ))
        session.commit()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(
            customer_id, case_id, technician_id, local_time="12:00",
            allow_unconfigured_technician=True,
            reason="no debería saltarse el bloqueo",
        ),
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "technician_unavailable"
    assert _snapshot_booking_state()["exception_audits"] == 0
    assert _snapshot_booking_state()["appointments"] == 0


def test_manual_configuration_exception_never_ignores_overlaps(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("overlap-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    other_customer_id, other_case_id = _linked_booking_rows("+56912340002")
    with SessionLocal() as session:
        session.add(Appointment(
            service="calefont", customer_id=other_customer_id, case_id=other_case_id,
            technician_id=technician_id,
            local_start=datetime(2030, 7, 15, 10), timezone="UTC",
            starts_at=datetime(2030, 7, 15, 10, tzinfo=timezone.utc),
            ends_at=datetime(2030, 7, 15, 11, tzinfo=timezone.utc),
            duration_minutes=60,
        ))
        session.commit()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(
            customer_id, case_id, technician_id,
            allow_unconfigured_technician=True,
            reason="no debería saltarse el solape",
        ),
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "appointment_conflict"
    assert _snapshot_booking_state()["appointments"] == 1
    assert _snapshot_booking_state()["exception_audits"] == 0


def test_reschedule_validates_configuration_and_audits_manual_exception(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    technician_id = make_user("reschedule-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    with SessionLocal() as session:
        appointment = Appointment(
            service="calefont", customer_id=customer_id, case_id=case_id,
            technician_id=technician_id,
            local_start=datetime(2030, 7, 14, 10), timezone="UTC",
            starts_at=datetime(2030, 7, 14, 10, tzinfo=timezone.utc),
            ends_at=datetime(2030, 7, 14, 11, tzinfo=timezone.utc),
            duration_minutes=60,
        )
        session.add(appointment)
        session.commit()
        appointment_id = appointment.id

    refused = client.patch(
        f"/panel/api/appointments/{appointment_id}",
        json={
            "local_date": "2030-07-15", "local_time": "10:00", "timezone": "UTC",
            "duration_minutes": 60, "technician_id": technician_id,
        },
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "TECHNICIAN_NOT_CONFIGURED"
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).local_start == datetime(2030, 7, 14, 10)
        assert session.query(AuditLog).filter_by(
            action="appointment.manual_configuration_exception"
        ).count() == 0

    accepted = client.patch(
        f"/panel/api/appointments/{appointment_id}",
        json={
            "local_date": "2030-07-15", "local_time": "10:00", "timezone": "UTC",
            "duration_minutes": 60, "technician_id": technician_id,
            "allow_unconfigured_technician": True,
            "reason": "reagenda excepcional",
        },
    )
    assert accepted.status_code == 200, accepted.text
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).local_start == datetime(2030, 7, 15, 10)
        audit = session.query(AuditLog).filter_by(
            action="appointment.manual_configuration_exception",
            entity_id=str(appointment_id),
        ).one()
        assert audit.actor == "elig-admin"
        assert audit.after["technician_id"] == technician_id
        assert audit.after["reason"] == "reagenda excepcional"


def test_reschedule_rejects_ineligible_technician(client, make_user):
    _login_as(client, make_user, "elig-admin", "elig-pass", "admin")
    operator_id = make_user("reschedule-oper-target", "oper-pass", role="operador")
    technician_id = make_user("reschedule-valid-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()
    with SessionLocal() as session:
        appointment = Appointment(
            service="calefont", customer_id=customer_id, case_id=case_id,
            technician_id=technician_id,
            local_start=datetime(2030, 7, 14, 10), timezone="UTC",
            starts_at=datetime(2030, 7, 14, 10, tzinfo=timezone.utc),
            ends_at=datetime(2030, 7, 14, 11, tzinfo=timezone.utc),
            duration_minutes=60,
        )
        session.add(appointment)
        session.commit()
        appointment_id = appointment.id

    response = client.patch(
        f"/panel/api/appointments/{appointment_id}",
        json={
            "local_date": "2030-07-15", "local_time": "10:00", "timezone": "UTC",
            "duration_minutes": 60, "technician_id": operator_id,
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).technician_id == technician_id


def test_availability_and_schedule_routes_validate_technician_identity(client, make_user):
    operator_id = _login_as(client, make_user, "identity-oper", "identity-pass", "operador")
    inactive_id = make_user("identity-inactive", "inactive-pass", role="tecnico")
    with SessionLocal() as session:
        session.get(User, inactive_id).active = False
        session.commit()

    params = {"starts_at": "2030-07-15T09:00:00+00:00", "ends_at": "2030-07-15T10:00:00+00:00"}
    missing_availability = client.get("/panel/api/availability/999999", params=params)
    assert missing_availability.status_code == 404
    assert missing_availability.json()["error"]["code"] == "TECHNICIAN_NOT_FOUND"

    for bad_id in (operator_id, inactive_id):
        ineligible = client.get(f"/panel/api/availability/{bad_id}", params=params)
        assert ineligible.status_code == 422
        assert ineligible.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"

        assert client.get(f"/panel/api/technicians/{bad_id}/schedule").status_code == 422
        put = client.put(
            f"/panel/api/technicians/{bad_id}/schedule",
            json={"schedule": [{"weekday": 2, "opens_at": "09:00", "closes_at": "17:00"}]},
        )
        assert put.status_code == 422
        assert put.json()["error"]["code"] == "INELIGIBLE_TECHNICIAN"

    assert client.get("/panel/api/technicians/999999/schedule").status_code == 404
    missing_schedule = client.put(
        "/panel/api/technicians/999999/schedule",
        json={"schedule": [{"weekday": 2, "opens_at": "09:00", "closes_at": "17:00"}]},
    )
    assert missing_schedule.status_code == 404
    assert missing_schedule.json()["error"]["code"] == "TECHNICIAN_NOT_FOUND"


def test_historical_visit_with_inactive_technician_is_readable_closable_and_cancellable(client, make_user):
    _login_as(client, make_user, "history-oper", "history-pass", "operador")
    technician_id = make_user("history-tech", "tech-pass", role="tecnico")
    with SessionLocal() as session:
        session.get(User, technician_id).active = False
        session.commit()
    customer_id, case_id = _linked_booking_rows()
    with SessionLocal() as session:
        closeable = Appointment(
            service="calefont", customer_id=customer_id, case_id=case_id,
            technician_id=technician_id,
            local_start=datetime(2026, 1, 10, 10), timezone="UTC",
            starts_at=datetime(2026, 1, 10, 10, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 10, 11, tzinfo=timezone.utc),
            duration_minutes=60,
        )
        cancellable = Appointment(
            service="calefont", customer_id=customer_id, case_id=case_id,
            technician_id=technician_id,
            local_start=datetime(2026, 1, 11, 10), timezone="UTC",
            starts_at=datetime(2026, 1, 11, 10, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 11, 11, tzinfo=timezone.utc),
            duration_minutes=60,
        )
        session.add_all([closeable, cancellable])
        session.commit()
        closeable_id, cancellable_id = closeable.id, cancellable.id

    assert client.get(f"/panel/api/appointments/{closeable_id}").status_code == 200
    assert client.post(
        f"/panel/api/appointments/{closeable_id}/close",
        json={"outcome": "completed"},
    ).status_code == 200
    assert client.post(
        f"/panel/api/appointments/{cancellable_id}/cancel",
        json={"reason": "histórica"},
    ).status_code == 200
    with SessionLocal() as session:
        assert session.get(Appointment, closeable_id).status is AppointmentStatus.COMPLETED
        assert session.get(Appointment, cancellable_id).status is AppointmentStatus.CANCELLED


def test_operator_exception_is_allowed_and_legacy_availability_detail_is_preserved(client, make_user):
    _login_as(client, make_user, "operator-exc", "exc-pass", "operador")
    technician_id = make_user("operator-exc-tech", "tech-pass", role="tecnico")
    customer_id, case_id = _linked_booking_rows()

    response = client.post(
        "/panel/api/appointments",
        json=_booking_body(
            customer_id, case_id, technician_id,
            allow_unconfigured_technician=True,
            reason="operador autorizado sin horario",
        ),
    )

    assert response.status_code == 200, response.text
    appointment_id = response.json()["appointment"]["id"]
    with SessionLocal() as session:
        audit = session.query(AuditLog).filter_by(
            action="appointment.manual_configuration_exception",
            entity_id=str(appointment_id),
        ).one()
        assert audit.actor == "operator-exc"
        assert audit.after["reason"] == "operador autorizado sin horario"

    legacy = client.get(
        f"/panel/api/availability/{technician_id}",
        params={
            "starts_at": "2030-07-15T10:00:00+00:00",
            "ends_at": "2030-07-15T09:00:00+00:00",
        },
    )
    assert legacy.status_code == 400
    assert legacy.json() == {"detail": "availability interval must be positive"}


def test_reschedule_rejects_archived_customer_with_customer_archived_409(
    client, make_user
):
    appointment_id, technician_id = _reschedule_setup(client, make_user)
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        customer = session.get(Customer, appointment.customer_id)
        customer.archived_at = datetime.now(timezone.utc)
        before = (
            appointment.local_start,
            appointment.starts_at,
            appointment.technician_id,
            appointment.duration_minutes,
        )
        session.commit()

    response = client.patch(
        f"/panel/api/appointments/{appointment_id}",
        json=_reschedule_body(
            technician_id, local_date="2026-07-17", local_time="12:00"
        ),
    )

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "customer_archived"
    assert "archivado" in detail["message"].lower()
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert (
            appointment.local_start,
            appointment.starts_at,
            appointment.technician_id,
            appointment.duration_minutes,
        ) == before
        assert session.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.action == "appointment.rescheduled"
            )
        ) == 0
