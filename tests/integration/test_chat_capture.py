"""T3.5 integration tests — capture / respond / summary / unresolved nodes.

Scenarios mapped 1:1 from openspec/specs/conversation-manager/spec.md:

- CM-2 "Complete capture": progressive fields persisted (conversation +
  customer record); "Customer skips a field": skip -> unknown, non-blocking
- CM-4 "In-scope guidance": KB-grounded answer only (<kb> tags, no invented prices).
  "No reliable answer" is a GUARD, not a reachable path: every intent the classifier
  declares is routed away from the linear retrieval, so the refusal branch only runs
  on an undeclared intent. Covered by the two `guard`/`never_reaches` tests below.
- CM-5 "Summary after flow": summary on completion/escalation stored on
  conversation + case
- CM-6 "Unresolved question logged": question + context + timestamp stored
- CR-6: consent answer updates the customer record

Runs the full graph per turn (multi-turn flows). OpenAI mocked via respx.
"""

import re
from dataclasses import replace

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation  # noqa: E402
from app.chat.nodes.respond import (  # noqa: E402
    CANNOT_ANSWER_REPLY,
    list_unresolved_questions,
    respond as respond_node,
)
from app.chat.state import ConversationState, get_or_create_conversation  # noqa: E402
from app.db import SessionLocal, session_scope  # noqa: E402
from app.models import (  # noqa: E402
    Case,
    Conversation,
    ConversationEvent,
    Customer,
    CustomerEquipment,
    DocumentFormat,
    KbVisibility,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
)
from app.services import kb as kb_service  # noqa: E402
from app.services import settings as settings_service  # noqa: E402
from app.services.settings import MESSAGE_DEFAULTS, REPLY_TEXT_DEFAULTS  # noqa: E402
from app.services.customers import get_or_create_customer  # noqa: E402
from _testdb import admin_database_url  # noqa: E402

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    """Reset chat + KB tables before every test (shared test DB)."""
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, technician_availability, technician_weekly_schedule, "
            "kb_chunks, kb_documents, audit_log, conversation_events, "
            "cases, messages, conversations, customer_notes, customers "
            "RESTART IDENTITY CASCADE"
        )
    yield


def _start_conversation(*, comuna: str | None = None) -> int:
    """Create a customer + open conversation (no messages yet)."""
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        if comuna is not None:
            customer.comuna = comuna
        conv = get_or_create_conversation(session, customer, "+56912345678")
        session.commit()
        return conv.id


