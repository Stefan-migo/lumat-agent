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
it differs from the ficha, with the date it was captured and an `Actualizar ficha` action; identical
values are not repeated. (The reference shows no captured table at all.)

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

