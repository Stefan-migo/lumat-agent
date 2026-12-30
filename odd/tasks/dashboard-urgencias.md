# ISSUES-F3 — Urgencias del dashboard (pendientes de reconocimiento)

Iniciativa ISSUES-F3 · worktree `lumat-agent-odd-dashboard-urgencias`, rama `odd/dashboard-urgencias`, base `origin/main` = `81d14ebb2`.
Problema original: la tarjeta de urgencias del dashboard conserva casos atendidos/resueltos hace semanas o meses; más el defecto de reconocimiento de emergencias por respuesta del cliente.

## Specs

- **S1 — Definición de emergencia pendiente.** Una emergencia pendiente cumple simultáneamente: «Ser una emergencia real (emergency).» + «Pertenecer a un caso abierto.» + «No haber sido reconocida por un miembro autorizado del equipo.» «Una derivación normal a atención humana no constituye por sí misma una emergencia.» «Utiliza una definición consistente y centralizada en dashboard, conversaciones, contadores y recordatorios, respetando las condiciones adicionales propias de cada flujo.»
- **S2 — Reconocimiento obligatorio al acceder.** «Cuando un administrador u operador autorizado intente acceder a una conversación que contiene una emergencia pendiente, debe aparecer inmediatamente un diálogo modal de reconocimiento obligatorio.» «El comportamiento debe ser consistente independientemente del punto de entrada: dashboard, conversaciones, búsqueda, navegación directa u otros accesos existentes.» Contenido: título «Emergencia pendiente de atención»; Cliente, Motivo de la emergencia, Tiempo transcurrido; mensaje «Para continuar, debes confirmar que asumirás la atención de esta emergencia.»; acciones «Volver.» y «Reconocer emergencia.» «No debe existir la opción de revisar la conversación sin reconocer la emergencia.» «Volver, cerrar el diálogo o presionar Escape debe devolver al usuario a un estado seguro sin acceder al contenido de la conversación y sin reconocer la emergencia.» «No permitir el acceso anticipado al contenido mientras se determina el estado de reconocimiento.» «El reconocimiento debe ser explícito. Abrir una conversación, navegar o visualizar el diálogo nunca constituye reconocimiento.» «Si falla la solicitud de reconocimiento, mantener la emergencia pendiente, mostrar el error correspondiente y permitir reintentar o volver.» «Respetar los permisos existentes. No otorgar permisos nuevos a otros roles.»
- **S3 — Efectos del reconocimiento.** Al reconocer: «Registrar la identidad del operador o administrador.» «Registrar fecha y hora.» «Retirar la emergencia de los indicadores pendientes.» «Detener los recordatorios correspondientes.» «Permitir el acceso a la conversación.» «Actualizar los indicadores sin requerir recargar manualmente el panel.» «Mostrar dentro de la conversación un indicador persistente y discreto de quién reconoció la emergencia y cuándo.» Ejemplo: «Emergencia reconocida por Stefan · 14:32». «Reconocer una emergencia NO equivale a resolverla ni cerrar el caso.» «No modificar automáticamente la asignación del responsable del caso ni introducir un nuevo modelo de gestión de incidentes.» «Reutilizar el mecanismo de reconocimiento existente cuando sea compatible con estos requisitos.» «Garantizar atomicidad e idempotencia. Si dos operadores intentan reconocer simultáneamente la misma emergencia, conservar el primer reconocimiento válido, sin sobrescribir identidad ni fecha. El segundo operador debe recibir el estado actualizado.» «Si existen varias emergencias pendientes en una misma conversación, no reconocerlas implícitamente mediante una única acción individual.»
- **S4 — Respuestas del cliente.** Una respuesta del cliente como «"ok", "listo", "recibido" o "gracias"»: «Nunca constituye reconocimiento interno del equipo.» «No modifica el reconocimiento del operador.» «No retira emergencias del dashboard.» «No detiene recordatorios internos.» «No modifica la responsabilidad del equipo.» «Puede registrarse como evidencia independiente de recepción mediante los mecanismos de auditoría existentes, sin almacenar innecesariamente contenido sensible.» «Mantener intacto el flujo conversacional normal.»
- **S5 — Dashboard y conversaciones.** «Mostrar exclusivamente emergencias abiertas pendientes de reconocimiento.» «Excluir casos cerrados, finalizados y cancelados.» «Excluir derivaciones normales a atención humana.» «Mostrar el total real de emergencias pendientes, sin truncarlo por el límite de resultados.» «Mantener un máximo de tres filas visibles en la tarjeta.» «El enlace general debe abrir la cola de Emergencias correspondiente.» «Cada fila debe conservar su navegación funcional, incorporando el reconocimiento obligatorio cuando corresponda.» «Mantener consistencia entre dashboard y contadores de Conversaciones.» «No eliminar emergencias automáticamente por antigüedad.»
- **S6 — Recordatorios.** «Los recordatorios internos deben continuar únicamente mientras la emergencia permanezca abierta, pendiente de reconocimiento y cumpla las demás condiciones operativas existentes.» «Un caso cerrado, finalizado, cancelado o reconocido por el equipo no debe seguir generando recordatorios.»
- **S7 — Datos históricos.** «Determina el impacto de los registros históricos que actualmente contienen ack_by="customer_reply".» «No ejecutes modificaciones masivas, migraciones de datos existentes ni reactivaciones indiscriminadas de recordatorios sin autorización explícita.» «Si el comportamiento histórico exige una decisión de negocio o una intervención sobre datos existentes, presenta el diagnóstico y continúa con el resto del trabajo independiente.»
- **S8 — Experiencia visual.** «Respeta web/DESIGN_SYSTEM.md y las convenciones actuales del panel.» «Reutiliza los componentes existentes de diálogo, botones, indicadores y estados de carga/error.» «La emergencia debe tener una jerarquía visual clara, sin introducir un lenguaje visual ajeno al producto.» «Garantiza accesibilidad, navegación por teclado y funcionamiento responsive.» «Entrega evidencia visual desktop y mobile del diálogo y del estado posterior al reconocimiento.» «No rediseñes el resto del dashboard ni de Conversaciones.»
- **S9 — Verificación.** Grafify, ODD, TDD, Engram, RDD y tiers del proyecto; pruebas verificables de: reconocimiento obligatorio desde distintos puntos de entrada; imposibilidad de acceso por cierre/Escape/navegación alternativa; respuesta del cliente sin reconocimiento interno; reconocimiento por admin y operador; permisos de no autorizados; fallo de reconocimiento y reintento; reconocimiento simultáneo; persistencia de identidad y fecha; casos cerrados sin reconocimiento; derivaciones humanas no urgentes; total real de 25 con tres filas visibles; actualización de contadores y navegación; continuidad del flujo conversacional; emergencias múltiples en una conversación si el modelo lo permite. Verificaciones independientes de permisos, concurrencia y contratos compartidos; gates backend y frontend al cierre.
- **S10 — Autonomía y entrega.** Autónomo hasta implementación y verificación; commits convencionales locales; sin push/PR/merge/deploy/VPS; sin F4; informe consolidado final con comportamiento, criterios, evidencia visual, pruebas/revisiones, commits y estado de rama, riesgos residuales y recomendación de elegibilidad.

