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

- **T1** — S1: backend F2 S19: lista dedicada de destinatarios autorizados para envío de prueba (persistencia/configuración admin, normalización/validación de WhatsApp y email con nombre, auditoría, bloqueo si vacía, validación en `POST /panel/api/notification-operations/test`). Tests RED→GREEN. Route: gentle-ai-worker. Commit: `b3a19f789`.
- **T2** — S1: panel F2 S19: administrar lista de destinatarios autorizados y reemplazar el ingreso libre del diálogo de prueba por desplegable filtrado por canal, estados vacío/error/denegado; tests, stories, `web/DESIGN_SYSTEM.md`, `docs/ops.md` §2.8.7. Route: gentle-ai-worker. Commit: `ce8868714`.
- **T3** — S2: F6 retry de plantilla WhatsApp: preservar plantilla/parámetros/tipo y entregar por `deliver_template_message` sin pasar por `deliver_message`; idempotencia/dedupe/historial/auditoría/estados; tests dentro y fuera de ventana. Route: gentle-ai-worker. Commit: `d4994c05b`.
- **T4** — S3: F6 continuidad handoff: sincronizar `case.summary` y `Conversation.summary` sin arrastrar estados obsoletos; regresión del reset de 24 h y del contexto devuelto al bot. Route: gentle-ai-worker. Commit: `565972313`.
- **T5** — S4, S5, S8: backend F5/F4: asunto fijo del email de prueba conservado en reintento/sweep, `selectinload` de `attempts_log`, consistencia de errores de validación Pydantic. Tests RED→GREEN. Route: gentle-ai-worker. Commit: `08b32c7e8`.
- **T6** — S6, S7, S9, S10: frontend F5: retry desde `action`, aplicar uniones TS, `keepData` en refresh, mockear fetch en stories. Tests, build y `web/DESIGN_SYSTEM.md` si corresponde. Route: gentle-ai-worker. Commit: `006e434de`.
- **T7** — S11, S12: F4: centralizar/endurecer extracción de `error_code` desde `provider_error` sin migración innecesaria y reemplazar el test de concurrencia con sincronización determinista. Tests. Route: gentle-ai-worker. Commit: `54ab0c421`.
- **T8** — S13, S14, S15, S16: limpieza F6: helper único de descarte de `_pending`, un solo mapa en `TemplatePicker`, docstring veraz de `send_operator_template`, quitar `getattr` en `_conversation_context`. Tests de regresión. Route: gentle-ai-worker. Commit: `de6deb765` (+ stubs de test `6cd0f18ff`).
- **T9** — S17, S18, S20: evidencia y documentación: buscar/reproducir aislado F1 S12 y registrar trazabilidad; actualizar auditoría F0–F6, handoff/tarea F7 obsoletos por #992 y acta E2E; verificar documentación de `META_WABA_ID`/`META_TEMPLATES_ACCESS_TOKEN` sin leer secretos; crear backlog separado de producción sin ejecutar acciones. Route: parent. Commit: `c26a33f81`.
- **T10** — S19, S21: verificación final: focalizadas, `quick`, `full` backend en base aislada, frontend `npm ci`/`npm run build`/`npm test`, E2E F7 mockeado, verificación independiente de alto riesgo, native review vigente, informe final con veredicto. Route: parent + gentle-ai-verify. Commit: pendiente (evidencia).
- **T11** — F2.1 / S1 (cierre): validación estricta de email reutilizando `normalize_recipient_list` (recetas y allowlist de prueba), consistencia backend/frontend, tests positivos/negativos/regresión, sin mutar configuraciones almacenadas. Route: gentle-ai-worker.
- **T12** — F2.3 / S21 (cierre): test explícito de destinatario agregado a mitad de período (recibe el tick siguiente, existentes no duplican, cerrados no se backfillean), documentar semántica aceptada y deuda F0–F4, corregir drifts documentales F0.1/F0.2/F0.3, mantener backlog de producción separado. Route: parent.
- **T13** — S19/S21 (cierre): verificación final post-correcciones (gates, full backend, frontend, E2E F7 mockeado, verificación independiente, native review acotada T5–T8, auditoría/acta/ficha/Engram). Route: parent + gentle-ai-verify.
- **T14** — R2-001/R2-002: recuperar modelo tipado de `/notification-operations/test` con validación centralizada y OpenAPI documentado, y unificar `TEST_SEND_SOURCE_ENTITY` en productor/consumidor (allowlist, retry/sweep con asunto fijo correcto); tests de regresión RED→GREEN. Route: parent.
- **T15** — R3-001: no inventar `error_code` al parsear `provider_error` sin código con título/razón numéricos, consistencia webhook/persistencia/replay/historial/auditoría y compatibilidad con registros históricos; tests de regresión RED→GREEN. Route: parent.
- **T16** — Verificación final y preparación de publicación: origin/main, focused, quick/shape, full backend aislado, frontend npm ci/build/test, E2E F7+probes, verificación independiente, native review, documentación/Engram y estrategia de PR; sin push/PR/merge/limpieza. Route: parent + gentle-ai-verify.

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

