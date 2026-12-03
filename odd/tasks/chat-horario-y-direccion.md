# chat-horario-y-direccion

Branch `odd/chat-horario-y-direccion`, worktree `../lumat-agent-odd-chat-horario-y-direccion`.
Origin: read-only review of production conversations 53 and 54 (customer Stefan, 2026-12-02). Block B of that review: the availability turn and the unverified address.
Out of scope: the numbered booking offer and its parser (block C) and the WhatsApp pin itself (block D).

## Specs

S1 — **The availability preview is the turn's answer, and it is one message.** When the customer names a day or franja, the reply states the real hours and asks which one they want; the capture does not speak in that turn. The owner chose this shape and its exact text:

```
bot: Para el sábado 5 tengo a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?
(la captura espera; no pide el correo en el mismo turno)
```

Observed today (conversation 54, messages 862-863, identical timestamp):

```
862  El sábado 5 tengo estas horas libres: a las 09:00, 09:30 y 10:00. Si te sirve alguna, te tomo los datos y te reservo.
863  Anoté sábado en la mañana como preferencia; la visita la confirmamos al coordinar, todavía no queda agendada. ¿Cuál es tu correo electrónico?
```

Two defects in those three lines: two outbound messages in one turn, and a contradiction inside it — 862 promises to book, 863 says the visit is not booked yet, and afterwards the bot booked on its own. Owner's words: «Y al ser dos mensajes es mucha información... Debería ser solo uno».

S2 — **A rejected address says why, and keeps offering the pin.** When the address cannot be validated, the re-ask names the reason and repeats the pin offer. The owner chose this shape and its exact text:

```
bot: No pude validar esa dirección: el número 01 no aparece en Av Las Condes. ¿Me la repites? O si te es más fácil, mándame el pin de WhatsApp.
```

Observed today (conversation 54, message 869): «¿Cuál es tu dirección o, si te es más fácil, puedes enviarme tu ubicación con el pin de WhatsApp?» — the customer had just given an address and `_asked.address` was already 2. Owner's words: «volver a preguntar cuál es tu dirección si la persona ya le dio la dirección es insistente y no explica por qué la insistencia... Debería explicar siempre por qué insiste».

The pin offer stays even though the pin does not work yet (owner decision: it is fixed in block D, not here).

## Tasks

- T1 — `app/services/settings.py` (`REPLY_TEXT_DEFAULTS`: `availability_preview_day`, and the sibling preview texts that end with a full stop) plus the tests that pin the old wording. S1. Inline/delegated. Commit: `fix(chat): make the availability preview the turn's answer`.
- T2 — `app/services/settings.py` (two new reply texts) and `app/chat/nodes/capture.py` (carry the validation reason into the re-ask). S2. Inline/delegated. Commit: `fix(chat): explain why an address could not be validated`.

## Log

