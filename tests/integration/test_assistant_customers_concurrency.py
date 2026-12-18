"""Two-session concurrency coverage for the six approved customer writes (T1/S1/S4)."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
    User,
    UserRole,
)
from app.services import customers
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin") -> User:
    user = User(
        username=f"customer-concurrency-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(session, *, phone=None, name="Ana", archived_at=None) -> Customer:
    customer = Customer(
        phone_e164=phone or f"+569{uuid4().hex[:10]}",
        name=name,
        state=CustomerState.NUEVO,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _approve(session, tool, arguments, *, actor) -> dict:
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=actor.role.value,
        scope=SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor) -> dict:
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=actor.role.value,
        owner_id=actor.id,
        trusted_thread_id=SCOPE["thread_id"],
        proyecto=SCOPE["proyecto"],
    )


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def test_customers_create_rejects_concurrent_duplicate_phone_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session)
        arguments = {"phone": "+56911112222", "name": "Nueva"}
        approval = _approve(session, "customers.create", arguments, actor=actor)

        with SessionLocal() as concurrent:
            concurrent.add(Customer(
                phone_e164="+56911112222", name="Concurrente", state=CustomerState.NUEVO,
            ))
            concurrent.commit()

        with pytest.raises(ToolValidationError):
            _run(session, "customers.create", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(Customer.id))) == 1
        assert reader.scalar(select(Customer.phone_e164)) == "+56911112222"
        assert _audits(reader, "customer.created") == []


def test_customers_update_rejects_concurrent_edit_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)
        stale = session.get(Customer, customer_id)
        assert stale.name == "Ana"

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).name = "Concurrente"
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).name == "Concurrente"
        assert _audits(reader, "customer.profile_updated", str(customer_id)) == []


def test_customers_update_rejects_concurrent_delete_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, name="Ana")
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)
        assert session.get(Customer, customer_id).name == "Ana"

        with SessionLocal() as concurrent:
            concurrent.delete(concurrent.get(Customer, customer_id))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id) is None
        assert _audits(reader, "customer.profile_updated", str(customer_id)) == []


def test_customers_update_rejects_concurrent_merge_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        survivor = _seed_customer(session, name="Sobrevive")
        loser = _seed_customer(session, name="Absorbida")
        for _ in range(3):
            session.add(Conversation(customer_id=survivor.id, wa_phone=survivor.phone_e164))
        session.commit()
        survivor_id, loser_id = survivor.id, loser.id
        arguments = {"customer_id": loser_id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)
        stale_loser = session.get(Customer, loser_id)
        assert stale_loser.merged_into_customer_id is None

        with SessionLocal() as concurrent:
            customers.merge_customers(
                concurrent,
                concurrent.get(Customer, loser_id),
                concurrent.get(Customer, survivor_id),
                actor="concurrent-operator",
            )
            concurrent.commit()

        assert stale_loser.merged_into_customer_id is None
        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.update", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Customer, loser_id)
        assert row.merged_into_customer_id == survivor_id
        assert row.name == "Absorbida"
        assert _audits(reader, "customer.profile_updated", str(loser_id)) == []


def test_customers_set_state_rejects_concurrent_state_change_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "state": "contactado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)
        assert session.get(Customer, customer_id).state is CustomerState.NUEVO

        with SessionLocal() as concurrent:
            concurrent.get(Customer, customer_id).state = CustomerState.PENDIENTE
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.set_state", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert _audits(reader, "customer.state_change", str(customer_id)) == []


def test_customers_set_state_rejects_concurrent_open_case_under_lock(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "state": "finalizado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

        with SessionLocal() as concurrent:
            concurrent.add(Case(customer_id=customer_id, service="reparacion", status="abierto"))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._set_customer_state(
                session,
                registry.CustomerSetStateArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.NUEVO
        assert _audits(reader, "customer.state_change", str(customer_id)) == []


def test_customers_set_state_rejects_concurrent_booked_visit_under_lock(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "state": "finalizado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

        with SessionLocal() as concurrent:
            technician = _user(concurrent, role="tecnico")
            case = Case(customer_id=customer_id, service="reparacion", status="cerrado")
            concurrent.add(case)
            concurrent.flush()
            start = datetime.now(timezone.utc) + timedelta(days=2)
            concurrent.add(Appointment(
                customer_id=customer_id,
                case_id=case.id,
                service="reparacion",
                technician_id=technician.id,
                local_start=start.replace(tzinfo=None),
                timezone="UTC",
                starts_at=start,
                ends_at=start + timedelta(hours=1),
                duration_minutes=60,
                status=AppointmentStatus.BOOKED,
            ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._set_customer_state(
                session,
                registry.CustomerSetStateArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.NUEVO
        assert _audits(reader, "customer.state_change", str(customer_id)) == []


def test_customers_archive_rejects_concurrent_archive_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id}
        approval = _approve(session, "customers.archive", arguments, actor=actor)
        assert session.get(Customer, customer_id).archived_at is None

        with SessionLocal() as concurrent:
            customers.archive_customer(
                concurrent, concurrent.get(Customer, customer_id), actor="concurrent-operator",
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.archive", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at is not None
        audits = _audits(reader, "customer.archived", str(customer_id))
        assert [audit.actor for audit in audits] == ["concurrent-operator"]


def test_customers_unarchive_rejects_concurrent_unarchive_without_effect(migrated_db):
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session, archived_at=archived_at)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id}
        approval = _approve(session, "customers.unarchive", arguments, actor=actor)
        assert session.get(Customer, customer_id).archived_at == archived_at

        with SessionLocal() as concurrent:
            customers.unarchive_customer(
                concurrent, concurrent.get(Customer, customer_id), actor="concurrent-operator",
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            _run(session, "customers.unarchive", arguments, approval, actor=actor)
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at is None
        audits = _audits(reader, "customer.unarchived", str(customer_id))
        assert [audit.actor for audit in audits] == ["concurrent-operator"]


def test_customers_merge_rejects_changed_resolution_without_effect(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        first = _seed_customer(session, name="Primera")
        second = _seed_customer(session, name="Segunda")
        for _ in range(3):
            session.add(Conversation(customer_id=first.id, wa_phone=first.phone_e164))
        for _ in range(2):
            session.add(Conversation(customer_id=second.id, wa_phone=second.phone_e164))
        session.commit()
        first_id, second_id = first.id, second.id
        arguments = {"customer_id": first_id, "other_customer_id": second_id}
        approval = _approve(session, "customers.merge", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["resolution"] == {
            "survivor_id": first_id,
            "loser_id": second_id,
        }

        with SessionLocal() as concurrent:
            loser = concurrent.get(Customer, second_id)
            for _ in range(4):
                concurrent.add(Conversation(customer_id=second_id, wa_phone=loser.phone_e164))
            concurrent.commit()

        with pytest.raises(
            ToolValidationError, match="^approval does not match exact tool arguments$"
        ):
            _run(session, "customers.merge", arguments, approval, actor=actor)
        session.rollback()
        with pytest.raises(ToolValidationError, match=STALE):
            registry._merge_customer(
                session,
                registry.CustomerMergeArgs.model_validate(arguments),
                actor=actor,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Customer, first_id).merged_into_customer_id is None
        assert reader.get(Customer, second_id).merged_into_customer_id is None
        assert _audits(reader, "customer.merged") == []
        assert reader.scalar(
            select(func.count(Conversation.id)).where(Conversation.customer_id == first_id)
        ) == 3
        assert reader.scalar(
            select(func.count(Conversation.id)).where(Conversation.customer_id == second_id)
        ) == 6
