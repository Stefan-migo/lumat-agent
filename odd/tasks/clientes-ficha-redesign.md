# ODD: clientes-ficha-redesign

Goal: bring the client ficha (`/panel/app/clients/<id>`) to the reference design
(`refs/Diseño Lumat/Clientes/ClientFicha.png`), removing the four-fold duplication of client data and
the broken desktop layout. Branch `odd/clientes-ficha-redesign`; worktree
`../lumat-agent-odd-clientes-ficha-redesign`.

## Specs

**S1 — Reference layout.** Left column (`1.7fr`): `Caso activo`, `Memoria del cliente`, `Notas`,
`Próximas visitas`. Right column (`1fr`): `Datos del cliente`, `Equipos`, `Historial del cliente`. The
current page has the columns inverted. Both columns are independent: no card is pinned to a shared grid
row, so no band of dead space may appear between the last card of one column and the next.

**S2 — Caso activo, as the reference draws it.** Eyebrow `CASO ACTIVO` with a status dot, `#<id>` and a
single overflow menu on the right; the case title is the service or motive in sentence case; the state
and priority chips sit under it; the narrative is ONE sentence. Below it, in two columns: `Responsable`
(avatar + name + chevron) and `Monto del servicio` (the value, or `Sin registrar` with a `Definir monto`
action), then `Editar caso` with a pencil. The card does not render the client identity and does not
render a `Datos capturados` table.

**S3 — One place for contact data.** `Datos del cliente` is the only surface showing phone, email and
address (each copyable), plus the divider and `Estado del cliente` / `Consentimiento`. It carries ONE
`Editar` with a pencil in its own header — not one edit affordance per row.

**S4 — Memoria as an extract.** The card keeps its count and `Ver todo →`. Each row is one line: an
eyebrow naming the source (`CONVERSACIÓN #<id>`), the short text, and a state chip. Markdown is
rendered through the existing `shared/Markdown.tsx`, never printed as raw text with literal `**`.

**S5 — Captured data is a difference, not a copy.** What the conversation captured surfaces only where
it differs from the ficha, naming the conversation it came from — the payload carries no per-field
capture timestamp (L10), so no date is invented — and an `Actualizar ficha` action writes the differing
values; identical values are not repeated. (The reference shows no captured table at all.)

**S6 — Single fields edit in place.** Responsable assigns from a dropdown in position; monto edits
inline with CLP; prioridad is a chip-dropdown; estado and consentimiento edit inside `Datos del
cliente`. Dialogs remain only for merge, archive and schedule flows. The backend already accepts
partial updates (`app/panel/api/routes/cases.py:43-46`), so a dialog for one field is UI cost only.

**S7 — One primary per surface.** The equipment card's action cluster (`Editar equipo`, `Confirmar
identificación`, `Vincular mención`) collapses to the reference's shape: one primary plus a menu. The
page has one primary action overall.

**S8 — Shared header.** The page renders through `PageFrame`: title = customer name, subtitle =
`Cliente desde <date>`, per `DESIGN_SYSTEM.md:394,398-399`. No hand-rolled identity block.

**S9 — Ledger and doc.** `odd/analysis/clientes/findings.md` is reconciled: the rows already shipped
(`clientes-011`, `-012`, `-014`, `-017`) are recorded as such, and `clientes-027` / `clientes-028`
(which asked for the dialogs the owner now rejects) are explicitly reversed with the reason. New rows
record the duplication, the dead gap and the raw-markdown memory. `DESIGN_SYSTEM.md` §client ficha is
amended in the same change as the layout.

**S10 — Each tab, as the reference draws it.** `ClientFichaTabCases.png`, `ClientFichaTabVisits.png` and
`ClientFichaTabConversaciones.png` are the authority; the tab strip keeps its four labels and the active
underline.

- *Casos:* the card `Casos del cliente` with the description `Caso activo e historial de atención.`,
  holding the S2 case panel; then a separate `Casos anteriores` card, full width under both columns, with
  the columns `Caso`, `Servicio`, `Prioridad`, `Estado`, `Responsable`, `Monto CLP`, `Acciones` and the
  footer `Mostrando 1 caso anterior`. The right column carries `Datos del cliente` alone.
- *Visitas:* `Próximas visitas` (`Visitas pendientes de este cliente.`) and `Historial de visitas`,
  both with the columns `Fecha y hora`, `Servicio`, `Estado`, `Acciones`; the date cell is the bold
  `28 sep 2026` line over a muted clock line, `Acciones` is `Reprogramar` with its calendar icon beside
  the row menu, and the history card closes with `Mostrando 1 visita del historial.`
- *Conversaciones:* `Conversaciones del cliente` with the columns `Conversación`, `Estado`, `Resumen`,
  `Creada`, `Acciones` — the state cell pairs the channel icon with its chip, and `Acciones` is
  `Abrir conversación` beside the row menu; then `Mensajes de la conversación #<id>`
  (`Historial de mensajes del hilo seleccionado.`) with the columns `Dirección`, `Tipo`, `Mensaje`,
  `Fecha`, the direction cell a chip carrying its arrow icon, and the footer `Mostrando 2 mensajes`.
