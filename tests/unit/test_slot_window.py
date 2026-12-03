"""S1 (agenda-preferencia): the window a customer asked for, read deterministically."""

from datetime import date, datetime, time, timezone

import pytest

from app.chat.slot_window import (
    SlotWindow,
    choice_clock,
    ordinal_position,
    resolve_window,
    slot_label,
    spoken_clock,
    when_label,
    window_label,
)

# 2026-10-27 is a Tuesday: every expectation below is anchored to the day the
# production conversation and the three harness conversations actually happened.
TUESDAY = date(2026, 10, 27)


def _resolve(text: str, today: date = TUESDAY) -> SlotWindow | None:
    return resolve_window(text, today=today)


def test_weekday_and_morning_franja_from_the_harness_conversation():
    window = _resolve("jueves por la mañana")

    assert window is not None
    assert window.day == date(2026, 10, 29)
    assert window.franja == (time(9, 0), time(13, 0))


def test_s6_bare_tarde_after_weekday_is_afternoon():
    window = _resolve("viernes tarde")

    assert window is not None
    assert window.day == date(2026, 10, 30)
    assert window.franja == (time(13, 0), time(18, 0))


def test_s6_madrugada_after_weekday_is_a_franja():
    window = _resolve("lunes de madrugada")

    assert window is not None
    assert window.day == date(2026, 11, 2)
    assert window.franja == (time(0, 0), time(9, 0))
    assert window_label(window) == "la madrugada del lunes 02/11"


def test_s6_article_binds_manana_to_the_weekday():
    window = _resolve("sábado en la mañana")

    assert window is not None
    assert window.day == date(2026, 10, 31)
    assert window.franja == (time(9, 0), time(13, 0))


def test_s6_bare_manana_after_weekday_does_not_become_a_franja():
    window = _resolve("viernes mañana")

    assert window is not None
    assert window.day == date(2026, 10, 30)
    assert window.franja is None


def test_weekday_without_franja_from_the_harness_conversation():
    window = _resolve("un dia sabado")

    assert window is not None
    assert window.day == date(2026, 10, 31)
    assert window.franja is None


def test_afternoon_franja_from_the_harness_conversation():
    window = _resolve("viernes en la tarde")

    assert window is not None
    assert window.day == date(2026, 10, 30)
    assert window.franja == (time(13, 0), time(18, 0))


def test_plural_afternoon_franja_matches_singular():
    assert _resolve("En las tardes me complica por los ñiños") == _resolve("En la tarde")


def test_proximo_weekday_from_the_production_conversation():
    window = _resolve("el proximo miercoles en la mañana")

    assert window is not None
    assert window.day == date(2026, 10, 28)


def test_question_about_a_weekday_mid_selection():
    window = _resolve("para el proximo jueves tienes algun tecnico disponible_")

    assert window is not None
    assert window.day == date(2026, 10, 29)


def test_question_with_an_explicit_day_of_month():
    window = _resolve("tienes horarios disponibles para el viernes 30?")

    assert window is not None
    assert window.day == date(2026, 10, 30)


def test_explicit_day_of_month_named_without_a_weekday():
    window = _resolve("el 30 de octubre")

    assert window is not None
    assert window.day == date(2026, 10, 30)


def test_cualquier_dia_drops_the_day_and_keeps_the_franja():
    window = _resolve("si, me sirve cualquier dia en la mañana")

    assert window is not None
    assert window.day is None
    assert window.franja == (time(9, 0), time(13, 0))


def test_today_matches_its_own_weekday():
    window = _resolve("el martes", today=date(2026, 10, 27))

    assert window is not None
    assert window.day == date(2026, 10, 27)


def test_past_weekday_moves_to_the_next_week():
    window = _resolve("el jueves", today=date(2026, 10, 30))

    assert window is not None
    assert window.day == date(2026, 11, 5)


def test_standalone_manana_is_tomorrow_not_a_franja():
    window = _resolve("mañana", today=date(2026, 10, 27))

    assert window is not None
    assert window.day == date(2026, 10, 28)
    assert window.franja is None


def test_a_long_slot_answer_is_not_a_window():
    assert _resolve("No me sirve ninguno de los horarios que me ofreces") is None


