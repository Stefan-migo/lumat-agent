# ODD: conversaciones-tabla-escritorio

Goal: render the desktop Conversaciones queue as the reference's single five-column table card, with
the thread beside it, closing list findings conversaciones-005…011. Branch
`odd/conversaciones-tabla-escritorio`; worktree `../lumat-agent-odd-conversaciones-tabla-escritorio`.

## Specs

**S1 — Split gate.** At `>= 80rem` (1280 px) the workspace keeps the queue beside the thread: table
column `minmax(40rem, 1.5fr)`, thread `minmax(0, 1fr)`, each scrolling independently. Below `80rem`
the queue table takes the full content width and the thread is its own screen with its back action.
The table itself starts at the shared `40rem` table switch (`primitives.css:1598`), which is what
every other list page already uses. Rationale: five columns need roughly 640 px, and the thread needs
320 px; expanded rail costs 240 px.

**S2 — Five columns, reference headings verbatim.** `Cliente y conversación`, `Estado y prioridad`,
`Caso`, `Última actividad`, `Acciones` (source: `refs/Diseño Lumat/Conversaciones/Conversation.png`).

**S3 — Column content.**
- `Cliente y conversación`: avatar, customer name, `+phone · #conversation-id`, summary. Missing
  summary renders `Sin resumen disponible`.
- `Estado y prioridad`: conversation state badge (`StatusBadge`) with the priority badge beneath it.
- `Caso`: `Caso #<id>`, em dash when there is no linked case.
- `Última actividad`: date and time of the last activity, em dash when unknown.
- `Acciones`: `Tomar conversación` when the row is takeable, plus the row action menu.

**S4 — One reference card.** Search and the `Responsable` filter share one toolbar row inside the
card; the table heading row, the rows, and the footer live in that same card. The footer reads
`Mostrando <from>–<to> de <total> conversaciones` and the pagination marks the current page.
Search and filter are side by side at desktop width, never stacked in one column.

**S5 — No clipping or overflow.** The queue never scrolls horizontally at a supported width. The
summary is one line with ellipsis, never wider than its cell, and exposes its full text through
`title` and the accessible description. The queue's own vertical scroll keeps a visible affordance.

**S6 — Existing behavior preserved.** Tabs stay filters that wrap (`Cerradas` = `state=closed`),
query/assignee/tab/page survive queue↔thread navigation, closed conversations stay read-only, and
pagination is hidden when there is a single page.

**S7 — Docs in the same change.** `web/DESIGN_SYSTEM.md` §`Conversaciones and human inbox` and the
responsive-behavior table are amended to state the split gate and the table composition.

**S8 — Split at the table's minimum.** The queue column is fixed at `40rem` and the thread takes every
remaining pixel (`grid-template-columns: 40rem minmax(0, 1fr)`), so the thread — not the table — is the
protagonist. At 1440 that is 640 px of queue and 560 px of thread, and the thread keeps growing with
the window.

**S9 — One-line thread header.** At `>= 80rem` the thread header is a single row: avatar, customer
name (one line, truncating with `title`), `+phone · #id`, conversation state badge, then the primary
`Tomar conversación` action (only when the conversation is takeable) and one overflow menu. Every
other header action — the customer record among them — moves inside that overflow menu. Nothing in
the header wraps, and the header row measures at most 56 px.

**S9b — Name before chrome.** Inside the thread header the customer name has priority over the
secondary chrome. When the pane is too narrow the state chip shortens to its short label and the
`+phone · #id` line steps out before the name truncates; at 1440 (528 px of pane content) a name of up
to 20 characters renders in full.

**S10 — One-row composer.** The reply composer is a single row: the reply field plus icon-only
`Adjuntar`, `Grabar audio` and `Enviar respuesta` buttons at its right. Each button carries an
`aria-label`, keeps a 44 px touch target, and shows no visible text label. The closed-window and
closed-conversation states keep their lock and caption treatment inside that same row.

**S11 — The queue still fits at its minimum.** At the 40 rem queue column nothing inside the card may
be clipped or push the table past its container: when the labeled row action does not fit, it
collapses to an icon button that keeps `aria-label` and `title` = `Tomar conversación`. Acceptance,
measured on a tab whose rows are takeable: the queue's `scrollWidth` equals its `clientWidth`, and no
element inside the card has a right edge beyond the card's content box.

## Tasks