- Every tab renders its loading, empty and error state, and every control in it is reachable by keyboard
  through the panel's focus ring.

**S11 — Times are 24-hour.** Every clock time on the ficha renders zero-padded 24-hour (`09:00`,
`13:00`), never `01:00 p. m.`, through one shared formatter; the summary's `Próximas visitas` card uses
the same one.

**S12 — The header carries the avatar.** The ficha header renders the client's initials in a circle
before the title, so `PageHeader` gains a leading adornment alongside the existing `titleAdornment`;
every existing consumer keeps today's rendering.

**S13 — The note row shows its date.** A note with a timestamp renders the panel's short date under its
author, and the story and Playwright fixtures carry a real `created_at` instead of `null` so that line is
actually exercised.

**S14 — The chip trigger belongs to the shared `Menu`.** `Menu` gains `trigger="chip"` with a
`.menu__trigger--chip` rule, and the priority chip uses it instead of composing `Badge` over the menu
grammar.

## Phases

**F0** — S9: reconcile the ledger, reverse `-027` / `-028`, record the new findings.
**F1** — S1, S2, S3, S4, S7, S8: layout and card composition to the reference, web only.
**F2** — S5: deduplication in origin. Touches `agent/prompts/*` (shape surface: full backend suite) and
must keep the parser tolerant to summaries already stored with the identity inside.
**F3** — S6: the whole in-place editing model and one status vocabulary.
**F4** — The remaining tabs (`Casos`, `Visitas`, `Conversaciones`) against `ClientFichaTabCases.png`,
`ClientFichaTabVisits.png`, `ClientFichaTabConversaciones.png`, plus loading, empty, error and keyboard
states. F4 also carries the consistency items F1 left measured: the visit time renders as `01:00 p. m.`
while the reference and the rest of the panel use 24-hour `13:00`; the header still has no avatar circle;
and `Ver todo` renders its arrow glyph awkwardly.

## Tasks

T1 — F0 — `odd/analysis/clientes/findings.md`: reconciliation section plus new rows. Commit C1.
T2 — F1 — `ClientFicha.tsx` / `ClientMemories.tsx` / `primitives.css` (`.client-ficha-*` selectors only)
plus their tests: two independent columns in the reference order; caso activo card per S2 (without the
captured table); `Datos del cliente` with a single `Editar`; memoria as an extract; equipment card
collapsed. Commit C2.
T3 — F1 — `web/DESIGN_SYSTEM.md` §client ficha amendment. Commit C3.
T4 — F2a — S5: `agent/prompts/summary.md` stops injecting the customer identity and the raw captured
dump; the frontend parser stays tolerant of the summaries already stored with them; the memory
serializer exposes `origin_thread_id` so the memoria eyebrow names its conversation. Commit C5.
T5 — F2b — S5: `Datos capturados` becomes the difference against the ficha, with its capture date and
an `Actualizar ficha` action that writes the differing values through the existing client PATCH.
Commit C6.
T6 — F3 (delivered) — S6: responsable assigned from a dropdown in position, inline CLP monto with
`Definir monto`, the priority chip-menu, client state and consent edited inside `Datos del cliente`, and
`priority` added to `CaseUpdateBody` with the audited `_set_priority` plus the AP-5 no-op guard.
Commits `626f896ca`, `600aeb2ff`, `c7b13434d`.
T7 — F4 — this document: S10–S14 and the F4 tasks. Commit C7.
T8 — F4a — S10 *Casos*: the tab's cards against the reference, its states, and its CSS
(`.client-ficha-*` selectors only) plus tests. Starts with the shared grid rows those three cards are
still pinned to. Commit C8.
T9 — F4b — S10 *Visitas* and S11: the two visit cards against the reference and one shared 24-hour
formatter, used by the summary's card too, plus tests. Commit C9.
T10 — F4c — S10 *Conversaciones*: the conversation list and the selected thread's messages against the
reference, plus tests. Commit C10.
T11 — F4d — S12: the leading header adornment in `PageHeader` and the ficha's initials circle, with the
existing consumers pinned unchanged. Commit C11.
T12 — F4e — S13: note fixtures with a real `created_at` in the story and the Playwright spec.
Commit C12.
T13 — F4f — S14: `Menu`'s chip trigger, its CSS rule, and the priority chip migrated onto it. Commit
C13.

