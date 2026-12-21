"""T4.4 integration tests — handoff state model, gate triggers, deriva bundle.

Scenarios mapped 1:1 from openspec/changes/hito-1-setup-whatsapp/specs/human-handoff/spec.md:

- HH-1 "Bot to human": an escalation trigger -> state `human` + transition
  recorded (conversation_events row with timestamp + cause + actor)
- HH-1 "Close conversation": a close -> state `closed` + closure recorded
  (the panel owns the close action in T5.3; `set_conversation_state` is the
  single auditable transition helper both paths use)
- HH-2 "Handoff bundle complete": the case contains full history, summary,
  customer data and captured fields
- HH-3 "Customer requests a person" / "Two failed comprehension attempts":
  deterministic triggers -> handoff (persona, 2x unknown,
  complaint keywords, SS-1 always_escalate scope)
- HH-5 "Webhook keeps recording during human phase": inbound messages in
  `human` state are persisted, never answered by the bot loop
- CR-5 "History complete": a closed conversation opens a NEW conversation on
  the next inbound; history stays linked to the customer

The chat LLM (gpt-4o-mini) is mocked via respx — no real API calls.
"""

import psycopg
import pytest
from sqlalchemy import select

from app.chat.nodes.handoff import handoff  # noqa: E402
from app.chat.nodes.handoff_gate import handoff_gate  # noqa: E402
from app.chat.state import (  # noqa: E402
    ConversationState,
    get_or_create_conversation,
    set_conversation_state,
)
from app.db import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    Case,
    Conversation,
    ConversationEvent,
    ConversationState as ConvState,
    Customer,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
)
from app.services.customers import get_or_create_customer  # noqa: E402
from app.services.settings import (
    REPLY_TEXT_DEFAULTS,
    REPLY_TEXTS_KEY,
    set_setting,
)  # noqa: E402
from _testdb import admin_database_url  # noqa: E402

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    """Reset chat + settings tables before every test (shared test DB)."""
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, audit_log, conversation_events, cases, messages, "
            "conversations, customer_notes, customers RESTART IDENTITY CASCADE"
        )
    yield


def _start_conversation() -> int:
    """Create a customer + open conversation (no messages yet)."""
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, "+56912345678")
        session.commit()
        return conv.id


def _turn(conv_id: int, text: str, wamid: str) -> list[str]:
    """Append an inbound message and run the graph (replies persisted)."""
    from app.chat.graph import run_conversation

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


def _events(conv_id: int) -> list[ConversationEvent]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(ConversationEvent)
                .where(ConversationEvent.conversation_id == conv_id)
                .order_by(ConversationEvent.id)
            )
        )


def _conversation_state(conv_id: int) -> str:
    with SessionLocal() as session:
        return session.get(Conversation, conv_id).state.value


# ---------------------------------------------------------------------------
# HH-1 — state model: every transition records a conversation_events row
# ---------------------------------------------------------------------------


def test_state_transition_bot_to_human_records_event():
    """HH-1 "Bot to human": transition + timestamp + cause + actor recorded."""
    conv_id = _start_conversation()
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        set_conversation_state(
            session, conv, ConvState.HUMAN, cause="escalation:persona", actor="rule"
        )
        session.commit()

    events = _events(conv_id)
    assert len(events) == 1
    assert events[0].event == "state_change"
    assert events[0].cause == "bot->human: escalation:persona"
    assert events[0].actor == "rule"
    assert events[0].created_at is not None  # HH-1: timestamp recorded
    assert _conversation_state(conv_id) == "human"


def test_state_transition_close_records_closure():
    """HH-1 "Close conversation": human -> closed recorded with closed_at."""
    conv_id = _start_conversation()
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        set_conversation_state(session, conv, ConvState.CLOSED, cause="resolved")
        session.commit()

    events = _events(conv_id)
    assert len(events) == 1
    assert events[0].cause.startswith("bot->closed: resolved")
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        assert conv.closed_at is not None  # closure timestamp on the row


def test_state_transition_same_state_is_noop():
    """A no-op transition (bot -> bot) writes no event row."""
    conv_id = _start_conversation()
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        set_conversation_state(session, conv, ConvState.BOT, cause="nothing")
        session.commit()
    assert _events(conv_id) == []


# ---------------------------------------------------------------------------
# HH-3 — deterministic handoff triggers (pre-LLM, handoff_gate node)
# ---------------------------------------------------------------------------