T1 — S1, S6 — `web/src/components/domain/AppShell.tsx`: separate the two gates. `DESKTOP_QUERY`
(`min-width: 64rem`) decides desktop table width, `SPLIT_QUERY` (`min-width: 80rem`) decides the
split. Render the thread pane only when `splitInbox || conversationId !== null`; pass `onBack`
whenever `!splitInbox`; stop passing `compact`. Commit C1.

T2 — S2, S3 — `web/src/components/pages/ConversationsList.tsx`: drop the `compact` prop and the
`conversations-list__compact` class so both branches always render and `primitives.css` does the
width switch, like every sibling list page. Keep the four column definitions plus the `actions`
column; add `title` on the summary. Commit C1.

T3 — S4, S5 — `web/src/components/pages/ConversationsList.css`: move the split grid from `64rem` to
`80rem` with `minmax(40rem, 1.5fr) minmax(0, 1fr)`; give the queue toolbar two tracks so search and
`Responsable` share a row; replace the fixed summary ceiling with a cell-bounded ellipsis; add the
table row selection treatment; restore a scroll affordance on the queue; delete the dead
`.conversations-list__compact` rule. Commit C2.

T4 — S7 — `web/DESIGN_SYSTEM.md`: amend §`Conversaciones and human inbox` (`:473`) to state the
table composition and the `80rem` gate, and correct the `:477` bullet that authorises cards in the
desktop split view. Commit C3.

T5 — S1–S6 — tests: `ConversationsList.test.tsx` pins the markup contract (both branches present,
five reference headings); `web/playwright/conversaciones-cerradas.spec.ts` pins the geometry per
viewport (table at 1000/1280/1440, cards at 390, zero queue horizontal overflow, split columns at
1440) instead of its current `if (isVisible)` escape hatch. Tests land in the same commit as the
behavior they pin.

T6 — S8 — `web/src/components/pages/ConversationsList.css`: pin the queue to `40rem` and hand the rest
to the thread. Commit C4.

T7 — S9 — `web/src/components/pages/ConversationThread.tsx` and its CSS: one-line header, secondary
header actions inside the overflow menu, badge never wrapping. Commit C4.

T8 — S10 — `web/src/components/pages/ConversationThread.tsx` and its CSS: the composer is one row —
the reply field plus icon-only attach, record-audio and send buttons, each with `aria-label` and a
44 px target, no visible text labels. Commit C4.

T10 — S11, S9b — `ConversationsList.css` plus `ConversationThread.tsx`/`.css`: collapse the queue row
action to an icon when the card cannot host its label, and reorder the header collapse so the customer
name wins over the state chip and the phone line. Tests extend the same two files. Commit C5.

T9 — S8..S10 — tests: a vitest contract test for the header menu and the icon-only composer, and a
Playwright geometry test at 1440 (queue exactly 640 px, header one row, composer one row).

## Log

**L1** — user, verbatim: «la version escritorio de la pagina casos tiene errores puedes revisarlo ?»
(Attached capture: `panel.lumat.cl` at 1440×900, Conversaciones with `Cerradas 54`.)

**L2** — Measured at 1440×900 with the project's Playwright harness and a stubbed backend: inbox grid
`384px / 816px`; card 345 px inside a 325 px track (queue scrolls 357 px in 349 visible);
`.conversations-list__summary` clipped everywhere (680–744 px of text in 243 px); queue
`scrollbar-width: none` over 1030 px of content in 817 px; toolbar one 345 px track, 96 px tall,
three stacked rows; tablist 71 px, two wrapped rows.

**L3** — Decisions taken by the owner after the diagnosis: scope = «Rediseñar a la tabla de 5
columnas»; on desktop the thread opens as «Split tabla + hilo» (~60/40) rather than replacing the
table; work = isolated worktree.

**L4** — Findings ledger alignment: this change closes `conversaciones-005` (single reference card),
`-006` (five-column table), `-007` (Estado y prioridad column), `-008` (Caso column), `-010` (row
action menu), `-011` (footer count plus current page). `-001`…`-004` and `-009` are already
compliant in the running app (subtitle, offline copy, tab labels, `Sin resumen disponible`).
`-012` (mobile filter composition) and the thread findings `-013`…`-027` stay out of scope.

**L5** — Spec refinement after the implementation map: the desktop table already existed behind
`compact={wideInbox}` (`AppShell.tsx:240`), so the work is two gates instead of a rewrite, and the
`< 80rem` tier renders the same table full width rather than the cards. The card list survives only
below the shared `40rem` table switch.