def _turn(conv_id: int, text: str, wamid: str) -> list[str]:
    """Append an inbound message and run the graph (replies persisted)."""
    with SessionLocal() as session:
        session.add(
            Message(
                wamid=wamid,
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text=text,
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        message = session.scalars(
            select(Message).where(
                Message.conversation_id == conv_id, Message.wamid == wamid
            )
        ).one()
        replies = run_conversation(session, message)
        session.commit()
        return replies


def _media_turn(conv_id: int, wamid: str) -> list[str]:
    """Append a media-only inbound message and run the graph."""
    with SessionLocal() as session:
        message = Message(
            wamid=wamid,
            conversation_id=conv_id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.IMAGE,
            status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        replies = run_conversation(session, message)
        session.commit()
        return replies


def _conversation_captured(conv_id: int) -> dict:
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        return conv.captured_data or {}


def _customer() -> Customer:
    with SessionLocal() as session:
        return session.scalar(select(Customer).where(Customer.phone_e164 == "+56912345678"))


# ---------------------------------------------------------------------------
# CM-2 — progressive capture (one field per turn) + persistence
# ---------------------------------------------------------------------------


def test_first_diagnosis_question_acknowledges_equipment_once(mock_openai_chat):
    conv_id = _start_conversation()

    replies = _turn(
        conv_id,
        "soy Roberta, necesito arreglar mi caldera",
        "wamid.capture-ack-duplicado",
    )

    diagnosis_question = " ".join(replies)
    assert "Entiendo" in diagnosis_question
    assert diagnosis_question.count("Entiendo") == 1
    assert "caldera" in diagnosis_question.casefold()


def test_cm2_progressive_capture_asks_fields_in_order(mock_openai_chat):
    conv_id = _start_conversation()

    # V4 §A3/A7: diagnose first (one question per turn); admin data last.
    replies = _turn(conv_id, "mi calefont falla", "wamid.cap1")
    assert any("qué pasa con el equipo" in r.lower() for r in replies)

    replies = _turn(conv_id, "no enciende", "wamid.cap2")
    assert any("qué equipo" in r.lower() for r in replies)

    replies = _turn(conv_id, "Calefont Bosch", "wamid.cap3")
    assert any("comuna" in r.lower() for r in replies)

    replies = _turn(conv_id, "Ñuñoa", "wamid.cap4")
    assert any("horario" in r.lower() for r in replies)

    replies = _turn(conv_id, "mañanas", "wamid.cap5")
    assert any("nombre" in r.lower() for r in replies)

    replies = _turn(conv_id, "Juan Perez", "wamid.cap6")
    assert any("correo" in r.lower() for r in replies)

    captured = _conversation_captured(conv_id)
    assert captured["failure"] == "no enciende"
    assert captured["equipment"] == "Calefont Bosch"
    assert captured["comuna"] == "Ñuñoa"
    assert captured["availability"] == "mañanas"
    assert captured["name"] == "Juan Perez"
    address_replies = _turn(conv_id, "juan@example.com", "wamid.cap7")
    assert len(address_replies) == 1
    assert "¿Cuál es tu dirección?" in address_replies[0]
    assert REPLY_TEXT_DEFAULTS["capture_evidence"] not in address_replies[0]
    # S14: the configured max is 1 by default, so the booking data is asked one
    # field per message too (it used to ride a 2–3 field batch).
    assert captured["_pending"] == ["email"]


# ---------------------------------------------------------------------------
# S14 — one question per message, one reformulation, then a derivation
# ---------------------------------------------------------------------------


def _configure_conduct(**overrides) -> None:
    with session_scope() as session:
        settings_service.set_setting(
            session,
            settings_service.CHAT_CONDUCT_KEY,
            {**settings_service.CHAT_CONDUCT_DEFAULTS, **overrides},
            actor="test",
        )
        session.commit()


def test_s14_one_question_per_message_is_the_default(mock_openai_chat):
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s14a1")
    _turn(conv_id, "No enciende", "wamid.s14a2")
    _turn(conv_id, "Calefont Bosch", "wamid.s14a3")

    replies = _turn(conv_id, "Ñuñoa", "wamid.s14a4")

    assert any("días y horarios" in reply.lower() for reply in replies)
    assert all("nombre" not in reply.lower() for reply in replies)
    assert _conversation_captured(conv_id)["_pending"] == ["availability"]


def test_s14_max_two_asks_two_booking_fields(mock_openai_chat):
    _configure_conduct(max_preguntas_por_mensaje=2)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s14b1")
    _turn(conv_id, "No enciende", "wamid.s14b2")
    _turn(conv_id, "Calefont Bosch", "wamid.s14b3")

    replies = _turn(conv_id, "Ñuñoa", "wamid.s14b4")

    assert _conversation_captured(conv_id)["_pending"] == ["availability", "name"]
    assert any("nombre" in reply.lower() for reply in replies)


def test_s14_a_field_asked_twice_without_an_answer_offers_a_derivation(
    mock_openai_chat, fake_embedder
):
    """Ask once, reformulate once (the KB deviation turn re-asks), then derive."""
    _seed_kb_doc("cuanto cuesta la revision anual de calefont: 15000 pesos", KbVisibility.CUSTOMER)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s14c1")
    _turn(conv_id, "cuanto cuesta la revision anual", "wamid.s14c2")

    replies = _turn(conv_id, "cuanto cuesta la revision anual", "wamid.s14c3")

    # S14: the same question is never sent twice in one turn.
    assert len(replies) == len(set(replies))
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"
        causes = session.scalars(
            select(ConversationEvent.cause).where(
                ConversationEvent.conversation_id == conv_id
            )
        ).all()
    assert "handoff:campo_sin_respuesta" in causes


def test_s14_two_questions_for_different_fields_do_not_derive(mock_openai_chat, fake_embedder):
    """The reformulation budget is per field: answering the field clears it."""
    _seed_kb_doc("cuanto cuesta la revision anual de calefont: 15000 pesos", KbVisibility.CUSTOMER)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s14d1")
    _turn(conv_id, "cuanto cuesta la revision anual", "wamid.s14d2")
    _turn(conv_id, "No enciende", "wamid.s14d3")
    _turn(conv_id, "cuanto cuesta la revision anual", "wamid.s14d4")

    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value != "human"
    assert _conversation_captured(conv_id)["_pending"] == ["equipment"]



def test_media_during_capture_resumes_agenda(mock_openai_chat):
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.media-start")
    pending_before = _conversation_captured(conv_id)["_pending"]

    replies = _media_turn(conv_id, "wamid.media-mid")

    captured = _conversation_captured(conv_id)
    assert any("Recibí tu archivo" in reply for reply in replies)
    assert any("Cuéntame qué pasa con el equipo" in reply for reply in replies)
    assert captured["_pending"] == pending_before
    assert all(value not in (None, "unknown") for key, value in captured.items() if key != "_pending")
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "bot"


def test_configured_consent_question_is_used(mock_openai_chat):
    custom = "¿Nos autorizas a guardar tus datos?"
    with session_scope() as session:
        settings_service.set_setting(
            session,
            settings_service.REPLY_TEXTS_KEY,
            {**settings_service.REPLY_TEXT_DEFAULTS, "capture_consent": custom},
            actor="test",
        )
        session.commit()

    conv_id = _start_conversation()
    replies: list[str] = []
    for index, text in enumerate(
        ["quiero una visita", "No enciende", "Calefont", "Ñuñoa",
         "mañanas", "Juan", "juan@mail.cl", "Avenida Irarrázaval 40"],
        start=1,
    ):
        replies = _turn(conv_id, text, f"wamid.custom-consent{index}")

    assert replies == [custom]


def test_configured_capture_questions_are_the_fallback_text(mock_openai_chat):
    """S7: `capture.questions` replaces the built-in fallback, field by field."""
    from app.chat.nodes.capture import CAPTURE_FIELDS

    custom = "Cuéntame la falla con tus palabras."
    questions = {**dict(CAPTURE_FIELDS), "failure": custom}
    with session_scope() as session:
        settings_service.set_setting(
            session, settings_service.CAPTURE_QUESTIONS_KEY, questions, actor="test"
        )
        session.commit()

    conv_id = _start_conversation()
    replies = _turn(conv_id, "quiero una visita", "wamid.custom-question")

    assert any(custom in reply for reply in replies)
    assert all("Cuéntame qué pasa con el equipo" not in reply for reply in replies)


def test_capture_does_not_ask_optional_evidence_before_booking(mock_openai_chat):
    from app.chat.nodes.capture import EVIDENCE_QUESTION
    conv_id = _start_conversation()
    all_replies = []
    for index, text in enumerate(
        ["quiero una visita", "No enciende", "Calefont", "Ñuñoa",
         "mañanas", "Juan", "juan@mail.cl", "Avenida Irarrázaval 40"],
        start=1,
    ):
        replies = _turn(conv_id, text, f"wamid.optional{index}")
        all_replies.extend(replies)

    # Evidence is asked after booking, not bundled with captured contact data.
    assert all(EVIDENCE_QUESTION not in reply for reply in all_replies)
    captured = _conversation_captured(conv_id)
    assert "evidence" not in captured
    assert captured["_pending"] == "consent"

    _turn(conv_id, "paso", "wamid.optional-skip")
    # S1: skipping the consent answer is not a yes. It is re-asked once and then
    # derived, because nothing is booked without an explicit consent.
    captured = _conversation_captured(conv_id)
    assert "consent" not in captured
    assert captured["_pending"] == "consent"

    _turn(conv_id, "paso", "wamid.optional-skip-2")
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"


def test_cm2_mid_capture_deviation_is_answered_and_agenda_resumes(mock_openai_chat, fake_embedder):
    _seed_kb_doc("cuanto cuesta la revision anual de calefont: 15000 pesos", KbVisibility.CUSTOMER)
    conv_id = _start_conversation()

    _turn(conv_id, "quiero una visita", "wamid.dev0")
    assert _conversation_captured(conv_id)["_pending"] == ["failure"]
    replies = _turn(conv_id, "cuanto cuesta la revision anual", "wamid.dev1")

    assert any("Segun el manual de Lumat" in reply for reply in replies)
    assert any("Cuéntame qué pasa con el equipo" in reply for reply in replies)
    captured = _conversation_captured(conv_id)
    assert captured.get("failure") != "cuanto cuesta la revision anual"
    assert captured["_pending"] == ["failure"]
    with SessionLocal() as session:
        unknown_count = session.scalar(
            select(ConversationEvent.id).where(
                ConversationEvent.conversation_id == conv_id,
                ConversationEvent.event == "unknown_intent",
            )
        )
        assert unknown_count is None
        assert session.get(Conversation, conv_id).state.value != "human"


def test_cm2_field_answers_do_not_burn_unknown_attempts(mock_openai_chat):
    conv_id = _start_conversation()
    for index, text in enumerate(["quiero una visita", "Juan Perez", "Ñuñoa"]):
        _turn(conv_id, text, f"wamid.unknown-field{index}")

    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value != "human"
        assert session.scalar(
            select(ConversationEvent.id).where(
                ConversationEvent.conversation_id == conv_id,
                ConversationEvent.event == "unknown_intent",
            )
        ) is None


def test_cm2_complete_capture_persists_and_confirms(mock_openai_chat, monkeypatch):
    from app.chat.nodes import capture as capture_node

    validation_results = []
    validate = capture_node.validate_address

    def observe_validation(address, commune):
        result = validate(address, commune)
        validation_results.append(result)
        return result

    monkeypatch.setattr(capture_node, "validate_address", observe_validation)
    conv_id = _start_conversation()
    turns = [
        ("quiero una visita", "wamid.comp1"),
        ("No enciende y pierde agua", "wamid.comp2"),
        ("Calefont Bosch 10 anios", "wamid.comp3"),
        ("Ñuñoa", "wamid.comp4"),
        ("manana en la manana", "wamid.comp5"),
        ("Juan", "wamid.comp6"),
        ("juan@mail.cl", "wamid.comp7"),
        ("Avenida Irarrázaval 40", "wamid.comp8"),
        ("si", "wamid.comp9"),  # consent
    ]
    last_replies = []
    for text, wamid in turns:
        last_replies = _turn(conv_id, text, wamid)

    captured = _conversation_captured(conv_id)
    assert captured["name"] == "Juan"
    assert captured["email"] == "juan@mail.cl"
    assert "evidence" not in captured
    assert captured["consent"] == "si"
    assert "_pending" not in captured  # capture finished
    # No technician schedule is configured: the completed request is handed off.
    # S4.5: a booking that finds no slot tells the customer an advisor calls.
    assert last_replies[-1] == REPLY_TEXT_DEFAULTS["handoff_booking_unavailable"]

    # CR-6: consent + captured data stored on the customer ficha
    customer = _customer()
    assert customer.name == "Juan"
    assert customer.email == "juan@mail.cl"
    assert customer.comuna == "Ñuñoa"
    assert [result.state for result in validation_results] == ["validada"]
    assert customer.address == "Avenida Irarrázaval 40"
    assert customer.consent_status is True
    assert customer.consent_at is not None

    # Validation metadata is read through a fresh session, separate from capture.
    with SessionLocal() as session:
        stored_customer = session.get(Customer, customer.id)
        assert stored_customer.direccion_estado == "validada"
        assert stored_customer.direccion_fuente == "callejero"
        assert stored_customer.direccion_validada_at is not None
        equipment = session.scalars(
            select(CustomerEquipment).where(CustomerEquipment.customer_id == customer.id)
        ).all()
        assert len(equipment) == 1
        assert equipment[0].details == "Calefont Bosch 10 anios"
        # V4 T07: the appliance in the message now sets the type.
        assert equipment[0].equipment_type == "calefont"


def test_capture_equipment_promotion_is_idempotent(mock_openai_chat):
    from app.services.customers import promote_captured_equipment

    conv_id = _start_conversation()
    _turn(conv_id, "calefont", "wamid.equipment0")
    for index, text in enumerate(
        ["No enciende", "Calefont Bosch 10L", "Ñuñoa", "mañana",
         "Juan", "juan@mail.cl", "Avenida Irarrázaval 40", "si"],
        start=1,
    ):
        _turn(conv_id, text, f"wamid.equipment{index}")

    with SessionLocal() as session:
        customer = session.scalar(select(Customer).where(Customer.phone_e164 == "+56912345678"))
        captured = _conversation_captured(conv_id)
        first = promote_captured_equipment(session, customer, conv_id, captured)
        session.commit()
        second = promote_captured_equipment(session, customer, conv_id, captured)
        session.commit()
        rows = session.scalars(
            select(CustomerEquipment).where(CustomerEquipment.source_conversation_id == conv_id)
        ).all()

    assert first is not None and second is not None
    assert first.id == second.id
    assert len(rows) == 1
    assert rows[0].details == "Calefont Bosch 10L"
    assert rows[0].equipment_type == "calefont"


def test_equipment_repromotion_preserves_operator_type_when_capture_omits_it():
    from app.services.customers import (
        promote_captured_equipment,
        update_customer_equipment,
    )

    conv_id = _start_conversation()
    captured = {"equipment": "Calefont Bosch 10L"}
    with SessionLocal() as session:
        customer = session.scalar(
            select(Customer).where(Customer.phone_e164 == "+56912345678")
        )
        equipment = promote_captured_equipment(session, customer, conv_id, captured)
        session.commit()
        assert equipment is not None
        assert equipment.equipment_type is None

        update_customer_equipment(
            session, equipment, actor="oper", equipment_type="caldera"
        )
        session.commit()
        original_details = equipment.details

        promoted_again = promote_captured_equipment(
            session, customer, conv_id, captured
        )
        session.commit()
        rows = session.scalars(
            select(CustomerEquipment).where(
                CustomerEquipment.source_conversation_id == conv_id
            )
        ).all()
        from app.models import AuditLog

        promotion_audits = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "customer.equipment_promoted",
                AuditLog.entity_id == str(equipment.id),
            )
        ).all()

    assert promoted_again is not None
    assert promoted_again.equipment_type == "caldera"
    assert promoted_again.details == original_details == "Calefont Bosch 10L"
    assert len(rows) == 1
    assert len(promotion_audits) == 1


def test_cm2_skip_is_unknown_and_non_blocking(mock_openai_chat):
    conv_id = _start_conversation()
    _turn(conv_id, "caldera", "wamid.skip0")
    replies = _turn(conv_id, "no se", "wamid.skip1")  # skip the failure field

    captured = _conversation_captured(conv_id)
    assert captured["failure"] == "unknown"
    assert captured["_pending"] == ["equipment"]  # continued, not blocked
    assert any("equipo" in r.lower() for r in replies)


def test_s6_explicit_email_refusal_skips_email_and_reaches_booking(mock_openai_chat):
    conv_id = _start_conversation()
    for index, text in enumerate(
        ["quiero una visita", "no enciende", "Calefont Bosch", "Ñuñoa",
         "mañana después de las 6", "Jorge"],
        start=1,
    ):
        _turn(conv_id, text, f"wamid.s6-{index}")

    assert _conversation_captured(conv_id)["_pending"] == ["email"]
    replies = _turn(
        conv_id, "no te voy a dar mi correo, con el telefono basta", "wamid.s6-refusal"
    )

    captured = _conversation_captured(conv_id)
    from app.chat.nodes.capture import CAPTURE_FIELDS

    assert "email" in [field for field, _ in CAPTURE_FIELDS]
    assert captured["email"] == "unknown"
    assert captured["_asked"]["email"] == 1
    assert captured["_pending"] == ["address"]
    assert all("correo" not in reply.lower() for reply in replies)
    assert any("dirección" in reply.lower() for reply in replies)

    _turn(conv_id, "Avenida Irarrázaval 40", "wamid.s6-address")
    _turn(conv_id, "si", "wamid.s6-consent")
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"
    causes = _turn_causes(conv_id)
    assert "handoff:booking_unavailable" in causes
    assert "handoff:campo_sin_respuesta" not in causes


def test_ci3_consent_is_a_separate_explicit_step(mock_openai_chat):
    """CI-3: consent is its own step, not a capture field (never extracted)."""
    from app.chat.nodes.capture import CAPTURE_FIELDS

    assert "consent" not in [field for field, _ in CAPTURE_FIELDS]
    assert "email" in [field for field, _ in CAPTURE_FIELDS]

    conv_id = _start_conversation()
    replies = []
    for index, text in enumerate(
        ["quiero una visita", "no enciende", "Calefont", "Ñuñoa",
         "manana", "Juan", "juan@mail.cl", "Avenida Irarrázaval 40"],
        start=1,
    ):
        replies = _turn(conv_id, text, f"wamid.consent{index}")

    # availability was the last data field; the bot now asks consent explicitly.
    assert any("autori" in r.lower() for r in replies)
    assert _conversation_captured(conv_id)["_pending"] == "consent"

    _turn(conv_id, "si", "wamid.consent10")
    captured = _conversation_captured(conv_id)
    assert captured["consent"] == "si"
    assert "_pending" not in captured


def test_cm3_extracts_multiple_fields_from_one_message(mock_openai_chat, monkeypatch):
    """CI-3b: one free-text message fills several fields; the ask skips them."""
    from app.chat.nodes import classify_intent as ci

    real = ci._llm_classify

    def fake(text: str, message_id: int, conversation: str = "") -> dict:
        result = real(text, message_id, conversation)
        if "Avenida Irarrázaval 40" in text:
            result["fields"] = {
                "name": "Juan Pérez",
                "email": "juan@mail.cl",
                "address": "Avenida Irarrázaval 40",
            }
        return result

    monkeypatch.setattr(ci, "_llm_classify", fake)

    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.ext1")
    replies = _turn(conv_id, "Juan Pérez, juan@mail.cl, Avenida Irarrázaval 40", "wamid.ext2")

    captured = _conversation_captured(conv_id)
    assert captured["name"] == "Juan Pérez"
    assert captured["email"] == "juan@mail.cl"
    assert captured["address"] == "Avenida Irarrázaval 40"
    assert captured["_address_pending_validation"] is True

    # the grouped ask skipped the fields the same message already supplied
    asked = " ".join(replies)
    assert "¿Cuál es tu nombre?" not in asked
    assert "¿Cuál es tu correo" not in asked
    assert "¿Cuál es tu dirección?" not in asked


# ---------------------------------------------------------------------------
# CM-4 / CM-6 — KB-grounded answers + unresolved logging
# ---------------------------------------------------------------------------


def _seed_kb_doc(text: str, visibility: KbVisibility) -> None:
    # Ingested the way the panel upload does: no `source_meta`. This used to seed
    # `{"category": "valores"}` to satisfy the research_triage scope, which made the
    # test pass while the production path could never satisfy that filter. The scope
    # is gone (odd/tasks/kb-triage-scope.md), so the seed is gone with it.
    with SessionLocal() as session:
        kb_service.ingest_document(
            session,
            title="Manual",
            fmt=DocumentFormat.MD,
            content=text.encode(),
            visibility=visibility,
        )
        session.commit()


def test_cm4_kb_grounded_answer_with_kb_tags(mock_openai_chat, fake_embedder):
    # the customer question is a prefix of the chunk -> semantic hit (mocked)
    _seed_kb_doc(
        "cuanto cuesta la revision anual de calefont: 15000 pesos",
        KbVisibility.CUSTOMER,
    )
    conv_id = _start_conversation()
    replies = _turn(conv_id, "cuanto cuesta la revision anual", "wamid.kb0")

    # the LAST reply is the KB-grounded answer (turn 1 also carries the greeting)
    grounded = replies[-1]
    assert "Segun el manual de Lumat" in grounded
    assert "15000" in grounded

    # SH-4/CM-4 structure: user text in <user_input>, KB content in <kb>
    assert len(mock_openai_chat) == 2  # classify + respond
    respond_call = mock_openai_chat[1]
    user = respond_call["messages"][-1]["content"]
    assert "<kb>" in user and "</kb>" in user
    assert "<user_input>cuanto cuesta la revision anual</user_input>" in user
    system = respond_call["messages"][0]["content"]
    assert "15000" not in system  # KB content never in the system prompt


def test_triage_kb_miss_offers_paths_without_the_cm4_refusal(mock_openai_chat, fake_embedder):
    """A KB-intent miss offers both paths (D18), not through CM-4's fallback.

    Renamed from ``test_cm4_kb_miss_cannot_answer_and_logs_unresolved``, which named the
    requirement whose text it asserts is ABSENT. That name is what made the traceability
    map claim a CM-4 coverage this test cannot provide, and what led a previous handoff
    to file the real finding as a defect. See ``odd/tasks/cm4-linear-path-scope.md``.
    """
    _seed_kb_doc("revision anual 15000", KbVisibility.CUSTOMER)
    conv_id = _start_conversation()
    replies = _turn(conv_id, "cuanto cuesta un grifo de cocina marca x", "wamid.miss0")

    # D18: the scoped miss reaches respond's configured offer, not a handoff.
    assert CANNOT_ANSWER_REPLY not in replies
    assert replies[-1].endswith(MESSAGE_DEFAULTS["kb_miss_offer"])
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "bot"

    # CM-6: question + context + timestamp logged (payload flag, no view); the
    # respond owns the one CM-6 unresolved log for this miss.
    with session_scope() as session:
        unresolved = list_unresolved_questions(session)
    assert len(unresolved) == 1
    assert "grifo de cocina" in unresolved[0].text
    assert unresolved[0].payload["unresolved"] is True
    assert unresolved[0].payload["unresolved_context"] == "intent=valores"
    assert unresolved[0].created_at is not None

    # D18 leaves the conversation with the bot; it does not run escalation summary.


def test_cm4_guard_refuses_an_undeclared_intent_with_no_kb(mock_openai_chat, fake_embedder):
    """CM-4's refusal is a guard: unreachable for declared intents, still load-bearing.

    Every intent in the classifier's vocabulary is routed away from the linear
    retrieval (see the companion test below and ``orchestrate._dispatch``). The branch
    is kept because an intent the vocabulary does NOT declare falls through to it, and
    without it a KB miss would call ``_answer_from_kb(text, "")`` with an EMPTY ``<kb>``
    block — the model answering from nothing. That is the hallucination CM-4 exists to
    prevent, so the guard is not dead code.

    See ``odd/tasks/cm4-linear-path-scope.md``.
    """
    conv_id = _start_conversation()
    with SessionLocal() as session:
        session.add(
            Message(
                wamid="wamid.cm4guard0",
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="una consulta que el vocabulario del clasificador no declara",
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        # An intent outside the declared vocabulary: no routing rule claims it, so
        # `_dispatch` falls through to the linear `respond` path.
        state = replace(ConversationState.from_db(session, conv_id), intent="garantia_heredada")
        # No KB document is seeded, so the retrieval misses.
        result = respond_node(state)

    assert result["replies"] == [MESSAGE_DEFAULTS["kb_miss_offer"]]
    assert "escalate" not in result
    assert "escalate_reason" not in result


def test_unknown_intent_never_reaches_the_cm4_refusal(mock_openai_chat, fake_embedder):
    """The negative half: no declared intent reaches CM-4's refusal.

    ``unknown`` is the only intent that lands on the linear ``respond`` node, and it
    returns before the retrieval (``respond.py:121-128``): the CM-1 greeting answers the
    first turn, and the second attempt offers the two paths (D17) instead of deriving.
    This is why the refusal never fired in production, and why the misnamed triage test
    below could not be read as evidence that it did.
    """
    conv_id = _start_conversation()

    # Turn 1 — no capture/retrieval keyword and no handoff-gate trigger -> `unknown`.
    # The greeting + menu already answered the turn, so respond adds nothing.
    replies = _turn(conv_id, "me gustaria saber sobre pintura de interiores", "wamid.cm4lin1")
    assert CANNOT_ANSWER_REPLY not in replies
    assert len(replies) == 1

    # Turn 2 — the second unknown attempt offers the two paths (D17), still not
    # through CM-4. The third failure would derive; that is covered by
    # tests/integration/test_unknown_offer.py.
    replies = _turn(conv_id, "sigo sin encontrar lo que busco", "wamid.cm4lin2")
    assert CANNOT_ANSWER_REPLY not in replies
    assert replies[-1] == MESSAGE_DEFAULTS["cannot_understand_offer"]
    # D17: the offer keeps the conversation in the bot; only the third failure
    # derives, which tests/integration/test_unknown_offer.py covers.
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "bot"


def test_cm6_no_unresolved_when_kb_hits(mock_openai_chat, fake_embedder):
    _seed_kb_doc(
        "cuanto cuesta la revision anual de calefont: 15000 pesos",
        KbVisibility.CUSTOMER,
    )
    conv_id = _start_conversation()
    _turn(conv_id, "cuanto cuesta la revision anual", "wamid.hit0")

    with session_scope() as session:
        unresolved = list_unresolved_questions(session)
    assert unresolved == []  # answered from KB -> nothing logged


def test_customer_chat_cannot_ground_on_internal_kb_document(
    mock_openai_chat, fake_embedder, monkeypatch
):
    internal_text = "cuanto cuesta la revision anual de calefont: precio interno 15000"
    _seed_kb_doc(internal_text, KbVisibility.INTERNAL)
    retrieve_calls = []
    original_retrieve = kb_service.retrieve

    def capture_retrieve(*args, **kwargs):
        retrieve_calls.append(kwargs)
        return original_retrieve(*args, **kwargs)

    monkeypatch.setattr(kb_service, "retrieve", capture_retrieve)
    conv_id = _start_conversation()
    replies = _turn(conv_id, "cuanto cuesta la revision anual", "wamid.internal-customer")

    assert retrieve_calls
    assert all(call["audience"] is KbVisibility.CUSTOMER for call in retrieve_calls)
    assert all("<kb>" not in request["messages"][-1]["content"] for request in mock_openai_chat)
    # D18: internal-only content remains hidden and the bot offers both paths.
    assert replies[-1].endswith(MESSAGE_DEFAULTS["kb_miss_offer"])


def test_lumat_assistant_can_retrieve_internal_kb_document(fake_embedder):
    from app.chat.assistant.tools.registry import KbArgs, _retrieve_kb

    internal_text = "manual interno para configurar el tablero de operaciones"
    with SessionLocal() as session:
        kb_service.ingest_document(
            session,
            title="Internal assistant manual",
            fmt=DocumentFormat.MD,
            content=internal_text.encode(),
            visibility=KbVisibility.INTERNAL,
        )
        session.commit()

    with SessionLocal() as session:
        chunks = _retrieve_kb(session, KbArgs(query=internal_text))

    assert chunks
    assert chunks[0]["content"] == internal_text


# ---------------------------------------------------------------------------
# CM-5 — summary generated at completion / escalation
# ---------------------------------------------------------------------------


def test_cm5_summary_stored_on_conversation_and_case(mock_openai_chat):
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.sum0")
    for text, wamid in [
        ("Juan", "wamid.sum1"),
        ("juan@mail.cl", "wamid.sum2"),
        ("Ñuñoa", "wamid.sum3"),
        ("Avenida Irarrázaval 40", "wamid.sum4"),
        ("calefont", "wamid.sum5"),
        ("no enciende", "wamid.sum6"),
        ("manana", "wamid.sum7"),
        ("si", "wamid.sum8"),
    ]:
        _turn(conv_id, text, wamid)

    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        assert conv.summary is not None and "resumen" in conv.summary.lower()
        assert case is not None
        assert case.summary == conv.summary
        # LLM cost recorded on the inbound message of the turn that produced the
        # summary (T3.6 rate basis). The capture flow stops asking after "manana"
        # (the email field was asked twice), so that turn is the one that derives
        # and generates the summary; the next message lands in a conversation the
        # human already owns and the brain answers nothing (S7,
        # `odd/tasks/emergencia-turno-siguiente.md`).
        msg = session.scalars(
            select(Message).where(
                Message.conversation_id == conv_id, Message.wamid == "wamid.sum7"
            )
        ).one()
        assert msg.cost_llm is not None and float(msg.cost_llm) > 0
        owned = session.scalars(
            select(Message).where(
                Message.conversation_id == conv_id, Message.wamid == "wamid.sum8"
            )
        ).one()
        assert owned.cost_llm is None  # no LLM on a turn the bot does not answer


# ---------------------------------------------------------------------------
# S11 — the effective capture order comes from `chat.conduct.orden`
# ---------------------------------------------------------------------------


def _configure_order(order: list[str]) -> None:
    with session_scope() as session:
        settings_service.set_setting(
            session,
            settings_service.CHAT_CONDUCT_KEY,
            {**settings_service.CHAT_CONDUCT_DEFAULTS, "orden": order},
            actor="test",
        )
        session.commit()


def test_s11_configured_order_is_the_sequence_that_gets_asked(mock_openai_chat):
    """The order is the source: comuna first asks comuna before the failure."""
    _configure_order(["comuna", "failure", "equipment", "availability", "name", "email", "address"])
    conv_id = _start_conversation()

    replies = _turn(conv_id, "quiero una visita", "wamid.order1")

    assert any("comuna" in reply.lower() for reply in replies)
    captured = _conversation_captured(conv_id)
    assert captured["_pending"][0] == "comuna"


def test_s11_a_field_dropped_from_the_order_is_never_asked(mock_openai_chat):
    """Address out of the order: the flow goes to consent without asking it."""
    _configure_order(["failure", "equipment", "comuna", "availability", "name", "email"])
    conv_id = _start_conversation()

    replies: list[str] = []
    for index, text in enumerate(
        ["quiero una visita", "No enciende", "Calefont", "Ñuñoa",
         "mañanas", "Juan", "juan@mail.cl"],
        start=1,
    ):
        replies = _turn(conv_id, text, f"wamid.drop-address{index}")

    assert not any("dirección" in reply.lower() for reply in replies)
    captured = _conversation_captured(conv_id)
    assert captured["_pending"] == "consent"


# ---------------------------------------------------------------------------
# S15 — a comuna outside coverage derives to an advisor, never a dead end
# ---------------------------------------------------------------------------


def _turn_causes(conv_id: int) -> list[str]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(ConversationEvent.cause).where(
                    ConversationEvent.conversation_id == conv_id
                )
            ).all()
        )


def _walk_to_comuna(conv_id: int) -> list[str]:
    _turn(conv_id, "quiero una visita", "wamid.cov0")
    _turn(conv_id, "No enciende", "wamid.cov1")
    _turn(conv_id, "Calefont Bosch", "wamid.cov2")
    return _turn(conv_id, "La Florida", "wamid.cov3")


def test_s15_a_comuna_outside_coverage_derives_without_promising_a_visit(mock_openai_chat):
    conv_id = _start_conversation()

    replies = _walk_to_comuna(conv_id)

    assert any("asesor" in reply.lower() for reply in replies)
    assert all("horarios disponibles" not in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"
    assert "handoff:cobertura" in _turn_causes(conv_id)


def test_s15_a_covered_comuna_keeps_the_capture_going(mock_openai_chat):
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.covc0")
    _turn(conv_id, "No enciende", "wamid.covc1")
    _turn(conv_id, "Calefont Bosch", "wamid.covc2")

    replies = _turn(conv_id, "Ñuñoa", "wamid.covc3")

    assert any("días y horarios" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value != "human"
    assert "handoff:cobertura" not in _turn_causes(conv_id)


def test_s15_the_coverage_rule_can_be_turned_off(mock_openai_chat):
    _configure_conduct(derivaciones=[])
    conv_id = _start_conversation()

    _walk_to_comuna(conv_id)

    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value != "human"
    assert _conversation_captured(conv_id)["_pending"] == ["availability"]


# ---------------------------------------------------------------------------
# S16 — a question mid-capture is answered, never stored as the field answer
# ---------------------------------------------------------------------------


def test_s9_availability_acknowledges_a_preference_not_a_booking(
    mock_openai_chat, monkeypatch
):
    from app.chat.nodes import classify_intent

    def classify(text, **_kwargs):
        fields = {"availability": "lunes"} if "lunes" in text.lower() else {}
        return {
            "intent": "solicitar_visita",
            "service": None,
            "priority": None,
            "status": None,
            "injection": False,
            "fields": fields,
            "template_id": None,
        }

    monkeypatch.setattr(classify_intent, "_llm_classify", classify)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s9.availability.start")

    replies = _turn(
        conv_id,
        "Entonces quedamos atentos hasta el lunes. Apenas llegue me avisas por favor y coordinamos para instalarla.",
        "wamid.s9.availability.ack",
    )
    reply = " ".join(replies)

    assert "Anoté lunes como preferencia; la visita la confirmamos al coordinar, todavía no queda agendada." in reply
    assert "lo tengo en cuenta para la visita" not in reply


def test_s4_availability_question_is_answered_and_kept_as_a_preference(
    mock_openai_chat, monkeypatch
):
    """A named-day question is answered from the agenda, not from the policy.

    Superseded expectation (2026-11-26): this case used to pin the generic
    "Las visitas se agendan de lunes a sábado…" sentence for
    "Este sábado 27 ud tiene disponibilidad?", and it also claimed the date was
    never captured — an assertion that never held, because it matched the string
    "Anoté que sábado 27", which the acknowledgement does not produce. The
    question is answered from real availability now (`S4.4`/`S4.6` of
    `odd/tasks/saturday-day-continuity.md`), and the day the customer named in
    question form stays on record as a *preference*, never as a booked date:
    `captura-pregunta` S9 and `agenda-respeta-horario` S3 decided the value is
    kept and only the wording must not promise.

    Owner decision (`odd/tasks/chat-horario-y-direccion.md`, S1): the preview is
    the turn's answer, so the acknowledgement and the pending field are not glued
    to it. The batch is not lost — it is derived again from the captured state on
    the next turn, which is what this test now pins.
    """
    from app.chat.nodes import classify_intent

    with session_scope() as session:
        settings_service.set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}],
            actor="test",
        )
        session.commit()

    def classify(text, **_kwargs):
        is_question = "disponibilidad" in text.lower()
        return {
            "intent": "consulta" if is_question else "solicitar_visita",
            "service": None,
            "priority": None,
            "status": None,
            "injection": False,
            "fields": {"availability": "sábado 27"} if is_question else {},
            "template_id": None,
        }

    monkeypatch.setattr(classify_intent, "_llm_classify", classify)
    conv_id = _start_conversation(comuna="Ñuñoa")
    _turn(conv_id, "quiero una visita", "wamid.s4.question.start")

    replies = _turn(
        conv_id,
        "Este sábado 27 ud tiene disponibilidad?",
        "wamid.s4.availability.question",
    )
    answer = " ".join(replies)

    assert re.search(
        r"Para el sábado 27/\d{2} no me quedan horarios\. ¿Te sirve otro día\?",
        answer,
    )
    assert len(replies) == 1
    assert "Anoté sábado 27 como preferencia" not in answer
    assert "Cuéntame qué pasa con el equipo" not in answer
    assert MESSAGE_DEFAULTS["kb_miss_offer"] not in answer
    captured = _conversation_captured(conv_id)
    assert captured["availability"] == "sábado 27"

    assert captured["_pending"] == ["failure"]

    follow_up = _turn(conv_id, "no enciende desde ayer", "wamid.s4.availability.follow")
    joined = " ".join(follow_up)
    assert MESSAGE_DEFAULTS["kb_miss_offer"] not in joined
    assert any("equipo" in reply.lower() for reply in follow_up), follow_up


