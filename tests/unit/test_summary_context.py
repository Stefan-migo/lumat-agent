"""The summary states the visit the agenda holds (S1-S5, summary-booked-visit).

Measured in production, conversation 52: appointment 25 was `booked` for
«Sábado 05/12 a las 10:00 con Max Escanilla» while the stored conversation and
case summaries read «aún no agendada». The summary is regenerated after the
booking (`booking()` returns `next_step: summary`); what it lacked was the fact.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app.chat.nodes import summary as summary_node
from app.services import prompts

REPLY_TEXTS = {
    "appointment_line": "{{fecha}} — {{servicio}}, técnico {{tecnico}}",
    "appointment_technician_unassigned": "por asignar",
}


def _state(**overrides):
    values = {
        "customer_id": 17,
        "conversation_id": 101,
        "turn": 3,
        "intent": "calefont",
        "case": {"service": "calefont"},
        "captured": {"availability": "sábado en la mañana"},
        "escalate": False,
        "escalate_reason": None,
        "phone": "+56911112222",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _session(appointment):
    return SimpleNamespace(scalar=lambda _statement: appointment)


def _visit_with(appointment, technician="Max Escanilla"):
    with (
        patch.object(summary_node, "get_reply_texts", return_value=REPLY_TEXTS),
        patch.object(summary_node, "technician_display_name", return_value=technician),
    ):
        return summary_node._booked_visit(_session(appointment), _state())


VISIT = SimpleNamespace(
    local_start=datetime(2026, 12, 5, 10, 0),
    technician_id=8,
    service="Visita técnica",
)


def test_the_booked_visit_is_read_from_the_agenda_and_rendered_for_a_reader():
    """S1, S5: date, local hour and technician, in the wording the visit answers use."""
    assert _visit_with(VISIT) == "Sábado 05/12 a las 10:00 — Visita técnica, técnico Max Escanilla"


def test_a_visit_without_a_technician_says_por_asignar():
    """S5: nobody assigned is stated, never derived to a person."""
    assert _visit_with(VISIT, technician="") == (
        "Sábado 05/12 a las 10:00 — Visita técnica, técnico por asignar"
    )


def test_no_booked_appointment_reads_as_no_visit():
    """S3: the context states «ninguna» instead of promoting the captured preference."""
    assert _visit_with(None) is None


def test_the_prompt_carries_the_booked_visit():
    """S1, S2: the template renders the visit, so the model never infers it."""
    context = summary_node._summary_context(_state(), "07/12 a las 09:00")

    rendered = prompts.render("prompts/summary.md", **context)

    assert "Visita en la agenda: 07/12 a las 09:00" in rendered


def test_the_prompt_states_no_visit_without_inventing_one():
    """S2, S4: the empty form is the default, and a captured preference is not a booking.

    F2a (S5): the captured preference is not rendered either — the summary states the
    agenda fact, and the captured data surfaces where it differs from the ficha (F2b).
    """
    context = summary_node._summary_context(
        _state(captured={"availability": "sábado en la mañana"}),
    )

    rendered = prompts.render("prompts/summary.md", **context)

    assert "Visita en la agenda: ninguna" in rendered
    assert "sábado en la mañana" not in rendered


def test_the_fallback_summary_names_the_visit_and_omits_it_when_there_is_none():
    """S4: the model may return nothing; the composed summary still tells the truth.

    «ninguna» belongs to the prompt's empty form, not to the fallback: a fallback
    that says nothing but that would replace the generic sentence with less.
    """
    state = _state(case={"service": "calefont"})

    with_visit = summary_node.compose_fallback_summary(state, "07/12 a las 09:00")

    assert "Visita en la agenda: 07/12 a las 09:00." in with_visit
    assert "Visita en la agenda" not in summary_node.compose_fallback_summary(state, None)
    assert summary_node.compose_fallback_summary(_state(case={}, captured={}), None) == (
        "Solicitud registrada sin detalle del problema."
    )