- **L4** (implementación T1–T9 y corrección del blocker S1, 2026-12-20):
  - **T1 `b3a19f789`** (S1 backend): `notify.test_authorized_recipients`, `GET/PUT /panel/api/notification-operations/authorized-recipients` admin-only, normalización/dedupe WhatsApp+email con nombre, auditoría `settings.change`, `POST .../test` bloquea lista vacía y destinatario no autorizado con 422 sin crear operación/intento/auditoría. TDD RED 8 failed → GREEN `tests/functional/test_api_notification_operations.py tests/unit/test_settings.py` **108 passed**.
  - **T2 `ce8868714`** (S1 panel): diálogo admin de destinatarios autorizados, desplegable filtrado por canal sin texto libre, estados vacío/error/denegado, mocks de stories; `web/DESIGN_SYSTEM.md` y `docs/ops.md` §2.8.7 actualizados. RED 9 failed/28 passed → GREEN focal 37+2; `npm ci`, `npm run build`, `npm test` **130 archivos / 1742 tests**.
  - **T3 `d4994c05b`** (S2): retry de plantilla resuelve/valida payload almacenado, preserva event/name/variables/params y entrega por `deliver_template_message`/`notify.send_template`; `deliver_message` rutea payload template para no caer a texto; rechaza plantilla inválida/no aprobada sin fallback. RED 12 failed → GREEN focal 63 funcionales + 30 integración + 20 assistant retry + 3 import-cycle; `docs/ops.md` §2.8.8 actualizado.
  - **T4 `565972313`** (S3): `create_handoff_case` sincroniza `case.summary` y `Conversation.summary` en éxito y fallbacks (incluido cost-blocked) reemplazando summary obsoleto; reset 24 h y retorno al bot preservados. RED 4 failed → GREEN 97 handoff/continuidad + 119 funcionales + 52 relacionados.
  - **T5 `08b32c7e8`** (S4/S5/S8): asunto fijo del email de prueba preservado en retry/sweep vía `_send_operation_email` y `source_entity == "test"`; `selectinload(NotificationOperation.attempts_log)` en listado; validación route-local del body de test-send con 422 string consistente. RED 3 failed/1 passed → GREEN focal 175 passed.
  - **T6 `006e434de`** (S6/S7/S9/S10): UI retry desde `action` (no status), uniones TS aplicadas, `keepData: true` en refresh, test de stories sin fetch sin mockear. RED 2 failed/41 + 2 errores TS → GREEN 43 focal + build; `npm test` 130 archivos / 1746 tests (luego 1747 al sumar el fix de T8).
  - **T7 `54ab0c421`** (S11/S12): formato/parseo canónico y escapado de `provider_error`/`error_code` sin migración; test de concurrencia con Event + `pg_stat_activity` y verificación de falla al quitar el lock. RED 3 unit failed + integration failed → GREEN 8 unit + 20 provider-status + 52 webhook ingest + 58 notificaciones; `docs/ops.md` §2.8.6 actualizado.
  - **T8 `de6deb765` + `6cd0f18ff`** (S13–S16): `drop_pending_capture` compartido, `TemplatePicker` con un solo mapa, docstring corregido y acceso directo a `ConversationState.previous_context/summary`; stubs de `tests/unit/test_prompts.py` alineados con los campos declarados. 272 backend + 66 frontend + build; `scripts/test.sh quick` posterior exit 0.
  - **T9 `c26a33f81`** (S17/S18/S20): evidencia F1 S12 (búsqueda histórica sin registro original; reproducción posterior aislada: pre-T1 `1ca3c3ea4` test assistant falla `True is not False`, pre-T2 `f10c17d31` ráfaga `13 == 0` y resumen `1 == 0`, HEAD `de6deb7` `3 passed`), resoluciones F8 en la auditoría (G1/G2 + advisories), addendum F8 al acta E2E, E2E adaptado a la allowlist y backlog separado `odd/backlogs/automatizaciones-produccion.md`; probes F7/E2E `6 passed`. El archivo de ejemplo de entorno de infraestructura no se leyó por política; `docs/ops.md` documenta placeholders y compose reenvía las variables Meta.
  - **Blocker S1 de verify independiente — fix `ecab37fb8`**: la verificación independiente detectó que una operación `test` podía reenviarse por sweep/retry tras vaciar o quitar el destinatario de la allowlist. `test_send_block_reason` centraliza la revalidación; `process_operation` bloquea antes del claim (sin proveedor/intento, marca `cancelled` y audita `notification.test_send_blocked`); `POST .../retry` devuelve 409 `notification_not_retryable` antes de mutar/auditar; 4 tests nuevos RED→GREEN. Focal: 22 functional + 18 integration + 6 probes/E2E; `docs/ops.md` §2.8.7 actualizado.
  - **Gates parciales**: `scripts/test.sh shape origin/main` exit 0 (sin superficies shape); `scripts/test.sh quick` exit 0 (gate+unit); frontend `npm ci` + `npm run build` + `npm test` exit 0 (**130 archivos / 1747 tests**). Pendiente en L5: full backend post-fix, E2E explícito, re-verify independiente y native review.