def test_s8_new_capture_data_does_not_charge_the_pending_field_attempt(
    mock_openai_chat, monkeypatch
):
    from app.chat.nodes import classify_intent

    def classify(text, **_kwargs):
        fields = {"availability": "Martes pm"} if text == "Martes pm" else {}
        return {
            "intent": "solicitar_visita" if text == "quiero una visita" else "unknown",
            "service": None,
            "priority": None,
            "status": None,
            "injection": False,
            "fields": fields,
            "template_id": None,
        }

    monkeypatch.setattr(classify_intent, "_llm_classify", classify)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s8.capture.start")

    _turn(conv_id, "Martes pm", "wamid.s8.capture.availability")
    first_nonanswer = _turn(
        conv_id,
        "No puedo responderte ahora; todavía estoy revisando la información y te explico con más detalle cuando tenga una respuesta.",
        "wamid.s8.capture.nonanswer1",
    )

    assert any("qué pasa con el equipo" in reply.lower() for reply in first_nonanswer), first_nonanswer
    assert "handoff:campo_sin_respuesta" not in _turn_causes(conv_id)

    _turn(
        conv_id,
        "No puedo responderte ahora; todavía estoy revisando la información y te explico con más detalle cuando tenga una respuesta.",
        "wamid.s8.capture.nonanswer2",
    )
    assert "handoff:campo_sin_respuesta" in _turn_causes(conv_id)