def test_a_bare_option_number_is_not_a_window():
    assert _resolve("3") is None


def test_an_unrecognized_time_of_day_is_ignored_instead_of_guessed():
    """`complejo-no-quiere-email` asks for "despues de las 6": guessing 18:00 would
    empty the agenda, so the text stays unconstrained and S2 never has to widen."""
    assert _resolve("si, cualquier dia despues de las 6") is None


def test_despues_del_mediodia_is_the_afternoon_franja():
    """S8: production #23 turn 304 — the customer asked for the afternoon and got
    the same three morning slots back, three times, until they stopped writing."""
    window = _resolve("Podría ser después del mediodía ?")

    assert window is not None
    assert window.day is None
    assert window.franja == (time(13, 0), time(18, 0))


def test_despues_del_mediodia_keeps_the_named_day():
    """S8/S9: production #23 turn 306 — day plus franja, not day alone."""
    window = _resolve("Podría ser para el 3 de noviembre después del mediodía?")

    assert window is not None
    assert window.day == date(2026, 11, 3)
    assert window.franja == (time(13, 0), time(18, 0))


def test_despues_de_las_12_is_the_afternoon_franja():
    """S8: production #23 turn 308, verbatim."""
    window = _resolve("Después de las 12 del mediodía?")

    assert window is not None
    assert window.day is None
    assert window.franja == (time(13, 0), time(18, 0))


def test_medium_day_spelling_and_the_named_day():
    """S8: production #23 turn 310, verbatim."""
    window = _resolve("3 de noviembre después de las 12 del mediodía")

    assert window is not None
    assert window.day == date(2026, 11, 3)
    assert window.franja == (time(13, 0), time(18, 0))


def test_a_bare_mediodia_alone_is_not_a_guessed_hour():
    """The boundary with the next cliff: "al mediodía" names 12:00 exactly, and the
    business sells 09:00-18:00, so it is left unconstrained rather than guessed."""
    assert _resolve("al mediodía") is None


def test_an_empty_message_is_not_a_window():
    assert _resolve("") is None


def test_abbreviated_month_keeps_the_requested_day():
    """S9: harness #45 turn 604 — "3 de nov" lost its day, so the offer started from
    today and proposed 29/10 and 30/10, days BEFORE the one the customer asked for."""
    window = _resolve("y para el dia 3 de nov podria ser en la tarde?", today=date(2026, 10, 29))

    assert window is not None
    assert window.day == date(2026, 11, 3)
    assert window.franja == (time(13, 0), time(18, 0))


@pytest.mark.parametrize("text", [
    "después de las 17", "después de las 17 hrs", "a las 17",
    "cerca de las 17", "desde las 17", "17:00", "17 hrs",
])
def test_requested_hour_is_parsed_as_an_inclusive_floor(text):
    window = _resolve(text)

    assert window is not None
    assert window.desde == time(17, 0)


def test_mas_tarde_uses_the_afternoon_floor():
    window = _resolve("podría ser más tarde")

    assert window is not None
    assert window.desde == time(13, 0)


def test_every_shipped_month_abbreviation_resolves():
    expected = {
        "ene": date(2027, 1, 5), "feb": date(2027, 2, 5), "mar": date(2027, 3, 5),
        "abr": date(2027, 4, 5), "may": date(2027, 5, 5), "jun": date(2027, 6, 5),
        "jul": date(2027, 7, 5), "ago": date(2027, 8, 5), "sep": date(2027, 9, 5),
        "sept": date(2027, 9, 5), "set": date(2027, 9, 5), "oct": date(2027, 10, 5),
        # November and December are still ahead of 2026-10-29, so they stay in 2026.
        "nov": date(2026, 11, 5), "dic": date(2026, 12, 5),
    }

    for abbreviation, day in expected.items():
        window = _resolve(f"el 5 de {abbreviation}", today=date(2026, 10, 29))
        assert window is not None and window.day == day, abbreviation