- **L5** (verificación final T10 y re-verificación independiente, 2026-12-20):
  - **Regresión detectada y corregida en la primera full post-fix**: `pytest tests/ -q -o addopts=''` sobre base aislada `lumat_automatizaciones_f8` dio `1 failed, 6405 passed` en `tests/integration/test_assistant_hardening_verifier_probes.py::test_s2_s3_provider_call_holds_no_tx_and_mismatch_commits_once`: el ruteo de templates agregado en T3 abría un `session_scope()` extra que cometía de más en `deliver_message` para mensajes de texto (2 commits donde se espera 1). Corregido en `7f00cb760` usando `SessionLocal()` en la lectura previa del payload; focal `test_s2_s3_provider_call_holds_no_tx_and_mismatch_commits_once` + templates `26 passed`; `scripts/test.sh quick` exit 0.
  - **Full suite final**: `DATABASE_URL=postgresql+psycopg://app:app@localhost:5986/lumat_automatizaciones_f8 TEST_ADMIN_DB_URL=postgresql://lumat:lumat@localhost:5986/lumat_automatizaciones_f8 FASTEMBED_CACHE_PATH=/home/stefan/.cache/lumat-fastembed .venv/bin/python -m pytest tests/ -q -o addopts=''` → **`6406 passed, 2 warnings in 1185.86s (0:19:45)`, exit 0**. Warnings conocidos de entorno: coroutine `_publish_all` never awaited en `test_webhook_ingest.py::test_startup_sweep_reprocesses_received` y UserWarning de fastembed mean pooling en `test_projects_spec.py::test_find_prefers_exact_slug_without_embedding`.
  - **Gates**: `bash scripts/test.sh shape origin/main` exit 0 (sin superficies shape → full no obligatorio por shape, igualmente corrida por cierre); `bash scripts/test.sh quick` exit 0 (gate+unit); frontend `cd web && npm ci && npm run build && npm test` exit 0 (**130 archivos / 1747 tests**).
  - **E2E F7**: `pytest tests/integration/test_acceptance_automatizaciones_e2e.py -o addopts='' -q` → **`2 passed in 32.97s`**, exit 0, con proveedores externos mockeados y sin envíos reales; probes F7 + E2E `6 passed` en la corrida combinada previa. Acta actualizada en `odd/acceptance/automatizaciones-f0-f6-e2e.md`.
  - **Verificación independiente (1ª, `gentle-ai-verify`)**: S2–S18 y S20 MET; **S1 PARTIAL con blocker** (allowlist reenviable por sweep/retry tras vaciarla/quitar destinatario). Focalizados: 127 + 187 + 3 + 22 backend, 50 frontend, build no mutante; probe S1 propio reprodujo 2 fallas; probe diferencial S11 exit 0. Corregido en `ecab37fb8` (ver L4) con 4 tests nuevos RED→GREEN.
  - **Re-verificación independiente (2ª, `gentle-ai-verify` sobre HEAD `7f00cb760`)**: **S1 MET** (blocker resuelto; `test_send_block_reason` + `process_operation` + retry 409 antes de mutar/auditar; probes independientes WhatsApp y sweep/retry bloqueados sin proveedor/intento/auditoría; autorizados y no-test preservados); **S2 MET** (`7f00cb760` sin commit extra; template rutea a `send_template` con 2 commits; mismatch 0 llamadas/1 commit/`FAILED`/attempts 0; retries dentro/fuera de ventana y duplicados verdes); S3–S18/S20 sin cambios y MET. Comandos: `pytest tests/unit/test_settings.py tests/functional/test_api_notification_operations.py -q` → **114 passed**; `pytest tests/functional/test_api_conversation_templates.py tests/integration/test_assistant_hardening_verifier_probes.py tests/integration/test_notifications.py tests/functional/test_f6_verifier_probes.py -q` → **51 passed**; probe independiente S1/S2 en scratch → **5 passed**. La re-verificación dejó DBs temporales `lumat_f8_verify*` y scratch en `/tmp` por bloqueo de seguridad a `DROP DATABASE`; la base aislada `lumat_automatizaciones_f8` permanece como evidencia local.
  - **Cierre documental**: `odd/acceptance/automatizaciones-f0-f6.md` «Resoluciones F8» conserva los 89 specs/87 MET/2 PARTIAL históricos y documenta G1 (reproducción posterior aislada, no histórica), G2 resuelto y advisories resueltos; `odd/tasks/automatizaciones-ciclo-seguro.md` L4; `odd/acceptance/automatizaciones-f0-f6-e2e.md` addendum y re-ejecución; `odd/backlogs/automatizaciones-produccion.md` separado y sin ejecutar; `docs/ops.md` §2.8.6–§2.8.10 actualizado con contratos F8.
  - **Deuda residual**: no bloqueantes documentados en la auditoría (follow-ups F0–F4 y decisiones Meta/Resend/producción); pendientes exclusivos de producción listados en el backlog separado. Sin acciones en VPS/Meta/Resend/producción, sin secretos accedidos, sin push/PR/merge/limpieza de worktree/ramas.
  - **Native review RDD**: el switch está encendido (`gentle-ai review mode status`: receipt-driven development on, global on). Se ejecuta sobre el commit final de esta ficha; el resultado/lienzo se registra en el informe final de la sesión.