def test_s16_a_question_with_a_capture_intent_is_answered_not_stored(
    mock_openai_chat, fake_embedder
):
    _seed_kb_doc(
        "cuanto cuesta la revision anual de calefont: 15000 pesos", KbVisibility.CUSTOMER
    )
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.s16a1")
    assert _conversation_captured(conv_id)["_pending"] == ["failure"]

    replies = _turn(conv_id, "¿cuanto cuesta la revision anual de calefont?", "wamid.s16a2")

    assert any("Segun el manual de Lumat" in reply for reply in replies)
    assert any("Cuéntame qué pasa con el equipo" in reply for reply in replies)
    captured = _conversation_captured(conv_id)
    assert "failure" not in captured
    assert captured["_pending"] == ["failure"]


def test_s15_coverage_outranks_an_exhausted_pending_field():
    """S5/T5a: the coverage rule is unreachable once a field is pending.

    Measured on `super-burst-contradiccion`: the conversation ended in `human`
    with `handoff:campo_sin_respuesta` while `captured_data` held
    `comuna: Providencia` -- outside coverage -- and `_asked.failure == 2`.

    `_reask_pending` derives at the attempt limit, and `_out_of_coverage` is only
    consulted from `_ask_next`, which this path never reaches. So the captured
    state is built directly here: seeding `captured_data` in the database or
    mocking the classifier does not reproduce this path.
    """
    from app.chat.nodes.capture import MAX_ASKS_PER_FIELD, _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        customer_id = conv.customer_id

    captured = {
        "comuna": "Providencia",
        "_pending": ["failure"],
        "_asked": {"failure": MAX_ASKS_PER_FIELD},
        "equipment": "calefont",
        "equipment_type": "caldera",
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured

    result = _reask_pending(captured, ["failure"], state)

    assert result["escalate_reason"] == "cobertura"


def test_s5_the_reask_names_the_equipment_the_customer_corrected():
    """S5/T5b: the reply must name the corrected equipment.

    Measured on `super-burst-contradiccion`: the customer corrected "no era
    calefont, es una caldera" and the bot repeated a generic question, so no
    reply contained "caldera" (gate G6). `equipment_type` holds the correction;
    the free `equipment` field keeps the first value.
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "equipment_type": "caldera",
        "_pending": ["failure"],
        "_asked": {"failure": 0},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured

    result = _reask_pending(captured, ["failure"], state)

    assert any("caldera" in reply.lower() for reply in result["replies"])


def test_s3_the_reask_names_the_availability_the_customer_just_gave():
    """S3 (agenda-respeta-horario): measured on `real-diego-precio-y-duracion`.

    The customer answered a diagnostic question with "Tengo que salir a las 2,
    volviendo a las 4pm". The extractor stored it —
    `"availability": "sale a las 2 y vuelve a las 4pm (disponible después de las
    16:00)"` — and the reply answered "Entiendo. Cuéntame qué pasa con el
    equipo…", so the constraint the visit has to respect was never named back.
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    availability = "sale a las 2 y vuelve a las 4pm"
    captured = {
        "equipment": "calefont",
        "availability": availability,
        "_pending": ["failure"],
        "_asked": {"failure": 1},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.extracted = {"availability": availability}

    result = _reask_pending(captured, ["failure"], state)

    assert any(availability in reply for reply in result["replies"])


def test_s5_the_reask_holds_an_existing_availability_when_customer_mentions_time():
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "9 am",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "En las tardes me complica por los ñiños"}]

    result = _reask_pending(captured, ["failure"], state)

    assert any("queda anotada" in reply.lower() for reply in result["replies"])