def test_an_hour_inside_a_stated_franja_is_twelve_hour_clock():
    """S3: "a las 3 de la tarde" is 15:00, never 03:00.

    The hour parser reads the digits, so a customer who already said which half of
    the day wins: without this, the S4 notice told them "a partir de las 03:00".
    """
    afternoon = _resolve("a las 3 de la tarde")
    morning = _resolve("a las 3 de la mañana")

    assert afternoon is not None and afternoon.desde == time(15, 0)
    assert morning is not None and morning.desde == time(3, 0)


def test_the_notice_label_reads_after_para():
    """S4: `booking_window_unavailable` renders "Para {{momento}} no me quedan…"."""
    day = date(2026, 11, 6)

    with_day = window_label(SlotWindow(day=day, desde=time(17, 0)))
    without_day = window_label(SlotWindow(desde=time(17, 0)))

    assert with_day == "el viernes 06/11 a partir de las 17:00"
    assert without_day == "las 17:00 en adelante"


def test_slot_label_names_the_weekday_first():
    """S5: "Viernes 06/11 a las 13:00" -- the owner's requested shape."""
    assert slot_label(date(2026, 11, 6), time(13, 0)) == "Viernes 06/11 a las 13:00"
    assert slot_label(date(2026, 11, 9), time(9, 30)) == "Lunes 09/11 a las 09:30"


def test_when_label_renders_a_stored_appointment_the_same_way():
    moment = datetime(2026, 11, 6, 13, 0, 45, tzinfo=timezone.utc)

    assert when_label(moment) == "Viernes 06/11 a las 13:00"


def test_the_preference_label_names_the_day_without_a_calendar_date():
    """S1 (acuse-horario-config): `simple-horario-sabado` read the date as a promise.

    The capture held «Sobre tu horario: el sábado 28/11. Queda anotada y la
    confirmamos al coordinar la visita.» and the judge read the calendar date as the
    promise the scenario forbids. The notice keeps the date because there the date is
    the day with no slots; the preference names the day, and the hour when the
    customer gave one.
    """
    saturday = date(2026, 11, 28)

    assert window_label(SlotWindow(day=saturday), with_date=False) == "el sábado"
    assert (
        window_label(SlotWindow(day=saturday, franja=(time(13, 0), time(18, 0))), with_date=False)
        == "la tarde del sábado"
    )
    assert (
        window_label(SlotWindow(day=saturday, desde=time(17, 0)), with_date=False)
        == "el sábado a partir de las 17:00"
    )
    assert window_label(SlotWindow(day=saturday)) == "el sábado 28/11"


def test_proximo_excludes_today_when_today_is_that_weekday():
    """S1 (slot-window-proximo): "próximo martes" said on a Tuesday is next week.

    Measured 2026-11-25 with the function in hand: `resolve_window("el próximo
    martes", today=<martes>)` returned **today**, so the offer started on the day
    the customer had just stepped over by asking for the next one. A bare "martes"
    keeps including today — the strict rule belongs to the marker.
    """
    window = _resolve("el próximo martes", today=date(2026, 11, 24))

    assert window is not None
    assert window.day == date(2026, 12, 1)


def test_que_viene_excludes_today_the_same_way():
    """S1: "el martes que viene" resolved to today on the same measurement."""
    window = _resolve("mejor el martes que viene", today=date(2026, 11, 24))

    assert window is not None
    assert window.day == date(2026, 12, 1)


def test_a_bare_weekday_still_includes_today():
    """S3: what works today keeps working — no marker, no strictness."""
    window = _resolve("el martes", today=date(2026, 11, 24))

    assert window is not None
    assert window.day == date(2026, 11, 24)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("el martes a las 3 pm", time(15, 0)),
        ("a las 3 pm", time(15, 0)),
        ("a las 3 p.m.", time(15, 0)),
        ("a las 3 P.M.", time(15, 0)),
        ("3:30 pm", time(15, 30)),
        ("después de las 3 pm", time(15, 0)),
        ("a las 12 pm", time(12, 0)),
        ("a las 12 am", time(0, 0)),
        ("a las 10 am", time(10, 0)),
    ],
)
def test_a_meridiem_decides_the_half_of_the_day(text, expected):
    """S2: "a las 3 pm" is 15:00, never 03:00.

    Measured 2026-11-25: with no meridiem the hour parser read the digits alone and
    `desde` became 03:00, so the notice told the customer "a partir de las 03:00"
    and the offer started in the madrugada. `12 am` and `12 pm` are the two corners
    where the twelve-hour clock is not `hour + 12`.
    """
    window = _resolve(text)

    assert window is not None
    assert window.desde == expected


