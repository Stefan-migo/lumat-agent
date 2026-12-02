# summary-booked-visit — the stored summary states the visit the agenda holds

Feature: `summary-booked-visit` · branch `odd/summary-booked-visit` · worktree
`../lumat-agent-odd-summary-booked-visit` · doc read until `## Log`.

## Specs

- **S1** — After a visit is booked, the summary stored on the conversation and on
  the case names it. Measured in production, conversation 52 (2026-12-01):
  appointment 25 is `booked` for «Sábado 05/12 a las 10:00 con Max Escanilla»,
  while both stored summaries read «Siguiente paso: confirmar la coordinación de
  la visita con el cliente (**aún no agendada**)».
- **S2** — The summary prompt context carries the booked visit, already rendered
  for a person to read, and a stated empty form when no visit is booked. The
  model must never have to infer the visit from `captured_data`.
- **S3** — The fact is read from the agenda rows the booking wrote
  (`appointments.status == booked`, `starts_at > now`, that conversation's
  customer), never from `captured_data["availability"]`.
- **S4** — `generate_summary` is shared with the handoff/escalation path: a
  conversation with no booked visit keeps working and renders the empty form.
- **S5** — The visit renders in the customer's local time and names the
  technician, with «por asignar» when nobody is assigned — the same wording
  `appointment_status_reply` uses, reusing `when_label`.

## Tasks

- T1 (S2, S4) RED: unit test of the summary context — a booked visit is
  rendered, none renders the empty form. Commit `fix(chat): name the booked visit in the conversation summary`
- T2 (S1, S3, S5) GREEN: read the agenda in `_summary_context`, add the prompt
  slot in `agent/prompts/summary.md`, same commit
- T3 (S1) `bash scripts/test.sh quick` plus the focused unit file
- T4 `bash scripts/test.sh full` is **mandatory**: `agent/prompts/*` is a shape
  surface, so `scripts/test.sh shape` must exit 3 for this diff
- T5 CHANGELOG entry under `## [Unreleased]`

## Log

- **L1** — «si vamos a arreglar ambos. arranca por el 1», and the owner chose a
  separate worktree for this feature.
- **L2** — Diagnosis (read-only production review, 2026-12-02): the summary is
  **not** stale. `app/chat/nodes/booking.py:489` returns `next_step: summary`
  after a successful booking, and message 832 carries the `cost_llm` row that
  proves `generate_summary` ran on that turn. The defect is the prompt:
  `agent/prompts/summary.md` renders only `{{case}}`, `{{captured}}` and
  `{{intent}}`, so the model wrote «aún no agendada» from the captured
  preference «sábado en la mañana».
- **L3** — Decision: the context reads the agenda instead of accepting the fact
  from the state, because `state.captured` holds a *preference* and a preference
  is not a booking. The rendering reuses `when_label` and the technician display
  already used by `appointment_status_reply`, so the two surfaces cannot drift.
- **L4** — Writer delivery and parent correction. The writer implemented T1-T2 and
  observed RED (`assert "Sábado 05/12 a las 10:00 con Max Escanilla" in rendered`),
  but `quick` stayed red on two consequences outside its edit surfaces and it used
  the customer-facing reply text `appointment_status_none` («No tienes visitas
  agendadas por ahora») as the empty form inside the *operator* prompt. Corrections
  by the parent: `_summary_context` takes the rendered visit as an argument (no
  session, no `dict` subclass, so it stays pure and unit-testable); the empty form
  is the internal `ninguna`; the fallback line is `Visita en la agenda:`; and
  `app/services/prompts.py`'s `prompts/summary.md` fallback plus the roundtrip
  expectation in `tests/unit/test_prompts.py` were updated — both are consequences
  of touching a shape surface, not new scope.
- **L5** — Verification: `focused tests/unit/test_summary_context.py tests/unit/test_prompts.py`
  green, `bash scripts/test.sh quick` exit 0, `bash scripts/test.sh shape` exit 3
  (`agent/prompts/summary.md`), so `full` is mandatory.
- **L6** — The first `full` was red on one test and it was a real defect of this
  change, not of the test: `tests/integration/test_handoff.py::test_empty_model_summary_is_persisted_as_fallback`
  expects «Solicitud registrada sin detalle del problema.» when there is nothing
  to state, and the fallback was appending «Visita en la agenda: ninguna.», leaving
  a summary with less information than the generic sentence. Fixed in the source:
  the fallback receives the visit only when one exists (`None` otherwise) and
  `ninguna` stays in the prompt's context, which is where it means something. The
  test was left untouched. Second `full`: exit 0, `[100%]`, no failure.