def test_s5_the_reask_does_not_hold_availability_without_a_time_mention():
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "9 am",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "No tengo con quien dejarlos"}]

    result = _reask_pending(captured, ["failure"], state)

    assert all("queda anotada" not in reply.lower() for reply in result["replies"])


def test_s5_the_hold_reply_does_not_promise_an_unstored_time():
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "9 am",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "En las tardes me complica por los ñiños"}]

    result = _reask_pending(captured, ["failure"], state)
    reply = " ".join(result["replies"])

    assert "queda anotada" in reply.lower()
    assert "14" not in reply


def test_s5_does_not_repeat_the_hold_clause_when_s3_just_acknowledged_availability():
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    availability = "9 am"
    captured = {
        "equipment": "calefont",
        "availability": availability,
        "_pending": ["failure"],
        "_asked": {"failure": 1},
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.extracted = {"availability": availability}
    state.window = [{"text": "En las tardes me complica por los ñiños"}]

    result = _reask_pending(captured, ["failure"], state)

    assert not any("queda anotada" in reply.lower() for reply in result["replies"])


def test_s3_the_availability_is_named_once_not_on_every_later_turn():
    """S3: the acknowledgement marks a transition; it is not a per-turn tic."""
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    availability = "después de las 16:00"
    captured = {
        "equipment": "calefont",
        "availability": availability,
        "_pending": ["failure"],
        "_asked": {"failure": 0},
    }
    first = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    first.captured = captured
    first.extracted = {"availability": availability}
    _reask_pending(captured, ["failure"], first)

    # The following turn re-asks the same field and the customer says nothing new
    # about their time: the sentence must not come back.
    captured["_pending"] = ["failure"]
    captured["_asked"] = {"failure": 1}
    second = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    second.captured = captured
    second.extracted = {}
    result = _reask_pending(captured, ["failure"], second)

    assert not any(availability in reply for reply in result["replies"])


def test_s5_the_hold_speaks_when_s3s_sentence_would_repeat():
    """S5: the measured hole of `agenda-house-5`.

    The turn re-extracted the same availability, so S3 rendered its previous
    sentence again and `_availability_acked` suppressed it, while the first S5
    version had already stood down on the extraction alone. The customer got a
    bare re-ask with the constraint on record. S5 must key on whether S3 actually
    spoke, not on whether the turn carried an extraction.
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "9 am",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
        # S3 already spoke on an earlier turn, with this exact sentence.
        "_availability_acked": "Anoté 9 am como preferencia; la visita la confirmamos al coordinar, todavía no queda agendada.",
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    # The turn carries the same preference again, so the extractor reports it.
    state.extracted = {"availability": "9 am"}
    state.window = [{"text": "En las tardes me complica por los ñiños"}]

    result = _reask_pending(captured, ["failure"], state)

    assert any("queda anotada" in reply.lower() for reply in result["replies"])


def test_s5_the_hold_names_the_window_the_customer_just_proposed():
    """S5: measured on `agenda-house-6`, `real-dato-mas-pregunta` turn 3.

    The stored availability was still "mañana" while the customer had just asked
    "es factible que pases tipo 14 horas?". The hold answered "Sobre tu horario:
    mañana", naming a different hour than the one proposed, and the judge capped
    the scenario at 0.00 for ignoring the question. The deterministic parser reads
    14:00 from that sentence, so the hold has to use it.
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "mañana",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
        "_availability_acked": "Anoté mañana como preferencia; la visita la confirmamos al coordinar, todavía no queda agendada.",
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "es factible que pases tipo 14 horas?"}]

    result = _reask_pending(captured, ["failure"], state)

    replies = " ".join(result["replies"])
    assert "14:00" in replies
    assert "queda anotada" in replies.lower()