def _gate_state(text: str | None = None, msg_type: str = "text") -> ConversationState:
    return ConversationState(
        customer_id=1,
        conversation_id=1,
        phone="+56912345678",
        window=[{"id": 1, "direction": "inbound", "msg_type": msg_type, "text": text}],
    )


def test_gate_persona_trigger():
    """HH-3 "Customer requests a person": menu 'persona' text -> handoff."""
    assert handoff_gate(_gate_state("quiero hablar con una persona")) == {
        "handoff_reason": "persona"
    }
    assert handoff_gate(_gate_state("necesito un humano")) == {"handoff_reason": "persona"}


def test_gate_media_is_not_a_handoff_trigger():
    """Media is case evidence, not a standalone reason to hand off."""
    for msg_type in ("image", "video", "audio", "document", "sticker"):
        assert handoff_gate(_gate_state(text=None, msg_type=msg_type)) == {
            "handoff_reason": None
        }, msg_type


def test_gate_complaint_trigger():
    """HH-3 complaint/warranty: complaint language -> handoff."""
    assert handoff_gate(_gate_state("quiero hacer un reclamo")) == {
        "handoff_reason": "complaint"
    }
    assert handoff_gate(_gate_state("estoy molesto con el servicio")) == {
        "handoff_reason": "complaint"
    }


# Real customer complaint phrasings that MUST fire the trigger.
#
# The calibration corpus (`scripts/kb_calibration_corpus.yaml`) contains ZERO real
# complaint cases, so before this set the trigger's recall had no instrument at all:
# narrowing the pattern could only ever be measured on the false-positive side. This set
# is that instrument. See odd/tasks/complaint-trigger-coverage.md.
_CUSTOMER_COMPLAINT_PHRASINGS = (
    "quiero hacer un reclamo",
    "quiero presentar un reclamo por el tecnico que vino",
    "tengo una queja formal sobre el trabajo",
    "estoy muy molesto con el servicio",
    "segunda vez con el mismo problema, estoy enojado",
    "me quedo mal la instalacion y quiero una devolucion",
    "el calefont vino defectuoso, exijo un reembolso",
    "esto es una estafa, no cumplieron nada",
    "el trabajo no me sirve para nada",
    # The three below were the measured recall gap: the word list carried the NOUN forms
    # (`devolucion`, `estafa`) and the infinitive `devolver`, which a customer filing a
    # complaint never types. Closed with PHRASES rather than bare conjugations, because
    # `devuelven` also appears in routine status questions — see the precision set below.
    "me devolvieron el equipo roto y nadie responde",
    "me estafaron con el presupuesto",
    "quiero que me devuelvan la plata",
    # The anchored pattern (see `_COMPLAINT_UPSET_PATTERN`) excludes the courtesy
    # CLITIC, so every upset shape the old bare word reached must still reach a human.
    # This half is what an earlier candidate failed: whitelisting "estoy/quedé + molesto"
    # lost "estoy bastante/re/sumamente/realmente/algo/medio molesto", "me siento molesto",
    # "sigo molesto" and "muy molesto" while the courtesy half stayed green — 15 silent
    # recall regressions behind 49 passing tests. Found by independent verification.
    "estoy bastante molesto con el servicio",
    "estoy algo molesto con la demora",
    "estoy sumamente molesto con el servicio",
    "estoy realmente molesto con el servicio",
    "estoy re molesto con el servicio",
    "estoy medio molesto con el servicio",
    "me siento molesto con el servicio",
    "me tiene molesto el servicio",
    "me tienen molesta las respuestas",
    "sigo molesto con el servicio",
    "muy molesto con el servicio",
    "molesto con el servicio, todavia no vienen",
    # Forms the old bare word never reached at all: the typo without the accent, the
    # progressive "ando", and the plural of one household filing one complaint.
    "quedo molesto con el trabajo",
    "ando molesto con el servicio",
    "estamos molestos con el servicio",
    "me molestan los cobros",
)

# Decided NOT to be part of the trigger (2026-09-23, unit complaint-gap-non-goal).
# "la boleta vino mal y necesito una correccion" is a billing-correction request rather than a
# complaint, and HH-3's list ("complaint, warranty, or upset customer") does not cover it. It is
# not silently missing: the turn-1 menu offers "Postventa/Garantia" and any retrieval miss
# escalates on turn 1, so the customer still reaches a human. Folding it in here would label a
# billing request `complaint`. See odd/tasks/complaint-gap-non-goal.md.

