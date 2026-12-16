"""S9 — admin, read-only preview endpoint for automation installations."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Customer,
    DomainEvent,
    NotificationOperation,
    User,
    UserRole,
)
from app.services.automation_installations import set_enabled


def _login(client, make_user, username, password, role):
    make_user(username, password, role=role)
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def _counts() -> dict[str, int]:
    models = {
        "events": DomainEvent, "executions": AutomationExecution,
        "operations": NotificationOperation, "audit": AuditLog,
        "rules": AutomationRule,
    }
    with SessionLocal() as session:
        return {
            name: int(session.scalar(select(func.count()).select_from(model)) or 0)
            for name, model in models.items()
        }


def _due_review_appointment() -> int:
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        suffix = uuid4().int % 10**8
        customer = Customer(phone_e164=f"+569{suffix:08d}", email=f"preview-{suffix}@example.com")
        technician = User(username=f"preview-tech-{uuid4().hex[:8]}", password_hash="x", role=UserRole.TECNICO)
        session.add_all([customer, technician])
        session.flush()
        case = Case(customer_id=customer.id, service="calefont")
        session.add(case)
        session.flush()
        appointment = Appointment(
            service="calefont", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
            local_start=(now - timedelta(days=5, hours=1)).replace(tzinfo=None), timezone="UTC",
            starts_at=now - timedelta(days=5, hours=1), ends_at=now - timedelta(days=5),
            duration_minutes=60, status=AppointmentStatus.COMPLETED,
        )
        session.add(appointment)
        session.commit()
        return appointment.id


def test_preview_endpoint_requires_admin(client, make_user):
    url = "/panel/api/automation-installations/1/preview"
    assert client.get(url).status_code == 401
    _login(client, make_user, "preview-operator", "operator-pass", "operador")
    assert client.get(url).status_code == 403


def test_preview_endpoint_is_read_only_for_an_inactive_installation(client, make_user):
    _login(client, make_user, "preview-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    created = client.post(
        url,
        json={"recipe_id": "appointment_review_request", "parameters": {"channel": "whatsapp", "days_after": 3}},
    )
    assert created.status_code == 201
    installation_id = created.json()["installation"]["id"]
    _due_review_appointment()
    before = _counts()

    response = client.get(f"{url}/{installation_id}/preview")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["installation_id"] == installation_id
    assert payload["recipe_id"] == "appointment_review_request"
    assert payload["enabled"] is False
    # An inactive installation activated at this instant never promises
    # historical recovery (S4/S14), so the due-in-the-past visit is not listed.
    assert payload["items"] == []
    assert payload["summary"] == {"total": 0, "enqueue": 0, "skip": 0}
    assert _counts() == before


def test_preview_endpoint_lists_pending_items_for_an_enabled_installation(client, make_user):
    _login(client, make_user, "preview-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    appointment_id = _due_review_appointment()
    created = client.post(
        url,
        json={"recipe_id": "appointment_review_request", "parameters": {"channel": "whatsapp", "days_after": 3}},
    )
    installation_id = created.json()["installation"]["id"]
    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation_id)
        set_enabled(session, installation, True, actor="preview-admin")
        installation.activated_at = datetime.now(timezone.utc) - timedelta(days=10)
        session.commit()
    before = _counts()

    response = client.get(f"{url}/{installation_id}/preview")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["enabled"] is True
    assert payload["summary"] == {"total": 1, "enqueue": 1, "skip": 0}
    item = payload["items"][0]
    assert item["event_type"] == "appointment.review_due"
    assert item["dedupe_key"] == f"appointment:{appointment_id}:review"
    assert item["appointment_id"] == appointment_id
    assert item["outcome"] == "enqueue" and item["reason"] is None
    assert item["recipient"].startswith("+569")
    assert item["due_at"]
    assert _counts() == before


def test_preview_endpoint_unknown_and_removed_installations_are_404(client, make_user):
    _login(client, make_user, "preview-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    assert client.get(f"{url}/999999/preview").status_code == 404

    created = client.post(
        url, json={"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}},
    )
    installation_id = created.json()["installation"]["id"]
    assert client.delete(f"{url}/{installation_id}").status_code == 200

    removed = client.get(f"{url}/{installation_id}/preview")
    assert removed.status_code == 404
    assert removed.json()["detail"] == "automation installation removed"