- **L6** (native review RDD y cierre final del árbol corregido, 2026-12-20):
  - **Full suite final sobre árbol corregido (`4bc18e016`)**: `pytest tests/ -q -o addopts=''` con base aislada `lumat_automatizaciones_f8` → **`6407 passed, 2 warnings in 1267.02s (0:21:07)`, exit 0** (mismos 2 warnings de entorno conocidos). `scripts/test.sh quick` exit 0; E2E explícito `2 passed in 33.97s`; frontend sin cambios posteriores a `npm ci` + `npm run build` + `npm test` (130 archivos / 1747 tests, exit 0). `scripts/test.sh shape origin/main` exit 0.
  - **Native review full-branch bloqueada por presupuesto de contexto**: assess `origin/main..HEAD` committedOnly con escalate item 2 → risk high, reviewDue true; `gentle_review_run` terminó `blocked` con `lens_context_budget_exceeded` (lineage `review-360edb606f2f1851`, sin autoridad creada, `not_started`). El proveedor indicó dividir en slices más chicos; se revisaron slices con autoridad nativa propia:
    - Slice F2 S19 (`837bd0b0c..ce8868714`, T1+T2): **closed/aprobado**, lineage `review-a799988b13ce51e8`, autoridad quemada `gentle-ai.review-acknowledged/v1`; advisory informativo `R2-AUTHORIZED-OVERRIDE` (readability WARNING, `web/src/components/pages/AutomationRecipesPage.tsx:375`): claim «The added authorizedOverride cache is a second source of truth that permanently takes precedence over authorizedRecipients.data and is never cleared after a successful save. Any subsequent authorized-recipients reload or retry is therefore silently masked, while rendering is still gated by the hook's separate authorizedState, so the allowlist UI can remain stale or inconsistent.»
    - Slice fixes finales (`6cd0f18ff..4abac3981`, `ecab37fb8`+`7f00cb760`+docs): **closed/aprobado**, lineage `review-8ecafcb32227d2cd`, autoridad quemada, sin advisories.
    - Slice F6 retry+handoff (`ce8868714..565972313`, T3+T4): **stopped/escalado** (`native_stop_required`), lineage `review-f09b9ebfacee30f5`, blocker R3-001/R1-001/R4-001: `_retry_operator_message` enrutaba el retry de plantilla a `deliver_template_message` sin reenviar `recipient`, saltando la verificación de teléfono aprobado; corregido en `4bc18e016` (pasa `recipient=recipient` y resuelve el teléfono del panel dentro de la transacción de claim) con test de regresión `test_template_retry_with_approved_recipient_rejects_conversation_phone_mismatch`; non-blocking R4-002 (carrera de teléfono en ruta sin recipient explícito) también corregido con `phone: str | None` y lectura dentro del claim.
    - Slice corrección de recipient (`4abac3981..4bc18e016`): **closed/aprobado**, lineage `review-5ab85b42cee309ad`, autoridad quemada, sin advisories.
  - **Cobertura native review**: slices de alto riesgo revisados y aprobados; el slice intermedio T5–T8 no tuvo lineage nativo propio por el bloqueo de presupuesto del candidato completo (cubierto por verificación independiente y suites completas). El advisory informativo `R2-AUTHORIZED-OVERRIDE` queda como deuda residual no bloqueante para decisión del owner.
  - **Estado final**: rama local `odd/automatizaciones-f8` con 15 commits sobre `origin/main` `9ce529de9`; sin push, PR, merge, limpieza de worktree/ramas ni acciones sobre producción/VPS/Meta/Resend. Base de test aislada `lumat_automatizaciones_f8` y DBs temporales de verify permanecen sin borrar por restricción de limpieza/safety.

