"""Runtime coverage for the approval-gated assistant customer write tools (S1, S2)."""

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