## Tasks

| ID | Spec | Route | Commit |
| --- | --- | --- | --- |
| T1 | S1, S5, S6 | writer backend · predicado central `pending_emergency` + dashboard (solo emergencias, total real) + contadores conversaciones + recordatorios (abierto+pendiente) | |
| T2 | S3, S4, S7 | writer backend · ACK del cliente deja de reconocer (evidencia auditada); ACK de operador atómico/idempotente (primero gana, segundo recibe estado actualizado); diagnóstico de históricos | |
| T3 | S5, S8 | writer frontend · card Urgentes: total real, enlace a cola Emergencias, filas con navegación | |
| T4 | S2, S3, S8 | writer frontend · compuerta modal de reconocimiento obligatorio en todos los accesos + error/retry + sin contenido anticipado | |
| T5 | S3, S5, S8 | writer frontend · indicador persistente en la conversación + refresco de contadores sin recargar | |
| T6 | S7, S8 | inline · diagnóstico de históricos `ack_by="customer_reply"` (solo lectura) + evidencia visual desktop/mobile + DESIGN_SYSTEM/docs | |
| T7 | S9, S10 | verify · matriz de pruebas, verificaciones independientes (permisos, concurrencia, contratos), gates backend/frontend, review nativa RDD | |

## Contrato técnico (fijado por el orchestrator; ambos writers lo respetan)

**Backend**