## Log

**L1** — user, verbatim: «necesito trabajar en todo lo que es la utilización, perdón, el UI/UX del panel
del cliente, o sea la página, la ficha del cliente, perdón. Si bien no está del todo mal, tiene muchos
errores sobre todo en la versión desktop. […] hay que mejorar esa UI/UX. Todavía sigue medio primitivo.
¿Podrías ayudarme a llevarlo a una versión UI/UX user-friendly, fácil de manejar y que tenga la
consistencia? […] al editar, al asignar un responsable y apretar en el botón editar, se abre todo un
embrollo en vez de simplemente tener un dropdown button ahí y asignar a alguien directamente y de forma
dinámica y no tener que abrir una especie de modal para registrar al responsable o al monto de servicio.
[…] en el caso activo […] está el resumen de la conversación, están los datos del cliente, después
están los datos capturados. Y además una ficha del cliente con los datos. Entonces los datos se están
repitiendo tres veces. Es absurdo. Y además en la versión desktop está ese espacio entre los datos del
cliente y la memoria que rompe completamente el layout.»

**L2** — Decision: «El rediseño completo por fases» (F0→F4), one PR per phase.

**L3** — Evidence for the four-fold duplication: the case summary string is composed server-side with
the client identity inside it (`agent/prompts/summary.md`, `app/chat/nodes/summary.py:132`), the ficha
re-parses it (`ConversationSummary.tsx:19`), and the memo card prints the same `conversation.summary`
verbatim (`app/services/tukulpan.py:846-862` → `ClientMemories.tsx:85`).

**L4** — Evidence for the dead gap: `primitives.css:738-740` pins the data card to grid row 1 and starts
the left column in row 2 while the right column spans rows 1–2, so row 1 stretches and the leftover band
sits between `Datos del cliente` and `Memoria del cliente`.

**L5** — The reference contradicts two of the parent's first impressions and wins: it keeps client state
and consent inside `Datos del cliente` (not as header chips), and it has no captured-data table. The
specs above follow the reference.

**L6** — F1 delivered by a worker, reviewed by the parent against the reference screenshot. The two
columns now follow the reference and the dead band is gone: `primitives.css:738-740` pinning was removed
and both columns are independent. Accepted deviations, all recorded: the memoria eyebrow falls back to
`MEMO DEL CLIENTE` because `app/panel/api/serializers.py:641` does not expose `origin_thread_id` (a
one-line F2 change makes `CONVERSACIÓN #<id>` real); the page header has no avatar circle because
`PageHeader.titleAdornment` renders after the title; `Datos del cliente` keeps the customer-actions menu
beside `Editar` because state, consent, merge and archive have no home in the reference and capability
may not be removed. The Casos tab still pins its cards to shared rows — F4 scope, excluded on purpose
from the no-pinning contract test.

**L7** — F0+F1 landed as three commits on the branch: `c694ecd85` (ledger), `da3e61cf6` (layout and
cards + tests), `2c1214ebf` (design system and this doc). 581 authored lines since `origin/main`, past
one 400-line review slice, so the delivery shape is one PR for this phase and one more per phase, or a
single stacked PR read in three passes — the owner's call when publishing.

