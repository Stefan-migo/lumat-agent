# sidebar-navegacion — separar navegación de acciones en el sidebar del asistente

Rediseño acotado del sidebar izquierdo del asistente LUMAT: el árbol muestra proyectos e hilos, el menú
reúne las acciones y el acceso a contexto. No toca el workspace de chat ni la administración de proyectos.

## Specs

S1. «El cambio central es **separar navegación de acciones**: el árbol muestra proyectos e hilos; el menú
reúne las acciones y el acceso al contexto del proyecto.»

S2. «**"Contexto y archivos" debe abrir la vista existente**, no mover datos ni iniciar una transferencia.»

S3. «Ocultar acciones con hover mejora la limpieza visual, pero también deben aparecer con foco de teclado
y permanecer accesibles en dispositivos táctiles.»

S4. «Keep the top-level: "Nueva conversación". Conversation history. Projects section.»

S5. «Preserve the Projects section's existing creation and administration destinations. Verify their
current labels; the intended actions are "Nuevo proyecto" and project administration.»

S6. «Distinguish the Projects SECTION menu from the overflow menu belonging to EACH project. Do not merge
their responsibilities.»

S7. «Replace the permanently expanded project-search field with a compact search-icon button.» — initial
state shows the icon, not a full-width input; activation reveals and focuses the input; accessible name such
as «Buscar proyectos»; preserves existing filtering semantics and scope; stays in the Projects section
header without a new toolbar; allows clearing the query.

S8. «Escape with a nonempty query clears it first. Escape with an empty query collapses the input and
returns focus to the search button. Do not silently hide an active filter or clear it merely because focus
leaves the input.»

S9. «Use the same interaction pattern for thread search.»

S10. «Each project row should contain: Its existing expand/collapse affordance. Project name. Project-scoped
new-conversation icon. Project overflow-menu icon.»

S11. «On devices with a fine pointer and hover support: Hide the two trailing action icons visually at rest.
Reveal them when the project row is hovered. Reveal them when keyboard focus is anywhere inside the row.
Keep them visible while that project's overflow menu is open. Reserve their layout space so the project name
does not jump.»

S12. «On touch/coarse-pointer devices: Keep these actions visible and usable without hover.»

S13. «The controls must remain keyboard accessible with visible focus and descriptive accessible names.»

S14. «Clicking new conversation must create/start a conversation in THAT project using the existing
project-scoped handler. It must not accidentally start a global conversation.»

S15. «Clicking either trailing action must not toggle project expansion or trigger the project row's main
action. Avoid nested buttons.»

S16. «Remove the visible "Contexto y archivos" entry from the project's expanded tree. Add that navigation
entry to the individual project's overflow menu.» — use «Contexto y archivos» consistently; open the same
existing destination; pass the correct project identity; preserve existing permissions; close the menu
using the existing menu primitive's behavior.

S17. «Remove the mistaken "Mover contexto y archivos" action from this assistant-sidebar project menu.»

S18. «CRITICAL: This means relocating a navigation entry, NOT transferring files or context.» — no
destination-project picker, no move/copy/delete of stored content, no transfer endpoint call, no replacement
context/files screen, no removal of backend transfer capabilities. The separate administration transfer
contract stays intact.

S19. «Preserve other valid existing project-menu actions, including deletion and its current confirmation
safeguards.»

S20. «Within an expanded project, present "Historial de hilos" as an expandable navigation row, not as a
prominent standalone action button.» — leading chevron right when collapsed, down when expanded; chevron and
children always agree; exposes `aria-expanded` and `aria-controls`; activates with Enter and Space.

S21. «Expanding the project should expose the history node without forcing all thread lists open. Preserve
existing initial expansion behavior unless it conflicts with this requirement.»

S22. «Expanding "Historial de hilos" reveals that project's threads. Collapsing it hides them.» — hierarchy
Project → Historial de hilos → Thread, consistent indentation/density/tokens, no decorative folder icons or
connector lines, no `role="tree"` unless the full tree keyboard model already exists.

S23. «Replace each permanently expanded thread-history search field with a search-icon trigger.» — placed
beside «Historial de hilos» when expanded; clicking the icon reveals and focuses the input; clicking search
must not collapse history or select a thread; filter only that project's threads; accessible name identifies
the project where needed; same clear/Escape behavior as project search.

S24. «Do not share search state accidentally between projects. Preserve the query when temporarily
collapsing and reopening that history node during the current sidebar session. Do not introduce new
persisted preferences for this UI state.»

S25. «Keep loading, error, empty-history, and no-search-results states distinguishable. Reuse existing
pagination/load-more behavior where present.»

S26. «Reuse existing: Menu and button primitives. Icon library. Semantic tokens. Navigation and
project-scoped conversation handlers. Data-fetching and filtering infrastructure. Do not add dependencies.»

S27. «Do not change: Backend APIs or stored data. Project administration workflows. Global conversation
history behavior. Chat composer or conversation layout. Brand palette or global typography.»

S28. «Update the assistant-sidebar/page-architecture documentation in DESIGN_SYSTEM.md to describe the
resulting navigation. Do not remove the separate administration transfer contract.»

S29. Acceptance checks 1–10 of the request, run as behavioral tests with RED → GREEN, plus the frontend gate
`npm ci` → `npm run build` → `npm test` from `web/`, plus rendered verification at desktop and mobile widths
(hover/resting, keyboard focus, touch/no-hover, open project menu, expanded/collapsed histories, long names,
empty/filtered-empty, no horizontal overflow or layout shift). «CSS visibility must be checked in a rendered
browser, not inferred from unit tests.»

## Tasks

- T1 → S1-S6, S26-S28 · mapa de archivos verificados + feature doc + rama (`odd/sidebar-navegacion`)
- T2 → S7-S9 · búsqueda compacta de proyectos (icono → input, limpiar/Escape, foco)
- T3 → S10-S15 · filas de proyecto: acciones reveladas por hover/foco, tacto, sin toggle accidental
- T4 → S16-S19 · «Contexto y archivos» se muda al menú del proyecto; se retira «Mover contexto y archivos»
- T5 → S20-S25 · «Historial de hilos» como disclosure con búsqueda compacta por proyecto
- T6 → S28-S29 · DESIGN_SYSTEM.md, tests de aceptación, gate de frontend y verificación renderizada

## Log

L1 — pedido del owner, verbatim:

```text
El cambio central es **separar navegación de acciones**: el árbol muestra proyectos e hilos; el menú reúne las acciones y el acceso al contexto del proyecto.

Hay dos cuidados importantes:
- **"Contexto y archivos" debe abrir la vista existente**, no mover datos ni iniciar una transferencia.
- Ocultar acciones con hover mejora la limpieza visual, pero también deben aparecer con foco de teclado y permanecer accesibles en dispositivos táctiles.

Revisé la autoridad de diseño, no los componentes actuales: el grafo está desactualizado y el proyecto exige actualizarlo antes de inspeccionar módulos. El prompt deja esa verificación al agente implementador, sin inventar archivos ni componentes.
```

más el prompt de implementación de 10 puntos entregado en el mismo mensaje (secciones «1. Inspect before
implementing» a «10. Delivery»), que es la fuente de S4-S29.

L2 — consentimiento de worktree, verbatim: «Sí, crear worktree odd/sidebar-navegacion». Creado por
`rapso worktree create sidebar-navegacion --yes` → `/home/stefan/repos/lumat-agent-odd-sidebar-navegacion`,
rama `odd/sidebar-navegacion`, base `eafa5530d`.
