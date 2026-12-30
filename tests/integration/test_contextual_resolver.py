"""Integration tests — deterministic contextual resolver in observation mode (F1-E1 S3).

Proves the I2-D10 guarantees over the persisted notification contexts:
verifiable references, no recency tie-break, no auto-association from the mere
presence of a notification, no automatic descent to another context, temporal
admissibility by message receipt instant, independent-receipt AC-27 treatment,
HUMAN and emergency preservation, flag-off behaviour untouched and no business
mutation from observation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select, text

from _testdb import admin_database_url
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    Case,
    ContextualResolution,
    Conversation,
    ConversationEvent,
    ConversationState,
    Customer,
    DomainEvent,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationAttempt,
    NotificationContext,
    NotificationOperation,
    Settings,
    TechnicianVisitState,
    User,
    UserRole,
)
from app.services import (
    automation_installations,
    contextual_contexts,
    contextual_resolver,
    customers,
    notifications,
    settings as settings_service,
    visit_state,
    vigencias,
)


def _enable_flag() -> None:
    with SessionLocal() as session:
        settings_service.set_setting(
            session,
            settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY,
            True,
            actor="test",
        )
        session.commit()


def _make_world(session, *, starts_delta=timedelta(minutes=30)):
    customer = Customer(phone_e164="+56920002000")
    session.add(customer)
    session.flush()
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        state=ConversationState.BOT,
    )
    session.add(conversation)
    session.flush()
    case = Case(
        conversation_id=conversation.id,
        customer_id=customer.id,
        service="calefont",
        status="abierto",
    )
    technician = User(
        username="resolver-tech",
        password_hash="x",
        role=UserRole.TECNICO,
        active=True,
    )
    session.add(case)
    session.add(technician)
    session.flush()
    starts = datetime.now(timezone.utc).replace(microsecond=0) + starts_delta
    appointment = Appointment(
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_start=starts.replace(tzinfo=None),
        timezone="UTC",
        starts_at=starts,
        ends_at=starts + timedelta(minutes=60),
        duration_minutes=60,
        status=AppointmentStatus.BOOKED,
    )
    session.add(appointment)
    session.flush()
    return customer, conversation, case, technician, appointment


def _install_recipe(session, recipe_id: str):
    installation = automation_installations.install(
        session, recipe_id, {"channel": "whatsapp"}, actor="tester"
    )
    installation.enabled = True
    installation.activated_at = datetime.now(timezone.utc) - timedelta(days=1)
    rule = automation_installations._compile(session, installation, "tester")
    rule.enabled = True
    session.flush()
    return installation, rule


def _visit_operation(session, appointment, state: TechnicianVisitState, key="1"):
    return notifications.create_operation(
        session,
        recipient="+56920002000",
        channel="whatsapp",
        content=f"visit_state:{state.value}",
        source_entity="appointment",
        source_id=str(appointment.id),
        idempotency_key=f"resolver-test:visit:{appointment.id}:{state.value}:{key}",
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )


def _recipe_operation(
    session,
    *,
    recipe_id: str,
    event_type: str,
    appointment,
    key="1",
):
    installation, rule = _install_recipe(session, recipe_id)
    event = DomainEvent(
        event_type=event_type,
        entity_type="appointment",
        entity_id=str(appointment.id),
        payload={},
        dedupe_key=f"resolver-test:evt:{event_type}:{appointment.id}:{key}",
    )
    session.add(event)
    session.flush()
    operation = notifications.create_operation(
        session,
        recipient="+56920002000",
        channel="whatsapp",
        content="renderizable",
        source_entity="appointment",
        source_id=str(appointment.id),
        idempotency_key=f"resolver-test:op:{key}",
        event_id=event.id,
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    session.add(
        AutomationExecution(
            rule_id=rule.id,
            event_id=event.id,
            execution_key=f"resolver-test:exec:{key}",
            outcome="enqueued",
            reason="matched",
            operation_id=operation.id,
        )
    )
    session.flush()
    return operation


def _send_operation(op_id: int, *, accepted_at: datetime, wamid: str):
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert notifications.process_operation(
                session, op_id, now=accepted_at, deliver=lambda _r, _c: wamid
            )
        finally:
            notifications._operation_template_event = original
        session.commit()


def _active_en_route_context(*, starts_delta=timedelta(minutes=30)):
    """Create an accepted en_route context and return ids + anchors."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer, conversation, case, technician, appointment = _make_world(
            session, starts_delta=starts_delta
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE)
        session.commit()
        op_id = operation.id
        appointment_id, conversation_id, customer_id = appointment.id, conversation.id, customer.id
        case_id = case.id
    accepted_at = t0 + timedelta(minutes=1)
    _send_operation(op_id, accepted_at=accepted_at, wamid="wamid.en.route")
    with SessionLocal() as session:
        context_id = session.scalar(
            select(NotificationContext.id).where(NotificationContext.operation_id == op_id)
        )
        assert context_id is not None
    return {
        "t0": t0,
        "accepted_at": accepted_at,
        "expires_at": t0 + timedelta(hours=3),
        "op_id": op_id,
        "context_id": context_id,
        "appointment_id": appointment_id,
        "conversation_id": conversation_id,
        "customer_id": customer_id,
        "case_id": case_id,
        "wamid": "wamid.en.route",
    }