**L8** — F2a landed (`db5bea85b` backend contract, plus the frontend commit that follows). Verified by
the parent: focused backend trio 55 passed, the database-free T1 tier 100%, `vitest` 136 passed across
the four touched suites, `npm run build` green. `scripts/test.sh shape origin/main` exits 3, so the full
backend suite is mandatory at this phase's closure and only CI can run it here: this worktree has no
`.venv` and `infra/.env` is fenced off, so `infra/test-db.sh up` cannot be run locally.
Accepted and recorded: the summary no longer restates the customer's preferred availability (it arrived
through the captured dump); `compose_fallback_summary` still writes Equipo/Problema/Evidencia/
Disponibilidad when the model returns nothing, which F2b aligns; the `Mensajes` tab still prints the
stored summary verbatim through `plainSummary`, identity included, and moves to the shared helper in F2b.

**L9** — F2b landed on the same branch. `Datos capturados` is a difference view: name, email, phone,
comuna and address render only when they differ from the loaded customer (normalized comparison, phone by
digits), equipment and problem always render because they have no ficha counterpart, and one `Actualizar
ficha` writes exactly the differing update-capable fields through the existing client PATCH. A differing
phone is listed but not sent, because that route does not accept it; the block says where it changes.

**L10** — The payload carries no per-field capture timestamp: `captured` is a flat map of seven keys to
strings with no time (`app/services/customers.py:1019`, `app/services/captured_fields.py:1-46`), and the
case's own stamps are lifecycle events, not the capture moment. Each row therefore names its
conversation (`Conversación #<id>`), falling back to `Origen no registrado`. Inventing a date was
rejected.

**L11** — Parent review of the F2b screenshot found three defects the worker's tests did not cover, now
fixed and pinned: the parsed summary (`Motivo`, `Clasificación`, `Siguiente paso`) was rendering inside a
disclosure labelled only `Datos capturados en la conversación` — the label now says both; the emergency
chip was orphaned under the action footer instead of sitting with the state and priority chips; and the
one-sentence narrative started lowercase because it took the raw motive. The narrative fix was observed
RED (`expected 'el calefón…' to be 'El calefón…'`) before being restored green.

**L12** — F3 was cut short by a worker crash (`process cleanup unconfirmed`, capacity quarantined) after 143
turns, with the work left uncommitted in the tree. The parent verified and kept it rather than redoing it:
`tests/unit/test_case_update_priority.py` 6 passed, the ficha suite 101 passed, `npm run build` green, and
a rendered 1440 screenshot confirms the three controls in position — responsable as a dropdown with the
assignee and a chevron, `Sin registrar` with `Definir monto`, client state as a select and consent as a
two-state control, priority editable, no dialogs left for single fields, and every `plainSummary` call
routed through `withoutClientIdentity`.

**L13** — `priority` needed a backend change: `CaseUpdateBody` accepted `status`, `responsible_id` and
`amount` only, so the route gained `priority` with an audited `_set_priority`, following the handler's own
partial-update contract, plus a handler-level test proving a priority-only request leaves the other three
fields untouched.

**L14** — Visual defects the parent found in the rendered result, carried into the polish unit: the
`Estado del caso` / emergency / `Prioridad` cluster mixes a chip, another chip and a native select at
different heights; the reference draws the priority as a chip, so the control should be a chip-dropdown;
the notes row lost its date and renders a stray glyph under `operador`; and `Ver todo` renders its arrow as
an underscore-like glyph instead of a real arrow.

**L15** — Polish unit landed. The state cluster is now two captioned facts whose chips share one row,
one height (28 px) and one baseline, with the emergency chip inside the state's control row; the priority
chip-dropdown (already a `ChipMenu` since `626f896ca`, not a native select) keeps the chevron so it reads
as a control; `Ver todo` uses the Lucide `ArrowRight` through `Icon`; and the note row prints the panel's
short date under the author. Root cause of the "lost date": every fixture in the repo — story, Playwright
spec and unit fixture — sets the note `created_at` to `null`, and the API always sends it
(`app/panel/api/serializers.py:74-82`, non-null column), so the stray `—` was fixture debt; a null
timestamp now renders nothing. Measured at 1440: captions aligned, chips 28 px, no element crossing the
viewport; at 390 the cluster wraps to caption-plus-chips pairs with no overflow.

**L16** — Reported gap, not fixed here: `web/src/components/primitives/Menu.tsx` exposes only
`trigger: "label" | "icon"`, so a true `Menu` chip trigger needs `trigger="chip"` plus a
`.menu__trigger--chip` rule. The priority control reaches the same visual result with the shared `Badge`
over the panel's own menu grammar, which is what the existing tests pin. Worth a shared-primitive unit if
another surface needs a chip trigger.

