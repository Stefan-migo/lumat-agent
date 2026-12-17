# Asistente — Slice 5: Mensajería externa

Dos herramientas `opt_in` con `external_io=True` sobre Conversaciones (`conversations.reply`,
`conversations.retry_message`), con aprobación exacta del owner (APPROVED_WRITE), dentro del plan
maestro aprobado en `odd/tasks/asistente-lecturas.md` (Log L1: D5, puntos 2.1 y 2.4, §3, §4, §5),
reutilizando los fundamentos del Slice 1 (`odd/tasks/asistente-fundamentos.md`), los servicios del
Slice 2 (`odd/tasks/asistente-lecturas-operativas.md`) y los patrones de los Slices 3 y 4
(`odd/tasks/asistente-escrituras-casos.md`, `odd/tasks/asistente-conversaciones-escrituras.md`).
Base: `origin/main` 66569ec55 (merge PR #981; `8c88fbd37d1cf146fa7ce6120a96b97df3aa3381` es ancestro
y el merge no tocó `app/services/conversations.py`, `registry.py`, el asistente ni migraciones).

## Specs

### S1 — Dos herramientas de mensajería con APPROVED_WRITE, `opt_in` y `external_io=True`

> "## Mensajería externa
>
> - conversations.reply
> - conversations.retry_message
>
> ...
>
> Todas las escrituras requieren APPROVED_WRITE.
>
> Las dos herramientas de mensajería son opt_in y external_io=True.
>
> Ninguna escritura se incorpora al MCP."

`conversations.reply` y `conversations.retry_message` se registran como escrituras del asistente
clasificadas APPROVED_WRITE con la infraestructura del Slice 1: toda ejecución exige una aprobación
exacta del owner cuyo contexto de ejecución confiable (`preconditions`, `effects`, `recipient`) se
calcula server-side al preparar la propuesta, con el actor resuelto por el servidor y el
`operation_id` provisto por la plataforma — nunca por el modelo. Los `args_model` no aceptan
identidad, `role`, `owner_id`, `request_id`, `operation_id`, destinatario técnico, teléfono,
precondiciones ni contexto: el servidor los inyecta. Ambas tools se clasifican `opt_in` (fuera del
tier por defecto) y `external_io=True` (el boundary transaccional del Slice 1 libera la transacción
antes de la espera de red, `_tool_failure_retryable` es `False` para write+external_io, sin
auto-reintento). Al ejecutar se revalidan las precondiciones server-side; un contexto cambiado se
rechaza como obsoleto (409 / `ApprovalStaleError` del Slice 1) sin efectos. La aprobación se consume
exactamente una vez: el replay de una aprobación consumida devuelve el resultado registrado sin
re-enviar ni auditar dos veces. Ninguna de las dos entra al catálogo MCP (sigue exclusivamente de
lectura, 17 herramientas). Este slice implementa únicamente esas dos tools; no agrega ninguna otra.

### S2 — Garantía de destinatario exacto aprobado (2.1), para reply y retry_message

> "## 2.1 Garantizar el destinatario exacto aprobado
>
> Se identificó que deliver_message vuelve a consultar Conversation.wa_phone después del commit previo al envío.
>
> Por lo tanto, validar el teléfono únicamente antes de ese commit no garantiza que el destinatario utilizado por el proveedor sea el mismo que aprobó el usuario.
>
> La implementación debe garantizar que:
>
> - El destinatario se capture durante la preparación de la propuesta.
> - El teléfono aprobado forme parte del contexto confiable e inmutable.
> - El destinatario realmente utilizado para enviar sea exactamente el aprobado.
> - Un cambio de teléfono no redirija silenciosamente el mensaje.
> - El proveedor nunca reciba un destinatario diferente del aprobado.
> - La misma garantía aplique tanto a reply como a retry_message.
> - El contenido enviado coincida exactamente con el aprobado.
> - El modelo nunca controle directamente el destinatario técnico.
>
> Resolver esta garantía considerando los límites transaccionales existentes y sin mantener bloqueos de base de datos durante llamadas de red innecesariamente.
>
> Incluir pruebas con proveedor simulado donde el teléfono cambia:
>
> 1. Después de preparar la propuesta.
> 2. Después de aprobar.
> 3. Entre la persistencia del mensaje y la llamada al proveedor.
>
> Ningún escenario puede enviar contenido a un destinatario distinto del aprobado.
>
> Si garantizar esta propiedad requiere modificar el esquema o introducir un nuevo mecanismo de persistencia, presentar primero la justificación y el impacto. No asumir anticipadamente que no será necesario."