# Benign messages that must stay OUT of the trigger — the precision half of the instrument.
_BENIGN_MESSAGES_THAT_MUST_NOT_TRIGGER = (
    "cuando me devuelven el calefont",
    "me devolvieron el equipo arreglado y quedo bien",
    "nadie me contesto el mensaje de ayer, cuando vienen",
    "mi calefont no enciende",
    "cuanto cuesta la revision anual",
    "el tecnico puede venir el martes",
    # Measured on the real WhatsApp corpus (34 conversations, 2.049 customer
    # messages, nov-2025..nov-2026): `molesto`/`molesta` fired on Chilean courtesy,
    # not on a complaint, in 3 of 3 occurrences. These three are the customer's
    # messages with their typos kept, one per source conversation.
    "maxi como estas?, te molesto con la ultima pls?, el agua de duchas esta impecable",  # Javier Galvez
    "pero te molesto el fin de seman un minuto cuando puedas para subirlo",  # Monica Dawabe
    "te molesto con una pregunta, la casa no logra calentarse a 22 grados",  # Pabla Leiva
    # The courtesy family the clitic exclusion has to keep out, including the le/les
    # forms and the one that ends in "te " ("bastante molesto" must NOT be blocked —
    # that is why each lookbehind carries its own \b).
    "te molesto de nuevo con lo mismo",
    "te molesto un ratito, cuando puedes venir",
    "te molesta si vengo el martes en la tarde",
    "disculpa que te moleste, a que hora vienen",
    "les molesto con una consulta rapida",
    "le molesto con una duda",
    "no quiero molestarlo mas, solo saber si viene",
    "te molesto con el cuento de la caldera",
    "perdon por la molestia, a que hora viene",
)


@pytest.mark.parametrize("text", _CUSTOMER_COMPLAINT_PHRASINGS)
def test_gate_complaint_recall_across_real_customer_phrasings(text):
    """HH-3 recall: an upset customer must reach a human, whatever words they choose."""
    assert handoff_gate(_gate_state(text)) == {"handoff_reason": "complaint"}


@pytest.mark.parametrize("text", _BENIGN_MESSAGES_THAT_MUST_NOT_TRIGGER)
def test_gate_benign_messages_do_not_fire_the_complaint_trigger(text):
    """HH-3 precision: closing the recall gap must not widen the net.

    The obvious fix was to add the verb conjugations as bare WORDS — and that would have
    caught "cuando me devuelven el calefont", a routine status question, which is exactly
    the false positive this unit decided not to chase. The gap was closed with PHRASES
    instead; this set is what proves the phrasing did not swallow the benign cases. It is
    the second half of the instrument, not a duplicate of the existing clear-message test.
    """
    assert handoff_gate(_gate_state(text)) == {"handoff_reason": None}


def test_gate_escalates_a_question_about_complaints_by_design():
    """The accepted over-escalation, pinned as a decision and not as a bug to fix.

    "cual es el guion para responder un reclamo" is the language of Lumat's OPERATOR
    script, not of an upset customer: the corpus marks that query `visible_to: internal`
    and answers it with `guion-interno-reclamos` ("Guion interno para reclamos de
    operadores"). It is the only one of the 52 corpus queries that fires this trigger.

    Its customer-chat outcome is the SAME handoff either way. With the trigger it escalates
    on `complaint`; without it, `audience=customer` retrieval finds nothing (the document is
    internal) and the turn escalates anyway through the triage miss or the CM-4 guard. The
    escalation is correct — only the reason label differs, and `escalate_reason` is consumed
    nowhere in `app/panel/` or `web/src/`; it reaches the case bundle and the CM-5 summary.

    So narrowing the pattern would trade that measured cosmetic cost for an UNMEASURABLE
    recall risk: with zero real complaint cases in the corpus, the only visible effect of
    narrowing would be this false positive dropping — never the upset customer we stopped
    escalating. See odd/tasks/complaint-trigger-coverage.md.
    """
    assert handoff_gate(_gate_state("cual es el guion para responder un reclamo")) == {
        "handoff_reason": "complaint"
    }