**L6** — Verified after the change, in `web/` of the odd worktree: `npx playwright test
playwright/conversaciones-cerradas.spec.ts` green on all four tiers (1440 → `720px 480px` split, 1280
→ `640px 400px`, 1000 → single column full-width table, 390 → compact cards); queue
`scrollWidth === clientWidth` at every tier, `scrollbar-width: thin` with a 1 px gutter, toolbar 44 px
high on one row with search plus filter, tablist on one row from 1000 up, and every summary inside its
cell.

**L7** — Gate evidence, all in `web/` of this worktree. `npm run build` (tsc `-b` plus vite): green.
`npm test`: 1532 of 1533 pass; the one failure is `src/components/pages/Settings.test.tsx:1145`
("Comuna sin cobertura"), which touches nothing in this change and passes when the file runs alone, so
it is a full-suite flake to report, not a regression to fix here. Playwright with `--workers=1`:
`conversaciones-cerradas.spec.ts` green on all four tiers and `client-ficha-viewport.spec.ts` green.
`playwright/command-center.spec.ts` fails 7 of 9 tests both on this branch and on the base commit
(aac2e9462), so that suite is already red before this change. Under the default parallel workers the
ficha and the 1000 px tier time out; both pass serially, so the parallel failures are load, not layout.

**L8** — user, verbatim: «Ok, ahora sí los pude ver. Está interesante, pero es la, el diseño y el lugar
donde está la conversación en el desktop version de las conversaciones. Cuando se abre una
conversación, el espacio es muy pequeño. La conversación tiene que tener más protagonismo. Los
botones adjuntar y grabar audio están pésimos. Quizás los podríamos hacer simplemente sin botón, sin
texto, solamente un botón con su ícono. Hacerlo más sencillo, que estén en una línea, uno sobre el
otro. Después todo lo que es el header, la cabecera con la información del cliente también es
demasiado grande. Hay que simplificarla. Quizá meter cosas dentro del botón tres puntos o acciones o
ver más y simplificar esto. Quizá dejar el header de una pura línea y así podemos crecer un poco la
conversación misma. Cabe muy pocas conversaciones. Y nada, eso, mejorar un poco el UI/UX de la
conversación. En la version mobile esta bastante mejor la conversacion. esa es la idea.»

**L9** — Decisions taken by the owner for this second unit: «Ajustar el split a favor del hilo»
(queue pinned at 40rem, thread takes the rest) and «Íconos en la misma fila del campo» for the
composer. The mobile thread stays the reference for the header and composer grammar.

**L10** — Second unit implemented by a worker, verified by the parent. `ConversationsList.css` now pins
the split queue at `40rem` and hands the rest to the thread; the thread header is one 48 px row with a
single overflow menu and a name-first collapse order (`+phone · #id` out at 34 rem of heading, the
state badge to its compact label at 26 rem); the composer is one row with icon-only attach, record and
send. Below `55 rem` of queue the table switches to a fixed layout with compact chips and an icon-only
row action, which is what keeps the 40 rem card from clipping. `primitives.css` was not touched.

**L11** — Two defects the parent found in the first worker's screenshots and rejected before commit:
the 40 rem queue clipped the `Acciones` column and the `Responsable` filter (the table needed 733 px
inside a 581 px card), and the customer name truncated to `Andr…` at 1440 because the state badge and
the phone line won the width. Both are fixed and pinned by the tests in T10.

**L12** — Accepted trade-off, measured: at the 40 rem queue the identity cell is about 109 px of text
after the avatar, so names truncate around 13 characters (`title` on the row button carries the full
name, and the thread shows it complete); a four-digit `Caso` badge wraps to two lines inside the
compact band. If the owner prefers a roomier queue the knob is the pinned `40rem` in
`ConversationsList.css`.

**L13** — Gate evidence for the second unit, run by the parent in `web/` of this worktree:
`npm run build` green; `npx vitest run` over the four page suites → 139 passed; `npx playwright test
playwright/conversaciones-cerradas.spec.ts --workers=1` → 7 passed, with 1440 reporting
`queueClientWidth/scrollWidth 639/639`, `cardWidth 581`, `outside: []`, an icon-only row action of
44×44 labelled `Tomar conversación`, and a one-row 48 px thread header carrying the full name; 1000
px keeps `tableLayout: auto` with the 196 px labelled action.

**L14** — Delivery shape: four commits on the branch, 940 authored lines since `origin/main`, past the
single 400-line review slice. The natural split is unit 1 (`105e8495b`, `2c76aad0b` — the queue
becomes the five-column table) and unit 2 (`79a500786`, `d3f1a0204`, plus this docs commit — the
thread gets the space, a one-row header and a one-row composer). Two stacked PRs, or one PR read in
those two passes, is the owner's call when publishing.