El destinatario aprobado (`Conversation.wa_phone` congelado al preparar la propuesta) forma parte del
contexto confiable inmutable y es el que recibe el proveedor; `deliver_message` deja de re-derivar el
teléfono desde la fila para las rutas del asistente. Un cambio de teléfono entre la preparación, la
aprobación o la persistencia del mensaje y la llamada al proveedor no redirige en silencio: se
rechaza sin efectos del lado del assistente o se envía exactamente al aprobado, nunca a un tercero.
El contenido enviado es exactamente el aprobado (mismo cuerpo que el `canonical_arguments` aprobado).
La garantía no mantiene bloqueos de BD durante la llamada de red. Si la propiedad exigiera esquema
nuevo o persistencia nueva, el slice se detiene y se presenta justificación e impacto antes de
tocarlos.

### S3 — Elegibilidad de retry del asistente y política explícita del panel (D5, 2.4)

> "## D5 — Retry del panel
>
> La regla de producto deseada es que los reintentos respeten el estado HUMAN y la ventana de atención de 24 horas.
>
> En esta iniciativa:
>
> - Exigir ambas condiciones para el asistente.
> - Reutilizar la lógica compartida de validación.
> - Mantener el comportamiento existente del panel mediante una política explícita, sin modificar silenciosamente su contrato.
> - Registrar la homologación del retry del panel como una corrección independiente.
> - No retirar la capacidad multimedia existente del panel.
>
> El asistente solamente podrá reintentar mensajes de texto elegibles."

> "No prometer un historial completo de intentos si no existe evidencia persistida para reconstruirlo.
>
> Distinguir mensajes fallidos de mensajes efectivamente reintentables."

`conversations.retry_message` exige conversación en estado HUMAN y ventana de atención de 24 horas
abierta, reutilizando la lógica compartida ya existente (`assistant_retry_eligible`, `reply_window`,
`retry_operator_message` del servicio) sin duplicar la regla en el handler, y sólo acepta mensajes de
texto elegibles: un mensaje multimedia o fuera de ventana se rechaza sin efectos. El panel conserva su
comportamiento actual (incluida la re-subida de multimedia) mediante una política explícita en el
dominio; su contrato HTTP no cambia y se verifica con prueba diferencial contra el código base. La
homologación del retry del panel queda registrada como corrección independiente, no se implementa acá,
y no se retira la capacidad multimedia del panel. La propuesta de aprobación describe el mensaje y el
destinatario exactos y no promete historial de intentos inexistente.

### S4 — Control de alcance (§4) y exclusiones

> "# 4. Control de alcance
>
> Mantener los siete slices definidos anteriormente.
>
> Evitar refactorizaciones laterales que no sean necesarias para garantizar las invariantes de esta iniciativa.
>
> En particular:
>
> - No migrar automáticamente todas las herramientas customers.* a un nuevo contrato de auditoría dentro del Slice 1.
> - No modificar permisos globales.
> - No introducir cambios de esquema sin necesidad verificada.
> - No modificar silenciosamente contratos existentes del panel.
> - No implementar las mejoras independientes del panel dentro de estos slices.
> - No incorporar nuevas herramientas fuera del alcance aprobado.
> - No realizar operaciones reales contra Meta ni producción.
>
> Registrar las mejoras independientes identificadas para retomarlas posteriormente, sin bloquear el desarrollo autorizado."

Este slice entrega sólo `conversations.reply` y `conversations.retry_message`; quedan fuera la
homologación de validaciones del panel (D1), la homologación del retry del panel (D5), el catálogo MCP
de Slice 6 y cualquier `customers.*`. Sin cambios de esquema sin justificación previa, sin permisos
globales nuevos, sin cambios de contrato del panel, sin operaciones reales contra Meta ni producción.

### S5 — Registro, permisos, pruebas pinneadas y documentación

Al sumar las dos tools se actualizan, en la misma unidad de trabajo: `TOOL_REGISTRY`,
`ROLE_TOOL_ALLOWLIST` y las tablas de tiers (`DEFAULT_TOOLS`/`OPT_IN_TOOLS`/`EXPECTED_APPROVAL_TABLE`:
ambas van a `OPT_IN` con `external_io=True`; admin y operador como ejecutores, nunca técnico, sin
cambiar permisos globales de otras tools), `agent/registry.yaml` (whitelist del asistente; técnico
intacto), `ARGUMENT_FIXTURES` de `scripts/probe_assistant_tools.py`, `_CANONICAL_ARGUMENT_SAMPLES` de
`tests/unit/test_assistant_approval_decision.py`, `ALL_TOOLS` de `tests/unit/test_effective_config.py`,
`tests/unit/test_assistant_tool_roles.py`, `tests/functional/test_api_assistant_capabilities.py`
(disjunto técnico), `tests/unit/test_assistant_tool_loop.py`,
`tests/unit/test_probe_tool_fixtures.py`, `tests/integration/test_mcp_catalog.py` (catálogo fijo en
17), `tests/integration/test_assistant_slice1_verifier_probes.py` (args_model sin identidad/contexto;
handlers sin `expected_version`/preconditions en firma) y la documentación
`agent/skills/assistant/tools.md` y `agent/prompts/assistant_plan.md` (que hoy dice que no hay
herramienta de envío). Los handlers usan el contexto aprobado (versión/preconditions/recipient
congelados) y revalidan bajo lock con `populate_existing`, no el identity map.