def test_gate_clear_message_no_trigger():
    """Normal commercial messages pass the gate untouched."""
    assert handoff_gate(_gate_state("mi calefont no enciende")) == {
        "handoff_reason": None
    }
    assert handoff_gate(_gate_state("cuanto cuesta la revision anual")) == {
        "handoff_reason": None
    }


def test_gate_empty_window_no_trigger():
    assert handoff_gate(
        ConversationState(customer_id=1, conversation_id=1, phone="+56912345678")
    ) == {"handoff_reason": None}


@pytest.mark.parametrize(
    "text",
    [
        "me dejaste la embarrada con el depto de Av. Siempre Viva, el arrendatario "
        "contrató otro gasfiter y dice que te llamó muchísimas veces y no contestas, "
        "eso yo lo sé, Así que lleguemos hasta aquí con el tema de trabajo. Tengo "
        "otra persona que hará la pega de Av. Siempre Viva",
        "Muy irresponsable tu forma de trabajar",
    ],
    ids=["explicit-end-of-work", "irresponsible-work"],
)
def test_a_declared_relationship_break_escalates_before_the_model(text, mock_openai_chat):
    """An explicit end to the working relationship takes the deterministic path."""
    conv_id = _start_conversation()
    replies = _turn(conv_id, text, f"wamid.ruptura.{text[:8]}")
    assert _conversation_state(conv_id) == "human"
    assert _case(conv_id).bundle["escalate_reason"] == "ruptura"
    assert not any("coordinar una visita" in reply.lower() for reply in replies)
    assert not any("tomar los datos" in reply.lower() for reply in replies)
    assert not any(
        "clasificador de intenciones" in request["messages"][0]["content"].lower()
        for request in mock_openai_chat
    )


def test_an_angry_message_that_asks_for_something_does_not_escalate_as_a_break(
    mock_openai_chat,
):
    conv_id = _start_conversation()
    replies = _turn(
        conv_id,
        "esto es una vergüenza, necesito que vengan mañana",
        "wamid.ruptura.precision",
    )
    assert handoff_gate(_gate_state("esto es una vergüenza, necesito que vengan mañana")) == {
        "handoff_reason": None
    }
    assert _conversation_state(conv_id) == "bot"
    assert not any(reply == REPLY_TEXT_DEFAULTS.get("handoff_ruptura") for reply in replies)


def test_relationship_break_phrase_class_recalls_generalized_declarations():
    plausible_breaks = (
        "no quiero seguir trabajando con ustedes",
        "busquen a otra persona",
        "tengo otra empresa que hace la pega",
        "hasta aquí llegamos con ustedes",
        "contraté otro técnico",
    )
    for text in plausible_breaks:
        assert handoff_gate(_gate_state(text)) == {"handoff_reason": "ruptura"}, text


def test_angry_service_requests_stay_out_of_the_relationship_break_path():
    angry_requests = (
        "esto es una vergüenza, necesito que vengan mañana",
        "son unos irresponsables, necesito que revisen el calefont",
        "estoy muy molesta, ¿pueden venir hoy?",
    )
    for text in angry_requests:
        assert handoff_gate(_gate_state(text)) != {"handoff_reason": "ruptura"}, text


def test_the_benign_corpus_does_not_trigger_the_break():
    for text in _BENIGN_MESSAGES_THAT_MUST_NOT_TRIGGER:
        assert handoff_gate(_gate_state(text)) != {"handoff_reason": "ruptura"}, text


def test_the_break_derivation_has_its_own_text(monkeypatch, mock_openai_chat):
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen"
    )
    custom = "Texto propio para una ruptura de relación."
    with SessionLocal() as session:
        set_setting(
            session,
            REPLY_TEXTS_KEY,
            {**REPLY_TEXT_DEFAULTS, "handoff_ruptura": custom},
            actor="test",
        )
        session.commit()
    conv_id = _start_conversation()
    replies = _turn(
        conv_id,
        "Muy irresponsable tu forma de trabajar",
        "wamid.ruptura.text",
    )
    assert replies == [custom]
    assert replies[0] != REPLY_TEXT_DEFAULTS["handoff"]


# ---------------------------------------------------------------------------
# HH-3 trigger 5 — SS-1 always_escalate scope rule (post-classification)
# ---------------------------------------------------------------------------