# --- S1/S2 (chat-seleccion-horario): the hour a customer speaks, and the
# position of the option they pick. The number stays the shortcut, so a bare
# digit is still an index and never a clock.


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9:30", time(9, 30)),
        ("09:30", time(9, 30)),
        ("9.30", time(9, 30)),
        ("9 y media", time(9, 30)),
        ("9 y 30", time(9, 30)),
        ("9 y cuarto", time(9, 15)),
        ("a las 9:30", time(9, 30)),
        ("sí, a las 9:30", time(9, 30)),
        ("el sábado a las 9 y media", time(9, 30)),
        ("a las 9", time(9, 0)),
        ("9 hs", time(9, 0)),
        ("10 am", time(10, 0)),
        ("3 pm", time(15, 0)),
    ],
)
def test_a_spoken_hour_is_read_as_a_clock(text, expected):
    assert spoken_clock(text) == expected


@pytest.mark.parametrize(
    "text", ["después de las 17 hrs", "desde las 9", "cerca de las 9", "a partir de las 09:30"]
)
def test_a_floor_or_an_approximation_is_not_the_chosen_hour(text):
    """The window path owns these: "después de las 17 hrs" widens, it does not book.

    Reading it as 17:00 booked a slot the customer had just asked to widen from
    (`test_hour_request_includes_exact_floor_and_excludes_earlier_slots`).
    """
    assert spoken_clock(text) is None


@pytest.mark.parametrize(
    "text",
    ["9", "2", "la segunda", "el sábado", "más horarios", "no me sirve", ""],
)
def test_a_bare_digit_or_a_plain_day_is_not_a_clock(text):
    """The number is the shortcut: "9" is option 9, never 09:00."""
    assert spoken_clock(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("la segunda", 2),
        ("segunda", 2),
        ("el segundo", 2),
        ("la primera", 1),
        ("la tercera", 3),
        ("opción la segunda", 2),
    ],
)
def test_an_ordinal_names_a_position_in_the_offer(text, expected):
    assert ordinal_position(text) == expected


@pytest.mark.parametrize("text", ["la 2", "2", "9:30", "el sábado", ""])
def test_a_digit_is_not_an_ordinal_word(text):
    assert ordinal_position(text) is None


# --- Promoted from the independent verification of block C (2026-12-03). The
# verifier reproduced both blockers with its own probes; these are the same cases
# as committed tests.


@pytest.mark.parametrize("text", ["9 y 65", "9 y 90", "13.75", "9 menos 75"])
def test_a_spoken_clock_never_rolls_the_minute_into_the_hour(text):
    """"9 y 65" used to read 10:05 and "13.75" 14:15: a minute is 0-59 or nothing."""
    assert spoken_clock(text) is None


@pytest.mark.parametrize(
    ("text", "expected"), [("primera opción", 1), ("segunda opcion", 2), ("la segunda opción", 2)]
)
def test_an_ordinal_accepts_the_noun_after_it(text, expected):
    assert ordinal_position(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "no puedo, tengo turno a las 9 y 30",
        "¿cuánto sale a las 9:30?",
        "Calle 9 y 30",
        "el calefont hace un ruido raro a las 9:30",
        "no me sirve, vivo en calle 9 y 30",
    ],
)
def test_a_sentence_that_mentions_an_hour_is_not_a_choice(text):
    """The blocker the verifier found: each of these booked 09:30 on the candidate.

    Booking is what a customer cannot take back, so a message chooses only when
    everything in it is a choice, a day, a franja or politeness.
    """
    assert choice_clock(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9:30", time(9, 30)),
        ("sí, a las 9:30", time(9, 30)),
        ("la de las 9:30", time(9, 30)),
        ("9 y media", time(9, 30)),
        ("el sábado a las 9 y media", time(9, 30)),
        ("ok, a las 9", time(9, 0)),
    ],
)
def test_a_message_that_only_chooses_is_a_choice(text, expected):
    assert choice_clock(text) == expected