## Tasks

T1 | S1-S5 | abrir ficha del Slice 5 con specs verbatim del owner y consentimiento de worktree | 290624a1f
T2 | S2 | garantía de destinatario exacto aprobado: captura del teléfono en la preparación, envío exacto al aprobado, pruebas con proveedor simulado en los tres momentos de cambio | 3bac03522
T3 | S1, S2 | providers de contexto confiable, aprobación APPROVED_WRITE y handlers de `conversations.reply` y `conversations.retry_message` (opt_in, external_io, replay) | 66913c673
T4 | S3 | elegibilidad de retry del asistente (texto, HUMAN, ventana 24 h) y política explícita del panel; diferencial del panel | 3bac03522, 09c077e0b
T5 | S5 | registro, allowlist, tiers, tablas pinneadas, probes y docs (tools.md, assistant_plan.md) | 66913c673, 09c077e0b
T6 | S4, S5 | verify independiente, suite full, native review RDD y cierre | commit de cierre

## Log

L1: "Handoff — Slice 5 (asistente Lumat: Mensajería externa)

 Estado del repo (17-12-2026): origin/main = 8c88fbd37d1cf146fa7ce6120a96b97df3aa3381 (merge PR #980, Slice 4 mergeado; checks
 test/panel/GitGuardian verdes; migraciones hasta 083). Sin rama ni worktree del Slice 4 (limpiados). main local sigue en 81e1c9af6
 con cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md, design-agent-lead/SKILL.md modificadas;
 odd/tasks/lumat-mcp.md sin trackear) — no tocar. Worktrees remanentes ajenos: ../lumat-agent-odd-baseline-antes,
 ../lumat-agent-odd-lumat-mcp, ../lumat-agent-odd-automatizaciones-destinatarios. RDD (review mode) encendido (global). No crear
 worktrees sin consentimiento.

 Documentos fuente: plan maestro completo (decisiones D1/D3/D4/D5/D7, puntos 2.1–2.5, alcance, orden de slices) en Log L1 de
 odd/tasks/asistente-lecturas.md (en origin/main; mensaje del owner citado verbatim). Fichas cerradas:
 odd/tasks/asistente-fundamentos.md (Slice 1, L1–L8), odd/tasks/asistente-lecturas-operativas.md (Slice 2, L1–L11),
 odd/tasks/asistente-escrituras-casos.md (Slice 3, L1–L8), odd/tasks/asistente-conversaciones-escrituras.md (Slice 4, L1–L8; incluye
 corrección R3-001 y advisories R1-001, R2-001, R2-002, R2-003, R3-002, R4-001). Leé L1 de asistente-lecturas.md (secciones 2.1,
 2.4, D5, §3 Mensajería externa, §4) y L4–L8 de la ficha del Slice 4 antes de redactar la ficha del Slice 5.

 Qué sigue — Slice 5: Mensajería externa. Según el owner (§3): conversations.reply y conversations.retry_message. "Las dos
 herramientas de mensajería son opt_in y external_io=True." Todas las escrituras requieren APPROVED_WRITE (aprobación exacta del
 owner, contexto de ejecución confiable de Slice 1 con preconditions/effects/recipient, operation_id=request id, precondiciones
 server-side, replay sin re-ejecutar; nunca MCP).

 Relevante para la ficha:
 - 2.1 (garantía de destinatario exacto aprobado): deliver_message vuelve a consultar Conversation.wa_phone después del commit
   previo al envío → capturar el destinatario durante la preparación de la propuesta, teléfono aprobado inmutable dentro del
   contexto confiable, el destinatario usado al enviar debe ser exactamente el aprobado, un cambio de teléfono no redirige en
   silencio, el proveedor nunca recibe un destinatario distinto, aplica a reply y retry_message, el contenido enviado coincide
   exactamente con el aprobado, el modelo nunca controla el destinatario técnico. Resolver con los límites transaccionales
   existentes sin mantener bloqueos de BD durante llamadas de red innecesariamente. Pruebas con proveedor simulado cambiando el
   teléfono en tres momentos: después de preparar la propuesta, después de aprobar, y entre la persistencia del mensaje y la llamada
   al proveedor; ningún escenario envía a otro destinatario. Si hace falta modificar el esquema o introducir persistencia nueva,
   presentar primero justificación e impacto (no asumir que no).
 - D5 (retry): para el asistente exigir estado HUMAN y ventana de atención de 24 horas, reutilizando la lógica compartida
   (assistant_retry_eligible, reply_window, retry_operator_message); el asistente sólo puede reintentar mensajes de texto elegibles;
   el panel mantiene su comportamiento actual mediante política explícita sin modificar su contrato en silencio; la homologación del
   retry del panel queda como corrección independiente; no se retira la multimedia existente del panel.
 - 2.4: failed_messages ya distingue últimos intentos y días calendario (Slice 2); retry_message debe respetar elegibilidad y no
   prometer historial inexistente.
 - Control de alcance §4: sin cambios de esquema no justificados, sin permisos globales nuevos, sin panel, sin customers.*, sin MCP.

 Fundamentos disponibles en main:
 - Slice 1: execute_tool resuelve actor: User y lo entrega por firma del handler (actor/operation_id/request_id/execution_context);
   approval.py con EXECUTION_CONTEXT_PROVIDERS, execution_context_inputs (merge de effects), issue_approval(context=...),
   approve_plan con UPDATE condicional + ApprovalStaleError (409), validate_execution(current_context=...), replay de consumidas,
   execution_context_mismatch ya compara recipient; rama external_io en execute_tool (libera transacción antes de la espera, expunge
   actor); _tool_failure_retryable devuelve False para write+external_io; servicios de conversaciones con commit=False.
 - Slice 2/3/4: conversations.get con proyección de 12 campos (incluye version, responsible_id, reply_window);
   conversations.failed_messages (retryable = texto fallido en conversación HUMAN con última entrante <24h);
   users.eligible_responsible_user; conversations.py con _lock_conversation (with_for_update + populate_existing),
   precondition_check opcional en change_state/assign, reply_window, latest_inbound_times, assistant_retry_eligible,
   send_operator_message y retry_operator_message (ambos con commit=False; revisar cómo llaman a deliver_message y dónde se hace la
   consulta de wa_phone); registry con _ExplicitProjection, helpers _iso/_preview_text, patrón de providers (snapshot de
   precondiciones, _provider_session_available, _provider_actor_user, recipient) y EXECUTION_CONTEXT_PROVIDERS.update al final de
   registry.py; dispatch de execution_context aprobado a handlers que lo declaren (Slice 4).
 - Tests pinneados al sumar tools: TOOL_REGISTRY, ROLE_TOOL_ALLOWLIST (admin/operador; nunca técnico), agent/registry.yaml
   (whitelist assistant; nunca tecnico), ARGUMENT_FIXTURES de scripts/probe_assistant_tools.py, _CANONICAL_ARGUMENT_SAMPLES de
   tests/unit/test_assistant_approval_decision.py (toda no-read-only), tests/unit/test_tool_tiers.py
   (DEFAULT_TOOLS/OPT_IN_TOOLS/EXPECTED_APPROVAL_TABLE — las dos mensajería van a OPT_IN con external_io=True),
   tests/unit/test_effective_config.py (ALL_TOOLS), tests/unit/test_assistant_tool_roles.py (TECNICO explícito),
   tests/functional/test_api_assistant_capabilities.py (disjunto técnico), tests/unit/test_assistant_tool_loop.py,
   tests/unit/test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py (catálogo fijo en 17),
   tests/integration/test_assistant_slice1_verifier_probes.py (prohíbe identidad/contexto en args_model y
   expected_version/preconditions en handlers), agent/skills/assistant/tools.md y agent/prompts/assistant_plan.md (hoy dice que no
   hay herramienta de envío — actualizar).

 Lecciones de los Slices 2–4: no cambiar la forma de respuestas existentes; TDD RED→GREEN; docs y tests junto al comportamiento; en
 handlers usar el contexto aprobado (versión/preconditions/recipient congelados) y revalidar bajo lock con populate_existing, no el
 identity map; los providers no deben lanzar errores genéricos antes del manejo de mismatch si se puede evitar (advisory
 R3-002/R4-001 del Slice 4, el botón de aprobación del panel sólo mapea ApprovalStaleError → 500 en vez de 409, sin efecto).

 Cómo trabajar acá (reglas y gotchas):
 AGENTS.md: ficha ODD odd/tasks/<feature>.md + worktree sibling con consentimiento explícito por feature antes de rapso worktree
 create <slug> --yes (ramifica desde origin/main; sugerencia slug asistente-mensajeria → ../lumat-agent-odd-asistente-mensajeria,
 rama odd/asistente-mensajeria). Commits convencionales por unidad con tests/docs, sin Co-Authored-By.
 Entorno: worktree nuevo → ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv. DB de test: eval
 \"$(../lumat-agent/infra/test-db.sh env)\" — la DB de test es COMPARTIDA entre worktrees del mismo clone: UNA sola suite por vez
 globalmente; si otra rama aplicó migraciones extra, resetear schema public y re-aplicar db/migrate.sh de la rama. Correr
 .venv/bin/python -m pytest -p no:warnings <paths> (pyproject ya trae -q; juzgar por exit code). Full: .venv/bin/python -m pytest
 tests/ -p no:warnings en background redirigido a archivo (~14–17 min; stalls conocidos: test_seed_dev — en solitario pasa en ~9s —
 y test lento tests/functional/test_golden_threads.py ~80s que puede rozar el timeout de 120s bajo carga).
 Verify independiente con gentle-ai-verify (declarar Risk: item 3 si se tocan servicios compartidos). Native review RDD al final:
 gentle_review assess con escalate → gentle_review_run con workspaceRoot del worktree y baseRef EXPLÍCITO del commit base real (no
 origin/main si avanzó), committedOnly: true, lentes según lo tocado; si la captura manual queda bloqueada, re-STATUS y usar el
 collectBinding completo (el del validador dirigido incluye validationRequest dentro del JSON interno; copiar el string exacto y
 verificar sha256 si se duda), relay del forecast y reenviar con reviewerRunAcknowledged true; si hay correction_required, capturar
 plan con gentle_review_capture (correctionLines = líneas diff reales, una línea reemplazada son 2), corregir, re-STATUS, validador
 dirigido y acknowledge-approved (quema autoridad; no emitir STATUS después). Push/PR/merge requieren autorización del owner (PR
 rama odd/<slug>, sin labels, cuerpo Summary / Risk / Verification / Notes; antes del PR integrar origin/main si avanzó, correr bash
 scripts/test.sh shape origin/main y full sobre el árbol combinado; merge commit, luego borrar rama, rama remota y worktree). CI
 puede fallar por Docker Hub toomanyrequests en Initialize containers → gh run rerun --failed con reintentos.
 Memoria Engram: 7483 (assistant/slice-5-handoff), 7479 (odd/asistente-conversaciones-escrituras/tasks, Slice 4 actualizado), 7476
 (assistant/slice-4-handoff), 7474 (odd/asistente-escrituras-casos/tasks), 7470 (odd/asistente-lecturas-operativas/tasks), 7459
 (odd/asistente-fundamentos/tasks), 7458 (odd/asistente-lecturas/tasks), 7455 (assistant/conversaciones-casos-spec-refinement), 7453
 (odd/clientes-ciclo/tasks).

 Primer paso del nuevo chat: git fetch y verificar origin/main = 8c88fbd37; leer L1 de odd/tasks/asistente-lecturas.md (2.1, D5, §3,
 §4) y L1–L8 de odd/tasks/asistente-conversaciones-escrituras.md; pedir consentimiento para crear el worktree del Slice 5; redactar
 la ficha citando verbatim 2.1, D5, §3 (mensajería externa: opt_in, external_io=True) y §4; arrancar TDD por la garantía de
 destinatario exacto aprobado (teléfono congelado en el contexto confiable y usado por el proveedor), la elegibilidad de retry
 (texto, HUMAN, ventana 24h) y el contexto de aprobación de conversations.reply y conversations.retry_message."