def _run_graph(conv_id: int) -> dict:
    from app.chat.graph import build_graph

    with SessionLocal() as session:
        state = ConversationState.from_db(session, conv_id)
    return build_graph().invoke(state)


def _seed(text: str, wamid: str = "wamid.handoff", phone: str = "+56912345678") -> int:
    """Seed a customer + open conversation + one inbound received message."""
    with SessionLocal() as session:
        customer = get_or_create_customer(session, phone)
        conv = get_or_create_conversation(session, customer, phone)
        session.add(
            Message(
                wamid=wamid,
                conversation_id=conv.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text=text,
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        return conv.id


def test_scope_always_escalate_category_escalates(mock_openai_chat):
    """HH-3/SS-1: an always_escalate category escalates regardless of answer."""
    with SessionLocal() as session:
        set_setting(session, "scope_rules", {"calefont": "always_escalate"})
        session.commit()

    conv_id = _seed("mi calefont falla")
    result = _run_graph(conv_id)

    assert result["intent"] == "calefont"
    assert result["escalate"] is True
    assert result["escalate_reason"] == "scope_always_escalate"


def test_scope_bot_resolve_category_does_not_escalate(mock_openai_chat):
    """SS-1 default: a bot_resolve category follows the normal capture flow."""
    conv_id = _seed("mi calefont falla")
    result = _run_graph(conv_id)

    assert result["intent"] == "calefont"
    assert result["escalate"] is False
    assert result["next_step"] == "capture"


# ---------------------------------------------------------------------------
# HH-3 full flow — triggers converge on the handoff node (state -> human,
# deriva case created, escalation + state_change events)
# ---------------------------------------------------------------------------


def _case(conv_id: int) -> Case:
    with SessionLocal() as session:
        return session.scalar(select(Case).where(Case.conversation_id == conv_id))


def test_persona_escalates_to_human_with_deriva_case(mock_openai_chat):
    """HH-3 "Customer requests a person": handoff with case + events."""
    conv_id = _start_conversation()
    replies = _turn(conv_id, "quiero hablar con una persona", "wamid.p1")

    assert replies[-1] == REPLY_TEXT_DEFAULTS["handoff_persona"]
    assert _conversation_state(conv_id) == "human"  # HH-1: bot -> human

    case = _case(conv_id)
    assert case is not None
    assert case.status == "escalado"
    assert case.escalated_at is not None
    assert case.bundle["escalate_reason"] == "persona"

    events = _events(conv_id)
    assert any(e.event == "escalation" and e.cause == "handoff:persona" for e in events)
    assert any(
        e.event == "state_change" and e.cause == "bot->human: handoff:persona"
        for e in events
    )


def test_three_unknown_intents_escalate_to_human(mock_openai_chat):
    """D17: offer two paths on failure 2; hand off after failure 3."""
    conv_id = _start_conversation()
    _turn(conv_id, "zzzzzx", "wamid.u1")  # failure 1 -> clarification
    second_replies = _turn(conv_id, "qqqqqw", "wamid.u2")  # failure 2 -> offer
    assert _conversation_state(conv_id) == "bot"
    assert any("coordinar una visita" in r.lower() and "persona" in r.lower() for r in second_replies)

    replies = _turn(conv_id, "wwwwwe", "wamid.u3")  # failure 3 -> handoff
    assert replies[-1] == REPLY_TEXT_DEFAULTS["handoff_unknown_intent_thrice"]
    assert _conversation_state(conv_id) == "human"
    case = _case(conv_id)
    assert case.bundle["escalate_reason"] == "unknown_intent_thrice"


def test_complaint_escalates_to_human(mock_openai_chat):
    """HH-3 complaint: deterministic keyword -> handoff before any LLM."""
    conv_id = _start_conversation()
    _turn(conv_id, "quiero hacer un reclamo", "wamid.c1")

    assert _conversation_state(conv_id) == "human"
    assert _case(conv_id).bundle["escalate_reason"] == "complaint"


def test_media_evidence_does_not_escalate(mock_openai_chat, mock_meta_send):
    """An inbound image is kept as evidence and acknowledged without handoff."""
    from app.webhook.ingest import process_message

    conv_id = _start_conversation()
    with SessionLocal() as session:
        session.add(
            Message(
                wamid="wamid.img1",
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.IMAGE,
                payload={"image": {"id": "media-1", "mime_type": "image/jpeg"}},
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        msg = session.scalars(
            select(Message).where(Message.wamid == "wamid.img1")
        ).one()
        process_message(session, msg)
        session.commit()

    assert _conversation_state(conv_id) == "bot"
    with SessionLocal() as session:
        assert session.scalar(select(Case).where(Case.conversation_id == conv_id)) is None
        inbound = session.scalars(select(Message).where(Message.wamid == "wamid.img1")).one()
        assert inbound.msg_type == MessageType.IMAGE
        assert inbound.media_url is None
        assert inbound.payload["image"]["id"] == "media-1"
        replies = list(
            session.scalars(
                select(Message).where(
                    Message.conversation_id == conv_id,
                    Message.direction == MessageDirection.OUTBOUND,
                )
            )
        )
        assert replies


# ---------------------------------------------------------------------------
# HH-2 — deriva bundle content
# ---------------------------------------------------------------------------


def test_handoff_bundle_contains_history_summary_customer_captured(mock_openai_chat):
    """HH-2 "Handoff bundle complete": history + summary + customer + captured."""
    conv_id = _start_conversation()
    _turn(conv_id, "quiero una visita", "wamid.b1")
    _turn(conv_id, "No enciende", "wamid.b2")
    _turn(conv_id, "Calefont", "wamid.b3")
    _turn(conv_id, "Ñuñoa", "wamid.b4")
    _turn(conv_id, "mañanas", "wamid.b5")
    _turn(conv_id, "Juan", "wamid.b6")
    _turn(conv_id, "juan@mail.cl", "wamid.b7")
    _turn(conv_id, "estoy molesto, quiero reclamar", "wamid.b8")

    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        assert conv.state.value == "human"
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        bundle = case.bundle

        # summary generated at escalation (CM-5) and persisted on conv + case
        assert bundle["summary"] is not None
        assert "resumen" in bundle["summary"].lower()
        assert case.summary == bundle["summary"]
        assert conv.summary == bundle["summary"]

        # customer ficha + captured fields
        # (CR-6: ficha data lands at consent — the escalation happened before
        # it, so the ficha name is None while the captured fields carry it)
        assert bundle["customer"]["phone_e164"] == "+56912345678"
        assert bundle["customer"]["name"] is None
        assert bundle["captured"]["name"] == "Juan"
        assert bundle["captured"]["email"] == "juan@mail.cl"
        assert bundle["captured"]["comuna"] == "Ñuñoa"
        assert bundle["escalate_reason"] == "complaint"

        # full history snapshot (inbound + bot replies)
        history = bundle["history"]
        assert len(history) >= 4
        assert any("reclamar" in (m["text"] or "") for m in history)


def test_handoff_summary_failure_uses_deterministic_fallback(monkeypatch):
    """A summary exception must not prevent handoff or erase its bundle summary."""
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: (_ for _ in ()).throw(RuntimeError("model unavailable")),
    )
    conv_id = _start_conversation()

    replies = _turn(conv_id, "quiero hablar con una persona", "wamid.failure")

    assert replies == [REPLY_TEXT_DEFAULTS["handoff_persona"]]
    assert _conversation_state(conv_id) == "human"
    with SessionLocal() as session:
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        conversation = session.get(Conversation, conv_id)
        assert case.summary == "Solicitud registrada sin detalle del problema."
        assert case.bundle["summary"] == case.summary
        assert conversation.summary == case.summary


def test_handoff_cost_blocked_persists_fallback_summary_on_conversation_and_case(
    monkeypatch,
):
    """SS-3 cost block skips the LLM but must still sync both summaries."""
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: (_ for _ in ()).throw(
            AssertionError("cost-blocked handoff must not call the summary LLM")
        ),
    )
    conv_id = _start_conversation()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        conversation.summary = "Resumen obsoleto de un handoff anterior."
        session.commit()

    with SessionLocal() as session:
        state = ConversationState.from_db(session, conv_id)
    state.cost_mode = "blocked"
    state.case = {"service": "calefont", "priority": "alta", "status": "abierto"}

    result = handoff(state)

    expected = "Motivo: calefont. Clasificación: prioridad alta, estado abierto."
    assert result["summary"] == expected
    assert _conversation_state(conv_id) == "human"
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        assert case.summary == expected
        assert case.bundle["summary"] == expected
        assert conversation.summary == expected
        assert "obsoleto" not in conversation.summary


def _coverage_handoff_state(
    conv_id: int, *, service: str | None, captured: dict
) -> ConversationState:
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        customer_id = conversation.customer_id
    return ConversationState(
        customer_id=customer_id,
        conversation_id=conv_id,
        phone="+56912345678",
        case={"service": service},
        captured=captured,
        escalate_reason="cobertura",
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": "no era calefont, es una caldera, y estoy en providencia",
            }
        ],
    )