- `app/services/cases.py`: `CUSTOMER_REPLY_ACTOR = "customer_reply"`; `case_is_open_expr(entity=Case)` (parametrizable para `aliased(Case)`); `pending_emergency_expr(entity=Case)` = `entity.emergency.is_(True) & case_is_open_expr(entity) & entity.acknowledged_at.is_(None)`; `is_pending_emergency(case)`; `case_acknowledgeable_by_team(case)` = `case.emergency and case_is_open(case) and (case.acknowledged_at is None or case.ack_by == CUSTOMER_REPLY_ACTOR)`. `assert_case_acknowledgeable` usa `case_acknowledgeable_by_team`.
- `app/services/dashboard.py::today_projection`: urgent = `pending_emergency_expr()` (sin `escalated_at OR emergency`), orden y `.limit(20)` iguales; agregar al payload `"urgent_cases_total": int` (conteo real sin límite).
- `app/panel/api/routes/conversations.py`: `_ranked_case_ids` rank 0 = `pending_emergency_expr(selected_case)`, rank 1 = abierto sin ack (igual); filtro `emergency=true` y `_queue_counts["emergency"]` = `pending_emergency_expr(selected_case)` (abierto + emergency + sin ack). `GET /panel/api/conversations/{id}` agrega `"pending_emergencies": [to_pending_emergency_dict(case), ...]` (orden `escalated_at ASC NULLS LAST, id ASC`); cuando hay ≥1 pendiente, `messages: []`, `messages_total: 0` y `"content_locked": true` (caso contrario `content_locked: false`). El payload de lista (`GET /conversations`) NO cambia. `to_pending_emergency_dict(case)` (en `app/panel/api/serializers.py`): `{id, summary, service, escalated_at, created_at}`.
- `app/services/notify.py`: reemplazar `acknowledge_emergency_if_ack` por `record_customer_receipt_if_ack(session, conversation_id, text) -> bool`: si `is_ack_message(text)` y la conversación tiene emergencias pendientes, registra auditoría `action="case.customer_receipt"`, `entity="case"`, `entity_id=<id del caso pendiente más reciente>`, `actor="system"`, `after={"conversation_id": id, "pending_case_ids": [...], "source": "customer_reply", "ack_words": True}` (sin texto del mensaje, sin escribir `acknowledged_at/ack_by`), y devuelve True; si no, False. `app/webhook/ingest.py:984` llama a la nueva función (sin tocar el resto del flujo).
- `acknowledge_case(session, case, actor) -> bool`: validar actor; si no `case_acknowledgeable_by_team(case)` → False sin escribir. Claim atómico: `UPDATE cases SET acknowledged_at=now, ack_by=actor WHERE id=:id AND emergency IS TRUE AND <caso abierto> AND (acknowledged_at IS NULL OR ack_by='customer_reply')`; si `rowcount == 0` → refrescar y devolver False (el ganador manda; identidad/fecha no se sobrescriben); si ganó: auditoría `case.acknowledged` (after incluye acknowledged_at, ack_by, channel="panel") y flush → True. `session.refresh(case)` tras la operación para exponer el estado actual.
- `POST /panel/api/cases/{id}/ack` (routes/cases.py): tras llamar al servicio, refrescar el caso y responder 200 `{"ok": True, "acknowledged": <bool ganó>, "case": to_case_dict(case)}` (idempotente; el segundo operador recibe el estado actualizado del primero). No-emergencia/cerrado → 200 con `acknowledged: false` y caso sin cambios.
- `send_pending_emergency_reminders`: agregar `case_is_open_expr()` al WHERE (sin tocar condiciones operativas existentes).
- Históricos `ack_by="customer_reply"`: NO se migran ni se reabren; `pending_emergency_expr()` exige `acknowledged_at IS NULL` (esos casos no reaparecen ni reactivan recordatorios); un operador SÍ puede reconocerlos (el claim los acepta y sobrescribe con su identidad). Diagnóstico en docs + informe (consulta SQL sugerida, sin ejecutar).
- `openspec/specs/advanced-dashboards/spec.md`: actualizar la definición de urgente (emergency + abierto + sin reconocer del equipo).

**Frontend**

