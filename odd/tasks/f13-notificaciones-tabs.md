# f13-notificaciones-tabs

Feature: la página de notificaciones usa pestañas Todas / No leídas, como el popover de escritorio, y los metadatos dejan de competir con el título.
Fuente de specs: aprobación del owner del 4 de diciembre de 2026 (F13 del traspaso `panel-fixes-inmediatos-source.md`).
Worktree: `../lumat-agent-odd-f13-notificaciones-tabs`, rama `odd/f13-notificaciones-tabs`.
Base: `0f7c32bbd`.

## Specs

S1. «Utilizar Todas / No leídas en la página de notificaciones, consistente con el popover.»

S2. «Actualizar DESIGN_SYSTEM.md en el mismo cambio.»

S3. «Conservar fuente y canal, con menor protagonismo visual que título, contenido y fecha.»

S4. «Preservar apertura contextual, marcado como leído, recuperación ante errores y accesibilidad.»

S5. «Validar desktop y mobile.»

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Reemplazar el checkbox por el `Tabs` existente en la página, sin tocar la resolución única del filtro inicial | S1, S4 | worker | `fix(notifications): …` |
| T2 | Bajar el protagonismo de fuente y canal frente a título, contenido y fecha | S3 | worker | (mismo commit que T1) |
| T3 | Enmendar `DESIGN_SYSTEM.md` en el mismo cambio | S2 | worker | (mismo commit que T1) |
| T4 | Pruebas: pestañas, marcado como leído, error y rollback, apertura contextual | S1, S4 | worker | (mismo commit que T1) |
| T5 | Validación visual desktop y mobile a 320/390/1280 | S5 | padre | — |

## Log

L1. (2026-12-04) Aprobación del owner, verbatim: «F13 — Aprobado: pestañas de notificaciones. Utilizar Todas / No leídas en la página de notificaciones, consistente con el popover. Actualizar DESIGN_SYSTEM.md en el mismo cambio. Conservar fuente y canal, con menor protagonismo visual que título, contenido y fecha. Preservar apertura contextual, marcado como leído, recuperación ante errores y accesibilidad. Validar desktop y mobile.»

L2. (2026-12-04) Consentimiento de worktree explícito y por unidad: el owner autorizó abrir el worktree de F13 únicamente. F10, F05 y F14 todavía no tienen consentimiento de worktree y no se tocan en esta rama. F04 queda como tabla por aprobar, sin código.

L3. (2026-12-04) Estado medido antes de empezar: la página usa un checkbox «Solo no leídas» (`web/src/components/pages/NotificationCenter.tsx:57-60`) con resolución única del filtro inicial (`:33-38`) sobre el estado de `web/src/hooks/useNotifications.ts:14`; el popover usa `Tabs` con «Todas» y «No leídas <n>» (`web/src/components/domain/PanelShell.tsx:638-640`); `web/DESIGN_SYSTEM.md:483` manda conservar el checkbox y debe enmendarse; tres pruebas de `NotificationCenter.test.tsx` y tres de `AppShell.test.tsx` fijan el checkbox.

L4. (2026-12-04) El worker dejó el cambio sin verificar: el worktree no tenía `node_modules`, así que no pudo correr pruebas ni build, y el código no compilaba (`TS1005` en el arreglo de pestañas: fragmento JSX como `label`). El padre instaló dependencias, reescribió el `label` como `span`, encontró cuatro supuestos de una sola fila en las pruebas nuevas (`getByRole` con cuatro botones «Marcar como leída» y una expectativa de vacío con filas no leídas) y los corrigió acotando por fila.

L5. (2026-12-04) Hallazgo de composición, corregido por el padre: envolver `Tabs` dentro de `.notification-center__toolbar` hacía que ese contenedor midiera 1088 px a 320 y 649 px a 1280 — el «toolbar» pasaba a contener toda la lista, el contador quedaba centrado a media página y el borde inferior se dibujaba al final. Se reestructuró: la tablist es la cabecera de la sección con su propio padding y el contador vive en una fila `.notification-center__count-row` con su divisor.

L6. (2026-12-04) Evidencia de cierre.
- RED observado por el padre con `git stash push` de sólo `NotificationCenter.tsx` y `NotificationCenter.css`: 2 archivos en rojo, 7 pruebas fallidas de 57. Verde tras restaurar: 57/57 en `NotificationCenter.test.tsx` + `AppShell.test.tsx`.
- Gate completo: `npm run build` (`tsc -b` + vite) verde y `npm test` 1520 pruebas en 125 archivos verdes.
- Visual: página capturada con captura de viewport (no por elemento) a 320, 390 y 1280, para las pestañas Todas y No leídas, con sonda `scrollWidth` vs `clientWidth`: cero desbordamiento, pestañas de 44 px de alto en mobile. La captura por elemento resultó engañosa: el stiching de Playwright omitía la tablist en 320 aunque la geometría medida la ubicaba dentro de la superficie, a 60 px del borde superior.
- Story nueva `src/stories/pages/NotificationCenter.stories.tsx` (la página no tenía): estado controlado y dos variantes, Todas y No leídas.
