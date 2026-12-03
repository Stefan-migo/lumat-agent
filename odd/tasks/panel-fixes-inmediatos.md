# panel-fixes-inmediatos — U1, U2, U4

Feature: correcciones locales de interacción y presentación del panel, tomadas del traspaso del 3 de diciembre de 2026.
Fuente de specs: `odd/tasks/panel-fixes-inmediatos-source.md` (transcripción íntegra del mensaje del usuario).
Base del traspaso: `c32b9e2e8`, ancestro de HEAD, sin cambios en los 18 archivos citados.
Alcance autorizado: F01, F02, F11 (solo el mensaje del compositor), F12. F03–F10, F13 y F14 quedan fuera de esta feature.

## Specs

S1. «Retirar cierres exitosos, conservar errores y actualizar diseño y pruebas.» (límite 1 del usuario)

S2. «Retirar la visita tras confirmación del servidor y anunciar el éxito de forma transitoria. Conservar pendientes y errores reintentables. Ocultar el bloque si no queda trabajo. Separar cierre exitoso de fallo posterior de refresco; no invitar a cerrar dos veces.»

S3. «Éxito total: bloque desaparece. Éxito parcial: solo quedan fallos/pendientes. Si el refresco falla después de guardar, el mensaje debe explicar ese resultado sin declarar que falló el cierre. Actualizar pruebas y DESIGN_SYSTEM.md.»

S4. «Quitar el banner fijo del calendario; no incorporar todavía una API de estado ICS.» (límite 2 del usuario)

S5. «No aparece una advertencia sin una causa real. La reserva y su fecha permanecen intactas.»

S6. «Corregir el motivo mostrado por el compositor, sin relajar las restricciones de envío.» (límite 3 del usuario)

S7. «Debe informar el motivo real: conversación cerrada, falta tomarla o ventana vencida.» y «Una conversación cerrada no se presenta como ventana vencida si esa no es la causa.»

S8. «Abrir notificaciones en "No leídas" cuando corresponda, sin cambiar de pestaña mientras se usa.» (límite 4 del usuario)

S9. «En cada apertura explícita, elegir No leídas si el contador cargado es mayor que cero; en caso contrario, Todas. Resolver la selección cuando se conozca el dato, una vez por apertura. No cambiarla después por variaciones del contador.»

S10. «Conservarlo: en No leídas desaparece la fila; en Todas permanece marcada.» — el marcado optimista, el bloqueo de solicitudes duplicadas y el rollback del hook no se tocan.

S11. Textos de UI en español; nombres de prueba, commits y comentarios de código en inglés (convención del proyecto).

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | F01: descartar resultados exitosos del panel y anunciarlos con toast transitorio | S1, S2 | inline | `fix(agenda): …` |
| T2 | F01: separar el fallo de refresco del cierre en Agenda y fijarlo con pruebas | S2, S3 | inline | (mismo commit que T1) |
| T3 | F01: enmendar `DESIGN_SYSTEM.md` (banda sin trabajo real; resultado retenido solo para fallos) | S3 | inline | (mismo commit que T1) |
| T4 | F02: quitar el aviso fijo del detalle de visita | S4, S5 | inline | `fix(agenda): …` |
| T5 | F11: motivo real del compositor no disponible, sin relajar bloqueos | S6, S7 | inline | `fix(chat): …` |
| T6 | F12: popover y página abren en No leídas cuando corresponde, una vez por apertura | S8, S9, S10 | inline | `fix(notifications): …` |

## Log

L1. (2026-12-03) Pedido del usuario: el documento «LUMAT: hallazgos y fixes» completo, más «Revisa todo ese documento. luego contrastalo con el codigo del repositorio. y dame un overview antes de proceder». Transcripción íntegra en `odd/tasks/panel-fixes-inmediatos-source.md`.