- `web/src/types.ts`: `DashboardToday.urgent_cases_total: number`; `PendingEmergency { id, summary, service, escalated_at, created_at }`; el detalle de conversación (`ConversationThread`/tipo de `getConversation`) suma `pending_emergencies: PendingEmergency[]` y `content_locked?: boolean`; `acknowledgeCase` devuelve `{ok, acknowledged, case}`.
- `web/src/components/pages/Dashboard.tsx`: número de la card = `urgent_cases_total` (fallback `urgent_cases.length` si el campo no viene en fixtures), filas `slice(0,3)`; enlace general de la card abre la cola Emergencias (`onOpenRoute({view:'conversations', conversationTab:'emergency'})`, fallback `navigate('cases')`); filas sin cambios de destino (la compuerta se aplica al abrir la conversación).
- Compuerta en `ConversationThread.tsx` (cubre todos los puntos de entrada porque toda apertura carga el detalle ahí): mientras `pending_emergencies.length > 0` NO se renderiza contenido del hilo (mensajes, cabecera de conversación, composer) — solo un `Dialog` abierto con título «Emergencia pendiente de atención», Cliente (nombre del customer), Motivo (`summary ?? service ?? "Emergencia"`), Tiempo transcurrido (desde `escalated_at ?? created_at`, texto legible es-CL), mensaje exacto «Para continuar, debes confirmar que asumirás la atención de esta emergencia.», acciones «Volver» (secondary → `onBack`/volver a la cola, estado seguro, sin ack) y «Reconocer emergencia» (primary/danger → `acknowledgeCase(id)` del PRIMER pendiente). `onClose`/Escape/cierre del Dialog = Volver (sin ack). Éxito → refrescar detalle y contadores (callback al AppShell: refrescar cola/contadores sin recargar); si quedan más pendientes, el diálogo muestra el siguiente (cada ack reconoce UN caso). Fallo → mantener pendientes, mostrar error `role="alert"` dentro del diálogo y permitir reintentar o Volver. Mientras se determina el estado (cargando detalle) no mostrar contenido.
- Indicador persistente en el contexto de la conversación (`ConversationThread.tsx` ~307): si `case.emergency && case.acknowledged_at` → `Emergencia reconocida por {ack_by} · HH:MM` (hora local es-CL); pendiente → `Pendiente`.
- Tests y stories: cubrir matriz S9; stories para evidencia (diálogo desktop/mobile, estado post-reconocimiento con indicador) usando fixtures de `_shared/mockData`.

**Verificación local**: DB tests con `/tmp/f3-dbtest.sh <paths pytest>` (BD desechable ya levantada, sin `.env`); `bash scripts/test.sh gate`/`unit`; frontend `cd web && npx vitest run <paths>` + `npm run build`.

## Log

### L1 — pedido original del owner (verbatim)