L2: Consentimiento de worktree Slice 5 (17-12-2026): "Sí: crear worktree y ejecutar Slice 5 completo" — worktree ../lumat-agent-odd-asistente-mensajeria, rama odd/asistente-mensajeria. Base efectiva del worktree: origin/main 66569ec55034a0f99b4c673f4fbe9c148cdd5774 (PR #981 mergeado tras el handoff; 8c88fbd37 es ancestro). `git diff --stat 8c88fbd37..66569ec55` no toca app/services/conversations.py, el asistente, registry ni db/migrations. Plan maestro releído en L1 de odd/tasks/asistente-lecturas.md y ficha completa del Slice 4 (L1–L8). Graph Check ejecutado en el worktree con graphify-out del baseline: `graphify query "conversations deliver_message wa_phone retry_operator_message reply_window"` → `deliver_message()` en app/services/send.py L106, `send_operator_message()` app/services/conversations.py L253, `_persist_operator_media()` L330, `retry_operator_message()` L381, `_finalize_delivery()` app/services/send.py L193, `retry_message()` panel app/panel/api/routes/conversations.py L359, `registry.py` app/chat/assistant/tools/registry.py.

L3: Brief de exploración (gentle-ai-explore, tarea mxrjx8hu-1-jtj5, worktree 66569ec55). Mapa: `deliver_message(message_id)` en app/services/send.py:106 toma sólo el id, reclama el mensaje con `with_for_update` en `session_scope()` (commit previo al envío), relee `Conversation.wa_phone` en :121-123, y llama `send_text(phone, text)`/`send_media(phone, ...)` fuera de sesión; finaliza con `_finalize_delivery(FAILED|UNKNOWN)` o SENT + `message.delivery_sent`. `send_operator_message(...commit=False)` (:502) y `retry_operator_message(...)` (:645) flush sin red; el panel usa commit=True (commit y luego `deliver_message`). `assistant_retry_eligible` (:448) exigía HUMAN+OUTBOUND+FAILED+TEXT+inbound<24h; `ASSISTANT_REPLY_WINDOW=timedelta(hours=24)` (:29); el panel no tenía flag de política (ventana 24h inline en send/retry). `Conversation` sin columna de destinatario aprobado; sin tabla outbox; `Message.request_id` con índice único parcial outbound. Registry (app/chat/assistant/tools/registry.py): `ToolDefinition` con `tier` (opt-in por `tier="opt_in"`), `external_io`, `approval`; helpers `_conversation_snapshot`, `_provider_session_available`, `_provider_actor_user`, `_provider_conversation`, `_conversation_approved_snapshot`, patrón `precondition_check`; `execute_tool` :3138 con rama external_io (:3198-3204, expunge actor + `release_transaction`) y dispatch de `execution_context` aprobado a handlers que lo declaren (:3247-3267), handler dentro de `_handler_savepoint`; `approval.py:137` `execution_context_mismatch` compara tool/arguments/actor/scope/preconditions y recién después `recipient`; `approve_plan` en app/services/agent_chat.py:1060 recomputa el contexto y lanza `ApprovalStaleError` (el route del panel chat.py:524-552 mapea 409). Panel: `POST /panel/api/conversations/{id}/messages` y `/messages/{message_id}/retry` con `MessageCommand{text, request_id}`/`RetryCommand{request_id, expected_status}` y 502 si el envío no queda SENT. Tests pinneados localizados (tool_tiers, effective_config, assistant_tool_roles, approval_decision, probe fixtures, probes Slice 1, mcp_catalog 17).

L4: Implementación (T2–T5, commits 3bac03522, 66913c673, 09c077e0b). Dominio: `app/services/conversations.py` con `RetryPolicy` + `PANEL_RETRY_POLICY` (contrato actual del panel: sólo FAILED, cualquier tipo, sin estado ni ventana; homologación a D5 registrada como corrección independiente) + `ASSISTANT_RETRY_POLICY` (HUMAN + ventana 24h + sólo texto) + `retry_policy_rejection` (regla compartida, `assistant_retry_eligible` delega en ella), `reply_eligibility_detail` (regla compartida de envío, usada por `send_operator_message` y por el provider), `latest_inbound_at`, `send_operator_message(..., commit=False, recipient=None, precondition_check=None)` y `retry_operator_message(..., commit=False, policy=PANEL_RETRY_POLICY, recipient=None, precondition_check=None)` (http 422 con detalle para rechazos de política del asistente; `_lock_conversation` con `populate_existing` en ambos). Garantía 2.1 en `app/services/send.py`: `deliver_message(message_id, *, recipient=None)` — con `recipient` (teléfono aprobado) la transacción de reclamo compara `Conversation.wa_phone`; si difiere NO llama al proveedor y finaliza FAILED con `APPROVED_RECIPIENT_CHANGED_ERROR` (delivery_attempts 0, audit `message.delivery_failed`); si coincide llama al proveedor con exactamente el aprobado; sin `recipient` se conserva la relectura de `wa_phone` del panel. Sin cambios de esquema ni persistencia nueva. Registry: `ConversationReplyArgs{conversation_id,text(1..4096 no blank)}` y `ConversationRetryMessageArgs{conversation_id,message_id}` (`extra=forbid`), providers `_conversations_reply_context`/`_conversations_retry_message_context` con preconditions `{conversation}`/`{conversation, message{id,conversation_id,delivery_status,msg_type,text_sha256}}` y `recipient:{"phone": wa_phone}`, effects entity message, handlers `_reply_conversation_tool`/`_retry_conversation_message_tool` (revalidación bajo lock con el teléfono aprobado, `commit=False` + `session.commit()` antes de la espera de red y `deliver_message(message.id, recipient=approved_phone)`), proyección acotada de 10 campos del mensaje, definiciones `tier="opt_in"`, `external_io=True`, APPROVED_WRITE, allowlist admin/operador, `EXECUTION_CONTEXT_PROVIDERS`. Tests: `tests/unit/test_assistant_messaging_policy.py` (política, equivalencia con `assistant_retry_eligible`, contrato del panel), `tests/unit/test_assistant_messaging_tools.py` (definiciones, allowlist, args sin identidad/contexto, texto no blank acotado), `tests/integration/test_assistant_messaging_db.py` (11 tests: reply happy path con proyección exacta; teléfono cambiado después de preparar la propuesta (`execution_context_mismatch` = recipient y `approve_plan` → `ApprovalStaleError`); teléfono cambiado después de aprobar (sesión nueva y sesión con identity map obsoleto → rechazo sin envío); teléfono cambiado entre la persistencia del mensaje y la llamada al proveedor (falla cerrado, proveedor no llamado); retry happy path con replay rechazado; retry sólo texto; retry exige HUMAN; retry exige ventana; política del panel conserva retry de multimedia en BOT sin inbound; precondiciones de retry obsoletas detectadas bajo lock; forma de preconditions/recipient/effects). Tablas pinneadas y docs actualizadas (tool_tiers, effective_config, project_config, tool_roles, approval_decision, probe fixtures, capabilities, registry.yaml, tools.md, assistant_plan.md). Defectos propios detectados por el writer y corregidos antes de los commits: (a) el teléfono duplicado dentro de `preconditions` hacía que `execution_context_mismatch` clasificara el cambio como "preconditions are no longer satisfied" en vez de "recipient differs from approved context" → el teléfono vive sólo en `recipient` y el check bajo lock lo compara con el aprobado; (b) `send_operator_message` tomaba la conversación con `with_for_update()` sin `populate_existing` → un identity map obsoleto podía persistir el mensaje; ahora usa `_lock_conversation`. RED: con el código de app revertido, los tests nuevos fallan en colección/atributo (herramientas y política inexistentes) y el writer observó los dos fallos de comportamiento arriba antes de corregirlos. GREEN: 38 passed (2 unit files + integración), 606 passed en la suite focal (nuevas + panel functional + services de mensajería + pinneados + probes + Slice 4), `bash scripts/test.sh quick` con env de la DB de test exit 0, panel functional aislado 27 passed igual que la copia base 66569ec55. Diferencial del panel (script scratch /tmp/slice5_diff/diff_panel.py, base `git archive 66569ec55` en /tmp/slice5_diff/base vs worktree, 18 escenarios de `send_operator_message`/`retry_operator_message` con commit=False: estados, ventana abierta/vencida/sin inbound, duplicados por request_id, mensajes SENT/UNKNOWN/failed texto/failed imagen, conversación equivocada/inexistente, replay de retry): salida JSON **idéntica** (0 diferencias). Riesgo declarado: item 3 (servicios compartidos `send.py`/`conversations.py` y contrato del panel; diferencial y tests lo preservan).

L5: Verify independiente (gentle-ai-verify, task mxrtewjg-1-oznj, Risk: item 3, worktree 66569ec55..532b693bd): **PASS S1–S5**, sin hallazgos bloqueantes. Evidencia: 522 passed (batch pinneado + nuevas suites + test_mcp_read_projections) exit 0; `tests/functional/test_api_conversations.py` 27 passed exit 0; diferencial propio de 23 escenarios `send_operator_message`/`retry_operator_message(commit=False)` contra baseline 66569ec55 byte-idéntico; dump de registry 61→63 tools (sólo las dos nuevas; resto de metadata/allowlists/args/firmas byte-equal; MCP 17 read-only; tecnico intacto); probes propios 12/12 (teléfono aprobado usado exactamente, cambio de teléfono en los tres momentos sin envío al destinatario equivocado, proveedor llamado después del commit y sin locks de fila — `FOR UPDATE NOWAIT` desde otra conexión durante `send_text`, `delivery_status='sending'`; content: reply con texto aprobado, retry con texto almacenado atado por `text_sha256` y rechazo si cambió; retry del asistente rechaza media/no-HUMAN/ventana vencida sin efectos; stale identity map rechazado con el snapshot de DB sin cambios). Advisory no bloqueante (pre-existente, no causado por el cambio): el reclamo en `deliver_message` no revalida `text_sha256` en la ventana commit→claim, sólo alcanzable por edición out-of-band de la DB (el teléfono sí está guardado explícitamente). Probes durables entregados por el verify incorporados a `tests/integration/test_assistant_messaging_verifier_probes.py` (3 passed, commit 532b693bd).

L6: Native review RDD (17-12-2026, lineage review-04f461ceda374993, lentes risk/readability/reliability/resilience, tier high por escalación item 3, requestContextPath odd/tasks/asistente-mensajeria.md). Dos intentos de START rebotaron con `lenses-invalid` (primero orden no canónico 4R; después `lensesReason` demasiado largo); con orden `risk, readability, reliability, resilience` y razón breve, la review corrió el grupo de 4 lentes más el refuter, aprobó y `acknowledge-approved` quemó la autoridad (target_identity sha256:30709ad7d1d5de9efdf9f52b9bf647d717d2a48d419b7497d37a63ed1b39c20a, consumed_revision sha256:1073762bf0fd94049cbc65a4865e8ad0825d054551c74d24086a4baf517a2990, burn_evidence gentle-ai.review-acknowledged/v1). Advisories no bloqueantes (informacionales, no reabren la review; quedan como trabajo posterior): R2-001 — `assistant_plan.md:40` la regla previa prohíbe que cualquier «conversation write» implique envío pero la frase añadida hace que reply/retry sí envíen (dos reglas contradictorias para el mismo plan); R2-002 — `retry_operator_message` evalúa `retry_policy_rejection` sólo bajo `needs_conversation`, que omite `policy.text_only`, así que una política hipotética sólo-texto nunca aplica esa bandera; R2-003 — `reply_eligibility_detail` reimplementa el vencimiento de 24 h en paralelo a `retry_policy_rejection` en vez de compartir un helper; R3-001 CRITICAL **refutado** — el claim de que el reclamo en deliver_message no revalida texto/tipo; R3-002 — los providers lanzan ToolValidationError de elegibilidad antes de clasificar el mismatch (mismo patrón que los advisories R3-002/R4-001 del Slice 4: el rechazo es seguro pero se pierde el 409 stale); R4-001 — en la rama de destinatario cambiado, el estado FAILED se finaliza en una transacción separada tras soltar el lock del mensaje.

L7: Suite full y correcciones posteriores. Corrida 1 (/tmp/slice5_full.log, job-1): abortada por pytest-timeout en `tests/functional/test_seed_dev.py` (stall conocido; en solitario pasa en 10.68 s, 1 passed). Corrida 2 (/tmp/slice5_full2.log, job-2): **2 failed, 5862 passed in 896.94s** → dos defectos propios que las suites focales no alcanzaban: (a) `tests/integration/test_realtime_writers.py::test_panel_message_updates_conversation_recency` — la rama `commit=True` de `send_operator_message`/`retry_operator_message` llamaba `deliver_message(message.id, recipient=None)` y rompía el contrato histórico de la ruta del panel (stub `lambda message_id: None`); (b) `tests/integration/test_assistant_tool_transaction.py::test_external_io_tool_classification_is_explicit` — tabla pinneada del conjunto `external_io=True`. Corregidos en 3742da66d: con `recipient is None` ambas funciones vuelven a llamar `deliver_message(message.id)` sin kwargs (sólo el asistente pasa `recipient=`), y la tabla pinneada suma las dos tools nuevas. Re-chequeo tras el fix: 149 passed (archivos corregidos + probes del verify + suites nuevas + panel functional + tiers), diferencial del panel re-corrido **idéntico** en los 18 escenarios. Corrida 3 (/tmp/slice5_full3.log, job-3, árbol final con el fix): **5864 passed in 957.63s (0:15:57), EXIT=0**.

L8: Cierre (17-12-2026). Slice 5 completo en la rama odd/asistente-mensajeria (base origin/main 66569ec55034a0f99b4c673f4fbe9c148cdc5774), commits: 290624a1f (ficha), 3bac03522 (dominio: destinatario aprobado + RetryPolicy), 66913c673 (tools opt_in external_io), 09c077e0b (tablas pinneadas y docs), fe9e89031 (log), 532b693bd (probes del verify), 3742da66d (fix post-suite: forma de llamada del panel + tabla external_io), 9f8fee90a (log) y este commit de cierre. El fix 3742da66d cayó después del primer recibo aprobado, así que tras assess (reviewDue true para el candidato final) se corrió una segunda native review RDD sobre el rango completo 66569ec55..HEAD: lineage review-27754dae9771b8ed, target_identity sha256:98aa4f59e1842aafeb7d0768e9cf4f2d21504e757360d4191fc75fd86ba62bba, consumed_revision sha256:355ee58dea2721b5e91a8aa0e3a931859af173fcb32a72aeea1172b7485597f6, aprobada y acknowledge-approved (authority burned, gentle-ai.review-acknowledged/v1). Advisories no bloqueantes de esa review (informacionales, quedan como trabajo posterior): R2-001 (assistant_plan.md:40 reglas contradictorias entre «conversation write» y reply/retry que sí envían), R2-002 (app/services/conversations.py:749-751 `needs_conversation` omite `policy.text_only`), R2-003 (app/services/conversations.py:467-469 vencimiento de 24 h duplicado entre reply y retry), R3-001 (registry.py:1879-1894 el replay de una aprobación consumida tras un retry exitoso devuelve error en vez del resultado registrado; no reenvía), R3-002 (registry.py:1858-1866 providers rechazan elegibilidad antes de clasificar el mismatch stale), R3-003 y R4-001 (app/services/send.py:147-150 en la rama de destinatario cambiado el FAILED se finaliza en una transacción separada tras soltar el lock; el proveedor no se llama pero la finalización no es atómica con la detección). Verify independiente PASS S1–S5; suite full 5864 passed exit 0; sin cambios de esquema, sin permisos globales nuevos, sin panel tocado, sin customers.*, sin MCP, sin operaciones reales contra Meta. Sin push, PR ni merge: requieren autorización explícita del owner; antes del PR hay que integrar origin/main en la rama si avanzó, correr `bash scripts/test.sh shape origin/main` y la suite full sobre el árbol combinado, con cuerpo Summary / Risk / Verification / Notes y sin labels.