**L17** — Owner's delivery decision for F4, verbatim: «Todo F4 en un worktree, commits por unidad».
Worktree `../lumat-agent-odd-clientes-ficha-f4` on `odd/clientes-ficha-f4`, one commit per task; whether
it ships as one PR or two is decided by the diff size at the end. The three tab references were read at
1440 and transcribed into S10 so a worker does not have to interpret them: the Casos tab keeps the case
panel beside `Datos del cliente` with `Casos anteriores` spanning both columns, both visit tables put a
bold date over a clock line with `Reprogramar` as the row action, and the conversations tab pairs the
channel icon with the state chip and gives the selected thread its own messages card.


**L18** — T8–T11 landed as `315f2b862` (410 authored lines): the three tabs to S10, S11 completed, and
S12. Verified by the parent on the rendered page at 1440 through the worktree's Storybook, one tab at a
time against its reference: `Casos del cliente` with its description and `Casos anteriores` across both
columns with the seven reference columns and `Mostrando 1 caso anterior`; `Reprogramar` plus the row menu
on the upcoming visits and the `Acciones` column on the history with `Mostrando 1 visita del historial.`;
the conversations list with the channel glyph and its chip, and the thread's own card with
`Dirección | Tipo | Mensaje | Fecha` and `Mostrando 2 mensajes`, rendered by intercepting the thread
request so the messages table was actually exercised. `npm run build` exit 0 and the whole `vitest` suite
125 files / 1592 tests green on the committed tree.

Two parent corrections over the worker's delivery, both against the reference: `Archivar` / `Desarchivar`
were a second visible button inside `Acciones`, so they moved into the row menu and the archived state
became a chip in `Estado` — one control per row, as the reference draws it; and the last twelve-hour path
on the ficha, the `Historial del cliente` dialog's visit `Fecha`, now formats through `messageWhen`, which
let `formatDateTime` and its `dateStyle/timeStyle: short` formatter go. S11 stays a test rather than a
fix for the visit cards, which already rendered 24-hour.

Accepted deviations, recorded: the conversation row's menu carries `Copiar enlace` (the reference draws
a menu with no items, and opening the thread is already the row button); `Estado` tones keep the panel's
own vocabulary (`Atención humana` neutral, `Saliente` neutral) instead of the reference's uniform green;
and the ficha now always requests `include_archived_cases=true`, so every read is a little heavier than
the previous opt-in call — the reference lists the archived cases without a control that hides them.

**L19** — T12 and T13 landed as `36b76db58`: both ficha note fixtures
carry a real `created_at` (story and Playwright), and `Menu` owns `trigger="chip"` with an optional
`BadgeTone`, styled through the badge's own `--badge-*` channel so no tone token is restated. The local
`ChipMenu` is gone; the priority control is the shared primitive with its tone, chevron, `Prioridad:
<value>` name, the check mark on the stored option and its pending-disabled state. `.menu__trigger--chip`
is the documented exception to the 40px control floor: a chip sits in a row of 28px chips.

The worker's first pass put a story-level note assertion inside `ClientFicha.test.tsx` by importing the
stories module, which the component ownership boundary rejects; the parent moved that assertion into
`ClientFicha.stories.test.tsx` and the boundary test is green again with the whole suite at 125 files /
1596 tests and `npm run build` exit 0. Rendered at 1440 the note row prints `11-09-26` under `operador`
and the priority chip reads as a chip with its chevron; at 390 every tab reports no horizontal overflow.

Recorded follow-ups, corrected in L21: the chip's menu was said to be labelled with the current value
rather than `Prioridad`, which is not what the browser computes; the Playwright viewport spec was said to
need a backend and to ride on CI, and both halves were wrong — it mocks `**/panel/api/**` and starts its
own dev server, and CI runs `npm ci`, `npm run build` and `npm test` only. The `Historial del cliente`
dialog's `Acciones`-free visit table keeps the panel's older row grammar, untouched on purpose.

**L20** — Slice boundary for publishing: `315f2b862` (T8–T11, 410 authored lines), `36b76db58`
(T12–T13) and the audit round (L21) are the three review slices, 1113 authored lines together on top of
the spec commit. One PR read in three passes, or stacked PRs — the owner's call when publishing; nothing
is pushed from here.