L1 (owner's words and decisions, verbatim):

> ok continua con bloque B. pero antes de comenzar explicame que tiene el bloque B

First decision — «¿Qué forma debe tener el turno en que el cliente dice «el sábado en la mañana»?» → **«El preview ES la oferta: un mensaje y nada más»**, with the preview:

> bot: Para el sábado 5 tengo a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?
> (la captura espera; no pide el correo en el mismo turno)

Second decision — «¿Qué hacemos con el mensaje de dirección no verificada?» → **«Motivo + pin, y el pin se arregla después»**, with the preview:

> bot: No pude validar esa dirección: el número 01 no aparece en Av Las Condes. ¿Me la repites? O si te es más fácil, mándame el pin de WhatsApp.

L2 (measured root causes, read-only review 2026-12-02):
- S1: `availability_reply` (`app/chat/nodes/configured_answers.py:512-604`) renders a real preview from `open_slots_for_assignment(..., limit=3)` for the named window, with `REPLY_TEXT_DEFAULTS["availability_preview_day"]` (`app/services/settings.py:115-118`), whose wording ends with a full stop. `_after_research_triage` (`app/chat/graph.py:253-271`) resumes capture unless the last reply ends with `?`, so `capture` appended its acknowledgement (`capture.py:1141-1175`) and the next field question in the same turn; both replies persist together (`graph.py:385-400`).
- S2: `_validate_address_candidate` (`app/chat/nodes/capture.py:596-656`) drops the candidate and re-asks through `_reask_pending`, whose `_address_reask_question` (`capture.py:888-895`) re-emits the configured question with the pin sentence hardcoded, discarding `outcome.state` and `outcome.reason`. `app/services/address_validation.py:120-131` returns reasons `unparseable`, `commune_not_covered`, `street_not_found`, `street_has_no_numbering`, `street_fuzzy_match`, `number_outside_ranges`, `number_in_range`, and no reply reads them.

L3 (constraints):
- The single-message rule already has a mechanism: `_after_research_triage` does not resume when the reply ends with `?` (S13). S1 is therefore mainly copy — the preview must ask — plus the tests that pin the old wording. Do not add a second mechanism.
- `get_reply_texts` merges the stored `reply.texts` over `REPLY_TEXT_DEFAULTS` (`settings.py:1259-1268`), and production's stored JSON does not carry the `availability_preview*` keys, so a default change takes effect on deploy. Every new key must be added to `REPLY_TEXT_DEFAULTS` or `validate_reply_texts` rejects it (`settings.py:1239-1256`).
- The sibling preview texts (`availability_preview`, `availability_preview_day_none`) end with a full stop for the same reason and carry the same double-message defect; S1 covers them and the tests must pin the new shape.
- The numbered booking offer (`booking_offer`, `manage_slots_offer`) keeps its current wording and parser: that is block C.
- The pin offer stays; it does not work yet (`ingest` drops `location` coordinates and the panel renders an empty bubble). Block D.

L4 (2026-12-02, the first `full` round): five integration tests failed, all of them pinning the old wording (`test_chat_capture`, `test_configured_answers_availability`, two cases in `test_saturday_day_continuity`). Updating them exposed a real regression introduced by T1, not a stale test: the S4 case asserts that the day named inside a question stays on record as a preference, and it does — because `capture` ran. Once the preview became the turn's answer, the graph ended before `capture`, so `conversations.captured_data` no longer received `availability`. The preference was silently lost.

L5 (fix): the graph edge still ends the turn (S13 is unchanged: no second question), but it now persists what the turn extracted and its pending batch first, through `keep_extracted_and_batch` (app/chat/nodes/capture.py), which runs the normal `_ask_next` for its bookkeeping and drops the reply. `test_chat_capture` now pins the three facts that matter: one outbound message, the preference stored, and the pending field asked on the next turn instead of in the same one.

L6 (boundary found, not fixed here): when the customer answers the preview with a day ("el sábado en la mañana"), `orchestrate` reads it as a schedule question and goes back to research. That is slot selection, block C's scope (`_resolve` in `booking.py`), so it stays out of this branch.

L7 (closure checks): `bash scripts/test.sh quick` exit 0; `bash scripts/test.sh focused tests/integration/test_chat_capture.py tests/integration/test_configured_answers_availability.py tests/integration/test_saturday_day_continuity.py` exit 0 (71 passed); `bash scripts/test.sh full` exit 0, `[100%]`, no `FAILED`/`ERROR`. A first `full` attempt failed because the parent ran it while an independent verifier was running the suite in the same worktree — the documented TRUNCATE collision, not a code failure; the verifier was cancelled and the suite re-run alone.

L8 (2026-12-02, independent verification round 1): the verifier reproduced two defects the parent introduced in `14bb1d19d`, plus one text deviation.
- F1: `keep_extracted_and_batch` ran the whole `_ask_next`, which charged `_asked[field]` for a reply it then discarded. One preview turn moved `_asked` from `{"failure": 1}` to `{"failure": 2}`, so the next "ok" produced the `campo_sin_respuesta` handoff although the question had been shown once.
- F2: the same helper was called from a routing edge, so derivations raised inside `_ask_next` (`COVERAGE_DERIVATION` out of coverage, `_exhausted`, `_offer_stored_contact`) had nowhere to go. With `comuna = Maipú` the customer read only the preview and never the advisor message.
- F3: the motive shipped generic («esa calle») while the owner's text names the street («Av Las Condes»); `AddressValidationResult.street_name` was available and unused.

L9 (fix, T3): the persistence moved out of the edge into a real graph node. `ConversationState.capture_silent` (`app/chat/state.py:256`), a `capture_silent` node registered in `build_graph` and routed by `_route_after_research_triage` (`app/chat/graph.py:281-297`), and the capture node suppresses only what it does not send: `_asked` is untouched, `_pending` still stores the batch, and derivations, handoffs and the stored-contact offer are delivered because a node's result is applied. `_after_research_triage` keeps its `END` contract for its direct callers. The address motive now uses the validator's street name and the number parsed from the candidate.

L10 (closure checks, round 3): `bash scripts/test.sh focused tests/integration/test_chat_horario_silent_turn.py tests/unit/test_capture_address_phrasing.py tests/integration/test_chat_capture.py tests/integration/test_saturday_day_continuity.py tests/integration/test_capture_address_validation.py` exit 0 (92 passed); `bash scripts/test.sh quick` exit 0; `bash scripts/test.sh full` exit 0, `[100%]`, no `FAILED`/`ERROR`. The three cases the verifier called blockers are now pinned tests in the new `tests/integration/test_chat_horario_silent_turn.py`.

L11 (2026-12-02, delivery shape): the branch is 909 authored lines across 15 files, past the ~400-line review slice. Owner decision: one PR with `size:exception` and the reason recorded, instead of chained PRs — S1 and S2 share `app/chat/nodes/capture.py` and most of the test files, so a split would need hunk surgery on a commit that mixes the silent-turn fix with the address motive, plus splitting a test file, for reviews of ~600 and ~300 lines. The owner accepted the heavier single review instead.

L12 (known, not fixed): on a commune without coverage the customer reads the availability preview and then the coverage handoff — two messages, both meaningful (the second is not a capture question, so it does not reproduce the S1 defect). The ordering is pre-existing; checking coverage before the preview is a product decision left open.