def test_coverage_handoff_is_exactly_the_rendered_coverage_text_without_extras(
    monkeypatch,
):
    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen")
    conv_id = _start_conversation()
    state = _coverage_handoff_state(
        conv_id,
        service="Mantención de caldera",
        captured={
            "comuna": "Providencia",
            "equipment": "calefont",
            "equipment_type": "caldera",
        },
    )

    result = handoff(state)

    reply = result["replies"][0]
    assert reply == (
        "Todavía no tenemos visitas técnicas en Providencia para tu caldera, "
        "un asesor de Lumat se contactará contigo para ayudarte a la brevedad."
    )
    assert "$" not in reply
    assert "coordinará" not in reply
    assert _conversation_state(conv_id) == "human"
    assert "handoff:cobertura" in [event.cause for event in _events(conv_id)]


def test_coverage_handoff_falls_back_when_equipment_is_missing(monkeypatch):
    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen")
    conv_id = _start_conversation()
    state = _coverage_handoff_state(
        conv_id,
        service="Mantención de caldera",
        captured={"comuna": "Providencia"},
    )

    result = handoff(state)

    assert result["replies"][0] == (
        "Todavía no tenemos visitas técnicas en Providencia para tu equipo, "
        "un asesor de Lumat se contactará contigo para ayudarte a la brevedad."
    )
    assert "$" not in result["replies"][0]
    assert "coordinará" not in result["replies"][0]