**L21** — Independent audit round over `b94ccde02`. Every finding was checked against the code before
anything was changed.

*Confirmed — amount.* `commitCaseAmount` closed the editor and kept no value of its own, and `refresh()`
had nothing to fall back on, so a successful `updateCaseAmount` followed by a rejected ficha read showed
the stored amount again with no message. RED observed first: stored 125000, save 250000, reload rejects →
the card read 125000 and rendered no feedback. Fixed with an `amountOverride` that survives a failed read
and is cleared by the next successful one, plus `LocalFeedback` moved out of the editor branch — it sat
inside the branch that closes on success, so the message had nowhere to render. A failed reload now says
`No pudimos actualizar la ficha` / `El monto se guardó.`; a rejected write keeps the editor open on the
typed value with `No pudimos guardar el caso`.

*Confirmed — priority, the analogous path.* `saveCasePriority` cleared `priorityOverride` in `finally`, so
a failed reload rewound the chip to the stored priority and reported the read failure as a rejected write.
Fixed with the `written` flag the responsible control already used: only a rejected write rewinds, a
failed reload keeps the saved chip and names the refresh. `refresh()` clears both overrides when a read
succeeds.

*Confirmed — legacy memory.* `ClientMemories` printed `contenido` verbatim, and the pre-F2a prompt
(`db5bea85b`'s parent) wrote `Cliente: <name> (telefono <phone>)` as the summary's first line, which the
memo stores, so every legacy memo re-printed the identity the ficha already owns. Fixed at presentation
only in `withoutStoredIdentity`: it drops the prompt's `Conversacion <id>, turno <n>` line and a
`Cliente:` clause only when that clause carries identity evidence (a phone, an email, a long digit run),
so an operational `Cliente: prefiere contacto por la tarde` survives. Nothing is migrated, rewritten or
deleted. Rendered proof at 1440 through the new `LegacyMemoState` story: the card reads `Intencion:
revisar el calefon / Clasificacion del caso: gasfiteria / Datos capturados: comuna Nunoa / Cliente:
prefiere contacto por la tarde.`

*Rejected — priority menu label.* The popup is already named from its trigger, so the menu's accessible
name is `Prioridad: <value>`; the L19 note that recorded it as an open follow-up was wrong. A `Menu` test
pins it.

*Corrected — verification record.* `client-ficha-viewport.spec.ts` mocks `**/panel/api/**` and starts its
own dev server, so it needs no backend: it ran here, 5 passed. The panel job in
`.github/workflows/tests.yml` runs `npm ci`, `npm run build` and `npm test` and never Playwright, so
"its fixture change rides on CI" was false on both counts. S5 is reconciled with L10: the captured
difference names the conversation it came from, because the payload carries no per-field capture
timestamp to print.

*Checks observed:* `npm run build` exit 0; `npx vitest run` 125 files / 1604 tests green (1596 before this
round, +8); `npx playwright test playwright/client-ficha-viewport.spec.ts --workers=1` 5 passed;
`src/deployment.test.ts` green, so `infra/nginx` is still read from outside `web/`. No backend check ran
because no backend file changed.

**L22** — Two cases the owner found in `00c24bfff`, both confirmed against the code and fixed with RED
first.

*Amount cannot be reverted after a failed reload.* `commitCaseAmount` compared the typed value against
`target.amount` — the stale payload — while the card shows `amountOverride`. After a failed reload the
card read 250000 and the stored payload still said 125000, so typing 125000 back was dismissed as "no
change" and the second write never left. RED: `updateCaseAmount` called once instead of twice. The guard
now compares against the amount the card shows, so reverting to the stored value is a real edit.

*The memo filter hid operational numbers.* `IDENTITY_EVIDENCE` accepted any run of seven or more digits,
so `Cliente: autoriza un presupuesto de 1500000 CLP.` was read as identity and the whole clause — the
agreement itself — disappeared from the card. RED observed. The evidence is now tied to the shape the
prompt actually wrote: the word `teléfono`, an email, or a `+`-prefixed number. A bare long number is
operational and stays.

*Checks:* `npm run build` exit 0; `npx vitest run` 125 files / 1606 tests green (+2); `npx playwright
test playwright/client-ficha-viewport.spec.ts --workers=1` 5 passed. No backend file changed.