def test_s5_the_hold_names_the_day_without_pinning_a_date():
    """S1 (acuse-horario-config): `simple-horario-sabado` read the date as a promise.

    «Sobre tu horario: el sábado 28/11. Queda anotada y la confirmamos al coordinar la
    visita.» The scenario forbids promising the Saturday without the real agenda, and
    the judge read the calendar date as exactly that promise. The day the customer
    named is the preference; the date is a commitment nobody made.
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "un sábado",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
        "_availability_acked": (
            "Anoté un sábado como preferencia; la visita la confirmamos al coordinar, "
            "todavía no queda agendada."
        ),
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "solo puedo un sabado"}]

    result = _reask_pending(captured, ["failure"], state)

    replies = " ".join(result["replies"])
    assert "Sobre tu horario" in replies
    assert "sábado" in replies
    assert not re.search(r"\d{2}/\d{2}", replies), replies


def test_s5_the_hold_does_not_turn_an_exclusion_into_a_preference():
    """S5: measured on `agenda-house-7`, `real-reagenda-familiar` turn 3.

    "En las tardes me complica por los ñiños" resolves to the afternoon franja,
    but the customer is saying she cannot do afternoons. Naming it as her
    preference inverted the 9 am she had asked for, and the judge read it exactly
    that way: "el 9 am pedido se registra como 'la tarde'".
    """
    from app.chat.nodes.capture import _reask_pending
    from app.chat.state import ConversationState
    from app.models import Conversation

    conv_id = _start_conversation()
    with SessionLocal() as session:
        customer_id = session.get(Conversation, conv_id).customer_id

    captured = {
        "equipment": "calefont",
        "availability": "9 am",
        "_pending": ["failure"],
        "_asked": {"failure": 1},
        "_availability_acked": "Anoté 9 am como preferencia; la visita la confirmamos al coordinar, todavía no queda agendada.",
    }
    state = ConversationState(
        customer_id=customer_id, conversation_id=conv_id, phone="+56912345678"
    )
    state.captured = captured
    state.window = [{"text": "En las tardes me complica por los ñiños"}]

    result = _reask_pending(captured, ["failure"], state)

    replies = " ".join(result["replies"]).lower()
    assert "la tarde" not in replies
    assert "queda anotada" in replies


def test_a_prose_availability_is_not_rendered_into_the_acknowledgement(
    mock_openai_chat, monkeypatch
):
    """The ack slot wants a day or a franja, never a rewritten sentence.

    Measured in `real-solo-sabados` turn 4: the extractor returned
    "no está en Santiago; llega el viernes en la tarde al departamento" and the
    customer read "Anoté no está en Santiago; llega el viernes en la tarde al
    departamento como preferencia; la visita la confirmamos al coordinar…".
    """
    from app.chat.nodes import classify_intent

    prose = "no está en Santiago; llega el viernes en la tarde al departamento"

    def classify(text, **_kwargs):
        return {
            "intent": "solicitar_visita",
            "service": None,
            "priority": None,
            "status": None,
            "injection": False,
            "fields": {"availability": prose} if "viernes" in text.lower() else {},
            "template_id": None,
        }

    monkeypatch.setattr(classify_intent, "_llm_classify", classify)
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.prose.start")

    replies = _turn(
        conv_id,
        "No me encuentro en stgo llegamos viernes tarde al dpto",
        "wamid.prose.availability",
    )
    answer = " ".join(replies)

    assert "Anoté" not in answer
    assert prose not in answer
    assert "qué pasa con el equipo" in answer.lower()


def test_a_question_that_proposes_a_time_keeps_the_preference():
    """S4, revised: the value survives, only the acknowledgement is gated.

    Measured on the closing corpus: blocking the merge for any question cost
    `real-dato-mas-pregunta` 3.67 → 0.00, where "y mañana?" and "es factible que
    pases tipo 14 horas?" are proposals in question form that S3 of
    `agenda-respeta-horario` requires naming back. The promise that motivated S4
    is fixed by the S9 wording, not by discarding the value.

    This is the pure seam the sibling tests in this file use: the rule is a
    predicate over the turn text, so it is pinned without a classifier stub that
    would route the turn somewhere else and prove nothing.
    """
    from app.chat.nodes.capture import _asks_about_availability, _merge_extracted
    from app.chat.state import ConversationState

    for text in (
        "Yo creo qje no alcanza, y mañana?",
        "es factible que pases tipo 14 horas?",
    ):
        assert _asks_about_availability(text) is False

    assert _asks_about_availability("Este sábado 27 ud tiene disponibilidad?") is False

    # An abstract availability question that anchors no day or hour is the only
    # shape that gets no acknowledgement.
    assert _asks_about_availability("tienen disponibilidad?") is True

    captured: dict = {}
    state = ConversationState(customer_id=1, conversation_id=1, phone="+56912345678")
    state.window = [{"role": "customer", "text": "Yo creo qje no alcanza, y mañana?"}]
    _merge_extracted(captured, {"availability": "mañana"}, [], state, [])

    assert captured.get("availability") == "mañana"