> He recuperado el requerimiento original de ISSUES-F3 y evaluado tu investigación.
>
> El problema original es que la tarjeta de urgencias del dashboard conserva casos que ya fueron atendidos o resueltos hace semanas e incluso meses.
>
> Confirmo también la inclusión del defecto funcional relacionado con el reconocimiento incorrecto de emergencias mediante respuestas del cliente.
>
> AUTORIZO LA IMPLEMENTACIÓN COMPLETA DE ISSUES-F3, incluyendo la creación del worktree independiente odd/dashboard-urgencias, implementación, pruebas, correcciones, commits locales, verificaciones independientes y revisión nativa correspondiente.
>
> Trabaja desde la referencia actualizada disponible de origin/main. No alteres el worktree principal ni las iniciativas de otros agentes.
>
> ==================================================
> 1. DEFINICIÓN DE EMERGENCIA PENDIENTE
> ==================================================
>
> Una emergencia pendiente debe cumplir simultáneamente:
>
> - Ser una emergencia real (emergency).
> - Pertenecer a un caso abierto.
> - No haber sido reconocida por un miembro autorizado del equipo.
>
> Una derivación normal a atención humana no constituye por sí misma una emergencia.
>
> Utiliza una definición consistente y centralizada en dashboard, conversaciones, contadores y recordatorios, respetando las condiciones adicionales propias de cada flujo.
>
> ==================================================
> 2. RECONOCIMIENTO OBLIGATORIO
> ==================================================
>
> Esta es una decisión explícita del propietario.
>
> Cuando un administrador u operador autorizado intente acceder a una conversación que contiene una emergencia pendiente, debe aparecer inmediatamente un diálogo modal de reconocimiento obligatorio.
>
> El comportamiento debe ser consistente independientemente del punto de entrada: dashboard, conversaciones, búsqueda, navegación directa u otros accesos existentes.
>
> Contenido orientativo:
>
> Título: Emergencia pendiente de atención
>
> Mostrar información disponible:
> - Cliente.
> - Motivo de la emergencia.
> - Tiempo transcurrido.
>
> Mensaje:
> "Para continuar, debes confirmar que asumirás la atención de esta emergencia."
>
> Acciones:
>
> - Volver.
> - Reconocer emergencia.
>
> No debe existir la opción de revisar la conversación sin reconocer la emergencia.
>
> Volver, cerrar el diálogo o presionar Escape debe devolver al usuario a un estado seguro sin acceder al contenido de la conversación y sin reconocer la emergencia.
>
> No permitir el acceso anticipado al contenido mientras se determina el estado de reconocimiento.
>
> El reconocimiento debe ser explícito. Abrir una conversación, navegar o visualizar el diálogo nunca constituye reconocimiento.
>
> Si falla la solicitud de reconocimiento, mantener la emergencia pendiente, mostrar el error correspondiente y permitir reintentar o volver.
>
> Respetar los permisos existentes. No otorgar permisos nuevos a otros roles.
>
> ==================================================
> 3. EFECTOS DEL RECONOCIMIENTO
> ==================================================
>
> Al reconocer correctamente una emergencia:
>
> - Registrar la identidad del operador o administrador.
> - Registrar fecha y hora.
> - Retirar la emergencia de los indicadores pendientes.
> - Detener los recordatorios correspondientes.
> - Permitir el acceso a la conversación.
> - Actualizar los indicadores sin requerir recargar manualmente el panel.
> - Mostrar dentro de la conversación un indicador persistente y discreto de quién reconoció la emergencia y cuándo.
>
> Ejemplo:
> "Emergencia reconocida por Stefan · 14:32"
>
> Reconocer una emergencia NO equivale a resolverla ni cerrar el caso.
>
> No modificar automáticamente la asignación del responsable del caso ni introducir un nuevo modelo de gestión de incidentes.
>
> Reutilizar el mecanismo de reconocimiento existente cuando sea compatible con estos requisitos.
>
> Garantizar atomicidad e idempotencia. Si dos operadores intentan reconocer simultáneamente la misma emergencia, conservar el primer reconocimiento válido, sin sobrescribir identidad ni fecha. El segundo operador debe recibir el estado actualizado.
>
> Si existen varias emergencias pendientes en una misma conversación, no reconocerlas implícitamente mediante una única acción individual.
>
> ==================================================
> 4. RESPUESTAS DEL CLIENTE
> ==================================================
>
> Una respuesta del cliente como "ok", "listo", "recibido" o "gracias":
>
> - Nunca constituye reconocimiento interno del equipo.
> - No modifica el reconocimiento del operador.
> - No retira emergencias del dashboard.
> - No detiene recordatorios internos.
> - No modifica la responsabilidad del equipo.
>
> Puede registrarse como evidencia independiente de recepción mediante los mecanismos de auditoría existentes, sin almacenar innecesariamente contenido sensible.
>
> Mantener intacto el flujo conversacional normal.
>
> ==================================================
> 5. DASHBOARD Y CONVERSACIONES
> ==================================================
>
> - Mostrar exclusivamente emergencias abiertas pendientes de reconocimiento.
> - Excluir casos cerrados, finalizados y cancelados.
> - Excluir derivaciones normales a atención humana.
> - Mostrar el total real de emergencias pendientes, sin truncarlo por el límite de resultados.
> - Mantener un máximo de tres filas visibles en la tarjeta.
> - El enlace general debe abrir la cola de Emergencias correspondiente.
> - Cada fila debe conservar su navegación funcional, incorporando el reconocimiento obligatorio cuando corresponda.
> - Mantener consistencia entre dashboard y contadores de Conversaciones.
> - No eliminar emergencias automáticamente por antigüedad.
>
> ==================================================
> 6. RECORDATORIOS
> ==================================================
>
> Los recordatorios internos deben continuar únicamente mientras la emergencia permanezca abierta, pendiente de reconocimiento y cumpla las demás condiciones operativas existentes.
>
> Un caso cerrado, finalizado, cancelado o reconocido por el equipo no debe seguir generando recordatorios.
>
> ==================================================
> 7. DATOS HISTÓRICOS
> ==================================================
>
> Determina el impacto de los registros históricos que actualmente contienen ack_by="customer_reply".
>
> No ejecutes modificaciones masivas, migraciones de datos existentes ni reactivaciones indiscriminadas de recordatorios sin autorización explícita.
>
> Si el comportamiento histórico exige una decisión de negocio o una intervención sobre datos existentes, presenta el diagnóstico y continúa con el resto del trabajo independiente.
>
> ==================================================
> 8. EXPERIENCIA VISUAL
> ==================================================
>
> Respeta web/DESIGN_SYSTEM.md y las convenciones actuales del panel.
>
> Reutiliza los componentes existentes de diálogo, botones, indicadores y estados de carga/error.
>
> La emergencia debe tener una jerarquía visual clara, sin introducir un lenguaje visual ajeno al producto.
>
> Garantiza accesibilidad, navegación por teclado y funcionamiento responsive.
>
> Entrega evidencia visual desktop y mobile del diálogo y del estado posterior al reconocimiento.
>
> No rediseñes el resto del dashboard ni de Conversaciones.
>
> ==================================================
> 9. VERIFICACIÓN
> ==================================================
>
> Aplica las políticas del proyecto: Graphify, ODD, TDD, Engram, RDD y los niveles de pruebas correspondientes.
>
> Incluye pruebas verificables de:
>
> - Reconocimiento obligatorio desde los distintos puntos de entrada.
> - Imposibilidad de acceder mediante cierre, Escape o navegación alternativa.
> - Respuesta del cliente sin reconocimiento interno.
> - Reconocimiento por administrador y operador autorizado.
> - Permisos de usuarios no autorizados.
> - Fallo de reconocimiento y reintento.
> - Reconocimiento simultáneo por dos operadores.
> - Persistencia de identidad y fecha.
> - Casos cerrados sin reconocimiento.
> - Derivaciones humanas no urgentes.
> - Total real de 25 emergencias con tres filas visibles.
> - Actualización de contadores y navegación.
> - Continuidad del flujo conversacional.
> - Emergencias múltiples en una conversación, si el modelo lo permite.
>
> Ejecuta las verificaciones independientes correspondientes a permisos, concurrencia y contratos compartidos.
>
> Realiza los gates backend y frontend obligatorios al cierre de la iniciativa.
>
> ==================================================
> 10. AUTONOMÍA Y ENTREGA
> ==================================================
>
> Continúa autónomamente desde la creación del worktree hasta completar la implementación y su verificación.
>
> No solicites aprobaciones intermedias para decisiones técnicas comprendidas dentro de este alcance.
>
> Puedes organizar internamente las unidades de trabajo y realizar commits convencionales locales sin esperar mi intervención entre ellas.
>
> Solicita intervención únicamente ante:
>
> - Una autorización nativa obligatoria.
> - Una decisión funcional no cubierta.
> - Necesidad de modificar datos históricos.
> - Un cambio de permisos o de arquitectura que exceda el alcance.
> - Un bloqueo real sin solución dentro del alcance aprobado.
>
> Evita sobreingeniería, refactors ajenos y auditorías redundantes.
>
> Al finalizar, entrega un único informe consolidado con:
>
> - Comportamiento implementado.
> - Criterios de aceptación y resultados.
> - Evidencia visual.
> - Pruebas y revisiones ejecutadas.
> - Commits y estado de la rama.
> - Riesgos residuales.
> - Recomendación de elegibilidad para publicación.
>
> No realices push, PR, merge, deploy, acceso al VPS ni operaciones remotas.
>
> No inicies F4 ni otras iniciativas.
>
> Comienza ahora la implementación de ISSUES-F3.

