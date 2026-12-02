import pytest

from app.chat.nodes.closure_gate import CLOSING_TOKENS, _is_refusal, is_farewell


@pytest.mark.parametrize(
    "phrase",
    [
        "chau",
        "chao",
        "adiós",
        "adios",
        "¡Adiós!",
        "hasta luego",
        "nos vemos",
        "bye",
        "chau!",
        "eso fue todo",
    ],
)
def test_closing_tokens_are_farewells(phrase):
    assert is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    ["gracias", "muchas gracias", "ok", "listo", "perfecto", "dale", "ok gracias"],
)
def test_acknowledgements_are_not_farewells(phrase):
    """S3 (chatbot-experiencia): courtesy belongs to the classifier, not the gate.

    These used to close the conversation with a goodbye. Now the classifier
    names them `smalltalk` and the bot answers with the courtesy reply, so the
    gate must not swallow them first.
    """
    assert not is_farewell(phrase)


def test_closing_vocabulary_is_flat_and_explicit():
    assert {"chao", "adios", "hasta", "luego", "bye"}.issubset(CLOSING_TOKENS)
    assert CLOSING_TOKENS.isdisjoint({"gracias", "ok", "listo", "perfecto", "dale"})


@pytest.mark.parametrize(
    "phrase",
    [
        "gracias, ¿cuánto sale la revisión anual?",
        "chau, pero antes dime los valores",
        "hola, necesito una visita",
        "¿cuánto cuesta?",
    ],
)
def test_non_closing_tokens_or_questions_are_not_farewells(phrase):
    assert not is_farewell(phrase)


def test_question_containing_thanks_is_not_a_farewell():
    assert not is_farewell("gracias, ¿puedes coordinar una visita?")


def test_booking_request_is_not_a_farewell():
    assert not is_farewell("ya agende una visita")


def test_farewell_detector_rejects_length_and_questions():
    assert not is_farewell("chau " + "a" * 36)
    assert not is_farewell("")
    assert not is_farewell("   \t\n")


@pytest.mark.parametrize(
    "phrase",
    ["eso era todo", "Eso era todo", "eso es todo", "nada más", "eso sería todo"],
)
def test_closings_with_era_are_farewells(phrase):
    """T3/S3: the customer closes and the bot asks another sales question.

    The judge reported it verbatim: «Respondio la despedida («eso era todo») con
    una nueva pregunta comercial». `_CLOSING_PHRASES` only knew "eso fue todo",
    and `era` must not become a closing token: it is an ordinary verb, so a token
    match would also close "el calefont era viejo".
    """
    assert is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "el calefont era viejo y hace ruido",
        "eso era lo que necesitaba saber del precio",
        "todo bien, pero el agua sale fria",
    ],
)
def test_a_statement_that_only_contains_those_words_does_not_close(phrase):
    """The closing must be the whole message, not a fragment of a sentence."""
    assert not is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "dale, muchas gracias, eso era todo",
        "ok gracias, eso era todo",
        "muchas gracias, nada más",
    ],
)
def test_a_closing_phrase_surrounded_by_courtesy_still_closes(phrase):
    """T3/S3: the real message wraps the closing in courtesy.

    The measured transcript was "dale, muchas gracias, eso era todo" and the bot
    answered "¿En qué más te puedo ayudar?". The phrase matched, but `is_farewell`
    required every remaining token to be a closing token, and acknowledgements
    were deliberately removed from that set (S3: courtesy belongs to the
    classifier). Courtesy around an explicit closing must not cancel it.
    """
    assert is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    ["eso era todo lo que necesitaba saber del precio", "gracias"],
)
def test_courtesy_alone_or_around_content_does_not_close(phrase):
    """The courtesy allowance only applies when a closing phrase matched."""
    assert not is_farewell(phrase)


def test_temporal_qualifier_after_closing_phrase_is_allowed():
    assert is_farewell("No, eso sería todo por ahora")
    assert not is_farewell("eso era todo lo que necesitaba saber del precio")
    assert not is_farewell("gracias")


