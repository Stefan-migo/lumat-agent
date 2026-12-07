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