L2. (2026-12-03) Correcciones del usuario al overview del agente, verbatim: «F03 — Datos capturados: nuestro documento ya distinguía bloques estructurados de campos internos sin estructura. El agente no demuestra que el problema observado venga del fallback Markdown: este solo se ejecuta cuando el parser no reconoce segmentos.» / «F06 — Memoria: acá corrijo mi análisis anterior: se pasa la primera conversación del historial —la más antigua—, no la última. Sigue siendo una procedencia injustificada para ese memo. Corresponde quitar esa etiqueta.» / «F07 — Monto: el agente se equivoca al decir que no se edita en ningún lado. Ya existe el diálogo "Definir monto del caso". El trabajo es acercar esa edición a la tarjeta, reutilizando lo existente.» / «F13 — Notificaciones: la precisión es correcta: hay una página responsive compartida y un popover desktop, no un centro exclusivamente mobile. Además, reemplazar el checkbox por pestañas exige actualizar explícitamente el contrato de diseño. No debe decidirlo silenciosamente el implementador.» / «F01 — Pruebas: sí existe una comprobación de "Cierre registrado". Lo que falta es simular que la actualización devuelve una lista vacía y verificar la desaparición del bloque.» / «También ajustaría la tabla de riesgos: U8 incluye una migración, y los cambios compartidos o sobre operaciones encoladas necesitan evaluar su alcance real.»

L3. (2026-12-03) Autorización de arranque, verbatim: «"U1 → U2 → U4 (fixes locales)", con estos límites: 1. Retirar cierres exitosos, conservar errores y actualizar diseño y pruebas. 2. Quitar el banner fijo del calendario; no incorporar todavía una API de estado ICS. 3. Corregir el motivo mostrado por el compositor, sin relajar las restricciones de envío. 4. Abrir notificaciones en "No leídas" cuando corresponda, sin cambiar de pestaña mientras se usa. Es un comienzo acotado y verificable. No necesita esperar las decisiones sobre estados, equipos o automatizaciones.» y «Worktree. Si crea el worktree».

L4. (2026-12-03) Decisiones de diseño tomadas por el agente dentro de lo autorizado:
- El anuncio transitorio de S2 usa el `ToastApi` existente (`web/src/app.tsx:26` monta `ToastProvider`), porque el bloque desaparece y un aviso intra-bloque se iría con él.
- `AgendaPage.closeOverdue` deja de propagar el fallo de `refreshOverdue` como fallo de cierre; el fallo de refresco se informa con su propio mensaje.
- El panel conserva únicamente resultados fallidos: `DisplayedResult` deja de tener rama de éxito.
- F02 se resuelve quitando el aviso; no se agrega estado ICS ni se toca el payload de detalle.
- F12 resuelve la pestaña al abrir (popover) y una vez por montaje (página), nunca en respuesta a cambios del contador.

L5. (2026-12-03) Memoria: decisiones previas de la auditoría conservadas en Engram (`Deliver 14-finding frontend handoff document`, `Audit Agenda, customer domain, automations and notifications at c32b9e2e8`).

L6. (2026-12-03) Evidencia de cierre y corte de slice.
- Comandos ejecutados: `npm ci` (458 paquetes), `npm run build` (`tsc -b`) y `npm test` desde `web/`, en el worktree `../lumat-agent-odd-panel-fixes-inmediatos`.
- RED observado por unidad, revirtiendo solo el fuente con `git stash`: F01 3 pruebas (retención del éxito, banda vacía, anuncio transitorio); F02 1 (aviso presente en el detalle); F11 2 (motivo real para cerrada y para bot); F12 5 (PanelShell y NotificationCenter) más 2 pruebas de `AppShell` que dependían del contrato anterior de pestaña inicial.
- GREEN: 1467 pruebas en el gate de U1; 1474 en el gate de cierre (122 archivos).
- Inspección renderizada desktop/mobile: NO ejecutada. En este entorno no hay servidor de panel levantado ni sesión autenticada, y `web/playwright/` no contiene specs; no se declara evidencia visual.
- Corte de slice: 609 líneas autoradas en 5 commits, casi todas la transcripción íntegra del traspaso en `-source.md`, que no es código de producción. Los slices revisables de código son F01 (5 archivos), F02 (2), F11 (2) y F12 (5).
- Decisiones del traspaso que siguen abiertas y no se tomaron aquí: estado ICS en el detalle (F02), pestañas frente a checkbox en notificaciones (F13, exige enmendar `DESIGN_SYSTEM.md:477`), reglas de dominio de F04 y F05, entrega de operaciones encoladas de F10 y granularidad de F14.
