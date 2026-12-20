# automatizaciones-f8

Feature 8 de Automatizaciones: cierre y estabilización de los pendientes funcionales, advisories técnicos, evidencia y documentación de F0–F7, sin producción ni despliegue. Worktree `../lumat-agent-odd-automatizaciones-f8`, rama `odd/automatizaciones-f8`, base `origin/main` `9ce529de9` (actualizada; incluye #991 F7 `cc0715094`, #992 `238eea58f`, #993 L8 `d05bf2782` y #994 `9ce529de9`).

## Specs

- **S1 — F2 S19 destinatarios autorizados.** «Revisar POST /panel/api/notification-operations/test.» «Actualmente la auditoría indica que un administrador puede dirigir envíos de prueba a cualquier destinatario normalizado.» Decisión del owner (verbatim): «Lista dedicada de destinatarios autorizados, configurable desde el panel exclusivamente por administradores. Debe admitir múltiples números de WhatsApp y correos electrónicos, con nombre identificativo. Validación obligatoria en backend, registro de auditoría y bloqueo de envíos si la lista está vacía. En el panel, seleccionar destinatarios autorizados mediante un desplegable, sin ingreso libre al momento de enviar la prueba.» Además: «Definir la fuente de destinatarios autorizados.» «Evaluar la reutilización de configuraciones existentes.» «Validar en backend, no únicamente en frontend.» «Cubrir WhatsApp y email.» «Mantener permisos y auditoría.» «Incorporar pruebas positivas y negativas.» «Actualizar documentación y diseño del panel.» «Consultar conmigo las decisiones funcionales antes de implementarlas.»
- **S2 — F6 reintentos de plantillas WhatsApp.** «Revisar el flujo «Reintentar entrega».» «Una plantilla fallida aparentemente se reintenta como texto libre mediante deliver_message, lo que puede provocar rechazo de Meta fuera de la ventana de 24 horas.» «Preservar el tipo de mensaje, plantilla y parámetros.» «Respetar las políticas de Meta.» «Verificar idempotencia y prevención de duplicados.» «Mantener historial, auditoría y estados de entrega.» «Cubrir reintentos dentro y fuera de ventana.»
- **S3 — F6 continuidad tras derivación humana.** «Investigar la inconsistencia entre case.summary y Conversation.summary.» «Determinar qué información debe conservarse tras el handoff.» «Garantizar continuidad sin arrastrar estados obsoletos.» «Preservar el comportamiento del reinicio por inactividad de 24 h.» «Incorporar pruebas de regresión.»
- **S4 — F5/F4 asunto fijo del email de prueba.** «Pérdida del asunto fijo del email de prueba al reintentar por sweep.»
- **S5 — F5/F4 N+1 de attempts_log.** «N+1 de attempts_log en to_notification_dict.»
- **S6 — F5/F4 retry derivado de status.** «UI que deriva retry desde status en vez de action.»
- **S7 — F5/F4 tipos de operación.** «Tipos NotificationOperationChannel y NotificationOperationStatus sin aplicar.»
- **S8 — F5/F4 validación Pydantic.** «Consistencia de errores de validación Pydantic.»
- **S9 — F5/F4 refresh con skeleton.** «Refresh que reemplaza contenido por skeleton.»
- **S10 — F5/F4 stories con fetch.** «Stories con fetch no mockeado.»
- **S11 — F4 parser de provider_error.** «Parser de provider_error en error_code.»
- **S12 — F4 test de concurrencia.** «Test de concurrencia con join(timeout=1.0).»
- **S13 — F6 descarte duplicado de _pending.** «Duplicación del descarte de _pending entre graph.py y state.py.»
- **S14 — F6 duplicación en TemplatePicker.** «Duplicación de currentValues y selectedValues en TemplatePicker.»
- **S15 — F6 docstring.** «Docstring de send_operator_template.»
- **S16 — F6 getattr en contexto.** «Uso de getattr en _conversation_context.»
- **S17 — Configuración sin secretos.** «Evaluar documentar META_WABA_ID y META_TEMPLATES_ACCESS_TOKEN en infra/.env.example mediante placeholders, únicamente si las políticas de acceso lo permiten.» «No acceder a secretos reales.» «No implementar refactors innecesarios. Cada cambio debe resolver un problema comprobado o una deuda técnica justificada.»
- **S18 — F1 S12 evidencia RED.** «Revisar la evidencia RED faltante de la fase F1.» «Recuperar evidencia histórica si existe o reproducir el fallo sobre una versión anterior aislada.» «No inventar resultados ni presentar una reproducción posterior como evidencia histórica original.» «Actualizar la auditoría F0–F6 conservando la trazabilidad de los hallazgos originales y su resolución.» Decisión del owner: «Buscar y, si falta, reproducir aislado» («Buscar evidencia histórica; si no existe, reproducir los tres fallos en copia aislada de un commit anterior y rotularlo como reproducción posterior.»).
- **S19 — Verificación final.** «Seguir AGENTS.md y el flujo ODD del proyecto.» «Graph Check obligatorio.» «Solicitar autorización antes de crear el worktree.» «Trabajar desde una base actualizada de main.» «Crear ficha odd/tasks/automatizaciones-f8.md y espejo en Engram.» «Aplicar TDD RED → GREEN → REFACTOR cuando corresponda.» «Ejecutar pruebas focalizadas y gates obligatorios.» «Ejecutar suite completa de backend al cierre.» «Si se modifica frontend: npm ci, npm run build y npm test.» «Verificación independiente para cambios de alto riesgo.» «Native review según la configuración vigente.» «Repetir la aceptación E2E de F7 con proveedores mockeados.» «Verificar que no existan regresiones en F0–F7.»
- **S20 — Fuera de alcance y límites.** «Crear un backlog separado para producción con:» «Deploy por tag.» «Migraciones 084/085/086.» «Configuración y verificación de crons.» «Aprobación y registro de case_new_request y emergency_alert.» «Confirmación de hello_world.» «Configuración de notify.* y SMTP.» «Decisión de Resend SMTP vs API HTTP.» «Verificación de buzón y dominio.» «Smoke tests reales y rollback.» «NO ejecutar ninguna de estas acciones.» «No acceder al VPS, Meta, Resend ni realizar envíos reales. No modificar producción ni utilizar credenciales sin autorización. No realizar push, PR, merge o limpieza sin autorización explícita.»
- **S21 — Criterios de cierre e informe.** «Todos los pendientes funcionales estén resueltos y verificados.» «Los PARTIAL de la auditoría tengan resolución documentada.» «Los advisories estén resueltos o explícitamente aceptados por el owner como deuda técnica.» «Las pruebas y verificaciones obligatorias estén verdes.» «La aceptación E2E esté actualizada.» «No existan bloqueadores de desarrollo sin identificar.» «El backlog de producción esté separado y documentado.» «Entregar un informe final con: 1. Estado consolidado F0–F8. 2. Hallazgos y correcciones realizadas. 3. Evidencia real de pruebas. 4. Deuda técnica residual. 5. Pendientes exclusivos de producción. 6. Veredicto explícito: desarrollo cerrado o no cerrado.»

## Tasks

- **T1** — S1: backend F2 S19: lista dedicada de destinatarios autorizados para envío de prueba (persistencia/configuración admin, normalización/validación de WhatsApp y email con nombre, auditoría, bloqueo si vacía, validación en `POST /panel/api/notification-operations/test`). Tests RED→GREEN. Route: gentle-ai-worker. Commit: pendiente.
- **T2** — S1: panel F2 S19: administrar lista de destinatarios autorizados y reemplazar el ingreso libre del diálogo de prueba por desplegable filtrado por canal, estados vacío/error/denegado; tests, stories, `web/DESIGN_SYSTEM.md`, `docs/ops.md` §2.8.7. Route: gentle-ai-worker. Commit: pendiente.
- **T3** — S2: F6 retry de plantilla WhatsApp: preservar plantilla/parámetros/tipo y entregar por `deliver_template_message` sin pasar por `deliver_message`; idempotencia/dedupe/historial/auditoría/estados; tests dentro y fuera de ventana. Route: gentle-ai-worker. Commit: pendiente.
- **T4** — S3: F6 continuidad handoff: sincronizar `case.summary` y `Conversation.summary` sin arrastrar estados obsoletos; regresión del reset de 24 h y del contexto devuelto al bot. Route: gentle-ai-worker. Commit: pendiente.
- **T5** — S4, S5, S8: backend F5/F4: asunto fijo del email de prueba conservado en reintento/sweep, `selectinload` de `attempts_log`, consistencia de errores de validación Pydantic. Tests RED→GREEN. Route: gentle-ai-worker. Commit: pendiente.
- **T6** — S6, S7, S9, S10: frontend F5: retry desde `action`, aplicar uniones TS, `keepData` en refresh, mockear fetch en stories. Tests, build y `web/DESIGN_SYSTEM.md` si corresponde. Route: gentle-ai-worker. Commit: pendiente.
- **T7** — S11, S12: F4: centralizar/endurecer extracción de `error_code` desde `provider_error` sin migración innecesaria y reemplazar el test de concurrencia con sincronización determinista. Tests. Route: gentle-ai-worker. Commit: pendiente.
- **T8** — S13, S14, S15, S16: limpieza F6: helper único de descarte de `_pending`, un solo mapa en `TemplatePicker`, docstring veraz de `send_operator_template`, quitar `getattr` en `_conversation_context`. Tests de regresión. Route: gentle-ai-worker. Commit: pendiente.
- **T9** — S17, S18, S20: evidencia y documentación: buscar/reproducir aislado F1 S12 y registrar trazabilidad; actualizar auditoría F0–F6, handoff/tarea F7 obsoletos por #992 y acta E2E; verificar documentación de `META_WABA_ID`/`META_TEMPLATES_ACCESS_TOKEN` sin leer secretos; crear backlog separado de producción sin ejecutar acciones. Route: parent. Commit: pendiente.
- **T10** — S19, S21: verificación final: focalizadas, `quick`, `full` backend en base aislada, frontend `npm ci`/`npm run build`/`npm test`, E2E F7 mockeado, verificación independiente de alto riesgo, native review vigente, informe final con veredicto. Route: parent + gentle-ai-verify. Commit: pendiente (evidencia).

## Log

- **L1** (owner, mensaje original verbatim):

  > Retomá la iniciativa de Automatizaciones de Lumat y organizá la última etapa:
  >
  > # F8 — Cierre y estabilización de Automatizaciones
  >
  > ## Contexto
  >
  > Las fases F0–F7 ya fueron implementadas y mergeadas en main.
  >
  > - F0: Observabilidad — PR #977.
  > - F1: Ciclo seguro — PR #978.
  > - F2: Destinatarios — PR #981.
  > - F3: Plantillas Meta — PR #984.
  > - F4: Entrega y estados del proveedor — PR #985.
  > - F4 advisories — PR #986.
  > - F5: Panel de envíos — PR #988.
  > - F6: Plantillas de operador y continuidad del chat — PR #989.
  > - F7: Auditoría integral, E2E y runbook — PR #991.
  > - Correcciones previas al despliegue — PR #992, merge 238eea58f.
  >
  > La PR #992 resolvió el reenvío de las variables de Meta en Docker
  > Compose y los parámetros null en plantillas de clientes sin nombre.
  >
  > No repetir trabajo ya realizado. Verificar el estado actual de main
  > antes de asumir que un pendiente sigue vigente.
  >
  > ## Fuentes de contexto obligatorias
  >
  > - AGENTS.md.
  > - odd/handoffs/automatizaciones-f7.md.
  > - odd/acceptance/automatizaciones-f0-f6.md.
  > - odd/acceptance/automatizaciones-f0-f6-e2e.md.
  > - Fichas odd/tasks/automatizaciones-*.md.
  > - docs/ops.md, secciones 2.8.6 a 2.8.10.
  > - web/DESIGN_SYSTEM.md si corresponde.
  > - Engram: observaciones 7513, 7518 y 7521.
  > - Historial de commits y código vigente.
  >
  > Los handoffs son evidencia histórica, no una fuente de verdad
  > superior al código actual.
  >
  > ## Objetivo
  >
  > Cerrar todos los pendientes de desarrollo local de Automatizaciones,
  > sin mezclar este trabajo con el despliegue a producción ni con la
  > iniciativa de herramientas del asistente/MCP.
  >
  > ## 1. Auditoría inicial y reorganización
  >
  > Antes de implementar:
  >
  > - Revisar cada pendiente contra el código actual.
  > - Identificar cuáles siguen vigentes, cuáles fueron resueltos y
  >   cuáles requieren una decisión del owner.
  > - Revisar los advisories de las fases anteriores.
  > - Clasificar por severidad, impacto, dependencias y riesgo.
  > - Identificar posibles regresiones entre fases.
  > - Proponer unidades de trabajo coherentes y verificables.
  >
  > Presentarme el diagnóstico y el plan antes de comenzar a implementar.
  >
  > ## 2. Pendientes funcionales prioritarios
  >
  > ### F2 S19 — Destinatarios autorizados
  >
  > Revisar POST /panel/api/notification-operations/test.
  >
  > Actualmente la auditoría indica que un administrador puede dirigir
  > envíos de prueba a cualquier destinatario normalizado.
  >
  > - Definir la fuente de destinatarios autorizados.
  > - Evaluar la reutilización de configuraciones existentes.
  > - Validar en backend, no únicamente en frontend.
  > - Cubrir WhatsApp y email.
  > - Mantener permisos y auditoría.
  > - Incorporar pruebas positivas y negativas.
  > - Actualizar documentación y diseño del panel.
  >
  > Consultar conmigo las decisiones funcionales antes de implementarlas.
  >
  > ### F6 — Reintentos de plantillas WhatsApp
  >
  > Revisar el flujo «Reintentar entrega».
  >
  > Una plantilla fallida aparentemente se reintenta como texto libre
  > mediante deliver_message, lo que puede provocar rechazo de Meta
  > fuera de la ventana de 24 horas.
  >
  > - Preservar el tipo de mensaje, plantilla y parámetros.
  > - Respetar las políticas de Meta.
  > - Verificar idempotencia y prevención de duplicados.
  > - Mantener historial, auditoría y estados de entrega.
  > - Cubrir reintentos dentro y fuera de ventana.
  >
  > ### F6 — Continuidad tras derivación humana
  >
  > Investigar la inconsistencia entre case.summary y Conversation.summary.
  >
  > - Determinar qué información debe conservarse tras el handoff.
  > - Garantizar continuidad sin arrastrar estados obsoletos.
  > - Preservar el comportamiento del reinicio por inactividad de 24 h.
  > - Incorporar pruebas de regresión.
  >
  > ## 3. Pendientes técnicos
  >
  > ### F5 / F4-advisories
  >
  > - Pérdida del asunto fijo del email de prueba al reintentar por sweep.
  > - N+1 de attempts_log en to_notification_dict.
  > - UI que deriva retry desde status en vez de action.
  > - Tipos NotificationOperationChannel y NotificationOperationStatus
  >   sin aplicar.
  > - Consistencia de errores de validación Pydantic.
  > - Refresh que reemplaza contenido por skeleton.
  > - Stories con fetch no mockeado.
  > - Parser de provider_error en error_code.
  > - Test de concurrencia con join(timeout=1.0).
  >
  > ### F6
  >
  > - Duplicación del descarte de _pending entre graph.py y state.py.
  > - Duplicación de currentValues y selectedValues en TemplatePicker.
  > - Docstring de send_operator_template.
  > - Uso de getattr en _conversation_context.
  >
  > ### Configuración
  >
  > - Evaluar documentar META_WABA_ID y META_TEMPLATES_ACCESS_TOKEN
  >   en infra/.env.example mediante placeholders, únicamente si las
  >   políticas de acceso lo permiten.
  > - No acceder a secretos reales.
  >
  > No implementar refactors innecesarios. Cada cambio debe resolver
  > un problema comprobado o una deuda técnica justificada.
  >
  > ## 4. Evidencia y documentación
  >
  > ### F1 S12
  >
  > Revisar la evidencia RED faltante de la fase F1.
  > Recuperar evidencia histórica si existe o reproducir el fallo sobre
  > una versión anterior aislada.
  > No inventar resultados ni presentar una reproducción posterior
  > como evidencia histórica original.
  > Actualizar la auditoría F0–F6 conservando la trazabilidad de los
  > hallazgos originales y su resolución.
  >
  > ## 5. Verificación final
  >
  > - Seguir AGENTS.md y el flujo ODD del proyecto.
  > - Graph Check obligatorio.
  > - Solicitar autorización antes de crear el worktree.
  > - Trabajar desde una base actualizada de main.
  > - Crear ficha odd/tasks/automatizaciones-f8.md y espejo en Engram.
  > - Aplicar TDD RED → GREEN → REFACTOR cuando corresponda.
  > - Ejecutar pruebas focalizadas y gates obligatorios.
  > - Ejecutar suite completa de backend al cierre.
  > - Si se modifica frontend: npm ci, npm run build y npm test.
  > - Verificación independiente para cambios de alto riesgo.
  > - Native review según la configuración vigente.
  > - Repetir la aceptación E2E de F7 con proveedores mockeados.
  > - Verificar que no existan regresiones en F0–F7.
  >
  > ## 6. Fuera de alcance
  >
  > Crear un backlog separado para producción con:
  >
  > - Deploy por tag.
  > - Migraciones 084/085/086.
  > - Configuración y verificación de crons.
  > - Aprobación y registro de case_new_request y emergency_alert.
  > - Confirmación de hello_world.
  > - Configuración de notify.* y SMTP.
  > - Decisión de Resend SMTP vs API HTTP.
  > - Verificación de buzón y dominio.
  > - Smoke tests reales y rollback.
  >
  > NO ejecutar ninguna de estas acciones.
  >
  > No acceder al VPS, Meta, Resend ni realizar envíos reales.
  > No modificar producción ni utilizar credenciales sin autorización.
  > No realizar push, PR, merge o limpieza sin autorización explícita.
  >
  > ## 7. Criterios de cierre
  >
  > La iniciativa de desarrollo podrá considerarse cerrada cuando:
  >
  > - Todos los pendientes funcionales estén resueltos y verificados.
  > - Los PARTIAL de la auditoría tengan resolución documentada.
  > - Los advisories estén resueltos o explícitamente aceptados
  >   por el owner como deuda técnica.
  > - Las pruebas y verificaciones obligatorias estén verdes.
  > - La aceptación E2E esté actualizada.
  > - No existan bloqueadores de desarrollo sin identificar.
  > - El backlog de producción esté separado y documentado.
  >
  > Entregar un informe final con:
  >
  > 1. Estado consolidado F0–F8.
  > 2. Hallazgos y correcciones realizadas.
  > 3. Evidencia real de pruebas.
  > 4. Deuda técnica residual.
  > 5. Pendientes exclusivos de producción.
  > 6. Veredicto explícito: desarrollo cerrado o no cerrado.
  >
  > IMPORTANTE: comenzá únicamente con la auditoría y reorganización.
  > Presentame el plan priorizado antes de escribir código.

- **L2** (owner, respuestas a las decisiones de F8, verbatim):
  - Plan y worktree: «Sí: aprobar y crear worktree» («Creo /home/stefan/repos/lumat-agent-odd-automatizaciones-f8 desde origin/main d05bf278, rama odd/automatizaciones-f8, ficha F8 y espejo Engram.») El worktree se creó finalmente desde el `origin/main` actualizado `9ce529de9` (PR #994 del panel, sin relación con Automatizaciones) con rama `odd/automatizaciones-f8`.
  - F2 S19: «Lista dedicada de destinatarios autorizados, configurable desde el panel exclusivamente por administradores. Debe admitir múltiples números de WhatsApp y correos electrónicos, con nombre identificativo. Validación obligatoria en backend, registro de auditoría y bloqueo de envíos si la lista está vacía. En el panel, seleccionar destinatarios autorizados mediante un desplegable, sin ingreso libre al momento de enviar la prueba.»
  - F1 S12: «Buscar y, si falta, reproducir aislado» («Buscar evidencia histórica; si no existe, reproducir los tres fallos en copia aislada de un commit anterior y rotularlo como reproducción posterior.»).

- **L3** (auditoría inicial y preparación, 2026-12-20):
  - Base auditada contra `origin/main` `9ce529de9`: F0–F7 y #992/#993/#994 presentes; #994 tocó `app/webhook/ingest.py` y `web/src/types.ts` (revisar al implementar S11/S7). El checkout principal estaba en `main` con cambios concurrentes ajenos; todo el trabajo va en el worktree `../lumat-agent-odd-automatizaciones-f8`.
  - Diagnóstico: F2 S19 abierto; F6 retry de plantilla abierto (`deliver_message`/`send_text`); F6 handoff abierto (`case.summary` sin `Conversation.summary`; reset 24 h correcto); los 9 advisories F5/F4 abiertos; los 4 advisories F6 abiertos; F1 S12 brecha de evidencia abierta; handoff F7 con pendientes 1–2 ya resueltos por #992 y acta E2E con observación previa al fix; `infra/docker-compose.yml:99-105` reenvía las dos variables Meta; `docs/ops.md` documenta placeholders de `infra/.env.example` (archivo no leído por política de seguridad). Sin regresiones observadas entre fases; F6 sin baseline separado (brecha de verificación).
  - Graph Check: `graphify . --update` y `graphify cluster-only . --no-viz` sobre el worktree (grafo actualizado a `9ce529de9`, 19420 nodos, 53371 edges, 1123 comunidades; `GRAPH_REPORT.md` regenerado). Consultas a registrar en cada tarea.
  - TDD y commits: T1–T8 se implementan con RED→GREEN y verificación focalizada; commits convencionales por unidad de trabajo; sin push/PR/merge/deploy.