def _pending_event_anchored_en_route_context(*, wamid="wamid.pending.enroute"):
    """Create an unaccepted visit state operation with a pending en_route context."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer, conversation, case, technician, appointment = _make_world(
            session, starts_delta=timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(session, appointment, TechnicianVisitState.EN_ROUTE)
        session.commit()
        op_id = operation.id
        appointment_id, conversation_id, customer_id = appointment.id, conversation.id, customer.id
        case_id = case.id
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert not notifications.process_operation(
                session,
                op_id,
                now=t0 + timedelta(minutes=1),
                deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("provider down")),
            )
        finally:
            notifications._operation_template_event = original
        session.commit()
    with SessionLocal() as session:
        op = session.get(NotificationOperation, op_id)
        assert op.delivered_at is None
        assert op.status != "sent"
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == op_id)
        )
        assert ctx is not None
        assert ctx.state == "pending_activation"
        assert ctx.anchor_at == t0
        assert ctx.activated_at is None
        assert ctx.expires_at is None
        context_id = ctx.id
        session.add(
            NotificationAttempt(
                operation_id=op_id,
                attempt_number=99,
                status="sent",
                external_id=wamid,
            )
        )
        session.commit()
    return {
        "t0": t0,
        "expires_at": t0 + timedelta(hours=3),
        "op_id": op_id,
        "context_id": context_id,
        "appointment_id": appointment_id,
        "conversation_id": conversation_id,
        "customer_id": customer_id,
        "case_id": case_id,
        "wamid": wamid,
    }


def _conflicting_observer(monkeypatch):
    """Wrap the real observer so it performs a real conflicting INSERT and flush."""
    real_observe = contextual_resolver.observe_inbound_message

    def failing_observe(session, message, **kwargs):
        result = real_observe(session, message, **kwargs)
        session.execute(
            text(
                "INSERT INTO contextual_resolutions "
                "(message_id, conversation_id, customer_id, evaluated_at, decision, details) "
                "VALUES (:message_id, :conversation_id, NULL, now(), 'injected', '{}'::jsonb)"
            ),
            {
                "message_id": message.id,
                "conversation_id": message.conversation_id,
            },
        )
        session.flush()
        return result

    monkeypatch.setattr(contextual_resolver, "observe_inbound_message", failing_observe)


def _patch_turn_calls(monkeypatch):
    from app.webhook import ingest

    calls = {"run": 0, "deliver": 0}
    monkeypatch.setattr(
        ingest,
        "run_conversation",
        lambda *a, **k: calls.__setitem__("run", calls["run"] + 1),
    )
    monkeypatch.setattr(
        ingest,
        "deliver_outbound",
        lambda *a, **k: calls.__setitem__("deliver", calls["deliver"] + 1),
    )
    return calls


def _archive_then_unarchive_customer(world):
    with SessionLocal() as session:
        customer = session.get(Customer, world["customer_id"])
        customers.archive_customer(session, customer, actor="oper")
        session.commit()
    with SessionLocal() as session:
        customer = session.get(Customer, world["customer_id"])
        customers.unarchive_customer(session, customer, actor="oper")
        session.commit()


def _message(
    session,
    *,
    conversation_id: int,
    wamid: str,
    text: str = "hola",
    payload: dict | None = None,
    received_at: datetime | None = None,
    msg_type: MessageType = MessageType.TEXT,
) -> Message:
    message = Message(
        wamid=wamid,
        conversation_id=conversation_id,
        direction=MessageDirection.INBOUND,
        msg_type=msg_type,
        text=text,
        status=MessageStatus.RECEIVED,
        payload=payload or {"id": wamid, "type": "text", "text": {"body": text}},
        received_at=received_at,
    )
    session.add(message)
    session.flush()
    return message


def _observe(message_id: int, now: datetime | None = None) -> ContextualResolution:
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        row = contextual_resolver.observe_inbound_message(session, message, now=now)
        session.commit()
        return row


def test_explicit_quote_resolves_active_context_without_business_mutation():
    world = _active_en_route_context()
    received_at = world["t0"] + timedelta(minutes=10)
    with SessionLocal() as session:
        before = {
            "appointment_status": session.get(Appointment, world["appointment_id"]).status,
            "conversation_state": session.get(Conversation, world["conversation_id"]).state,
            "operations": len(session.scalars(select(NotificationOperation)).all()),
            "messages": len(session.scalars(select(Message)).all()),
        }
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.1",
            text="ok, vamos",
            payload={
                "id": "wamid.resp.1",
                "type": "text",
                "text": {"body": "ok, vamos"},
                "context": {"id": world["wamid"]},
            },
            received_at=received_at,
        )
        session.commit()
        msg_id = msg.id

    row = _observe(msg_id, now=datetime.now(timezone.utc))
    assert row.decision == "context_resolved"
    assert row.evidence_type == "explicit_reference"
    assert row.matched_context_id == world["context_id"]
    assert row.received_at == received_at
    assert row.details["context_id"] == world["context_id"]
    assert row.details["vigencia_id"] == "en_route"
    assert row.details["policy_value"] == 3
    assert row.details["policy_unit"] == "hours"
    assert row.details["policy_origin"] == "default"
    assert row.details["policy_catalog_revision"]
    assert row.details["policy_settings_key"] == "vigencias.en_route"
    assert row.details["policy_snapshot_snapshot_at"]
    assert row.details["activated_at"] == world["accepted_at"].isoformat()
    assert row.details["expires_at"] == world["expires_at"].isoformat()

    with SessionLocal() as session:
        assert session.get(Appointment, world["appointment_id"]).status is before["appointment_status"]
        assert session.get(Conversation, world["conversation_id"]).state is before["conversation_state"]
        assert len(session.scalars(select(NotificationOperation)).all()) == before["operations"]
        # One inbound message persisted; no outbound reply/notification was produced.
        assert len(session.scalars(select(Message)).all()) == before["messages"] + 1
        ctx = session.get(NotificationContext, row.matched_context_id)
        assert ctx.state == "active"  # observation does not consume the notification context
        assert session.scalar(select(AuditLog).where(AuditLog.action == "contextual.resolution")) is None


def test_observation_is_idempotent_per_message():
    world = _active_en_route_context()
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.idem",
            payload={"id": "wamid.resp.idem", "type": "text", "context": {"id": world["wamid"]}},
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.commit()
        msg_id = msg.id
    first = _observe(msg_id)
    second = _observe(msg_id)
    assert first.id == second.id
    with SessionLocal() as session:
        rows = session.scalars(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ).all()
        assert len(rows) == 1


def test_expired_reference_is_not_resolved_and_does_not_descend_to_other_context():
    world = _active_en_route_context()
    # A second, active context for the same customer must never be substituted.
    with SessionLocal() as session:
        customer = session.get(Customer, world["customer_id"])
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired",
            payload={
                "id": "wamid.resp.expired",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["expires_at"],  # exact boundary is expired (>=)
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_expired"
    assert row.reason_code == "received_at_at_or_after_expiry"
    assert row.evidence_type == "explicit_reference"
    assert row.details["received_at"] == world["expires_at"].isoformat()
    assert row.matched_context_id == world["context_id"]


def test_generic_text_ordinal_polar_and_button_without_identity_are_insufficient():
    world = _active_en_route_context()
    cases = [
        ("wamid.gen.1", "sí", {"id": "wamid.gen.1", "type": "text", "text": {"body": "sí"}}),
        ("wamid.gen.2", "1", {"id": "wamid.gen.2", "type": "text", "text": {"body": "1"}}),
        ("wamid.gen.3", "ok", {"id": "wamid.gen.3", "type": "text", "text": {"body": "ok"}}),
        (
            "wamid.gen.4",
            "",
            {
                "id": "wamid.gen.4",
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": "btn.1", "title": "Confirmar"},
                },
            },
        ),
    ]
    for wamid, text, payload in cases:
        with SessionLocal() as session:
            msg = _message(
                session,
                conversation_id=world["conversation_id"],
                wamid=wamid,
                text=text,
                payload=payload,
                received_at=world["t0"] + timedelta(minutes=5),
            )
            session.commit()
            msg_id = msg.id
        row = _observe(msg_id)
        assert row.decision == "insufficient_evidence", (wamid, row.decision, row.reason_code)
        assert row.matched_context_id is None
        assert row.details["candidate_count"] >= 1
    # Button reply without identity is recorded as a differentiated (but insufficient) evidence kind.
    with SessionLocal() as session:
        row = session.scalar(
            select(ContextualResolution).where(
                ContextualResolution.message_id
                == session.scalar(select(Message.id).where(Message.wamid == "wamid.gen.4"))
            )
        )
        assert row.evidence_type == "option_selection"
        assert row.reason_code == "option_without_identity"


def test_unknown_reference_does_not_descend_to_active_context():
    world = _active_en_route_context()
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.unknown",
            payload={
                "id": "wamid.resp.unknown",
                "type": "text",
                "context": {"id": "wamid.does.not.exist"},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "no_context"
    assert row.reason_code == "unknown_reference"
    assert row.matched_context_id is None


def test_received_before_activation_is_not_admitted_and_missing_receipt_is_fail_closed():
    world = _active_en_route_context()
    with SessionLocal() as session:
        msg_before = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.early",
            payload={
                "id": "wamid.resp.early",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["accepted_at"] - timedelta(seconds=1),
        )
        msg_missing = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.noreceipt",
            payload={
                "id": "wamid.resp.noreceipt",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=None,
        )
        session.commit()
        early_id, missing_id = msg_before.id, msg_missing.id

    early = _observe(early_id)
    assert early.decision == "context_not_yet_active"
    assert early.reason_code == "received_before_activation"
    assert early.matched_context_id == world["context_id"]
    missing = _observe(missing_id)
    assert missing.decision == "temporal_evidence_insufficient"
    assert missing.reason_code == "missing_received_at"
    assert missing.matched_context_id is None


def test_human_owned_conversation_logs_without_intervention():
    world = _active_en_route_context()
    with SessionLocal() as session:
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = ConversationState.HUMAN
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.human",
            payload={
                "id": "wamid.resp.human",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.commit()
        msg_id = msg.id
    with SessionLocal() as session:
        operations_before = len(session.scalars(select(NotificationOperation)).all())
        contexts_before = len(session.scalars(select(NotificationContext)).all())
    row = _observe(msg_id)
    assert row.decision == "human_owned"
    assert row.reason_code == "conversation_state_human"
    assert row.matched_context_id is None
    with SessionLocal() as session:
        assert session.get(Conversation, world["conversation_id"]).state is ConversationState.HUMAN
        assert session.get(Message, msg_id).status is MessageStatus.RECEIVED
        assert len(session.scalars(select(NotificationOperation)).all()) == operations_before
        assert len(session.scalars(select(NotificationContext)).all()) == contexts_before
        assert session.get(NotificationContext, world["context_id"]).state == "active"


def test_persistent_invalidation_is_applied_during_resolution():
    world = _active_en_route_context()
    with SessionLocal() as session:
        customer = session.get(Customer, world["customer_id"])
        customers.archive_customer(session, customer, actor="oper")
        session.commit()
    with SessionLocal() as session:
        customer = session.get(Customer, world["customer_id"])
        customers.unarchive_customer(session, customer, actor="oper")
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.invalidated",
            payload={
                "id": "wamid.resp.invalidated",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_invalidated"
    assert row.reason_code == "customer_archived"
    assert row.matched_context_id == world["context_id"]
    with SessionLocal() as session:
        ctx = session.scalar(
            select(NotificationContext).where(NotificationContext.operation_id == world["op_id"])
        )
        assert ctx.state == "invalidated"
        assert ctx.invalidation_reason == "customer_archived"


def test_ac27_independent_receipt_for_pending_event_anchored_context():
    world = _pending_event_anchored_en_route_context()

    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.ac27",
            text="sí, confirmo esa visita",
            payload={
                "id": "wamid.resp.ac27",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_resolved_independent_receipt"
    assert row.reason_code == "ac27_independent_receipt"
    assert row.evidence_type == "explicit_reference"
    assert row.matched_context_id == world["context_id"]
    assert row.details["ac27_independent_receipt"] is True
    assert row.details["projected_expires_at"] == (world["t0"] + timedelta(hours=3)).isoformat()
    # Observation mode does not revive or mutate the context lifecycle.
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "pending_activation"
        assert ctx.activated_at is None
        assert ctx.expires_at is None

    # The same pending context without a verifiable reference is not admitted.
    with SessionLocal() as session:
        msg2 = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.ac27.generic",
            text="ok",
            payload={"id": "wamid.resp.ac27.generic", "type": "text", "text": {"body": "ok"}},
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg2_id = msg2.id
    generic = _observe(msg2_id)
    assert generic.decision == "insufficient_evidence"
    assert generic.matched_context_id is None


def test_pending_event_anchored_context_rejects_receipt_before_anchor():
    world = _pending_event_anchored_en_route_context(wamid="wamid.pending.before")
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.before.anchor",
            payload={
                "id": "wamid.resp.before.anchor",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] - timedelta(seconds=1),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_not_yet_active"
    assert row.reason_code == "received_before_anchor"
    assert row.matched_context_id == world["context_id"]
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "pending_activation"


def test_pending_event_anchored_context_rejects_receipt_at_or_after_expiry():
    world = _pending_event_anchored_en_route_context(wamid="wamid.pending.expired")
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.after.pending",
            payload={
                "id": "wamid.resp.after.pending",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["expires_at"],
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_expired"
    assert row.reason_code == "received_at_at_or_after_expiry"
    assert row.matched_context_id == world["context_id"]
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "pending_activation"


def test_expired_state_context_uses_receipt_instant_without_revival():
    world = _active_en_route_context()
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        ctx.state = "expired"
        session.commit()

    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.inside",
            payload={
                "id": "wamid.resp.expired.inside",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_resolved"
    assert row.reason_code is None
    assert row.matched_context_id == world["context_id"]
    assert row.details["expires_at"] == world["expires_at"].isoformat()
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "expired"
        assert ctx.activated_at == world["accepted_at"]
        assert ctx.expires_at == world["expires_at"]

    with SessionLocal() as session:
        msg_before = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.before",
            payload={
                "id": "wamid.resp.expired.before",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["accepted_at"] - timedelta(seconds=1),
        )
        msg_after = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.after",
            payload={
                "id": "wamid.resp.expired.after",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["expires_at"],
        )
        session.commit()
        before_id, after_id = msg_before.id, msg_after.id
    before = _observe(before_id)
    assert before.decision == "context_not_yet_active"
    assert before.reason_code == "received_before_activation"
    after = _observe(after_id)
    assert after.decision == "context_expired"
    assert after.reason_code == "expired"
    with SessionLocal() as session:
        assert session.get(NotificationContext, world["context_id"]).state == "expired"


def test_expired_state_context_without_window_is_fail_closed():
    world = _active_en_route_context()
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        ctx.state = "expired"
        ctx.activated_at = None
        session.commit()
        msg1 = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.noact",
            payload={
                "id": "wamid.resp.expired.noact",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg1_id = msg1.id
    row1 = _observe(msg1_id)
    assert row1.decision == "context_expired"
    assert row1.reason_code == "expired"

    with SessionLocal() as session:
        ctx = session.get(NotificationContext, world["context_id"])
        ctx.activated_at = world["accepted_at"]
        ctx.expires_at = None
        session.commit()
        msg2 = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.noexp",
            payload={
                "id": "wamid.resp.expired.noexp",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg2_id = msg2.id
    row2 = _observe(msg2_id)
    assert row2.decision == "context_expired"
    assert row2.reason_code == "expired"


def test_option_selection_with_verifiable_quote_is_differentiated_and_resolved():
    world = _active_en_route_context()
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.option",
            text="",
            msg_type=MessageType.OTHER,
            payload={
                "id": "wamid.resp.option",
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": "btn.confirm", "title": "Confirmar"},
                },
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_resolved"
    assert row.evidence_type == "option_selection"
    assert row.matched_context_id == world["context_id"]
    assert row.details["option_id"] == "btn.confirm"


def test_multiple_active_contexts_with_reference_are_not_disambiguated_by_recency():
    # One quoted reference maps to an operation whose two responsibility
    # contexts are both active: without a response contract, the resolver must
    # not pick one by recency.
    world = _active_en_route_context()
    with SessionLocal() as session:
        op = session.get(NotificationOperation, world["op_id"])
        # Add a second responsibility snapshot entry + context for the same op.
        snapshot = dict(op.policy_snapshot)
        snapshot["entries"] = list(snapshot["entries"]) + [
            {
                "vigencia_id": "arrived",
                "responsibility": "Aviso de técnico en domicilio",
                "value": 1,
                "unit": "hours",
                "origin": "default",
                "anchor": "transition",
                "cap": None,
                "catalog_revision": snapshot["catalog_revision"],
                "settings_key": "vigencias.arrived",
            }
        ]
        op.policy_snapshot = snapshot
        second_context = NotificationContext(
            operation_id=op.id,
            customer_id=world["customer_id"],
            vigencia_id="arrived",
            state="active",
            activated_at=world["accepted_at"],
            expires_at=world["accepted_at"] + timedelta(hours=1),
            anchor_at=world["t0"],
        )
        session.add(second_context)
        session.flush()
        second_context_id = second_context.id
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.multi",
            payload={
                "id": "wamid.resp.multi",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "ambiguous_context"
    assert row.matched_context_id is None
    assert set(row.details["resolved_context_ids"]) == {
        world["context_id"],
        second_context_id,
    }


def test_policy_unavailable_fails_closed():
    world = _active_en_route_context()
    with SessionLocal() as session:
        op = session.get(NotificationOperation, world["op_id"])
        op.policy_snapshot = None
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.nopolicy",
            payload={
                "id": "wamid.resp.nopolicy",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "policy_unavailable"
    assert row.matched_context_id is None


def test_process_turn_hook_flag_off_is_noop_and_flag_on_logs_each_burst_message(monkeypatch):
    from app.webhook import ingest

    calls = {"run": 0, "deliver": 0}
    monkeypatch.setattr(ingest, "run_conversation", lambda *a, **k: calls.__setitem__("run", calls["run"] + 1))
    monkeypatch.setattr(ingest, "deliver_outbound", lambda *a, **k: calls.__setitem__("deliver", calls["deliver"] + 1))

    world = _active_en_route_context()
    # Turn the flag off to assert the existing behaviour stays untouched.
    with SessionLocal() as session:
        settings_service.set_setting(
            session, settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY, False, actor="test"
        )
        session.commit()

    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.burst.off",
            payload={"id": "wamid.burst.off", "type": "text", "text": {"body": "hola"}},
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.flush()
        ingest.process_turn(session, [msg])
        session.commit()
        msg_id = msg.id
    with SessionLocal() as session:
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None
    assert calls == {"run": 1, "deliver": 1}
    # Contextual observation never sends new outbound messages.
    with SessionLocal() as session:
        assert len(session.scalars(select(NotificationOperation)).all()) == 1

    with SessionLocal() as session:
        settings_service.set_setting(
            session, settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY, True, actor="test"
        )
        session.commit()

    with SessionLocal() as session:
        m1 = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.burst.1",
            payload={
                "id": "wamid.burst.1",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=6),
        )
        m2 = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.burst.2",
            text="gracias",
            payload={"id": "wamid.burst.2", "type": "text", "text": {"body": "gracias"}},
            received_at=world["t0"] + timedelta(minutes=6, seconds=5),
        )
        session.flush()
        ingest.process_turn(session, [m1, m2])
        session.commit()
        ids = [m1.id, m2.id]
    with SessionLocal() as session:
        rows = {
            row.message_id: row
            for row in session.scalars(
                select(ContextualResolution).where(ContextualResolution.message_id.in_(ids))
            )
        }
        assert set(rows) == set(ids)
        assert rows[ids[0]].decision == "context_resolved"
        assert rows[ids[0]].matched_context_id == world["context_id"]
        assert rows[ids[1]].decision == "insufficient_evidence"
        # Each message keeps its own receipt instant (batch does not collapse them).
        assert rows[ids[0]].received_at == world["t0"] + timedelta(minutes=6)
        assert rows[ids[1]].received_at == world["t0"] + timedelta(minutes=6, seconds=5)


def test_receipt_within_window_is_admissible_even_when_processed_later():
    world = _active_en_route_context()
    received_at = world["expires_at"] - timedelta(seconds=2)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.delayed",
            payload={
                "id": "wamid.resp.delayed",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=received_at,
        )
        session.commit()
        msg_id = msg.id
    # Evaluated five hours after the contextual window closed, but the message
    # had been received before expiry.
    row = _observe(msg_id, now=world["expires_at"] + timedelta(hours=5))
    assert row.decision == "context_resolved"
    assert row.matched_context_id == world["context_id"]
    assert row.details["received_at"] == received_at.isoformat()


def test_ac27_pending_acceptance_anchored_context_without_acceptance_is_temporally_insufficient():
    _enable_flag()
    with SessionLocal() as session:
        customer, conversation, case, tech, appointment = _make_world(
            session, starts_delta=timedelta(hours=48)
        )
        operation = _recipe_operation(
            session,
            recipe_id="appointment_confirmation",
            event_type="appointment.booked",
            appointment=appointment,
            key="ac27-acc",
        )
        session.commit()
        op_id, conversation_id = operation.id, conversation.id

    # First send fails retryable: snapshot/context exist, but no acceptance.
    with SessionLocal() as session:
        original = notifications._operation_template_event
        notifications._operation_template_event = lambda _s, _o: None
        try:
            assert not notifications.process_operation(
                session,
                op_id,
                now=datetime.now(timezone.utc),
                deliver=lambda _r, _c: (_ for _ in ()).throw(RuntimeError("provider down")),
            )
        finally:
            notifications._operation_template_event = original
        session.commit()
    with SessionLocal() as session:
        attempt = NotificationAttempt(operation_id=op_id, attempt_number=99, status="sent", external_id="wamid.pending.acc")
        session.add(attempt)
        msg = _message(
            session,
            conversation_id=conversation_id,
            wamid="wamid.resp.pending.acc",
            payload={
                "id": "wamid.resp.pending.acc",
                "type": "text",
                "context": {"id": "wamid.pending.acc"},
            },
            received_at=datetime.now(timezone.utc),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "temporal_evidence_insufficient"
    assert row.reason_code == "acceptance_unknown"
    assert row.matched_context_id is None


def test_expired_reference_never_substitutes_a_different_active_context():
    world = _active_en_route_context()
    # Another active notification context for the same customer, later expiry.
    with SessionLocal() as session:
        appointment = session.get(Appointment, world["appointment_id"])
        far_start = datetime.now(timezone.utc) + timedelta(hours=48)
        second_appt = Appointment(
            service="calefont",
            customer_id=appointment.customer_id,
            case_id=appointment.case_id,
            technician_id=appointment.technician_id,
            local_start=far_start.replace(tzinfo=None),
            timezone="UTC",
            starts_at=far_start,
            ends_at=far_start + timedelta(hours=1),
            duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        session.add(second_appt)
        session.flush()
        op2 = _recipe_operation(
            session,
            recipe_id="appointment_confirmation",
            event_type="appointment.booked",
            appointment=second_appt,
            key="second-active",
        )
        session.commit()
        second_op_id = op2.id
    _send_operation(
        second_op_id,
        accepted_at=datetime.now(timezone.utc),
        wamid="wamid.confirm.second",
    )
    with SessionLocal() as session:
        second_context_id = session.scalar(
            select(NotificationContext.id).where(
                NotificationContext.operation_id == second_op_id
            )
        )
        assert second_context_id is not None
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.expired.with.other",
            payload={
                "id": "wamid.resp.expired.with.other",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["expires_at"] + timedelta(minutes=1),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "context_expired"
    # Matched the referenced expired context, never the other active one.
    assert row.details["vigencia_id"] == "en_route"
    assert row.matched_context_id == world["context_id"]
    assert row.matched_context_id != second_context_id


def test_process_turn_isolates_observer_flush_failure_and_commits(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    _conflicting_observer(monkeypatch)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.iso.normal",
            payload={
                "id": "wamid.iso.normal",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None


def test_process_turn_observer_failure_rolls_back_context_invalidation(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    _archive_then_unarchive_customer(world)
    _conflicting_observer(monkeypatch)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.iso.invalidation",
            payload={
                "id": "wamid.iso.invalidation",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "active"
        assert ctx.invalidated_at is None
        assert ctx.invalidation_reason is None


def test_process_turn_observer_failure_preserves_earlier_outer_writes(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    _conflicting_observer(monkeypatch)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.iso.outer",
            payload={
                "id": "wamid.iso.outer",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        session.add(
            ConversationEvent(
                conversation_id=world["conversation_id"],
                event="test.before_observer",
                cause="outer write before process_turn",
                actor="test",
            )
        )
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        events = session.scalars(
            select(ConversationEvent).where(
                ConversationEvent.conversation_id == world["conversation_id"],
                ConversationEvent.event == "test.before_observer",
            )
        ).all()
        assert len(events) == 1
        assert events[0].cause == "outer write before process_turn"
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None


def test_process_turn_observer_failure_isolated_in_human_conversation(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    with SessionLocal() as session:
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = ConversationState.HUMAN
        session.commit()
    _conflicting_observer(monkeypatch)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.iso.human",
            text="hola",
            payload={"id": "wamid.iso.human", "type": "text", "text": {"body": "hola"}},
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 0, "deliver": 0}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.get(Conversation, world["conversation_id"]).state is ConversationState.HUMAN
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None


def test_process_turn_observer_failure_isolated_on_human_strong_emergency(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    with SessionLocal() as session:
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = ConversationState.HUMAN
        session.commit()
    _conflicting_observer(monkeypatch)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.iso.emergency",
            text="fuga de gas",
            payload={
                "id": "wamid.iso.emergency",
                "type": "text",
                "text": {"body": "fuga de gas"},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.get(Conversation, world["conversation_id"]).state is ConversationState.HUMAN
        assert session.scalar(
            select(ContextualResolution).where(ContextualResolution.message_id == msg_id)
        ) is None


def test_human_conversation_strong_emergency_still_runs_conversation(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    with SessionLocal() as session:
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = ConversationState.HUMAN
        session.commit()
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.emergency.human",
            text="fuga de gas",
            payload={
                "id": "wamid.emergency.human",
                "type": "text",
                "text": {"body": "fuga de gas"},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.get(Conversation, world["conversation_id"]).state is ConversationState.HUMAN


def test_case_sourced_operation_creates_no_context_or_resolution():
    world = _active_en_route_context()
    with SessionLocal() as session:
        operation = notifications.create_operation(
            session,
            recipient="+56920002000",
            channel="whatsapp",
            content="alerta interna de caso",
            source_entity="case",
            source_id=str(world["case_id"]),
            idempotency_key=f"resolver-test:case-internal:{world['case_id']}",
            next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        session.commit()
        case_op_id = operation.id
    _send_operation(
        case_op_id,
        accepted_at=world["t0"] + timedelta(minutes=2),
        wamid="wamid.case.internal",
    )
    with SessionLocal() as session:
        op = session.get(NotificationOperation, case_op_id)
        assert op.policy_snapshot is None
        assert (
            session.scalars(
                select(NotificationContext).where(
                    NotificationContext.operation_id == case_op_id
                )
            ).all()
            == []
        )
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.case.internal",
            payload={
                "id": "wamid.resp.case.internal",
                "type": "text",
                "context": {"id": "wamid.case.internal"},
            },
            received_at=world["t0"] + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id)
    assert row.decision == "no_context"
    assert row.reason_code == "operation_without_context"
    assert row.matched_context_id is None


def test_pending_unknown_outcome_does_not_skip_functional_invalidation():
    """A quoted in-window reply to a pending context whose operation ended with
    an unknown attempt is still invalidated when the domain subject was
    archived; it never becomes an AC-27 independent receipt."""
    _enable_flag()
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer, conversation, _case, technician, appointment = _make_world(
            session, starts_delta=timedelta(minutes=30)
        )
        visit_state.mark(
            session,
            appointment,
            state=TechnicianVisitState.EN_ROUTE,
            actor=technician.username,
            now=t0,
        )
        operation = _visit_operation(
            session,
            appointment,
            TechnicianVisitState.EN_ROUTE,
            key="pending-unknown-invalid",
        )
        operation.attempts = 1
        contextual_contexts.snapshot_policy_for_claim(session, operation, t0)
        session.add(
            NotificationAttempt(
                operation_id=operation.id,
                attempt_number=1,
                status="unknown",
                external_id="wamid.pending.unknown.invalid",
            )
        )
        operation.status = "permanently_failed"
        operation.error = "local cancellation with provider state unclear"
        session.flush()
        ctx_id = session.scalar(
            select(NotificationContext.id).where(
                NotificationContext.operation_id == operation.id
            )
        )
        customers.archive_customer(session, customer, actor="oper")
        session.commit()
        conversation_id = conversation.id

    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=conversation_id,
            wamid="wamid.resp.pending.unknown.invalid",
            payload={
                "id": "wamid.resp.pending.unknown.invalid",
                "type": "text",
                "context": {"id": "wamid.pending.unknown.invalid"},
            },
            received_at=t0 + timedelta(minutes=10),
        )
        session.commit()
        msg_id = msg.id

    row = _observe(msg_id)
    assert row.decision == "context_invalidated"
    assert row.reason_code == "customer_archived"
    assert row.matched_context_id == ctx_id
    with SessionLocal() as session:
        ctx = session.get(NotificationContext, ctx_id)
        assert ctx.state == "invalidated"
        assert ctx.invalidation_reason == "customer_archived"


def test_process_turn_isolates_real_sql_error_reading_feature_flag(monkeypatch):
    """A real server-side SQL error during the flag read must not abort the
    outer ingestion transaction; the message still processes and commits."""
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    with SessionLocal() as session:
        session.add(
            ConversationEvent(
                conversation_id=world["conversation_id"],
                event="pre_turn_write",
                actor="test",
            )
        )
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.flag.sql.error",
            payload={
                "id": "wamid.flag.sql.error",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        admin = psycopg.connect(admin_database_url(), autocommit=True)
        try:
            admin.execute("REVOKE SELECT ON TABLE settings FROM app")
            ingest.process_turn(session, [msg])
            session.commit()
        finally:
            admin.execute("GRANT SELECT ON TABLE settings TO app")
            admin.close()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.scalar(
            select(ContextualResolution).where(
                ContextualResolution.message_id == msg_id
            )
        ) is None
        assert (
            session.scalar(
                select(ConversationEvent.id).where(
                    ConversationEvent.event == "pre_turn_write"
                )
            )
            is not None
        )


def test_process_turn_invalid_flag_config_is_fail_closed(monkeypatch):
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    with SessionLocal() as session:
        row = session.get(
            Settings, settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY
        )
        row.value = "not-a-boolean"
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.flag.invalid",
            payload={
                "id": "wamid.flag.invalid",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    with SessionLocal() as session:
        assert session.get(Message, msg_id).status is MessageStatus.PROCESSED
        assert session.scalar(
            select(ContextualResolution).where(
                ContextualResolution.message_id == msg_id
            )
        ) is None
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "active"


def test_unknown_reference_is_reconciled_when_attempt_becomes_visible():
    """An immediate reply before NotificationAttempt.external_id is committed
    must not stay permanently recorded as unknown_reference once the reference
    becomes visible; reconciliation is idempotent and read-only for business."""
    world = _active_en_route_context()
    with SessionLocal() as session:
        before = {
            "appointment_status": session.get(
                Appointment, world["appointment_id"]
            ).status,
            "operations": len(
                session.scalars(select(NotificationOperation)).all()
            ),
            "messages": len(session.scalars(select(Message)).all()),
        }
        attempt = session.scalar(
            select(NotificationAttempt).where(
                NotificationAttempt.operation_id == world["op_id"]
            )
        )
        attempt.external_id = None
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.reconcile",
            payload={
                "id": "wamid.resp.reconcile",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.commit()
        msg_id = msg.id

    first = _observe(msg_id)
    assert first.decision == "no_context"
    assert first.reason_code == "unknown_reference"
    assert first.matched_context_id is None

    with SessionLocal() as session:
        attempt = session.scalar(
            select(NotificationAttempt).where(
                NotificationAttempt.operation_id == world["op_id"]
            )
        )
        attempt.external_id = world["wamid"]
        session.commit()

    second = _observe(msg_id, now=world["accepted_at"] + timedelta(minutes=10))
    assert second.id == first.id
    assert second.message_id == msg_id
    assert second.decision == "context_resolved"
    assert second.matched_context_id == world["context_id"]

    third = _observe(msg_id)
    assert third.id == first.id
    assert third.decision == "context_resolved"
    with SessionLocal() as session:
        rows = session.scalars(
            select(ContextualResolution).where(
                ContextualResolution.message_id == msg_id
            )
        ).all()
        assert len(rows) == 1
        assert session.get(Appointment, world["appointment_id"]).status is before[
            "appointment_status"
        ]
        assert len(session.scalars(select(NotificationOperation)).all()) == before[
            "operations"
        ]
        assert len(session.scalars(select(Message)).all()) == before["messages"] + 1
        ctx = session.get(NotificationContext, world["context_id"])
        assert ctx.state == "active"


@pytest.mark.parametrize(
    "blocked_state", [ConversationState.HUMAN, ConversationState.CLOSED]
)
def test_unknown_reference_reconciliation_waits_for_bot_conversation(blocked_state):
    """A HUMAN/CLOSED retry must not finalize the transient unknown_reference row:
    the reference was not evaluated, so a later BOT retry can still reconcile."""
    world = _active_en_route_context()
    with SessionLocal() as session:
        attempt = session.scalar(
            select(NotificationAttempt).where(
                NotificationAttempt.operation_id == world["op_id"]
            )
        )
        attempt.external_id = None
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.resp.reconcile.state",
            payload={
                "id": "wamid.resp.reconcile.state",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        session.commit()
        msg_id = msg.id
    first = _observe(msg_id)
    assert first.decision == "no_context"
    assert first.reason_code == "unknown_reference"

    with SessionLocal() as session:
        attempt = session.scalar(
            select(NotificationAttempt).where(
                NotificationAttempt.operation_id == world["op_id"]
            )
        )
        attempt.external_id = world["wamid"]
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = blocked_state
        session.commit()

    blocked = _observe(msg_id, now=world["accepted_at"] + timedelta(minutes=10))
    assert blocked.id == first.id
    assert blocked.decision == "no_context"
    assert blocked.reason_code == "unknown_reference"

    with SessionLocal() as session:
        conversation = session.get(Conversation, world["conversation_id"])
        conversation.state = ConversationState.BOT
        session.commit()
    resolved = _observe(msg_id, now=world["accepted_at"] + timedelta(minutes=11))
    assert resolved.id == first.id
    assert resolved.decision == "context_resolved"
    assert resolved.matched_context_id == world["context_id"]


def test_process_turn_reads_feature_flag_once(monkeypatch):
    """The observer hook must not perform a second, exception-swallowing flag
    read inside the SAVEPOINT after the strict read already enabled it."""
    from app.webhook import ingest

    calls = _patch_turn_calls(monkeypatch)
    world = _active_en_route_context()
    original_get_setting = settings_service.get_setting
    reads = {"flag": 0}

    def counting_get_setting(session, key, default=None):
        if key == settings_service.CONTEXTUAL_ENGINE_ENABLED_KEY:
            reads["flag"] += 1
        return original_get_setting(session, key, default=default)

    monkeypatch.setattr(settings_service, "get_setting", counting_get_setting)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.flag.single.read",
            payload={
                "id": "wamid.flag.single.read",
                "type": "text",
                "context": {"id": world["wamid"]},
            },
            received_at=world["t0"] + timedelta(minutes=5),
        )
        msg_id = msg.id
        ingest.process_turn(session, [msg])
        session.commit()
    assert calls == {"run": 1, "deliver": 1}
    assert reads["flag"] == 1
    with SessionLocal() as session:
        row = session.scalar(
            select(ContextualResolution).where(
                ContextualResolution.message_id == msg_id
            )
        )
        assert row is not None
        assert row.decision == "context_resolved"


def test_resolution_fails_closed_on_catalog_revision_mismatch():
    """A snapshot frozen under another catalog revision is never reinterpreted."""
    world = _active_en_route_context()
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, world["op_id"])
        snapshot = dict(operation.policy_snapshot)
        snapshot["catalog_revision"] = "vigencias.v0"
        operation.policy_snapshot = snapshot
        session.commit()
    received_at = world["t0"] + timedelta(minutes=10)
    with SessionLocal() as session:
        msg = _message(
            session,
            conversation_id=world["conversation_id"],
            wamid="wamid.rev.mismatch",
            text="ok, vamos",
            payload={
                "id": "wamid.rev.mismatch",
                "type": "text",
                "text": {"body": "ok, vamos"},
                "context": {"id": world["wamid"]},
            },
            received_at=received_at,
        )
        session.commit()
        msg_id = msg.id
    row = _observe(msg_id, now=datetime.now(timezone.utc))
    assert row.decision == "policy_unavailable"
    assert row.reason_code == "catalog_revision_mismatch"
    assert row.matched_context_id is None
