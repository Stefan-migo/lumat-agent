from app.models import CustomerState
from app.services.customers import CUSTOMER_STATE_TRANSITIONS, derive_customer_state


def test_derivation_uses_six_step_precedence_and_returns_justifying_facts():
    facts = {
        "visita_futura": True,
        "evaluacion_iniciada": True,
        "caso_abierto": True,
        "visita_sin_resolver": True,
        "cierre_de_ciclo": True,
        "respuesta_aceptada": True,
    }
    result = derive_customer_state(facts, closing_case_id=17)

    assert result.state is CustomerState.AGENDADO
    assert result.facts == facts
    assert result.closing_case_id is None


def test_derivation_precedence_covers_each_step():
    cases = [
        ({"evaluacion_iniciada": True, "caso_abierto": True}, CustomerState.EN_EVALUACION),
        ({"caso_abierto": True}, CustomerState.PENDIENTE),
        ({"visita_sin_resolver": True}, CustomerState.PENDIENTE),
        ({"cierre_de_ciclo": True}, CustomerState.FINALIZADO),
        ({"respuesta_aceptada": True}, CustomerState.CONTACTADO),
        ({}, CustomerState.NUEVO),
    ]
    for facts, expected in cases:
        assert derive_customer_state(facts).state is expected


def test_repeated_identical_facts_are_idempotent():
    facts = {"caso_abierto": True, "respuesta_aceptada": True}
    first = derive_customer_state(facts)
    second = derive_customer_state(facts)

    assert first == second
    assert first.state is CustomerState.PENDIENTE


def test_future_visit_precedes_evaluation_and_open_work():
    result = derive_customer_state(
        {"visita_futura": True, "evaluacion_iniciada": True, "caso_abierto": True}
    )

    assert result.state is CustomerState.AGENDADO


def test_overdue_unresolved_visit_blocks_cycle_closure():
    result = derive_customer_state(
        {"cierre_de_ciclo": False, "visita_sin_resolver": True}
    )

    assert result.state is CustomerState.PENDIENTE


def test_transition_map_allows_derivation_back_from_agendado_to_pendiente():
    assert CustomerState.PENDIENTE in CUSTOMER_STATE_TRANSITIONS[CustomerState.AGENDADO]


def test_cycle_closure_precedes_accepted_reply_but_not_open_work():
    facts = {"cierre_de_ciclo": True, "respuesta_aceptada": True}

    result = derive_customer_state(facts, closing_case_id=29)

    assert result.state is CustomerState.FINALIZADO
    assert result.facts == facts
    assert result.closing_case_id == 29

    blocked = derive_customer_state({**facts, "caso_abierto": True}, closing_case_id=29)
    assert blocked.state is CustomerState.PENDIENTE
    assert blocked.closing_case_id is None