@pytest.mark.parametrize("phrase", ["No", "no gracias", "No, gracias!", "Noooooooooo", "nop"])
def test_a_bare_refusal_counts_towards_closing(phrase):
    assert _is_refusal(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "No tengo agua caliente",
        "No me llega el agua",
        "Nada, el calefont era viejo",
        "Si, perfecto",
        "",
    ],
)
def test_a_refusal_with_content_is_not_a_bare_refusal(phrase):
    """Only a refusal with nothing left to answer counts towards the pair."""
    assert not _is_refusal(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "eso seria todo muchas gracias! que tengas buen dia",
        "eso seria todo. gracias nuevament",
    ],
)
def test_long_closing_with_courtesy_is_still_a_farewell(phrase):
    assert is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "no, eso seria todo gracias",
        "no eso seria todo gracias",
        "no, nada mas gracias",
        "no, gracias, eso es todo",
    ],
)
def test_a_refusal_does_not_cancel_an_explicit_closing(phrase):
    """Measured (conversación #53): the loop the owner reported.

    `_COURTESY_TOKENS` accepted "gracias", "dale", "listo"… but not "no", so one
    refusal in front of the closing phrase cancelled it. The turn fell to
    `smalltalk` and the bot answered "Con gusto. ¿Te puedo ayudar en algo más?"
    three times to a customer who was leaving.
    """
    assert is_farewell(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "no",
        "no gracias",
        "no, nada",
        "no, el calefont era viejo",
        "no, tengo mas informacion para pasar",
    ],
)
def test_a_refusal_alone_or_with_content_is_not_a_farewell(phrase):
    """The explicit closing phrase is still required: a bare "no" never ends the chat."""
    assert not is_farewell(phrase)


def test_a_refusal_that_answers_the_closing_question_closes():
    """Owner report (conversación #53): «no» answered the closing question.

    Production: "Perfecto muchas gracias" was answered with the closing question,
    the customer replied "No", and the bot asked "¿Te puedo ayudar en algo más?"
    again instead of saying goodbye.
    """
    from app.chat.nodes.closure_gate import _answered_closing_question

    window = [
        {"direction": "inbound", "text": "Perfecto muchas gracias"},
        {"direction": "outbound", "text": "Con gusto. ¿Te puedo ayudar en algo más?"},
        {"direction": "inbound", "text": "No"},
    ]
    closing = {"con gusto. ¿te puedo ayudar en algo mas?"}

    assert _answered_closing_question(window, 2, closing)


def test_the_greeting_prefix_does_not_hide_the_closing_question():
    """The first reply fuses the greeting with the turn's text."""
    from app.chat.nodes.closure_gate import _answered_closing_question

    window = [
        {"direction": "outbound", "text": "Hola, soy Max, de Lumat. ¿Con quién tengo el gusto?\n\nCon gusto. ¿Te puedo ayudar en algo más?"},
        {"direction": "inbound", "text": "No"},
    ]

    assert _answered_closing_question(window, 1, {"con gusto. ¿te puedo ayudar en algo mas?"})


def test_a_capture_question_is_not_a_closing_question():
    from app.chat.nodes.closure_gate import _answered_closing_question

    window = [
        {"direction": "outbound", "text": "¿Cuál es tu correo electrónico?"},
        {"direction": "inbound", "text": "No"},
    ]

    assert not _answered_closing_question(window, 1, {"¿te puedo ayudar en algo mas?"})


def test_without_a_previous_reply_there_is_no_closing_question():
    from app.chat.nodes.closure_gate import _answered_closing_question

    window = [{"direction": "inbound", "text": "No"}]

    assert not _answered_closing_question(window, 0, {"¿te puedo ayudar en algo mas?"})


def test_the_closing_text_is_the_configured_one():
    """Production overrides `messages.smalltalk`; a hardcoded default would not close."""
    from app.chat.nodes.closure_gate import _answered_closing_question

    window = [
        {"direction": "outbound", "text": "De nada. ¿Algo más en que te ayude?"},
        {"direction": "inbound", "text": "No"},
    ]

    assert _answered_closing_question(window, 1, {"de nada. ¿algo mas en que te ayude?"})
    assert not _answered_closing_question(
        window,
        1,
        {"con gusto. ¿en que mas te puedo ayudar?", "¿te puedo ayudar en algo mas?"},
    )
