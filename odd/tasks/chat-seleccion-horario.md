# chat-seleccion-horario

Branch `odd/chat-seleccion-horario`, worktree `../lumat-agent-odd-chat-seleccion-horario`.
Origin: block C of the review of production conversations 53 and 54, handed off after blocks A
(`odd/tasks/chat-cierre-falsos-miss.md`), B (`odd/tasks/chat-horario-y-direccion.md`) and E
(`odd/tasks/chat-cobertura-preview.md`) landed.
Out of scope: the WhatsApp location pin (block D, `odd/tasks/chat-pin-whatsapp.md`), and the coverage
gate's KB gap recorded as L10 of block E.

## Specs

S1 — **The number is a shortcut, not the obligation.** A reply to an open offer that names an hour,
or an ordinal position, resolves against the offered list: `2`, `opcion 2`, `la 2`, `la segunda`,
`9:30`, `9 y media`, `a las 9:30`, `sí, a las 9:30`, `el sábado a las 9 y media`. Owner's decision:

> Decisión de producto que necesitás tomar: cuánta libertad acepta el parser. Mi recomendación es aceptar las formas naturales que nombraste —«sí, a las 9:30», «la segunda», «el sábado a las 9 y media»— resolviéndolas contra la lista ofrecida, y dejar el número como atajo, no como obligación.

S2 — **A clock that matches an offered slot selects it.** Naming one of the offered times never
rebuilds the window, never lands on the same page and never spends the single clarification. Owner's
measurement:

> «a las 9:30» no selecciona: reconstruye la ventana y, si devuelve la misma página, _unchanged_offer (:239-249) la declara inválida y gasta el único intento.

S3 — **One list per decision.** The hours a preview just listed are not listed again, numbered, one
turn later. Owner:

> La oferta duplicada: el preview lista las horas y después booking_offer lista los mismos tres cupos con numeración (mensaje 871 de tu conversación).

S4 — **A day or franja answer to the preview reaches the offer.** Answering the availability preview
with `el sábado en la mañana` continues the booking, and is not answered as a schedule consultation.
Owner:

> El lazo que dejé abierto: responder al preview con «el sábado en la mañana» se rutea a research, porque asks_about_schedule lo lee como consulta de horario.

S5 — **Nothing else moves.** An offer whose page was never previewed keeps its wording, its
numbering and its pagination byte for byte; an input that resolves to no single slot keeps the
existing bounded clarification and the existing handoff; a covered commune's preview keeps the
wording block E's S3 froze.

## Tasks

- T1 — `app/chat/slot_window.py`: pure parsers for a spoken clock and an ordinal position, reusing the
  module's existing folding and day vocabulary. S1-S2.
- T2 — `app/chat/nodes/booking.py`: `_resolve` resolves number, position, clock and day+clock against
  the offered page. S1-S2.
- T3 — `app/chat/nodes/configured_answers.py` + `app/chat/nodes/booking.py`: the preview records what
  it listed, and the offer built for those very hours does not repeat them. S3-S4.
- T4 — tests: unit for the parsers, integration for S1-S4 plus the S5 regressions (a clock no slot
  holds, the hour floor, pagination, the single clarification). S1-S5.
- T1-T4 ship as one commit, `feat(chat): read the hour the customer speaks and stop re-listing the
  offer`: the end-to-end path preview → refinement → hour is one behaviour, and a split would leave an
  intermediate commit whose pick prompt could not be answered.

## Log

