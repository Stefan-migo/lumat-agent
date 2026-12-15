"""Runtime coverage for the approval-gated assistant customer write tools (S1, S2)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import consume_approval, issue_approval
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool, get_tool
from app.db import SessionLocal
from app.models import AuditLog, Customer
from app.services import customers
from app.services.prompts import load_assistant_config

CREATE = "customers.create"
UPDATE = "customers.update"


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _approval(tool: str, arguments: dict) -> dict:
    normalized = get_tool(tool).args_model.model_validate(arguments).model_dump()
    plan = {"tool": tool, "arguments": normalized}
    approval = issue_approval(plan)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _execute(session, tool, arguments, *, role="admin"):
    return execute_tool(
        session,
        tool,
        arguments,
        approval=_approval(tool, arguments),
        whitelist=_whitelist(),
        role=role,
    )


def _seed_customer(**fields) -> int:
    phone = fields.pop("phone", "+56911112222")
    with SessionLocal() as session:
        customer = customers.create_customer(session, phone, actor="oper", **fields)
        session.commit()
        return customer.id


def _counts() -> tuple[int, int]:
    with SessionLocal() as session:
        return (
            session.scalar(select(func.count()).select_from(Customer)),
            session.scalar(select(func.count()).select_from(AuditLog)),
        )


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_customer_create_creates_ficha_audits_and_returns_bounded_projection(migrated_db, role):
    arguments = {
        "phone": "+56 9 1234 5678",
        "name": "Marcela Fuentes",
        "email": "marcela@example.com",
        "comuna": "Ñuñoa",
        "address": "Av. Grecia 1234",
    }
    with SessionLocal() as session:
        result = _execute(session, CREATE, arguments, role=role)
        session.commit()

    assert result["status"] == "completed"
    assert result["read_only"] is False
    customer_id = result["result"]["id"]
    assert result["result"] == {
        "id": customer_id,
        "name": "Marcela Fuentes",
        "phone_e164": "+56912345678",
        "state": "nuevo",
        "consent_status": False,
        "email": "marcela@example.com",
        "comuna": "Ñuñoa",
        "address": "Av. Grecia 1234",
        "archived_at": None,
    }
    with SessionLocal() as session:
        row = session.get(Customer, customer_id)
        assert row.phone_e164 == "+56912345678"
        assert row.name == "Marcela Fuentes"
        audits = session.scalars(select(AuditLog).where(AuditLog.action == "customer.created")).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.entity == "customer"
        assert audit.entity_id == str(customer_id)
        assert audit.before is None
        assert audit.after == {"phone_e164": "+56912345678", "channel": "panel"}


def test_customer_create_rejects_duplicate_phone_without_changing_rows_or_audit(migrated_db):
    existing_id = _seed_customer(phone="+56911112222", name="Ana")
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError) as refused:
            _execute(session, CREATE, {"phone": "+56 9 1111 2222", "name": "Otra"})

    assert str(existing_id) in str(refused.value)
    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, existing_id).name == "Ana"
        created = session.scalars(select(AuditLog).where(AuditLog.action == "customer.created")).all()
        assert len(created) == 1
        assert created[0].actor == "oper"


@pytest.mark.parametrize("phone", ["", "   ", "sin-digitos"])
def test_customer_create_rejects_unnormalizable_phone_without_changing_rows_or_audit(
    migrated_db, phone
):
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="phone cannot be normalized to E.164"):
            _execute(session, CREATE, {"phone": phone})

    assert _counts() == before


def test_customer_create_requires_consumed_approval(migrated_db):
    arguments = {"phone": "+56912345678", "name": "Marcela"}
    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="requires consumed exact approval"):
            execute_tool(session, CREATE, arguments, whitelist=_whitelist(), role="admin")

    assert _counts() == (0, 0)


def test_customer_update_writes_only_provided_fields_and_audits_changes(migrated_db):
    customer_id = _seed_customer(
        phone="+56911112222",
        name="Ana",
        email="old@example.com",
        comuna="Santiago",
        address="Calle 1",
    )
    arguments = {
        "customer_id": customer_id,
        "name": "Ana Nueva",
        "email": "new@example.com",
        "comuna": None,
    }
    with SessionLocal() as session:
        result = _execute(session, UPDATE, arguments)
        session.commit()

    assert result["status"] == "completed"
    assert result["read_only"] is False
    assert result["result"] == {
        "id": customer_id,
        "name": "Ana Nueva",
        "phone_e164": "+56911112222",
        "state": "nuevo",
        "consent_status": False,
        "email": "new@example.com",
        "comuna": "Santiago",
        "address": "Calle 1",
        "archived_at": None,
    }
    with SessionLocal() as session:
        row = session.get(Customer, customer_id)
        assert (row.name, row.email, row.comuna, row.address) == (
            "Ana Nueva",
            "new@example.com",
            "Santiago",
            "Calle 1",
        )
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.profile_updated")
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.entity == "customer"
        assert audit.entity_id == str(customer_id)
        assert audit.before == {"name": "Ana", "email": "old@example.com"}
        assert audit.after == {"name": "Ana Nueva", "email": "new@example.com"}


def test_customer_update_explicit_none_does_not_clear_and_audits_nothing(migrated_db):
    customer_id = _seed_customer(
        phone="+56911112222",
        name="Ana",
        email="old@example.com",
        comuna="Santiago",
        address="Calle 1",
    )
    before = _counts()

    with SessionLocal() as session:
        result = _execute(session, UPDATE, {"customer_id": customer_id, "address": None})
        session.commit()

    assert result["result"]["address"] == "Calle 1"
    assert result["result"]["name"] == "Ana"
    assert _counts() == before


def test_customer_update_same_value_writes_no_audit(migrated_db):
    customer_id = _seed_customer(phone="+56911112222", name="Ana")
    before = _counts()

    with SessionLocal() as session:
        result = _execute(session, UPDATE, {"customer_id": customer_id, "name": "Ana"})
        session.commit()

    assert result["result"]["name"] == "Ana"
    assert _counts() == before


def test_customer_update_rejects_no_profile_fields_without_changing_rows_or_audit(migrated_db):
    customer_id = _seed_customer(phone="+56911112222", name="Ana")
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="invalid arguments for customers.update"):
            execute_tool(session, UPDATE, {"customer_id": customer_id}, whitelist=_whitelist(), role="admin")

    assert _counts() == before


@pytest.mark.parametrize(
    ("field", "value"),
    [("name", "  "), ("email", ""), ("comuna", "   "), ("address", "\t")],
)
def test_customer_update_rejects_blank_profile_field_without_changing_rows_or_audit(
    migrated_db, field, value
):
    customer_id = _seed_customer(
        phone="+56911112222",
        name="Ana",
        email="old@example.com",
        comuna="Santiago",
        address="Calle 1",
    )
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="profile fields cannot be empty"):
            _execute(session, UPDATE, {"customer_id": customer_id, field: value})

    assert _counts() == before
    with SessionLocal() as session:
        row = session.get(Customer, customer_id)
        assert (row.name, row.email, row.comuna, row.address) == (
            "Ana",
            "old@example.com",
            "Santiago",
            "Calle 1",
        )


def test_customer_update_rejects_mixed_valid_and_blank_fields_atomically(migrated_db):
    customer_id = _seed_customer(
        phone="+56911112222",
        name="Ana",
        email="old@example.com",
        comuna="Santiago",
        address="Calle 1",
    )
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="profile fields cannot be empty"):
            _execute(session, UPDATE, {"customer_id": customer_id, "name": "Nueva", "email": "   "})

    assert _counts() == before
    with SessionLocal() as session:
        result = session.get(Customer, customer_id)
        assert result.name == "Ana"
        assert result.email == "old@example.com"


def test_customer_update_rejects_missing_customer_without_audit(migrated_db):
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="customer not found"):
            _execute(session, UPDATE, {"customer_id": 999999, "name": "Nadie"})

    assert _counts() == before


def test_customer_update_requires_consumed_approval(migrated_db):
    customer_id = _seed_customer(phone="+56911112222", name="Ana")
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="requires consumed exact approval"):
            execute_tool(
                session,
                UPDATE,
                {"customer_id": customer_id, "name": "Nueva"},
                whitelist=_whitelist(),
                role="admin",
            )

    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).name == "Ana"


# ---------------------------------------------------------------------------
# S3 — customers.set_state
# ---------------------------------------------------------------------------

SET_STATE = "customers.set_state"
ARCHIVE = "customers.archive"
UNARCHIVE = "customers.unarchive"


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_customer_set_state_transitions_and_audits_with_reason(migrated_db, role):
    from app.models import CustomerState

    customer_id = _seed_customer(phone="+56911112222", name="Ana")

    with SessionLocal() as session:
        result = _execute(
            session,
            SET_STATE,
            {"customer_id": customer_id, "state": "contactado", "reason": "llamada exitosa"},
            role=role,
        )
        session.commit()

    assert result["status"] == "completed"
    assert result["read_only"] is False
    assert result["result"] == {"customer_id": customer_id, "state": "contactado"}
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.CONTACTADO
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.entity == "customer"
        assert audit.entity_id == str(customer_id)
        assert audit.before == {"state": "nuevo"}
        assert audit.after == {"state": "contactado", "reason": "llamada exitosa"}


def test_customer_set_state_without_reason_audits_state_only(migrated_db):
    from app.models import CustomerState

    customer_id = _seed_customer(phone="+56911112222", name="Ana")

    with SessionLocal() as session:
        result = _execute(
            session, SET_STATE, {"customer_id": customer_id, "state": "pendiente"}
        )
        session.commit()

    assert result["result"] == {"customer_id": customer_id, "state": "pendiente"}
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.PENDIENTE
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        ).all()
        assert len(audits) == 1
        assert audits[0].actor == "assistant"
        assert audits[0].before == {"state": "nuevo"}
        assert audits[0].after == {"state": "pendiente"}


def test_customer_set_state_rejects_invalid_transition_without_changes(migrated_db):
    from app.models import CustomerState

    customer_id = _seed_customer(phone="+56911112222")
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(
            ToolValidationError, match="invalid customer transition nuevo -> postventa"
        ):
            _execute(session, SET_STATE, {"customer_id": customer_id, "state": "postventa"})

    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.NUEVO
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        ).all() == []


def test_customer_set_state_rejects_closing_with_open_cases_without_changes(migrated_db):
    from app.models import Case, CustomerState

    customer_id = _seed_customer(phone="+56911112222")
    with SessionLocal() as session:
        session.add(Case(customer_id=customer_id, service="reparacion", status="abierto"))
        session.commit()
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError) as refused:
            _execute(session, SET_STATE, {"customer_id": customer_id, "state": "finalizado"})

    assert str(refused.value) == (
        "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver."
    )
    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.NUEVO
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        ).all() == []


def test_customer_set_state_rejects_closing_with_booked_visit_without_changes(migrated_db):
    from uuid import uuid4

    from app.models import (
        Appointment,
        AppointmentStatus,
        Case,
        CustomerState,
        User,
        UserRole,
    )

    customer_id = _seed_customer(phone="+56911112222")
    with SessionLocal() as session:
        technician = User(
            username=f"assistant-lifecycle-{uuid4().hex[:10]}",
            password_hash="unused",
            role=UserRole.TECNICO,
        )
        session.add(technician)
        session.flush()
        closed_case = Case(customer_id=customer_id, service="reparacion", status="cerrado")
        session.add(closed_case)
        session.flush()
        start = datetime.now(timezone.utc) + timedelta(days=2)
        session.add(
            Appointment(
                customer_id=customer_id,
                case_id=closed_case.id,
                service="reparacion",
                technician_id=technician.id,
                local_start=start.replace(tzinfo=None),
                timezone="UTC",
                starts_at=start,
                ends_at=start + timedelta(hours=1),
                duration_minutes=60,
                status=AppointmentStatus.BOOKED,
            )
        )
        session.commit()
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError) as refused:
            _execute(session, SET_STATE, {"customer_id": customer_id, "state": "finalizado"})

    assert str(refused.value) == (
        "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver."
    )
    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).state is CustomerState.NUEVO
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.state_change")
        ).all() == []


# ---------------------------------------------------------------------------
# S4 — customers.archive and customers.unarchive
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_customer_archive_sets_timestamp_audits_and_returns_it(migrated_db, role):
    customer_id = _seed_customer(phone="+56911112222", name="Ana")

    with SessionLocal() as session:
        result = _execute(session, ARCHIVE, {"customer_id": customer_id}, role=role)
        session.commit()

    assert result["status"] == "completed"
    assert result["read_only"] is False
    with SessionLocal() as session:
        archived_at = session.get(Customer, customer_id).archived_at
        assert archived_at is not None
        assert result["result"] == {
            "customer_id": customer_id,
            "archived_at": archived_at.isoformat(),
        }
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.archived")
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.entity == "customer"
        assert audit.entity_id == str(customer_id)
        assert audit.before == {"archived_at": None}
        assert audit.after == {"archived_at": archived_at.isoformat()}


def test_customer_archive_is_idempotent_and_keeps_first_timestamp_and_audit(migrated_db):
    customer_id = _seed_customer(phone="+56911112222")

    with SessionLocal() as session:
        first = _execute(session, ARCHIVE, {"customer_id": customer_id})
        session.commit()
    first_archived_at = first["result"]["archived_at"]
    before = _counts()

    with SessionLocal() as session:
        second = _execute(session, ARCHIVE, {"customer_id": customer_id})
        session.commit()

    assert second["result"] == {"customer_id": customer_id, "archived_at": first_archived_at}
    assert _counts() == before
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).archived_at.isoformat() == first_archived_at
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.archived")
        ).all()
        assert len(audits) == 1


@pytest.mark.parametrize("role", ["admin", "operador"])
def test_customer_unarchive_clears_timestamp_audits_and_returns_none(migrated_db, role):
    customer_id = _seed_customer(phone="+56911112222")
    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        customers.archive_customer(session, customer, actor="oper")
        archived_at = customer.archived_at.isoformat()
        session.commit()

    with SessionLocal() as session:
        result = _execute(session, UNARCHIVE, {"customer_id": customer_id}, role=role)
        session.commit()

    assert result["status"] == "completed"
    assert result["read_only"] is False
    assert result["result"] == {"customer_id": customer_id, "archived_at": None}
    with SessionLocal() as session:
        assert session.get(Customer, customer_id).archived_at is None
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.unarchived")
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == "assistant"
        assert audit.entity == "customer"
        assert audit.entity_id == str(customer_id)
        assert audit.before == {"archived_at": archived_at}
        assert audit.after == {"archived_at": None}


def test_customer_unarchive_on_active_customer_changes_nothing(migrated_db):
    customer_id = _seed_customer(phone="+56911112222")
    before = _counts()

    with SessionLocal() as session:
        result = _execute(session, UNARCHIVE, {"customer_id": customer_id})
        session.commit()

    assert result["result"] == {"customer_id": customer_id, "archived_at": None}
    assert _counts() == before
    with SessionLocal() as session:
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "customer.unarchived")
        ).all() == []


# ---------------------------------------------------------------------------
# Shared refusal contract for S3/S4
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "extra"),
    [
        (SET_STATE, {"state": "contactado"}),
        (ARCHIVE, {}),
        (UNARCHIVE, {}),
    ],
)
def test_customer_lifecycle_tools_reject_missing_customer_without_audit(
    migrated_db, tool, extra
):
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="^customer not found$"):
            _execute(session, tool, {"customer_id": 999999, **extra})

    assert _counts() == before


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (SET_STATE, {"customer_id": 1, "state": "contactado"}),
        (ARCHIVE, {"customer_id": 1}),
        (UNARCHIVE, {"customer_id": 1}),
    ],
)
def test_customer_lifecycle_tools_require_consumed_approval(migrated_db, tool, arguments):
    before = _counts()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="requires consumed exact approval"):
            execute_tool(session, tool, arguments, whitelist=_whitelist(), role="admin")

    assert _counts() == before
