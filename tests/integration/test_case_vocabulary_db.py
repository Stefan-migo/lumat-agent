"""F3 U1 — domain writes enforce the vocabulary, amount and service contract.

Exercised against the database: every write entry point validates before any
side effect, a mixed update persists nothing, and historical rows keep their
legacy values readable and untouched.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.chat.nodes import classify_intent
from app.chat.state import ConversationState as ChatConversationState
from app.db import SessionLocal
from app.errors import ErrorCode
from app.models import (
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
    DomainEvent,
)
from app.services import cases


def _customer(session, *, state=CustomerState.NUEVO) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}", name="Cliente Caso", state=state
    )
    session.add(customer)
    session.flush()
    return customer


def _conversation(session, *, customer: Customer) -> Conversation:
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    return conversation


def _seed_case(
    session,
    *,
    customer: Customer,
    status="abierto",
    priority=None,
    amount=None,
    service="calefont",
    conversation_id=None,
) -> Case:
    case = Case(
        conversation_id=conversation_id,
        customer_id=customer.id,
        service=service,
        status=status,
        priority=priority,
        amount=amount,
        summary="resumen",
    )
    session.add(case)
    session.flush()
    return case


def _audits(session, action: str = "case.updated", entity_id: int | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == str(entity_id))
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


# ---------------------------------------------------------------------------
# status — P-13
# ---------------------------------------------------------------------------


def test_update_case_rejects_a_status_outside_the_canonical_vocabulary(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="escalado")
        session.commit()
        case_id = case.id
        with pytest.raises(cases.CaseValidationError, match="status") as excinfo:
            cases.update_case(session, case, status="en_atencion", actor="oper")
        assert excinfo.value.code is ErrorCode.INVALID_CASE_STATUS
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "escalado"
        assert _audits(reader, entity_id=case_id) == []


def test_update_case_normalizes_a_status_syntactically_and_keeps_transition_rules(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="escalado")
        session.commit()
        cases.update_case(session, case, status=" ABIERTO ", actor="oper")
        session.commit()
        row = session.get(Case, case.id)
        assert row.status == "abierto"
        audit = _audits(session, entity_id=case.id)[-1]
        assert audit.after["status"] == "abierto"


def test_update_case_normalizing_a_closing_status_still_sets_closed_at(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto")
        session.commit()
        cases.update_case(session, case, status=" CERRADO ", actor="oper")
        session.commit()
        row = session.get(Case, case.id)
        assert row.status == "cerrado"
        assert row.closed_at is not None


def test_set_case_status_rejects_a_non_canonical_status(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="escalado")
        session.commit()
        case_id = case.id
        with pytest.raises(cases.CaseValidationError, match="status"):
            cases.set_case_status(case, "en_atencion")
        assert case.status == "escalado"
        session.rollback()
    with SessionLocal() as reader:
        assert reader.get(Case, case_id).status == "escalado"


# ---------------------------------------------------------------------------
# priority — P-13 (no `normal`, ever)
# ---------------------------------------------------------------------------


def test_update_case_rejects_normal_priority_without_persisting_anything(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto", priority="alta")
        session.commit()
        case_id = case.id
        for value in ("normal", "Normal", "NORMAL", " Normal "):
            with pytest.raises(cases.CaseValidationError, match="priority") as excinfo:
                cases.update_case(session, case, priority=value, actor="oper")
            assert excinfo.value.code is ErrorCode.INVALID_CASE_PRIORITY
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).priority == "alta"
        assert _audits(reader, entity_id=case_id) == []


def test_update_case_normalizes_priority_and_clears_with_null(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto")
        session.commit()
        cases.update_case(session, case, priority=" MEDIA ", actor="oper")
        session.commit()
        assert session.get(Case, case.id).priority == "media"
        audits = _audits(session, entity_id=case.id)
        assert [a.after["priority"] for a in audits if "priority" in (a.after or {})] == ["media"]

        cases.update_case(session, case, priority=None, actor="oper")
        session.commit()
        assert session.get(Case, case.id).priority is None


def test_set_case_priority_rejects_normal_and_normalizes_the_canonical_value(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto", priority="baja")
        session.commit()
        case_id = case.id
        before_audits = len(_audits(session, entity_id=case_id))
        with pytest.raises(cases.CaseValidationError, match="priority") as excinfo:
            cases.set_case_priority(session, case, "Normal", actor="oper")
        assert excinfo.value.code is ErrorCode.INVALID_CASE_PRIORITY
        assert session.get(Case, case_id).priority == "baja"
        assert len(_audits(session, entity_id=case_id)) == before_audits

        cases.set_case_priority(session, case, " ALTA ", actor="oper")
        session.commit()
        assert session.get(Case, case_id).priority == "alta"
        assert _audits(session, entity_id=case_id)[-1].after == {"priority": "alta"}

        cases.set_case_priority(session, case, None, actor="oper")
        session.commit()
        assert session.get(Case, case_id).priority is None


def test_omitted_priority_is_kept_even_when_the_stored_value_is_historical(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(
            session, customer=_customer(session), status="abierto", priority="critica"
        )
        session.commit()
        cases.update_case(session, case, amount=1500, actor="oper")
        session.commit()
        row = session.get(Case, case.id)
        assert row.priority == "critica"
        assert float(row.amount) == 1500.0


# ---------------------------------------------------------------------------
# amount — P-07
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value", [-1, -1500, 1500.5, 1.0, True, False, "1500", cases.MAX_CLP_AMOUNT + 1]
)
def test_update_case_rejects_invalid_amount_without_side_effects(migrated_db, value):
    with SessionLocal() as session:
        case = _seed_case(
            session, customer=_customer(session), status="abierto", amount=125000
        )
        session.commit()
        case_id = case.id
        with pytest.raises(cases.CaseValidationError, match="amount") as excinfo:
            cases.update_case(session, case, amount=value, actor="oper")
        assert excinfo.value.code is ErrorCode.INVALID_AMOUNT
        session.rollback()

    with SessionLocal() as reader:
        assert float(reader.get(Case, case_id).amount) == 125000.0
        assert _audits(reader, entity_id=case_id) == []
        assert list(
            reader.scalars(
                select(DomainEvent).where(DomainEvent.event_type == "case.updated")
            )
        ) == []


def test_update_case_keeps_null_unknown_and_zero_explicit(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto")
        session.commit()
        case_id = case.id

        cases.update_case(session, case, amount=0, actor="oper")
        session.commit()
        assert float(session.get(Case, case_id).amount) == 0.0

        cases.update_case(session, case, amount=None, actor="oper")
        session.commit()
        assert session.get(Case, case_id).amount is None


def test_amount_at_the_exact_ieee_754_bound_round_trips_in_the_database(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="abierto")
        session.commit()
        cases.update_case(session, case, amount=cases.MAX_CLP_AMOUNT, actor="oper")
        session.commit()
        stored = session.get(Case, case.id).amount
        assert isinstance(stored, (Decimal, int, float))
        assert int(stored) == cases.MAX_CLP_AMOUNT
        assert Decimal(str(stored)) == Decimal(cases.MAX_CLP_AMOUNT)


# ---------------------------------------------------------------------------
# atomicity of a mixed update
# ---------------------------------------------------------------------------


def test_a_mixed_update_with_one_invalid_field_persists_nothing(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(
            session, customer=_customer(session), status="escalado", amount=None
        )
        session.commit()
        case_id = case.id
        with pytest.raises(cases.CaseValidationError, match="amount"):
            cases.update_case(
                session, case, status="abierto", priority="alta", amount=-1, actor="oper"
            )
        session.rollback()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.status == "escalado"
        assert row.priority is None
        assert row.amount is None
        assert _audits(reader, entity_id=case_id) == []
        assert list(
            reader.scalars(
                select(DomainEvent).where(DomainEvent.event_type == "case.updated")
            )
        ) == []


def test_a_historical_row_keeps_untouched_legacy_fields_on_a_valid_update(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(
            session,
            customer=_customer(session),
            status="en_atencion",
            priority="critica",
            amount=10,
        )
        session.commit()
        case_id = case.id
        cases.update_case(session, case, amount=0, actor="oper")
        session.commit()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.status == "en_atencion"
        assert row.priority == "critica"
        assert float(row.amount) == 0.0


def test_idempotent_replay_matches_the_normalized_values(migrated_db):
    with SessionLocal() as session:
        case = _seed_case(session, customer=_customer(session), status="escalado")
        session.commit()
        case_id = case.id

        cases.update_case(
            session,
            case,
            status=" ABIERTO ",
            actor="oper",
            actor_id=77,
            operation="panel.cases.update",
            request_id="req-vocab-1",
        )
        session.commit()

        replayed = cases.update_case(
            session,
            session.get(Case, case_id),
            status="abierto",
            actor="oper",
            actor_id=77,
            operation="panel.cases.update",
            request_id="req-vocab-1",
        )
        session.commit()
        assert replayed.id == case_id
        assert len(_audits(session, entity_id=case_id)) == 1
        assert session.get(Case, case_id).status == "abierto"


# ---------------------------------------------------------------------------
# service — U1 contract
# ---------------------------------------------------------------------------


def test_create_manual_case_rejects_blank_and_overlong_service_without_creating_a_case(
    migrated_db,
):
    with SessionLocal() as session:
        customer = _customer(session)
        session.commit()
        for value in ("", "   ", "a" * 101):
            with pytest.raises(cases.CaseValidationError, match="service") as excinfo:
                cases.create_manual_case(
                    session, customer.id, value, summary="x", actor="oper"
                )
            assert excinfo.value.code is ErrorCode.INVALID_SERVICE
        session.rollback()

    with SessionLocal() as reader:
        assert list(reader.scalars(select(Case).where(Case.customer_id == customer.id))) == []


def test_create_manual_case_normalizes_service_priority_and_status(migrated_db):
    with SessionLocal() as session:
        customer = _customer(session)
        session.commit()
        case = cases.create_manual_case(
            session,
            customer.id,
            "  calefont  ",
            summary="No enciende",
            priority=" MEDIA ",
            status=" ABIERTO ",
            actor="oper",
        )
        session.commit()
        assert case.service == "calefont"
        assert case.priority == "media"
        assert case.status == "abierto"

        with pytest.raises(cases.CaseValidationError, match="priority"):
            cases.create_manual_case(
                session, customer.id, "calefont", priority="Normal", actor="oper"
            )
        session.rollback()

        with pytest.raises(cases.CaseValidationError, match="status"):
            cases.create_manual_case(
                session, customer.id, "calefont", status="en_atencion", actor="oper"
            )
        session.rollback()

    with SessionLocal() as reader:
        rows = list(reader.scalars(select(Case).where(Case.customer_id == customer.id)))
        assert len(rows) == 1


# ---------------------------------------------------------------------------
# classifier delegation (U1 bridge; the per-field fallback policy stays in U2)
# ---------------------------------------------------------------------------


def test_classification_does_not_persist_a_non_canonical_status_or_priority(migrated_db):
    with SessionLocal() as session:
        customer = _customer(session)
        conversation = _conversation(session, customer=customer)
        case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="abierto",
            priority="alta",
            service="calefont",
        )
        session.commit()
        customer_id, conversation_id, case_id = customer.id, conversation.id, case.id

    state = ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone="+56900000000",
        window=[
            {"id": 1, "direction": "inbound", "msg_type": "text", "text": "hola"}
        ],
    )
    with SessionLocal() as session:
        classify_intent._store_classification(
            session,
            state,
            {"service": "gas", "priority": "Normal", "status": "en_atencion"},
        )
        session.commit()

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.status == "abierto"
        assert row.priority == "alta"
        assert row.service == "gas"
