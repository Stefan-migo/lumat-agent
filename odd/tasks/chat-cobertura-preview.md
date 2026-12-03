# chat-cobertura-preview

Branch `odd/chat-cobertura-preview`, worktree `../lumat-agent-odd-chat-cobertura-preview`.
Origin: the advisory the independent verifier left at the end of block B (`odd/tasks/chat-horario-y-direccion.md`, L12). Block E of the review of production conversations 53 and 54.
Out of scope: the numeric slot selection (block C) and the WhatsApp pin (block D).

## Specs

S1 — **Never offer hours to a commune we do not serve.** When the customer's commune is known — captured in the conversation or stored on the customer record — and that commune has no coverage, the availability preview does not list slots. The reply is the coverage explanation that already exists, so the customer never reads an offer the business will deny one message later.

Measured (independent verification, 2026-12-02): `configuration_reply` already evaluates `coverage_reply` before `availability_reply` (`app/chat/nodes/configured_answers.py:636-651`), but `coverage_reply` answers only turns that *name a place*. `availability_reply` never reads the known commune, so a customer in Maipú reads `Para el sábado 5 tengo a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?` and then `Todavía no tenemos visitas técnicas en Maipú …`.

S2 — **With an unknown commune, answer the day and ask the commune.** When the commune is not known and the customer asks about days or hours, the reply states what is true about the schedule — only when the configured schedule actually serves that day — and asks for the commune before listing slots. Owner's words:

> si la comuna no es conocida aún, es un cliente nuevo y no se conoce ese dato de comuna. Y consulta, por ejemplo, atiende los días sábados o realizan visitas los días sábados, la pregunta más o la respuesta más correcta es sí, atendemos los sábados, pero necesito saber tu comuna para saber si tenemos cobertura dentro del lugar donde estás o algo así. rephrasea con algo más estético.

S3 — **A known commune with coverage keeps the preview exactly as it is today.** S1 and S2 must not change the answer for a customer the business serves: same preview, same wording, same order.

## Tasks

- T1 — `app/chat/nodes/configured_answers.py` (`availability_reply`) plus the reply texts in `app/services/settings.py`. S1-S3. Commit: `fix(chat): never preview hours for a commune without coverage`.
- T2 — tests that pin the three branches, including the schedule condition of S2. S1-S3. Same commit.

## Log