@pytest.mark.parametrize("service", ["reparación de caldera", "caldera", None])
def test_coverage_handoff_does_not_infer_a_tariff_from_equipment(monkeypatch, service):
    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen")
    conv_id = _start_conversation()
    state = _coverage_handoff_state(
        conv_id,
        service=service,
        captured={"comuna": "Providencia", "equipment_type": "caldera"},
    )

    result = handoff(state)

    reply = result["replies"][0]
    assert reply == (
        "Todavía no tenemos visitas técnicas en Providencia para tu caldera, "
        "un asesor de Lumat se contactará contigo para ayudarte a la brevedad."
    )
    assert "$" not in reply
    assert "coordinará" not in reply


def test_legacy_custom_coverage_text_without_equipment_slot_is_preserved(monkeypatch):
    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", lambda state, customer: "resumen")
    custom = "Cobertura para {{comuna}}; un asesor coordina."
    with SessionLocal() as session:
        set_setting(
            session,
            REPLY_TEXTS_KEY,
            {**REPLY_TEXT_DEFAULTS, "handoff_cobertura": custom},
            actor="test",
        )
        session.commit()
    conv_id = _start_conversation()
    state = _coverage_handoff_state(
        conv_id,
        service="reparación de caldera",
        captured={"comuna": "Providencia", "equipment_type": "caldera"},
    )

    result = handoff(state)

    assert result["replies"] == ["Cobertura para Providencia; un asesor coordina."]
    assert "{{equipo}}" not in result["replies"][0]
    assert "$" not in result["replies"][0]


def test_configured_handoff_reply_is_used(monkeypatch):
    """S4: the owner's text for this reason wins over the shipped default."""
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: "resumen",
    )
    custom = "Ya avisamos a un asesor; te escribe en breve."
    with SessionLocal() as session:
        set_setting(
            session,
            REPLY_TEXTS_KEY,
            {**REPLY_TEXT_DEFAULTS, "handoff_persona": custom},
            actor="test",
        )
        session.commit()
    conv_id = _start_conversation()

    replies = _turn(conv_id, "quiero hablar con una persona", "wamid.custom-handoff")

    assert replies == [custom]


def test_empty_model_summary_is_persisted_as_fallback(monkeypatch):
    """Empty model content must persist the same non-empty case and bundle summary."""
    from types import SimpleNamespace

    empty_response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=""))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=0),
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: empty_response)
        )
    )
    monkeypatch.setattr("app.chat.nodes.summary.openai_client", lambda: client)
    conv_id = _start_conversation()

    _turn(conv_id, "quiero hablar con una persona", "wamid.empty")

    with SessionLocal() as session:
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        conversation = session.get(Conversation, conv_id)
        assert case.summary == "Solicitud registrada sin detalle del problema."
        assert case.bundle["summary"] == case.summary
        assert conversation.summary == case.summary


