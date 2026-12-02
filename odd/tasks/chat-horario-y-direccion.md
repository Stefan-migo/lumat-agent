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