### L2 — Graph Check (graphify en el worktree, base 81d14ebb2)

`graphify . --update` + `graphify cluster-only .` → 20631 nodos, 896 comunidades, `graphify-out/GRAPH_REPORT.md`. Consultas: `graphify query "dashboard urgent emergency acknowledge case conversation"` → nodos `Dashboard()` (Dashboard.tsx:120), `emergency()` (nodes/emergency.py:68), `Case` (models.py:468), `acknowledge_emergency_if_ack()` (services/notify.py:485), `Conversation` (models.py:329), `record_audit()` (services/audit.py:18), `serializers.py`, `services/cases.py`, `AppShell.tsx`, `ingest.py`, `ConversationState`; `graphify path acknowledge_case today_projection` → sin camino dirigido (comparten `Case` vía SQL, no llamadas).

### L3 — verificación independiente y correcciones (2026-12-29)

Verificadores independientes (gentle-ai-verify) sobre `142dff4ef`:

- **Backend (permisos, concurrencia, contratos)** — 310 tests propios verdes; 2 defectos:
  - **D1 (bloqueante, S5)**: `counts.emergency` filtraba `state != CLOSED` mientras dashboard y lista `emergency=true` usaban el predicado de caso. Corregido: el contador de emergencias cuenta conversaciones con emergencia pendiente en cualquier estado y la cola Emergencias ya no excluye conversaciones cerradas; test de regresión en `tests/functional/test_verifier_f3_regressions.py` y expectativa actualizada en `test_api_conversations.py`.
  - **D2 (bloqueante, S3)**: un usuario llamado literalmente `customer_reply` podía escribir el marcador de cliente y habilitar una segunda reclamación. Corregido: `customer_reply` es identidad reservada en `validate_actor_identifier` (422 en el panel, rechazo en la tool), con test de regresión.