# ---------------------------------------------------------------------------
# HH-5 — webhook keeps persisting during `human`, no bot loop
# ---------------------------------------------------------------------------


def test_hh5_human_state_persists_without_bot_reply(mock_openai_chat):
    """HH-5: inbound during `human` is persisted; the bot never answers."""
    from app.webhook.ingest import process_message

    conv_id = _start_conversation()
    _turn(conv_id, "quiero hablar con una persona", "wamid.h51")  # -> human

    with SessionLocal() as session:
        session.add(
            Message(
                wamid="wamid.h52",
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="sigo esperando respuesta",
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        msg = session.scalars(
            select(Message).where(Message.wamid == "wamid.h52")
        ).one()
        calls_before = len(mock_openai_chat)
        process_message(session, msg)
        session.commit()
        assert msg.status == MessageStatus.PROCESSED  # persisted (HH-5)

    # no new bot reply, no LLM call for the human-phase message
    with SessionLocal() as session:
        outbound = list(
            session.scalars(
                select(Message).where(
                    Message.conversation_id == conv_id,
                    Message.direction == MessageDirection.OUTBOUND,
                )
            )
        )
    # only the handoff reply, and it is the one for a person request (S4)
    assert [m.text for m in outbound] == [REPLY_TEXT_DEFAULTS["handoff_persona"]]
    assert len(mock_openai_chat) == calls_before


def test_hh5_human_state_graph_direct_still_persists_events(mock_openai_chat):
    """HH-5: a direct graph run on a human conversation never re-escalates.

    Two layers enforce it: the ingest boundary (`process_message`) never runs the
    graph, and the brain mutes the turn in `ownership_gate` (S7,
    `odd/tasks/emergencia-turno-siguiente.md`). The observable acceptance is the
    same in both: no new escalation and no state change. The emergency strong hit
    is the one exception, pinned in `test_brain_ownership_boundary.py`.
    """
    conv_id = _start_conversation()
    _turn(conv_id, "quiero hablar con una persona", "wamid.h53")
    escalations_before = [
        e
        for e in _events(conv_id)
        if e.event in ("escalation", "state_change")
    ]
    _turn(conv_id, "algo mas", "wamid.h54")
    escalations_after = [
        e
        for e in _events(conv_id)
        if e.event in ("escalation", "state_change")
    ]
    assert len(escalations_after) == len(escalations_before)  # no re-escalation


# ---------------------------------------------------------------------------
# CR-5 — closed conversation -> new conversation on next inbound (ingest path)
# ---------------------------------------------------------------------------


def test_cr5_closed_opens_new_conversation_through_ingest():
    """CR-5: a closed conversation never reopens; the next inbound lands in a
    new conversation on the same customer (history stays linked)."""
    from app.webhook.ingest import NormalizedMessage, persist_message

    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        first = get_or_create_conversation(session, customer, "+56912345678")
        set_conversation_state(session, first, ConvState.CLOSED, cause="resolved")
        session.commit()
        customer_id = customer.id
        first_id = first.id

    nm = NormalizedMessage(
        wamid="wamid.cr51",
        phone_e164="+56912345678",
        msg_type=MessageType.TEXT,
        text="nueva consulta",
        media_url=None,
        payload={},
    )
    with SessionLocal() as session:
        # persist_message's boolean reflects ON CONFLICT dedup (latent psycopg
        # rowcount quirk returns False even for new rows) — the acceptance is
        # the persisted row landing in a NEW conversation, asserted below.
        persist_message(session, nm)
        session.commit()
        conversations = list(
            session.scalars(
                select(Conversation)
                .where(Conversation.customer_id == customer_id)
                .order_by(Conversation.id)
            )
        )
        assert [c.id for c in conversations] == [first_id, conversations[-1].id]
        assert conversations[0].state.value == "closed"
        assert conversations[1].state.value == "bot"
        msg = session.scalars(select(Message).where(Message.wamid == "wamid.cr51")).one()
        assert msg.conversation_id == conversations[1].id  # new conversation