L1 (owner's decision, verbatim):

> Ok, aquí hay dos casos efectivamente, si la comuna ya es conocida y no hay cobertura para esa comuna, entonces se le vuelve a decir, bueno, en tu comuna no tenemos cobertura. Se da esa explicación. Ahora, si la comuna no es conocida aún, es un cliente nuevo y no se conoce ese dato de comuna. Y consulta, por ejemplo, atiende los días sábados o realizan visitas los días sábados, la pregunta más o la respuesta más correcta es sí, atendemos los sábados, pero necesito saber tu comuna para saber si tenemos cobertura dentro del lugar donde estás o algo así. rephrasea con algo más estético.

Then, asked whether to reorder the flow to ask the commune first, the parent answered no: the guarantee is "do not offer what you will deny", which the reply can enforce without adding a step to every conversation or moving the corpus order. The owner chose the surgical shape over reordering and over measuring first.

L2 (measured state, read-only): `configuration_reply` precedence is `duration_reply → coverage_reply → appointment_status_reply → availability_reply → hours_reply`. `coverage_reply` (`app/chat/nodes/configured_answers.py:304-340`) fires only on a named place plus `_PLACE_TERMS`, or on `_COVERAGE_TERMS`; it never consults the stored commune. `availability_reply` (`:512-604`) renders slots from `open_slots_for_assignment` with no coverage input. Coverage is only consulted in `capture._ask_next` (`app/chat/nodes/capture.py:1310-1316`), once the commune is captured, through `_derive(captured, COVERAGE_DERIVATION)`.

L3 (constraints):
- The commune can be known from `state.captured["comuna"]` or from the customer record (`Customer.comuna`, `app/models.py`), because a returning customer already has it. Read the same normalization `coverage_reply` uses (`_fold`, `_mentions`, `get_coverage_communes`) instead of writing a second comparison.
- S2 may only affirm the day when the configured schedule serves it; otherwise `hours_reply` owns the answer. `_schedule_closes_day` and the configured week are the authority, not a guess.
- Both new texts are panel-editable keys in `REPLY_TEXT_DEFAULTS` with their placeholders declared in `REPLY_TEXT_SLOTS`; `tests/unit/test_reply_texts.py` pins the catalog and the closed placeholder vocabulary and must be updated.
- S1's reply is the existing coverage explanation (`reply_texts["coverage_out_of_area"]`, as `coverage_reply` renders it), not a new sentence: one cause, one wording.
- The preview already owns the turn when it answers (`availability_reply` returns a string, `configuration_reply` returns it), so no routing change is expected; if a routing change turns out to be needed, it must be stated in the report.
- Known boundary, accepted: after S2 asks for the commune and the customer answers it, the flow continues in capture — the customer may have to name the day again. This block does not redesign that; it only stops the contradiction. A test must pin that the next schedule turn offers hours once coverage is known and the commune is covered.

L4 (2026-12-02, implementation): the gate sits in `availability_reply` right after the turn is recognised as an availability question and before `open_slots_for_assignment`, because the slots are irrelevant once they cannot be offered. Two corrections were made to the delegated output:
- the day text shipped as «Sí, atendemos el <el sábado 05/12>» — the template carried its own article and `window_label` already renders one; the template lost the article;
- the day-open decision was re-implemented with `_covers_every_hour` plus a weekday scan, duplicating `_schedule_closes_day`. `_schedule_closes_day` is the only authority now.

L5 (2026-12-02, one comparison): the commune check now uses `comuna_cubierta` (`app/services/settings.py:814`), the project's existing folded comparison, instead of a second hand-rolled `_mentions(_fold(...))`. An empty coverage configuration means no restriction (the guard `coverage_reply` already applies), so an operator who clears the list cannot make the bot refuse everyone.

L6 (2026-12-02, eleventh-hour blast radius): the first `full` failed with 11 tests, all driving a schedule question from a conversation whose commune is unknown — `test_chat_capture::test_s4_...` and ten cases in `test_saturday_day_continuity`. The new rule answers «¿En qué comuna estás?» there, which is the intended S2 behaviour, so the fixtures were corrected to seed a covered commune (`Ñuñoa`) and nothing else: no assertion was weakened and no case removed. The closed-day cases still expect the configured hours, never «sí, atendemos».

L7 (2026-12-02, closure checks): `bash scripts/test.sh focused` on the new file plus `test_chat_capture` and `test_saturday_day_continuity` → green (68); `bash scripts/test.sh quick` → exit 0; `bash scripts/test.sh full` → exit 0, `[100%]`, no `FAILED`/`ERROR`.

L8 (2026-12-02, independent verification): the verifier reproduced two blockers, both introduced by this branch.
- D1: `capture` stores `"unknown"` as the sentinel of a skipped answer (`app/chat/nodes/capture.py:862`), and the gate read it as a real commune — the customer read «No tenemos cobertura habitual en unknown», an internal token plus a coverage claim about a commune nobody gave. The sentinel is now excluded, the same way `capture` excludes it.
- D2: `window_label` returns a franja or an hour floor when the window carries no day («la tarde», «el sábado 05/12 a partir de las 17:00»), and `_schedule_closes_day` cannot answer for those, so the gate affirmed «Sí, atendemos la tarde» (ungrammatical, the same defect as the earlier «atendemos el el sábado») and «Sí, atendemos el sábado 05/12 a partir de las 17:00» against a 09:00-12:00 week. The affirmation is now limited to a window that is only a day; a franja or an hour floor asks for the commune without affirming anything.

L9 (blast radius, measured base against candidate): seven of eight turn shapes improve or stay identical — the first-contact «¿Atienden el sábado?», «¿Realizan visitas los sábados?», «¿Qué días tienen disponibles?», «necesito agendar una visita», «¿Tienen hora disponible para reservar?» and the mid-capture question turn now answer «Sí, atendemos el sábado 05/12 … ¿en qué comuna estás?» instead of offering slots they might deny; «¿Cuándo tienen hora?» is unchanged. The covered-commune preview is byte-identical to the base build across seven turns. The eighth shape was the franja defect D2.

L10 (known, not fixed): the gate does not consult `_customer_kb_mentions_place`, which `coverage_reply` uses to let a customer KB document answer for a place. Not reproduced with a KB fixture, and adding it would widen this block's scope; recorded so the next reader knows it is a gap and not an oversight.

L11 (closure checks, round 3): `bash scripts/test.sh focused tests/integration/test_chat_cobertura_preview.py` → 9 passed; `bash scripts/test.sh quick` → exit 0; `bash scripts/test.sh full` → exit 0, `[100%]`, no `FAILED`/`ERROR`. The three verifier probes for D1, D2 and the hour floor are committed as tests.