- **Frontend (compuerta y anti-bypass)** — 190 tests propios verdes; 2 defectos + 1 aviso:
  - **Bloqueante (S2)**: la tarjeta «Mensajes» de `ClientFicha` cargaba el detalle sin compuerta (el backend ya retenía el contenido). Corregido: compuerta compartida `EmergencyGateDialog` usada también en `ClientFicha` (diálogo obligatorio, «Volver» deja la tarjeta bloqueada sin reconocer, ack explícito con error/reintento) y tests en `ClientFicha.test.tsx`.
  - **Contrato (S3)**: `ConversationThread` ignoraba `acknowledged=false` y desbloqueaba contenido con el pendiente aún vigente. Corregido: solo `acknowledged=true` marca el caso localmente; con `false` se refresca y la compuerta permanece; test en `EmergencyGate.regression.test.tsx`.
  - **Aviso (S3, indicador)**: el indicador solo vivía en el panel de contexto (oculto por defecto). Corregido: además de «Detalles del cliente»/«Información del chat», la conversación muestra la nota persistente y discreta «Emergencia reconocida por {ack_by} · HH:MM» (`.conversation-thread__ack-note`) visible por defecto.

Correcciones aplicadas en `2ceb64c48`.

### L4 — diagnóstico de datos históricos (S7, solo lectura, sin ejecutar)

Filas con `ack_by = 'customer_reply'` son reconocimientos del cliente escritos por el código anterior. No se migran, no se reabren (el predicado pendiente exige `acknowledged_at IS NULL`, así que no reaparecen en la tarjeta ni reactivan recordatorios) y un miembro del equipo puede reclamarlas con un ACK explícito (sobrescribe con su identidad y queda inmutable). Consulta de diagnóstico sugerida para el owner (no ejecutada):

```sql
SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE status IS NULL OR status NOT IN ('closed','cerrado','finalizado','cancelado')) AS open_cases
FROM cases WHERE ack_by = 'customer_reply';
SELECT status, COUNT(*) FROM cases WHERE ack_by = 'customer_reply' GROUP BY status ORDER BY COUNT(*) DESC;
```

### L5 — revisión nativa (RDD) y gates finales

- `gentle_review assess` sobre el rango completo (`81d14ebb2..5fb740a91`, 42 archivos con PNG) → `nativeRisk: high` (`hot_path` en `app/webhook/ingest.py`) y `reviewDue: true`; preflight `lens_context_budget_exceeded` (evidencia binaria PNG en el candidato, sin autoridad creada).
- Revisión nativa por rango de código:
  - **Feature `81d14ebb2..3f85188d7`** (29 archivos, 1871 líneas; lentes risk + resilience): **aprobada**, lineage `review-133d75092641418f`, autoridad quemada. 2 advisories informativos: R1-001 (el lock de contenido redacta `messages`/`messages_total`, pero `_conversation_payload` sigue devolviendo metadata/captured_data al operador antes del ACK) y R4-001 (la evidencia `case.customer_receipt` no se deduplica por mensaje/turno ante reintentos del webhook).
  - **Correcciones `b43a9f108..2ceb64c48`** (16 archivos, 386 líneas): `assess` → `nativeRisk: medium`, `reviewDue: false` (under_budget), sin review nativa requerida; verificadores independientes y tests cubren los defectos D1/D2/S2/S3.
  - Docs y evidencia (`142dff4ef`, `b43a9f108`, `14e074bb1`, `5fb740a91`) son pasivos (sin revisión nativa requerida).
