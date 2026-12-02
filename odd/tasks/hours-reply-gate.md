# hours-reply-gate — the hours answer stops firing on a statement

Feature: `hours-reply-gate` · branch `odd/hours-reply-gate` · worktree
`../lumat-agent-odd-hours-reply-gate` · doc read until `## Log`.

## Specs

- **S1** — A turn that only tells how long the failure lasts receives no hours
  sentence. Measured in production, conversation 52 (2026-12-01 13:53:16 UTC):
  inbound 820 «Dejo de encender hace un par de días» was answered with outbound
  821 «Las visitas se agendan según la disponibilidad de los técnicos.»
  `hours_reply` must return `None` for that text, and so must
  `configuration_reply`, which consults it last.
- **S2** — A question that names a day keeps the configured week:
  «¿hasta qué hora abren el sábado?» → the week/window sentence.
- **S3** — A statement that carries a business-hours word still answers:
  «necesito saber el horario» → the week/window sentence.
- **S4** — The questions already pinned keep their answers: «¿qué días atienden?»
  and «¿cuál es el horario?» name the configured week; an empty window answers
  `None`; a place question («¿atienden en Providencia?») is not an hours answer.
- **S5** — Another measured duration statement, «hace dos horas que no calienta»,
  receives no hours sentence either.

## Tasks

- T1 (S1, S5) RED: unit tests for both statements in `tests/unit/test_configured_answers.py`, commit `fix(chat): stop answering the hours policy to a statement`
- T2 (S2, S3, S4) GREEN: gate `hours_reply` and keep the pinned questions green, same commit
- T3 S4: `bash scripts/test.sh quick` plus the focused file; `full` at closure

## Log

- **L1** — «si vamos a arreglar ambos. arranca por el 1»
- **L2** — Diagnosis (read-only production review, 2026-12-02): `hours_reply`
  matches `_HOURS_TERMS` without requiring the turn to ask. `_HOURS_TERMS` holds
  the bare `dia`/`dias`/`hora`/`horas`, so «hace un par de días» claims the turn.
  Verified inside the deployed image: `_words("Dejo de encender hace un par de
  días") & _HOURS_TERMS` → `{'dias'}`, and the configured 24/7 placeholder
  (`days [1..7]`, `00:00–23:59`) resolves to `_NO_RESTRICTION_REPLY`.
  `odd/tasks/saturday-day-continuity.md` L10 already split `_HOURS_VOCABULARY`
  for `availability_reply`; `hours_reply` kept the wide match and was never
  gated.
- **L3** — Decision: the gate answers when the turn asks (question mark, `¿`, or
  an asking verb) **or** when it states a business-hours word
  (`_HOURS_VOCABULARY`). A bare day/hour word inside a statement no longer
  claims the turn; the turn falls through to capture/booking, which is where it
  belongs.
