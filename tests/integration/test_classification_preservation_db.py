"""F3 U2 — the classifier validates per field, preserves valid values and audits discards.

Exercised against the database through the real `_store_classification` entry
point: a classified value is only written when it satisfies the U1 domain
contract; an absent, null, empty, invalid or non-allowed value never clears what
the case already held, never invalidates the other fields, and a discard is
audited as `case.classification_discarded` with field, reason and length only.
"""

from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy import select

from app.chat.nodes import classify_intent
from app.chat.state import ConversationState as ChatConversationState
from app.db import SessionLocal
from app.models import (
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerState,
)
from app.services import cases

DISCARD_ACTION = "case.classification_discarded"


def _customer(session, *, state=CustomerState.NUEVO) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}", name="Cliente Clasificado", state=state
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
    conversation_id: int,
    status="abierto",
    priority=None,
    service=None,
) -> Case:
    case = Case(
        conversation_id=conversation_id,
        customer_id=customer.id,
        service=service,
        status=status,
        priority=priority,
        summary="resumen",
    )
    session.add(case)
    session.flush()
    return case


def _state(customer_id: int, conversation_id: int, text: str = "hola") -> ChatConversationState:
    return ChatConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone="+56900000000",
        window=[{"id": 1, "direction": "inbound", "msg_type": "text", "text": text}],
    )


def _discards(session, case_id: int) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action == DISCARD_ACTION,
                AuditLog.entity_id == str(case_id),
            )
            .order_by(AuditLog.id)
        ).all()
    )


def _store(customer_id: int, conversation_id: int, result: dict) -> None:
    with SessionLocal() as session:
        classify_intent._store_classification(
            session, _state(customer_id, conversation_id), result
        )
        session.commit()


def _seed(**case_fields) -> tuple[int, int, int]:
    with SessionLocal() as session:
        customer = _customer(session)
        conversation = _conversation(session, customer=customer)
        case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            **case_fields,
        )
        session.commit()
        return customer.id, conversation.id, case.id


# ---------------------------------------------------------------------------
# preservation of the last valid value
# ---------------------------------------------------------------------------


def test_absent_fields_preserve_stored_values_without_a_discard_audit(migrated_db):
    customer_id, conversation_id, case_id = _seed(
        status="en_evaluacion", priority="alta", service="calefont"
    )

    _store(customer_id, conversation_id, {"intent": "calefont"})

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority, row.service) == ("en_evaluacion", "alta", "calefont")
        assert _discards(reader, case_id) == []


def test_null_fields_do_not_clear_valid_values_and_are_audited(migrated_db):
    customer_id, conversation_id, case_id = _seed(
        status="abierto", priority="alta", service="calefont"
    )

    _store(
        customer_id,
        conversation_id,
        {"intent": "calefont", "status": None, "priority": None, "service": None},
    )

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority, row.service) == ("abierto", "alta", "calefont")
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"]) for a in audits] == [
            ("status", "null"), ("priority", "null"), ("service", "null"),
        ]
        assert all(a.after["length"] is None for a in audits)
        assert all(a.actor == "system" for a in audits)


def test_null_over_null_is_not_audited(migrated_db):
    customer_id, conversation_id, case_id = _seed(status="abierto", priority=None, service=None)

    _store(
        customer_id,
        conversation_id,
        {"intent": "calefont", "priority": None, "service": None},
    )

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.priority, row.service) == (None, None)
        assert _discards(reader, case_id) == []


# ---------------------------------------------------------------------------
# discards, reasons and safe audit metadata
# ---------------------------------------------------------------------------


def test_non_canonical_status_and_priority_are_discarded_and_audited(migrated_db):
    customer_id, conversation_id, case_id = _seed(
        status="abierto", priority="alta", service="calefont"
    )

    _store(
        customer_id,
        conversation_id,
        {"intent": "calefont", "status": "en_atencion", "priority": "Normal"},
    )

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority) == ("abierto", "alta")
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"], a.after["length"]) for a in audits] == [
            ("status", "not_canonical", 11),
            ("priority", "not_canonical", 6),
        ]
        payload = json.dumps([a.after for a in audits], ensure_ascii=False)
        assert "en_atencion" not in payload
        assert "Normal" not in payload


def test_closing_status_from_classification_is_never_applied(migrated_db):
    customer_id, conversation_id, case_id = _seed(status="escalado", priority="alta")

    _store(customer_id, conversation_id, {"intent": "calefont", "status": "cerrado"})

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.status == "escalado"
        assert row.closed_at is None
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"]) for a in audits] == [
            ("status", "not_allowed")
        ]
        # The customer still derives open work, never a closure caused by the
        # classifier: the closing status was discarded, not applied.
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE


def test_overlong_service_is_discarded_without_leaking_its_text(migrated_db):
    secret = "calefont-" + "x" * 100
    customer_id, conversation_id, case_id = _seed(status="abierto", service="calefont")

    _store(customer_id, conversation_id, {"intent": "calefont", "service": secret})

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert row.service == "calefont"
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"], a.after["length"]) for a in audits] == [
            ("service", "too_long", len(secret))
        ]
        assert secret not in json.dumps([a.after for a in audits], ensure_ascii=False)
        assert "xxxx" not in json.dumps([a.after for a in audits], ensure_ascii=False)


def test_empty_service_is_discarded_and_valid_service_is_normalized(migrated_db):
    customer_id, conversation_id, case_id = _seed(status="abierto", service="calefont")

    _store(customer_id, conversation_id, {"intent": "calefont", "service": "   "})

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).service == "calefont"
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"]) for a in audits] == [
            ("service", "empty")
        ]

    _store(customer_id, conversation_id, {"intent": "calefont", "service": "  gas  "})

    with SessionLocal() as reader:
        assert reader.get(Case, case_id).service == "gas"


def test_non_string_model_values_are_discarded_as_invalid_type(migrated_db):
    customer_id, conversation_id, case_id = _seed(status="abierto", priority="alta")

    _store(
        customer_id,
        conversation_id,
        {"intent": "calefont", "status": 7, "priority": ["alta"]},
    )

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority) == ("abierto", "alta")
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"], a.after["length"]) for a in audits] == [
            ("status", "invalid_type", None),
            ("priority", "invalid_type", None),
        ]


# ---------------------------------------------------------------------------
# partial classification: one bad field never spoils the others
# ---------------------------------------------------------------------------


def test_mixed_classification_applies_the_valid_fields_only(migrated_db):
    customer_id, conversation_id, case_id = _seed(
        status="abierto", priority="baja", service="calefont"
    )

    _store(
        customer_id,
        conversation_id,
        {
            "intent": "caldera",
            "status": " EN_EVALUACION ",
            "priority": "normal",
            "service": "caldera",
        },
    )

    with SessionLocal() as reader:
        row = reader.get(Case, case_id)
        assert (row.status, row.priority, row.service) == (
            "en_evaluacion", "baja", "caldera",
        )
        audits = _discards(reader, case_id)
        assert [(a.after["field"], a.after["reason"]) for a in audits] == [
            ("priority", "not_canonical")
        ]


# ---------------------------------------------------------------------------
# new cases keep the legitimate defaults
# ---------------------------------------------------------------------------


def test_new_case_with_only_invalid_values_gets_the_legitimate_defaults(migrated_db):
    with SessionLocal() as session:
        customer = _customer(session)
        conversation = _conversation(session, customer=customer)
        session.commit()
        customer_id, conversation_id = customer.id, conversation.id

    _store(
        customer_id,
        conversation_id,
        {
            "intent": "calefont",
            "status": "en_atencion",
            "priority": "Normal",
            "service": "x" * 150,
        },
    )

    with SessionLocal() as reader:
        row = reader.scalars(
            select(Case).where(Case.customer_id == customer_id)
        ).one()
        assert row.status == "abierto"
        assert row.priority is None
        assert row.service is None
        audits = _discards(reader, row.id)
        assert sorted(a.after["field"] for a in audits) == ["priority", "service", "status"]


def test_classify_node_with_a_result_omitting_the_case_keys_creates_the_defaults(
    migrated_db, monkeypatch
):
    """End-to-end node path: an optional key is never indexed and defaults stay legitimate."""
    with SessionLocal() as session:
        customer = _customer(session)
        conversation = _conversation(session, customer=customer)
        session.commit()
        customer_id, conversation_id = customer.id, conversation.id

    result = {
        "intent": "consulta", "intents": ["consulta"], "injection": False,
        "fields": {}, "template_id": None,
    }
    monkeypatch.setattr(classify_intent, "_llm_classify", lambda *args, **kwargs: result)

    update = classify_intent.classify_intent(
        _state(customer_id, conversation_id, "hola, una consulta")
    )

    assert update["intent"] == "consulta"
    with SessionLocal() as reader:
        row = reader.scalars(select(Case).where(Case.customer_id == customer_id)).one()
        assert (row.status, row.priority, row.service) == ("abierto", None, None)
        assert _discards(reader, row.id) == []


def test_new_case_applies_the_valid_classification_without_inventing_the_rest(migrated_db):
    with SessionLocal() as session:
        customer = _customer(session)
        conversation = _conversation(session, customer=customer)
        session.commit()
        customer_id, conversation_id = customer.id, conversation.id

    _store(
        customer_id,
        conversation_id,
        {"intent": "calefont", "service": "calefont", "priority": "alta", "status": "abierto"},
    )

    with SessionLocal() as reader:
        row = reader.scalars(
            select(Case).where(Case.customer_id == customer_id)
        ).one()
        assert (row.status, row.priority, row.service) == ("abierto", "alta", "calefont")
        assert _discards(reader, row.id) == []
