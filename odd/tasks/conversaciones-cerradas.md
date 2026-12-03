# conversaciones-cerradas — devolver el acceso manual a las conversaciones cerradas

El filtro «Cerradas» dejó de ser alcanzable en `Conversaciones`: la pestaña existe en el DOM, pero el
tablist del panel de cola es una tira de scroll horizontal con la barra oculta dentro de una columna de
17–24rem, así que la quinta pestaña queda fuera del borde visible. No hay defecto de backend.

## Specs

S1. «An authorized operator can open "Conversaciones", select "Cerradas", find an older conversation, open
it, and inspect its message history without using the LUMAT assistant.»

S2. «Opening or reading a closed conversation must not reopen it or change its ownership/state.»

S3. «Restore "Cerradas" within the existing Conversations filter/tab area.» — reachable directly, desktop y
split-view y mobile, no dependiente de hover ni del conteo, visiblemente seleccionada, accesible por teclado,
con las primitivas y tokens existentes; sin página nueva, sin destino de sidebar, sin segundo sistema de
filtros.

S4. «Preserve existing live filters and their semantics. Do not make the default live queue include closed
conversations as a workaround.» — `Cerradas` pide `state=closed` sin `exclude_closed` ni predicados de cola
viva; paginación, búsqueda y responsable server-side; reiniciar página al cambiar pestaña/búsqueda/
responsable; no limpiar filtros elegidos en silencio.

S5. «Selecting a closed conversation must open its existing thread/history view.» — mensajes cargan, estado
cerrado visible, sin requests de mutación (state/take/send), sin composer habilitado, permisos y ventana de
respuesta intactos.

S6. «Handle complete states»: loading, sin cerradas, sin coincidencias, error con reintento, permiso denegado,
fallo al cargar el hilo; el fallo nunca se presenta como archivo vacío; limpiar búsqueda no cambia de pestaña
ni borra el responsable.

S7. «Regression tests» 1–10 del pedido, con RED observado donde exista prueba determinista ejecutable, más la
verificación renderizada de que las cinco pestañas se ven y operan en desktop y mobile.

S8. «Update the relevant design-system entry and stories to document the restored access.»

## Tasks

- T1 → S3, S7 · causa renderizada + fix de CSS del tablist de la cola + spec Playwright
  (`web/playwright/conversaciones-cerradas.spec.ts`, `web/src/components/pages/ConversationsList.css`)
- T2 → S4-S8 · tests de regresión unitarios, story `Closed`, entrada de DESIGN_SYSTEM.md

## Log

L1 — pedido del owner, verbatim: «continuamos con esto: Restore manual access to closed conversations in the
LUMAT panel's Conversations section.» más el prompt de 7 secciones entregado en el mismo mensaje.

L2 — consentimiento de worktree, verbatim: «Sí, crear worktree odd/conversaciones-cerradas». Creado por
`rapso worktree create conversaciones-cerradas --yes` → `/home/stefan/repos/lumat-agent-odd-conversaciones-cerradas`,
rama `odd/conversaciones-cerradas`, base `0d6944cf4`.

L3 — Graph Check: `graphify . --update` + `cluster-only` (15438 nodos, 38886+ aristas, `GRAPH_REPORT.md`
regenerado) y consultas `ConversationsList tabs closed filter queue` y `listConversations state closed
pagination`. Nodos consultados: `ConversationsList()` (`web/src/components/pages/ConversationsList.tsx:55`),
`Tabs()` (`web/src/components/primitives/Tabs.tsx:30`), `listConversations()` (`web/src/api.ts:167`),
`apiFetch()` (`web/src/api.ts:23`), `Pagination()` (`web/src/components/primitives/Pagination.tsx:23`),
`ConversationState` (`app/chat/state.py:213`).

L4 — causa raíz verificada en código: la pestaña se declara siempre
(`ConversationsList.tsx:123-128`), `tabFilters` mapea `closed → { state: "closed" }` (`:32`), la ruta
acepta `closed` (`panelRoutes.ts:134`) y el backend acepta `state=closed` sin excluirlo
(`app/panel/api/routes/conversations.py:173-176`, `exclude_closed` sólo agrega `!= CLOSED`). Lo que falla
es el render: `ConversationsList.css:10` deja el tablist en `overflow-x: auto; overflow-y: hidden` con la
barra oculta (`:8-9`), tabs `flex: 0 0 auto; white-space: nowrap` (`:11`) dentro de una columna
`minmax(17rem, 24rem)` (`:80`): las cinco pestañas miden ~460–490px contra ~330px útiles, así que
«Cerradas» queda fuera del borde visible sin indicio de scroll. `bfaab24a6` movió esa regla fuera del
media query del split view y ocultó la barra; `60a3b1a3a` ya la tenía dentro del split view. Ningún commit
elimina la pestaña. `DESIGN_SYSTEM.md:510` prohíbe el scroll horizontal en el panel.

L5 — evidencia de la corrección. RED renderizado medido en Chrome antes del fix: tablist del split view
`clientWidth=325`, `scrollWidth=520`; rects `Todas 273–337.53`, `Atención humana 341.53–481.84`,
`Emergencias 485.84–597.48`, `Con caso 601.48–690.86`, `Cerradas 694.86–785` contra un borde derecho en
594 — la pestaña entera afuera. Mobile: tablist `340` vs `520`, `Cerradas 450.86–541`. GREEN tras el CSS:
`scrollWidth == clientWidth` (325 split, 870 full-width, 340 mobile) y las cinco pestañas dentro del
recorte, con `Con caso` y `Cerradas` en una segunda fila. `npx playwright test
playwright/conversaciones-cerradas.spec.ts` → 3/3 (1280, 1000, 390): selección con `aria-selected`, request
`state=closed` sin `exclude_closed`, sólo filas cerradas, `offset=10` con el registro antiguo, mensajes del
hilo visibles, cero requests `POST/PUT/PATCH/DELETE`, retorno con la pestaña y la página conservadas, y foco
de teclado con `outline-style: solid`.

Guardas unitarias nuevas (`ConversationsList.test.tsx`): archivo vacío con `counts.closed = 0` seleccionable,
búsqueda + responsable combinados con `state=closed` (sin `exclude_closed`), `offset=10` con el registro
viejo visible, reset a `offset=0` al cambiar pestaña o búsqueda, apertura de una cerrada con
`onOpenThread(20)` y sin métodos mutantes, error 500 y 403 distintos del archivo vacío. Story `Closed`
agregada. `npm run build` ok (4.61 s) y `npm test` → 122 archivos, 1463 tests, todo verde.

L6 — alcance: sólo frontend. `app/` no se tocó: el backend ya aceptaba `state=closed`
(`app/panel/api/routes/conversations.py:173-176`) y el defecto era de render. Riesgo: ninguno de los ítems
1-6; `ConversationsList.css` sólo lo consume `ConversationsList`, y la spec renderizada cubre la regresión.