L1 (owner's handoff, verbatim, block C):

> **Bloque C — selección de horario**
>
> Causa raíz: _resolve (app/chat/nodes/booking.py:308-333) acepta solo 2, opcion 2, horario 2 o el label exacto del slot. Rechaza «la 2», «la segunda» y «9 y media» pelado.
>
> Lo que además hay que resolver ahí:
> - «a las 9:30» no selecciona: reconstruye la ventana y, si devuelve la misma página, _unchanged_offer (:239-249) la declara inválida y gasta el único intento.
> - La oferta duplicada: el preview lista las horas y después booking_offer lista los mismos tres cupos con numeración (mensaje 871 de tu conversación).
> - El lazo que dejé abierto: responder al preview con «el sábado en la mañana» se rutea a research, porque asks_about_schedule lo lee como consulta de horario.
>
> Decisión de producto que necesitás tomar: cuánta libertad acepta el parser. Mi recomendación es aceptar las formas naturales que nombraste —«sí, a las 9:30», «la segunda», «el sábado a las 9 y media»— resolviéndolas contra la lista ofrecida, y dejar el número como atajo, no como obligación.

L2 (measured state, read-only, before any edit):
- `booking._resolve` (`app/chat/nodes/booking.py:308-318`) matches only `[opcion|horario] N` and the
  three exact spellings of `_accepted_slot_spellings` (`:321-331`). A clock in prose is therefore not
  a selection, and `resolve_window` (`app/chat/slot_window.py:248`) takes the turn instead: it returns
  `SlotWindow(desde=09:30)`, `booking` rebuilds with `attempts+1` (`booking.py:422`), and
  `_new_offer`'s `unchanged_against` comparison (`:236-238`) turns the same page into
  `_invalid_offer` (`:427`, `:254-269`, `MAX_INVALID_REPLIES = 1`).
- `resolve_window` already reads franjas (`_MORNING`/`_AFTERNOON`/`_MADRUGADA`, `slot_window.py:93-104`)
  and hour floors (`_HOUR`, `:115-124`, `_LATER` `:125`), so the vocabulary for a spoken hour exists in
  the module; what does not exist is an exact clock ("9 y media", "9:30" as a *point*, not a floor).
- The two lists come from two independent formatters: `configured_answers.availability_reply` renders
  `availability_preview_day` with `f"{slot_time:%H:%M}"` (`:644-651`), while `booking._options`
  renders `slot_label` with numbering (`booking.py:90-96`, `booking_offer` at
  `app/services/settings.py:131-136`). `availability_reply` persists nothing, so the offer the
  customer answers is always a fresh one built by `booking`.
- `asks_about_schedule` lives in `app/chat/nodes/respond.py:105` and feeds `_is_question`
  (`orchestrate.py:266`); `day_selection` is checked before `question` (`orchestrate.py:~331` vs
  `:184`), and `_after_handoff_gate` sends every turn with `_booking_offer` straight to `booking`
  (`graph.py:216`). S4's exact hop is therefore unproven statically and is measured with a RED test
  before any routing change (T4).
- `booking`'s node edges are `summary | handoff | END` only (`graph.py:400`), so the node cannot hand a
  turn back to `respond`; any fallback that keeps a turn in the normal flow has to happen at the
  router, not inside the node.

L3 (constraints):
- One authority per rule, reused not re-implemented: the day vocabulary and the folding stay in
  `slot_window`/`booking._fold`; the offered page stays `offer["slots"]`; the no-coverage answer stays
  `coverage_out_of_area`.
- A preview may only become answerable in a way that cannot create an appointment before capture is
  complete: `_missing_fields` (`capture.py:318`) with the configured `orden` (`get_conduct`) is the
  authority for "nothing left to ask", never a new flag.
- A new reply key, if a new sentence is needed, goes to `REPLY_TEXT_DEFAULTS` with its placeholders in
  `REPLY_TEXT_SLOTS`; `tests/unit/test_reply_texts.py` pins both catalogs and is updated in the same
  commit.
- The lists block E's S3 froze for a covered commune are not reworded here; S5 keeps them byte for byte.

L4 (measured reproduction, before the fix): the handoff's S4 diagnosis does not reproduce as
written. Driving the graph with a complete capture and a Saturday preview gave:
- `¿Tienen hora el sábado?` → `Para el sábado 5 tengo a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?`
- `el sábado en la mañana` → `Tengo estos horarios disponibles … 1. Sábado 05/12 a las 09:00 …` — the
  same three hours, printed again, now numbered (this is production message 871);
- `9:30` → a *third* list, `1. 09:30 / 2. 10:00 / 3. 10:30`, instead of a booking.
No turn reached `research` in any shape, complete capture or mid-capture: with `day_selection` before
`question` (`orchestrate.py:331` vs `:184`) and `graph.py:216` routing an open offer straight to
`booking`, the loop the owner remembered is a **re-listing**, not a research answer. S4 is therefore
satisfied by making the refinement continue the offer, and no routing change was made.
Mid-capture the same refinement reads `Disculpa, no te entendí bien … ¿Qué días y horarios te
acomodan?`: that is `capture` refusing a franja-only answer to its availability question, a separate
defect left out of this block (recorded here, not silently fixed).

L5 (implementation, S1/S2): `spoken_clock` and `ordinal_position` are pure functions in
`app/chat/slot_window.py`, the module that already owns day and franja vocabulary. `_resolve` tries,
in this order: the number (now also `la 2` / `el 2`), the ordinal word, the exact slot spellings, and
the clock filtered by the day the message names. A clock the page does not hold returns `None`, so the
existing window path keeps "11:45" from booking the nearest slot.
One correction during implementation: `spoken_clock("después de las 17 hrs")` read 17:00 and booked
the slot `test_hour_request_includes_exact_floor_and_excludes_earlier_slots` expects to be widened
from. A floor or an approximation (`después de`, `desde`, `a partir de`, `cerca de`, `más tarde`) is
not the chosen hour, so `spoken_clock` refuses those and `resolve_window` keeps them.

L6 (implementation, S3): the preview records the page it printed in
`captured["_booking_preview"]` — a note with a TTL, **not** an offer. `_new_offer` compares its page
to that note and, when they are the same page, answers with `booking_pick_offered` instead of
re-listing. The note deliberately does not create `_booking_offer`: `graph.py:216` sends every turn
that carries `_booking_offer` to the booking node, so a preview that persisted a real offer would
swallow the next unrelated turn and could book before capture is complete. The note is consumed when
used, so the pick prompt happens once per preview and the single clarification stays intact.

L7 (self-review of the diff): one duplication was removed before committing — the first draft added a
third weekday-name table; `_names_the_slot_day` now reads the weekday from `slot_label`, the formatter
the offer already prints with. `_CLOCK_LED_IN` lost the floor lead-ins once `spoken_clock` refused
them, so no dead vocabulary remains.

L8 (closure checks): `bash scripts/test.sh focused tests/unit/test_slot_window.py tests/unit/test_reply_texts.py`
→ green; `tests/integration/test_chat_booking.py`, `test_chat_cobertura_preview.py`,
`test_saturday_day_continuity.py`, `test_chat_capture.py` plus `tests/unit` → green; `scripts/test.sh shape`
→ no shape surface touched (the full run is still taken at closure on its own merits).

L9 (closure evidence, 2026-12-03): `bash scripts/test.sh full` → exit 0, `[100%]`, no `FAILED` / `ERROR`
(13m on this machine, one suite at a time in this worktree). Work unit committed as `50e06e361`
`feat(chat): read the hour the customer speaks and stop re-listing the offer`, which holds T1-T4:
`app/chat/slot_window.py`, `app/chat/nodes/booking.py`, `app/chat/nodes/configured_answers.py`,
`app/services/settings.py` and the tests of both layers.
Risk: none — the parser only answers where an offer is already open, the preview note grants no
booking authority, and no shape surface, migration or stored contract changes.

L10 (slice size, 2026-12-03): the published branch carries 616 authored changed lines, past the ~400
guidance. The boundary is deliberate and stated for the reviewer: 50e06e361 is one behaviour —
"the hour the customer speaks selects, and the hours already listed are not listed again" — and the
two halves cannot be reviewed apart, because the preview note is only reachable through the parser and
the parser's end-to-end proof is preview → refinement → hour. Test lines are ~230 of the 616; the
production change is ~300 lines across four modules.

L11 (independent verification, 2026-12-03 — two blockers introduced by this branch, both fixed):
- **Any sentence with a clock booked.** With an offer open, `no puedo, tengo turno a las 9 y 30`,
  `¿cuánto sale a las 9:30?`, `Calle 9 y 30`, `el calefont hace un ruido raro a las 9:30` and
  `no me sirve, vivo en calle 9 y 30` all booked 09:30 on the candidate build; on `05b0ba7f2` none of
  them did. The last one also defeated S3 (agenda-preferencia): the phrase the offer owns became a
  booking. Fix: `choice_clock` — a message chooses an hour only when choosing is all it does, with a
  closed vocabulary for what may surround a choice (politeness, the act of choosing, day/franja, the
  clock's own words) and a question mark vetoing it. Booking is what the customer cannot take back, so
  the safer default is the offer left open.
- **A clock for another day booked the day on screen.** With a Saturday-only page, `el lunes a las
  9:30` booked Saturday, because the day filter ran only when two slots shared the clock. Fix: a day
  the message names must match the slot's date, and a day no slot matches selects nothing.
- Verified edges now pinned: `9 y 65` / `9 y 90` / `13.75` used to roll into the next hour; a spoken
  minute is 0-59 or nothing. `primera opción` / `segunda opcion` now parse (the noun after the ordinal).
- Verifier probes promoted to committed tests: the five non-choosing sentences, the other-day clock,
  the mid-capture preview that must not book, the four unusable-note shapes, the note consumed once,
  the clock-minute and ordinal-noun unit tests.
- The verifier also confirmed what S3 promised: the preview note never creates `_booking_offer`, a
  stale or malformed note changes nothing, the note is consumed exactly once, and pagination plus the
  single clarification are unchanged.
- Boundary kept, not fixed: mid-capture (`_pending` set) `capture` rewrites `captured_data` from its own
  dict and the preview note is lost, so that branch falls back to the old re-listing. Baseline had the
  duplication there too; this is not a regression, and closing it would mean changing who owns the
  conversation's `captured_data`.