- **L7** (cierre post-advisory R2/R3, integración con origin/main y revisión final, 2026-12-20):
  - **R2-AUTHORIZED-OVERRIDE resuelto (`77bd5f213`)**: se eliminó el estado paralelo `authorizedOverride`; `useAsyncData` expone `mutate` como única fuente canónica y el panel guarda con `authorizedRecipients.mutate(result)`, de modo que un reload posterior del servidor sí actualiza la lista. Pruebas nuevas: hook (`mutate` no enmascara reload) y panel (guardar y recargar desde servidor muestra la lista del servidor, no el cache local); focalizados `AutomationRecipesPage.test.tsx` + `useAsyncData.test.tsx` **45 passed**, build OK.
  - **Native review del slice R2**: lineage `review-2864e94e41aa4fef` **closed/aprobado** (autoridad quemada), con advisory informativo `R3-001` (reliability WARNING, `web/src/hooks/useAsyncData.ts:36-41`): «The new `mutate` updates visible data and state without cancelling or versioning an effect-driven fetch already in flight... a delayed pre-save authorized-recipient GET or failure can replace the just-saved recipient list...». Corregido en `a009fe2f6`: generación monótona `requestIdRef` invalida fetch en vuelo al mutar y descarta éxitos/errores tardíos; tests de regresión de éxito y error stale mientras hay fetch pendiente. Native review del fix: lineage `review-d98c6d2e8cc3413d` **closed/aprobado**, sin advisories.
  - **Integración con origin/main**: `origin/main` había avanzado a `f6e90c5f1` (#995 release v2026.12.11 + #996 registro de deploy); merge local `900a6d150` sin conflictos, sólo metadatos/CHANGELOG/docs/pyproject/uv.lock, sin cambios de código de Automatizaciones. Sin push.
  - **Verificación completa post-merge**: `scripts/test.sh shape origin/main` exit 0; `scripts/test.sh quick` + E2E/probes → exit 0 y **`6 passed in 34.58s`** (2 E2E + 4 probes F7, proveedores mockeados); backend full post-merge `pytest tests/ -q -o addopts=''` en base aislada `lumat_automatizaciones_f8` → **`6407 passed, 2 warnings in 1214.47s (0:20:14)`, exit 0** (código backend idéntico entre `900a6d150` y `a009fe2f6`; sólo cambió frontend después); frontend final aislado `npm ci` + `npm run build` + `npm test` → **130 archivos / 1750 tests**, exit 0. La primera corrida frontend post-merge falló por 8 timeouts/errores de workers Vitest al competir con `quick` en la misma máquina; rerun aislado verde, no defecto de código.
  - **Follow-ups F0–F4 revisados y clasificados** en `odd/acceptance/automatizaciones-f0-f6.md` («Deuda técnica residual no bloqueante y clasificación de follow-ups F0–F4»): único bug funcional local barato **F2.1** (regex email laxa); F2.3 semántica aceptada a decidir/documentar; F2.5/F4.1 dependencia operativa de producción (emergencias email-only con `owner_whatsapp=""`); F3.1/F4.1 backlog producción/owner; resto deuda técnica/documental. Backlog de producción actualizado en `odd/backlogs/automatizaciones-produccion.md`.
  - **Estado final rama**: HEAD de código `a009fe2f6` + merge local `900a6d150` + commits de docs; sin push, PR, merge a main, limpieza, producción/VPS/Meta/Resend. Base aislada y DBs temporales de verify permanecen sin borrar por restricción de limpieza.

- **L8** (continuación F2.1/F2.3/deuda y verificación final, 2026-12-20):
  - **F2.1 corregido (`517c773fe`)**: `app/services/recipes.py` reemplaza `_EMAIL_RE` laxa por `_is_valid_email` (un solo `@`; local dot-atom ASCII 1–64; dominio DNS con labels 1–63; TLD ≥2 letras o `xn--`; total ≤254) usado por `normalize_recipient_list`, que ya era el validador único de instalaciones de receta, `notify.test_authorized_recipients` (`settings.normalize_test_recipient`) y `automation.resolve_recipients`. Mensaje `ValueError` existente preservado (`parameter {key}[{index}] is not a valid email address`). RED focal `12 failed, 141 passed` → GREEN focal `153 passed`. Tests en `tests/integration/test_automation_recipients.py` (casos malformados y formas válidas con normalización/dedupe), `tests/functional/test_api_automation_recipients.py` (422 sin persistir), `tests/unit/test_settings.py` (allowlist), `tests/functional/test_api_notification_operations.py` (payload malformado sin guardar/auditar + regresión de fila legacy malformada: GET devuelve `[]` sin reescribir valor/`updated_at`/auditoría y un PUT válido posterior guarda y audita). Sin mutación de configuraciones almacenadas ni migraciones; sin cambios web (el panel ya muestra el 422 del backend inline; grep backend confirma que `recipes` es el único validador de email, `notify.owner_email` sin validador queda fuera de alcance).
  - **F2.3 cubierto y documentado (`68c537695`)**: `test_summary_recipient_changes_never_duplicate_or_backfill_a_period` afirma explícitamente que el destinatario agregado a mitad de período recibe el resumen en el tick siguiente (`a,b,c` cada 1), los existentes no se duplican, el período cerrado no se backfillea para el agregado posterior y el día siguiente entrega sólo a los vigentes; `docs/ops.md` §2.8.2 documenta la semántica.
  - **Deuda y drifts (`941275ef3`)**: `docs/ops.md` corrige `app/ops/worker.py:27`, documenta `LUMAT_OPS_STALE_SECONDS` (default 900 s) en §2.8.10 y la validación de email en §2.8.7; `app/models.py` y `db/migrations/082_ops_heartbeats.sql` citan `082_ops_heartbeats.sql` (sólo comentario; el runner no guarda checksum); `odd/acceptance/automatizaciones-f0-f6.md` registra F0.1–F0.3 resueltos, F2.1/F2.3 resueltos/documentados y deuda residual F0–F4 aceptada con justificación/impacto; `odd/backlogs/automatizaciones-produccion.md` actualizado y separado (dependencia SMTP/email de emergencias con `owner_whatsapp` vacío, Meta `case_new_request`/`emergency_alert`, Resend SMTP vs API HTTP, migraciones 084/085/086, crons, deploy/tag, smoke/rollback; nada ejecutado).
  - **Verificación**: focused F2.1+F2.3 `154 passed in 9.73s`; E2E F7 + probes F7 mockeados `6 passed in 34.72s` (2 E2E + 4 probes, sin envíos reales); frontend `npm run build` exit 0 y `npm test` `130 archivos / 1750 tests` exit 0 (199.42s; primera corrida completa tuvo 1 fallo flaky de `AgentChat.test.tsx` bajo carga, el archivo aislado dio 97 passed y el rerun completo quedó verde); `bash scripts/test.sh quick` exit 0 con las envs aisladas exportadas; `bash scripts/test.sh shape origin/main` exit 3 porque los comentarios tocaron `app/models.py` y `db/migrations/*` → full obligatoria; backend full en base aislada `lumat_automatizaciones_f8`: **`6419 passed, 2 warnings in 1317.35s (0:21:57)`, exit 0** (mismos 2 warnings de entorno conocidos). Probe durable de verificación `d4d7e76fa` (`tests/functional/test_verifier_f8_continuation_probes.py`): 3 passed.
  - **Verificación independiente (`gentle-ai-verify`)**: F2.1 MET (validador compartido, 422 sin efectos, límites y legacy fail-closed sin reescritura), F2.3 MET (test y docs), drifts documentales MET, deuda/backlog MET; probes independientes propios 5 passed + 3 passed; sin regresiones; `Risk: none`.
  - **Slice y límites**: commits nuevos `517c773fe..d655e7e23` (6 commits: F2.1, F2.3, docs/drifts, probe verifier, cierre documental y native review T5–T8; rango total sobre `origin/main` 26 commits / ~3790 líneas autoradas, >400 → se registra el boundary; la forma de entrega/PR queda para decisión de publicación). Sin push, PR, merge a main, limpieza, producción/VPS/Meta/Resend ni acceso a secretos. Native review T5–T8 acotada: ver L9.

- **L9** (native review acotada T5–T8, 2026-12-20):
  - **Candidato y preparación**: rango committedOnly `56597231304f85f6ad6f1cd59f023e363701f0d6..de6deb765723e40ec822fb76265fdfa9f1a3ba08` (T5 `08b32c7e8`, T6 `006e434de`, T7 `54ab0c421`, T8 `de6deb765`), `untrackedScope: exclude`, sin `requestContextPath` para presupuesto; checkout temporal `--detach de6deb765` con árbol limpio verificado y vuelta a `odd/automatizaciones-f8` (`a37374d14`) sin cambios. Antes, `assess` del candidato de continuación `2976d2c05..941275ef3` dio `risk: medium`, `reviewDue: false` (`under_budget`), sin lineage iniciado; la revisión T5–T8 se ejecutó por pedido explícito del owner.
  - **Resultado**: lineage `review-80c9a72714589edb` **closed / aprobado** (`native-approved-acknowledgement-completed`, autoridad quemada `gentle-ai.review-acknowledged/v1`, entrega según política ordinaria del repositorio). Forecast de captura: `transport: pi_host_relay`, `model_runs: 4`, `lenses: [review-risk, review-resilience, review-readability, review-reliability]`; los 4 revisores completaron. Sin hallazgos bloqueantes ni transición de corrección.
  - **Advisories informativos (no bloqueantes, no reabren el review, pendientes de decisión del owner)**:
    - `R2-001` (readability, WARNING, `app/panel/api/routes/notifications.py:172`): claim del reviewer: «Changing the test-send payload from the typed request model to `body: Any` and reimplementing its checks inline removes the request field schema from static and OpenAPI contracts while leaving the old payload model defined. The endpoint now has two representations of the accepted payload that can drift, making future validation changes unsafe. Keep a single typed request model or remove the obsolete model and centralize the manual validation while preserving the exact 422 details.»
    - `R2-002` (readability, SUGGESTION, `app/services/notifications.py:328`): claim del reviewer: «The new fixed-subject branch keys test email delivery on `operation.source_entity == TEST_SEND_SOURCE_ENTITY`, but the panel endpoint still writes the literal test marker rather than using this constant. The producer and consumer therefore share an implicit string contract; changing either side independently would silently send retries or sweeps with the generic subject. Expose and reuse one marker or encode an explicit operation kind.»
    - `R3-001` (reliability, WARNING, `app/webhook/ingest.py:291-294`): claim del reviewer: «A missing-code error entry whose title or reason is purely numeric is still classified as a provider error code during replay. The initial webhook path returns no error_code because no code field was present, while parsing the stored provider_error later returns those digits as a code, producing inconsistent audit data. This edge behavior predates the refactor but contradicts the newly documented guarantee that missing-code entries do not invent codes.»
  - **Cierre**: con esta revisión queda cubierta la brecha native review T5–T8; el slice T1–T9 y la continuación F2.1/F2.3/docs tienen autoridad nativa aprobada o `reviewDue: false` según assess. Sin push, PR, merge, limpieza ni acciones de producción.

- **L10** (resolución de advisories R2-001/R2-002/R3-001 y verificación final, 2026-12-20):
  - **Graph Check (antes de editar)**: `graphify query "test send notification endpoint payload validation"` y `graphify query "provider error format webhook ingest error_code"`; nodos/aristas consultados: `send_test_notification()`, `app/panel/api/routes/notifications.py`, `app/services/notifications.py`, `settings.py`, `_delivery_error()`, `_error_code_from_message()`, `_parse_provider_error()`, `app/webhook/ingest.py`, `app/panel/api/serializers.py`, `tests/functional/test_api_notification_operations.py`, `tests/unit/test_webhook_statuses.py`, `tests/integration/test_notification_provider_status.py`; comunidades `ingest.py`, `services/notifications.py`.
  - **R2-001 (`ab1227fa5`)**: `TestNotificationBody` tipado (`channel: Literal["whatsapp","email"]`, `recipient`, `message`) vuelve a ser el body de `POST /panel/api/notification-operations/test`, expuesto en OpenAPI (`requestBody` → `#/components/schemas/TestNotificationBody`, enum de canal y campos requeridos). Un único `_validated_test_notification_payload` / `model_validator(mode="before")` centraliza la validación y preserva exactamente los 422 existentes (`invalid request body`, `invalid channel`, `invalid recipient`, `message must be between 1 and 1000 characters`) y su orden; la ruta sólo consume `body.channel/recipient/message`. Permisos admin, allowlist, bloqueo 422 y auditoría intactos; tests de contrato OpenAPI, cuerpos no-objeto/tipos inválidos y no-efectos laterales.
  - **R2-002 (`ab1227fa5`)**: productor (`source_entity`/`source_id`), revalidación de retry y de sweep y consumidor de asunto fijo usan la única constante `TEST_SEND_SOURCE_ENTITY` en `app/services/notifications.py` (sin literales `"test"` duplicados en el contrato backend); test con marcador alternativo monkeypatched prueba que envío inicial, retry y sweep conservan `TEST_SEND_EMAIL_SUBJECT`; operaciones no-test siguen con asunto genérico y allowlist revalida. Observación no bloqueante: el label de display del panel `source_entity === 'test'` en `web/src/components/pages/AutomationRecipesPage.tsx:158` queda como literal de UI, sin efecto en el contrato de envío/asunto.
  - **R3-001 (`e685497cd`)**: `_format_delivery_error_entry` escribe `sin código: ` delante de entradas sin código cuyo texto se leería como un código numérico legado; `_parse_provider_error` mapea ese marcador a `code=None` y `_error_code_from_message` no inventa códigos, manteniendo compatibilidad con registros históricos (`"131053 — Audio rejected"`, `"500"`, multi-código legado). Webhook inicial, persistencia en attempt/operation, replay con mirror atrasado, historial y auditoría (`error_code=None` o sólo códigos explícitos reales) consistentes; tests unitarios e integración de replay/auditoría. `docs/ops.md` §2.8.6 documenta el marcador y la compatibilidad histórica; §2.8.7 documenta el body tipado y el marcador compartido (`9d42a0073`).
  - **TDD**: RED enfocado `5 failed, 31 passed` (2 unit webhook numérico, contrato OpenAPI, marcador compartido, replay/auditoría de `provider_error`); GREEN `59 passed in 11.59s` (unit webhook + functional notification operations completo + integration provider status completo + probe F8 de continuación).
  - **Verificación final**: `origin/main` verificado en `f6e90c5f1` (sin avance; rama ya integrada, merge-base `f6e90c5f1`); `scripts/test.sh quick` exit 0; E2E F7 + probes F7 mockeados `6 passed in 33.60s`; frontend `npm ci` exit 0, `npm run build` exit 0, `npm test` **130 archivos / 1750 tests** exit 0 (209.58s; dos corridas completas previas tuvieron 1 fallo flaky distinto — `AgentChat.test.tsx` y `AssistantWorkspace.test.tsx` — con el archivo de `AgentChat` aislado en 97 passed y la tercera corrida completa verde); `scripts/test.sh shape origin/main` exit 3 por superficies shape de commits previos (`app/models.py`, `db/migrations/082_ops_heartbeats.sql`, sólo comentarios) → full obligatoria; backend full en base aislada `lumat_automatizaciones_f8`: **`6427 passed, 3 warnings in 1178.07s (0:19:38)`, exit 0** (dos warnings de entorno conocidos + `PydanticJsonSchemaWarning` del `app.openapi()`, confirmado pre-existente en baseline `f6e90c5f1` por el verifier).
  - **Verificación independiente (`gentle-ai-verify`)**: R2-001 MET, R2-002 MET, R3-001 MET; `Risk: none`; focused sugerido 56 tests exit 0; probes independientes 9 passed + durables 10 passed (incluye OpenAPI, bordes 422/permisos/trim, marcador alternativo, asunto en retry/sweep/bloqueo, matriz de errores numéricos, marcador literal escapado, tope 2000, legacy bare code replay). Sin regresiones.
  - **Native review del fix**: assess `07692f5c0..9d42a0073` → `risk: medium`, `nativeRisk: high` (`hot_path` en `app/webhook/ingest.py`), `reviewDue: true`; lineage `review-1be546626f435255` **closed / aprobado** (`native-approved-acknowledgement-completed`, autoridad quemada `gentle-ai.review-acknowledged/v1`), 4 lenses (`review-risk`, `review-resilience`, `review-readability`, `review-reliability`) completados, sin `advisory_findings`.
  - **Cierre y publicación**: commits nuevos `ab1227fa5`, `e685497cd`, `9d42a0073` + cierre documental; total **30 commits** sobre `origin/main` `f6e90c5f1` (4008 líneas autoradas, 48 archivos; >400 líneas). Sin push, PR, merge a main, limpieza, producción/VPS/Meta/Resend ni secretos. Backlog de producción separado sin ejecutar en `odd/backlogs/automatizaciones-produccion.md`. Estrategia recomendada de publicación: PRs encadenadas/stacked por slices coherentes (no PR única, por presupuesto de revisión >400 líneas y 48 archivos), con issue aprobada + label `type:*`, checks requeridos `test`/`panel` y rama al día con `origin/main` (detalle en el informe final).
