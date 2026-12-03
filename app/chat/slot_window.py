"""S1 (agenda-preferencia): the local day and franja a customer asked for.

The booking node is deterministic and never asks the model, so the only place a
requested day can come from is the customer's own words. This module turns those
words into a narrow, testable ``SlotWindow``; it deliberately understands less
than a human would, because a wrong guess here silently offers a day the customer
did not ask for.

Rules that matter, and why:

* **Narrow by default.** Only an explicit day of the month, a month name or a
  weekday name produces a ``day``. Anything else leaves it ``None`` so the offer
  stays unrestricted exactly as it is today.
* **No guessed times.** "después de las 6" is not parsed: mapping it to 18:00
  would empty the agenda of a business open 09:00-18:00. S2 widens instead. The
  line is *does the phrase land on a franja boundary the business already sells*:
  "después del mediodía" and "después de las 12" start the afternoon, so they are
  read; "al mediodía" names 12:00 exactly and is not.
* **"cualquier día" removes the day, never the franja.** "cualquier día en la
  mañana" keeps the morning and drops the day.
* **"mañana" is ambiguous in Spanish.** After the franja has been consumed
  ("por la mañana", "en la mañana"), a bare "mañana" means *tomorrow*.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

# The franjas the business actually sells. Weekdays open 09:00-18:00, so a
# franja is a filter over that window, not a second schedule.
MADRUGADA = (time(0, 0), time(9, 0))
MORNING = (time(9, 0), time(13, 0))
AFTERNOON = (time(13, 0), time(18, 0))

_WEEKDAYS = {
    "lunes": 1,
    "martes": 2,
    "miercoles": 3,
    "jueves": 4,
    "viernes": 5,
    "sabado": 6,
    "sabados": 6,
    "domingo": 7,
    "domingos": 7,
}

_WEEKDAY_LABELS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
    # S9 (chatbot-realismo-conversacional): people write "3 de nov". Before these,
    # the day silently disappeared and the offer started from today, proposing days
    # EARLIER than the one the customer named (harness #45 turn 604).
    "ene": 1,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "sep": 9,
    "sept": 9,
    "set": 9,
    "oct": 10,
    "nov": 11,
    "dic": 12,
}

# Phrases that say "you pick" without naming a day. They drop the day constraint
# and leave any franja in place.
_ANY_DAY = (
    "cualquier dia",
    "cualquier fecha",
    "cualquier horario",
    "cualquiera",
    "cuando puedan",
    "cuando pueda",
    "cuando le acomode",
    "cuando te acomode",
    "cuando sea",
    "el que sea",
    "la que sea",
)

_MORNING = re.compile(r"\b(?:a|de|en|por|durante)\s+la\s+manana\b|\bla\s+manana\b|\bmanana\s+(?:temprano|am)\b")
_MADRUGADA = re.compile(r"\b(?:(?:de|en|por)\s+(?:la\s+)?)?madrugada\b")
_AFTERNOON = re.compile(
    r"\b(?:a|de|en|por|durante)\s+las?\s+tardes?\b"
    r"|\blas?\s+tardes?\b"
    # S8 (chatbot-realismo-conversacional): production #23 asked "después del
    # mediodía" / "después de las 12" four times and was offered the same three
    # morning slots every time, because only "la tarde" was read. Both phrasings
    # start the afternoon the business sells, so they are not a guess.
    r"|\bdespues\s+del\s+(?:medio\s*dia|mediodia)\b"
    r"|\bdespues\s+de\s+las\s+12(?:\s+del\s+(?:medio\s*dia|mediodia))?\b"
)
_BARE_AFTERNOON = re.compile(r"\btardes?\b")
_TOMORROW = re.compile(r"\bmanana(?:\s+mismo)?\b")
_HOUR = re.compile(
    r"\b(?:(?:despues\s+de\s+las?|cerca\s+de\s+las?|desde\s+las?|a\s+las?)\s*"
    r"(\d{1,2})(?::(\d{2}))?|"
    r"(\d{1,2}):(\d{2})|"
    r"(\d{1,2})\s*(?:hrs?|horas?))"
    # The twelve-hour clock: "a las 3 pm" is 15:00. Without this the digits were
    # read alone and `desde` became 03:00, so the notice offered the madrugada
    # (measured 2026-11-25). `a` and `p` require their `m`, so a bare "a" is not a
    # meridiem.
    r"\s*(a\.?\s?m\.?|p\.?\s?m\.?)?\b"
)
_LATER = re.compile(r"\bmas\s+tarde\b")

# "próximo martes" is not today. Measured 2026-11-25: with the weekday alone,
# said on a Tuesday, it resolved to that same Tuesday.
_NEXT_WEEK = re.compile(r"\b(?:proxim[oa]|siguiente)\b|\bque\s+viene\b")

_DAY_MONTH_YEAR = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")
_DAY_OF_MONTH = re.compile(r"\b(\d{1,2})\s+de\s+([a-z]+)\b")
_WEEKDAY_AND_DAY = re.compile(r"\b([a-z]+)\s+(\d{1,2})\b")

# A day of the month with no month name is only trusted next to a weekday
# ("viernes 30"), never alone: a bare number is a slot answer.


@dataclass(frozen=True)
class SlotWindow:
    """Requested local day, franja and/or inclusive hour floor."""

    day: date | None = None
    franja: tuple[time, time] | None = None
    desde: time | None = None


def _fold(value: str) -> str:
    """Lowercase and strip accents so "miércoles" and "miercoles" read the same."""

    return "".join(
        char for char in unicodedata.normalize("NFD", value.casefold())
        if not unicodedata.combining(char)
    ).strip()


def _next_weekday(today: date, weekday: int) -> date:
    """The next date on or after ``today`` that falls on ``weekday`` (1 = Monday)."""

    return today + timedelta(days=(weekday - today.isoweekday()) % 7)


def _next_weekday_strict(today: date, weekday: int) -> date:
    """The next date **after** ``today`` on ``weekday``, never today itself."""

    return today + timedelta(days=(weekday - today.isoweekday()) % 7 or 7)


def _next_month_day(today: date, month: int, day: int) -> date | None:
    """The next occurrence on or after ``today`` of ``day``/``month``, if valid."""

    for year in (today.year, today.year + 1, today.year + 2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if candidate >= today:
            return candidate
    return None


def _weekday_and_day(today: date, weekday: int, day: int) -> date | None:
    """Resolve "viernes 30" to the next date matching both, within a year."""

    candidate = _next_weekday(today, weekday)
    for _ in range(53):
        if candidate.day == day:
            return candidate
        candidate += timedelta(days=7)
    return None


def franja_label(franja: tuple[time, time]) -> str:
    if franja == MADRUGADA:
        return "la madrugada"
    return "la mañana" if franja == MORNING else "la tarde"


def slot_label(day: date, clock: time) -> str:
    """The one rendering of a slot the customer reads: "Viernes 06/11 a las 13:00".

    S5 (agenda-horarios): the owner asked for the weekday by name; a bare
    "06/11/2026" makes the customer count days in their head. One formatter, so
    the offer, the reschedule list, the confirmation and the panel prompt cannot
    drift apart.
    """
    weekday = _WEEKDAY_LABELS[day.isoweekday() - 1]
    return f"{weekday.capitalize()} {day:%d/%m} a las {clock:%H:%M}"


def when_label(moment: datetime) -> str:
    """`slot_label` for a stored appointment: a visit the customer already holds."""
    return slot_label(moment.date(), moment.time().replace(second=0, microsecond=0))


def window_label(window: SlotWindow, *, with_date: bool = True) -> str:
    """Name the window in the customer's own words for the S2 notice.

    `with_date=False` drops the calendar date and keeps the day, the franja and the
    hour. The notice needs the date — "Para {{momento}} no me quedan horarios" is
    about one concrete day — but the capture acknowledgement does not: measured on
    `simple-horario-sabado`, «Sobre tu horario: el sábado 28/11. Queda anotada y la
    confirmamos al coordinar la visita.» read as the promise the scenario forbids,
    even though the sentence says the visit is confirmed later. The day the customer
    named is the preference; the date is a commitment nobody made.
    """

    def day_label(day: date) -> str:
        name = _WEEKDAY_LABELS[day.isoweekday() - 1]
        return f"{name} {day:%d/%m}" if with_date else name

    if window.desde is not None:
        # The notice renders "Para {{momento}} no me quedan horarios", so the label
        # has to read after "Para": "el viernes 06/11 a partir de las 17:00" and
        # "las 17:00 en adelante".
        if window.day is None:
            return f"las {window.desde:%H:%M} en adelante"
        return f"el {day_label(window.day)} a partir de las {window.desde:%H:%M}"
    if window.day is None:
        return franja_label(window.franja or AFTERNOON)
    label = day_label(window.day)
    if window.franja is None:
        return f"el {label}"
    return f"{franja_label(window.franja)} del {label}"


def resolve_window(text: str, *, today: date) -> SlotWindow | None:
    """Return the window ``text`` asks for, or ``None`` when it names none."""

    normalized = _fold(text or "")
    if not normalized:
        return None

    franja: tuple[time, time] | None = None
    afternoon_pattern = _AFTERNOON
    if not afternoon_pattern.search(normalized) and any(
        re.search(rf"\b{name}\b", normalized) for name in _WEEKDAYS
    ):
        afternoon_pattern = _BARE_AFTERNOON
    if afternoon_pattern.search(normalized):
        franja = AFTERNOON
        normalized = afternoon_pattern.sub(" ", normalized)
    elif _MADRUGADA.search(normalized):
        franja = MADRUGADA
        normalized = _MADRUGADA.sub(" ", normalized)
    elif _MORNING.search(normalized):
        franja = MORNING
        normalized = _MORNING.sub(" ", normalized)

    hour_match = _HOUR.search(normalized)
    desde: time | None = None
    if hour_match:
        groups = hour_match.groups()
        if groups[0] is not None:
            hour, minute = int(groups[0]), int(groups[1] or 0)
        elif groups[2] is not None:
            hour, minute = int(groups[2]), int(groups[3])
        else:
            hour, minute = int(groups[4]), 0
        meridiem = (groups[5] or "").replace(".", "").replace(" ", "")
        ambiguous_evening_six = (
            hour == 6
            and normalized[hour_match.start():].startswith("despues de las 6")
            and not re.match(r"despues de las 6\s*(?:hrs?|horas?)\b", normalized[hour_match.start():])
        )
        if meridiem.startswith("p"):
            # "a las 3 pm" is 15:00; "12 pm" is noon, not midnight.
            hour = hour + 12 if 0 < hour < 12 else hour
        elif meridiem.startswith("a"):
            # "12 am" is midnight; every other am hour is itself.
            hour = 0 if hour == 12 else hour
        elif franja == AFTERNOON and 0 < hour < 12:
            # "a las 3 de la tarde" is 15:00: when the customer already said which
            # half of the day, the digits are a twelve-hour clock. Without this the
            # notice told them "a partir de las 03:00".
            hour += 12
        if 0 <= hour <= 23 and 0 <= minute <= 59 and not ambiguous_evening_six:
            desde = time(hour, minute)
            normalized = normalized[:hour_match.start()] + " " + normalized[hour_match.end():]
    elif _LATER.search(normalized):
        desde = AFTERNOON[0]
        normalized = _LATER.sub(" ", normalized)

    day: date | None = None

    match = _DAY_MONTH_YEAR.search(normalized)
    if match:
        day_of_month, month = int(match.group(1)), int(match.group(2))
        year = match.group(3)
        if year:
            year = int(year) + (2000 if len(str(year)) == 2 else 0)
            try:
                day = date(year, month, day_of_month)
            except ValueError:
                day = None
            if day is not None and day < today:
                day = None
        else:
            day = _next_month_day(today, month, day_of_month)

    if day is None:
        match = _DAY_OF_MONTH.search(normalized)
        if match:
            day_of_month = int(match.group(1))
            month = _MONTHS.get(match.group(2))
            if month is not None:
                day = _next_month_day(today, month, day_of_month)

    if day is None:
        match = _WEEKDAY_AND_DAY.search(normalized)
        if match and match.group(1) in _WEEKDAYS:
            day = _weekday_and_day(today, _WEEKDAYS[match.group(1)], int(match.group(2)))

    if day is None:
        strict = bool(_NEXT_WEEK.search(normalized))
        for name, weekday in _WEEKDAYS.items():
            if re.search(rf"\b{name}\b", normalized):
                resolver = _next_weekday_strict if strict else _next_weekday
                day = resolver(today, weekday)
                break

    if day is None and _TOMORROW.search(normalized):
        day = today + timedelta(days=1)

    if day is None and any(phrase in normalized for phrase in _ANY_DAY):
        return SlotWindow(day=None, franja=franja, desde=desde) if franja or desde else None

    if day is None and franja is None and desde is None:
        return None
    return SlotWindow(day=day, franja=franja, desde=desde)


# --- S1/S2 (chat-seleccion-horario): the hour a customer speaks, and the
# position of the option they mean.
#
# The number stays the shortcut: a bare digit is option 9, never 09:00, so the
# clock patterns below all require a shape that cannot be a menu index.

_CLOCK_SEPARATED = re.compile(r"\b(\d{1,2})\s*[:.]\s*(\d{2})(?!\d)")
_CLOCK_WITH_HALF = re.compile(r"\b(\d{1,2})\s+y\s+(media|cuarto|\d{1,2})\b")
_CLOCK_LESS = re.compile(r"\b(\d{1,2})\s+menos\s+(cuarto|\d{1,2})\b")
_CLOCK_LED_IN = re.compile(r"\b(?:(?:a|para)\s+las?|las)\s+(\d{1,2})(?:\s*[:.]\s*(\d{2}))?\b")
_CLOCK_UNITS = re.compile(r"\b(\d{1,2})\s*(?:hrs?|horas?|hs)\b")
_CLOCK_MERIDIEM = re.compile(r"\b(\d{1,2})\s*([ap])\.?\s?m\.?\b")
_CLOCK_TAIL_PART = re.compile(r"\s*de\s+la\s+(manana|tarde|noche)\b")
_CLOCK_TAIL_MERIDIEM = re.compile(r"\s*([ap])\.?\s?m\.?\b")
# A floor or an approximation is not the one hour the customer chose: "después de
# las 17 hrs" asks for the window from 17:00, and `resolve_window` already owns
# that answer. Reading it as 17:00 booked a slot the customer asked to widen from.
_CLOCK_FLOOR = re.compile(
    r"\b(?:despues\s+de|desde|a\s+partir\s+de|cerca\s+de|alrededor\s+de|tipo|mas\s+tarde|mas\s+temprano)\b"
)

_CLOCK_FRACTIONS = {"media": 30, "cuarto": 15}
_PART_OFFSET = {"manana": 0, "tarde": 12, "noche": 12}

# A message chooses an hour only when choosing is all it does. These are the words
# that may surround a choice without making it something else: politeness, the act
# of choosing, the day or franja it names and the clock's own vocabulary.
_CHOICE_WORDS = frozenset({
    "si", "ok", "oka", "dale", "bueno", "buenisimo", "perfecto", "joya", "genial",
    "gracias", "por", "favor", "quiero", "prefiero", "elijo", "reservame", "reserva",
    "reservar", "reservo", "agendame", "agenda", "agendar", "agendo", "me", "quedo",
    "queda", "quedaria", "con", "esa", "ese", "opcion", "opciones", "horario",
    "horarios", "numero", "nro", "la", "el", "los", "las", "de", "del", "a", "al",
    "para", "en", "hora", "horas", "dia", "dias", "fecha", "esta", "este", "es",
    "son", "seria", "ahi", "manana", "tarde", "noche", "madrugada", "temprano",
    "mediodia", "am", "pm", "m", "p", "hs", "hrs", "y", "media", "cuarto", "menos",
})
_WEEKDAY_WORDS = frozenset(_fold(name) for name in _WEEKDAY_LABELS)
_DIGITS = re.compile(r"\b\d{1,2}\b")
_WORDS = re.compile(r"[a-z\u00f1]+")

_ORDINALS = {
    "primera": 1, "primero": 1, "segunda": 2, "segundo": 2,
    "tercera": 3, "tercero": 3, "cuarta": 4, "cuarto": 4,
    "quinta": 5, "quinto": 5, "sexta": 6, "sexto": 6,
    "septima": 7, "septimo": 7, "octava": 8, "octavo": 8,
}
_ORDINAL_LEAD = re.compile(r"^(?:\s*(?:opcion|numero|nro\.?|n°|la|el)\b)*\s*")
_ORDINAL_TAIL = re.compile(r"\s*(?:opcion|horario|numero|nro\.?)?\s*$")


def spoken_clock(value: str) -> time | None:
    """The exact clock time a customer spoke, or None when they spoke none.

    "9:30", "9.30", "9 y media", "a las 9", "10 am" and "3 pm" are all the same
    choice, which is what the owner asked for. It stays safe because a clock is
    never a menu index: "9" alone keeps meaning option 9.
    """
    normalized = _fold(value)
    if _CLOCK_FLOOR.search(normalized):
        return None
    hour, minute, end = _clock_digits(normalized)
    if hour is None:
        return None
    tail = normalized[end:]
    part = _CLOCK_TAIL_PART.match(tail)
    if part:
        hour += _PART_OFFSET[part.group(1)]
    else:
        meridiem = _CLOCK_TAIL_MERIDIEM.match(tail)
        if meridiem:
            hour = _with_meridiem(hour, meridiem.group(1))
    total = hour * 60 + minute
    # A minute that is not a minute is not a clock: "9 y 65" used to roll into
    # 10:05 and "13.75" into 14:15 (independent verification, 2026-12-03).
    if not 0 <= total < 24 * 60 or not -59 <= minute <= 59:
        return None
    return time(total // 60, total % 60)


def choice_clock(value: str) -> time | None:
    """The hour this message chooses, or None when the message does more than choose.

    Independent verification (2026-12-03) reproduced a blocker: with an offer open,
    "no puedo, tengo turno a las 9 y 30", "¿cuánto sale a las 9:30?" and "Calle 9 y
    30" all booked 09:30, because a clock anywhere in the sentence counted as the
    choice. Booking is what the customer cannot take back, so the safer answer is
    the offer left open: a message chooses only when everything in it is a choice,
    a day, a franja or politeness, and never when it asks something.
    """
    if "?" in value or "¿" in value:
        return None
    normalized = _fold(value)
    clock = spoken_clock(normalized)
    if clock is None:
        return None
    residue = _DIGITS.sub(" ", normalized)
    for word in _WORDS.findall(residue):
        if word not in _CHOICE_WORDS and word not in _WEEKDAY_WORDS:
            return None
    return clock


def ordinal_position(value: str) -> int | None:
    """The position "la segunda" names, 1-based, or None when it names no ordinal.

    Only a whole word is accepted, so "9 y cuarto" stays a clock and never
    becomes option 4.
    """
    normalized = _ORDINAL_LEAD.sub("", _fold(value)).strip(" .,!¿?¡")
    return _ORDINALS.get(_ORDINAL_TAIL.sub("", normalized))


def _clock_digits(normalized: str) -> tuple[int | None, int, int]:
    """The first clock shape in the text, as (hour, signed minute, end offset)."""
    for pattern in (_CLOCK_SEPARATED, _CLOCK_WITH_HALF, _CLOCK_LESS, _CLOCK_LED_IN, _CLOCK_UNITS):
        match = pattern.search(normalized)
        if match is None:
            continue
        hour = int(match.group(1))
        minute = _clock_minute(pattern, match)
        return hour, minute, match.end()
    match = _CLOCK_MERIDIEM.search(normalized)
    if match is not None:
        return _with_meridiem(int(match.group(1)), match.group(2)), 0, match.end()
    return None, 0, 0


def _clock_minute(pattern: re.Pattern[str], match: re.Match[str]) -> int:
    if pattern is _CLOCK_SEPARATED:
        return int(match.group(2))
    if pattern is _CLOCK_WITH_HALF:
        return _fraction(match.group(2))
    if pattern is _CLOCK_LESS:
        return -_fraction(match.group(2))
    if pattern is _CLOCK_LED_IN:
        return int(match.group(2) or 0)
    return 0


def _fraction(word: str) -> int:
    return _CLOCK_FRACTIONS[word] if word in _CLOCK_FRACTIONS else int(word)


def _with_meridiem(hour: int, letter: str) -> int:
    return hour + 12 if letter == "p" and hour < 12 else (0 if letter == "a" and hour == 12 else hour)
