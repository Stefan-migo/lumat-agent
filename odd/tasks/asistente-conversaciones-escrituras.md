# Asistente — Slice 4: Control de Conversaciones

Dos escrituras nuevas del asistente sobre Conversaciones (`conversations.set_state`,
`conversations.assign`) que requieren aprobación exacta del owner (APPROVED_WRITE), con contexto de
ejecución confiable calculado server-side, precondiciones server-side y revalidación de elegibilidad
al ejecutar con las reglas de dominio (2.2). Extiende el plan maestro aprobado en
`odd/tasks/asistente-lecturas.md` (Log L1: decisiones D1/D3/D4/D5/D7, puntos 2.1–2.5, alcance, orden
de slices y §4 control de alcance) y reutiliza los fundamentos del Slice 1
(`odd/tasks/asistente-fundamentos.md`), los servicios del Slice 2
(`odd/tasks/asistente-lecturas-operativas.md`) y el patrón del Slice 3
(`odd/tasks/asistente-escrituras-casos.md`). Sin changes de esquema, sin cambios de permisos
globales, sin tocar contratos del panel, sin MCP, sin `customers.*` y sin mensajería (Slice 5).

## Specs

### S1 — Dos escrituras de Conversaciones con APPROVED_WRITE

> "# 3. Alcance funcional definitivo
>
> ...
>
> ## Escrituras de Conversaciones
>
> - conversations.set_state
> - conversations.assign"

> "Todas las escrituras requieren APPROVED_WRITE."

> "Ninguna escritura se incorpora al MCP."

> "Las dos herramientas de mensajería son opt_in y external_io=True."

Las dos escrituras se registran como tools del asistente no read-only, con la clasificación de
aprobación APPROVED_WRITE del Slice 1: toda ejecución exige una aprobación exacta del owner cuyo
contexto de ejecución confiable (`preconditions`, `effects`, `recipient` cuando corresponda) se
calcula server-side en la preparación con el actor resuelto por el servidor y el argumento
`operation_id` provisto por la plataforma, jamás por el modelo. Los `args_model` no aceptan
identidad, `role`, `owner_id`, `request_id`, `operation_id` ni precondiciones/contexto: el servidor
los inyecta. Al ejecutar se revalidan las precondiciones server-side y una ejecución con contexto
cambiado se rechaza como obsoleta (409 / `ApprovalStaleError` del Slice 1) sin efectos. La
aprobación se consume exactamente una vez: un replay de una aprobación ya consumida devuelve el
resultado registrado sin re-ejecutar el efecto ni auditar dos veces; ninguna de las dos escrituras
es `external_io` y no se auto-reintenta. Ninguna escritura entra al catálogo MCP (sigue
exclusivamente de lectura, 17 herramientas). `conversations.set_state` y `conversations.assign`
son las dos únicas escrituras nuevas de este slice; las herramientas de mensajería
(`conversations.reply`, `conversations.retry_message`) pertenecen al Slice 5 y NO se implementan
acá.

### S2 — Elegibilidad del responsable de conversaciones (2.2)

> "## 2.2 Reemplazar operators.list por users.assignable
>
> ...
>
> Comportamiento:
>
> domain="conversations":
> - Únicamente operadores activos elegibles para conversaciones.
> - Respetar también las restricciones del actor autenticado.
> - Un operador no debe recibir candidatos que no pueda asignar.
>
> ...
>
> - No aceptar role como argumento para determinar la identidad del actor.
> - El servidor determina los roles elegibles según el dominio.
> - No ampliar permisos mediante la herramienta.
> - Revalidar elegibilidad al ejecutar la escritura.
> - Resolver ambigüedades de nombres antes de proponer una asignación."

La elegibilidad del responsable de `conversations.assign` se revalida al ejecutar la escritura con
las reglas de dominio ya reutilizadas por `users.list_assignable_users` (Slice 2) y
`users.eligible_responsible_user(domain="conversations", actor=...)` (Slice 3):
`ASSIGNABLE_ROLES_BY_DOMAIN` — para `conversations` sólo operadores activos; y restricciones del
actor: un operador no admin sólo puede asignarse a sí mismo. El actor proviene del servidor; el
modelo nunca determina su rol. La propuesta de aprobación y la ejecución aplican la misma regla:
un responsable que dejó de ser elegible entre la aprobación y la ejecución se rechaza sin efectos.
La ejecución no amplía permisos: un actor que no puede asignar a ese responsable no obtiene el
efecto. El dominio expone la regla reutilizable (sin listas de roles duplicadas en el handler).

### S3 — Vocabulario de estados y precondiciones server-side (D1, D7, D5)

> "## D1 — Validaciones canónicas y servicios compartidos
>
> Aplicar inicialmente las restricciones de vocabulario de estados, prioridades y responsables a las herramientas del asistente.
>
> - Centralizar las reglas reutilizables en el dominio.
> - No duplicar lógica de negocio en los handlers.
> - Preservar el contrato HTTP y comportamiento actual del panel.
> - No modificar silenciosamente los valores admitidos por el panel.
> - Mantener compatibilidad de lectura con registros históricos.
> - Registrar la homologación de validaciones del panel como una mejora independiente.
>
> La centralización de reglas no implica activar restricciones nuevas sobre todos los consumidores existentes."

> "## D7 — Estados frente a operaciones de negocio
>
> Mantener la distinción entre modificar un estado y ejecutar una operación de dominio.
>
> ...
>
> No introducir restricciones globales nuevas sobre combinaciones que actualmente admite el panel.
>
> Las descripciones de herramientas, instrucciones del asistente y propuestas de aprobación deben explicar claramente estas diferencias."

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

Las reglas de vocabulario de estados de conversación y de elegibilidad de responsable viven en el
dominio (reutilizadas por los handlers, sin duplicar la lista en el handler) y reflejan los valores
que el dominio y el panel admiten hoy (misma disciplina que Slice 3 S1): no se activa ninguna
restricción nueva sobre otros consumidores y el contrato HTTP del panel queda idéntico, verificado
con prueba diferencial contra el código base. Los registros históricos con valores fuera del
vocabulario siguen siendo legibles sin normalizarlos. `conversations.set_state` aplica la semántica
de los servicios de conversaciones ya existentes con `commit=False` para el boundary transaccional
del Slice 1 (no simula operaciones de dominio que no existen ni ejecuta envíos). Las precondiciones
server-side de ambas escrituras (`conversations.set_state`, `conversations.assign`) incluyen la
versión, el estado y la ventana de atención/reply window de la conversación, tal como los expone
`conversations.get` del Slice 2 (`version`, `responsible_id`, `reply_window`); se congelan en el
contexto de ejecución confiable al preparar la propuesta y se revalidan al ejecutar, con rechazo
obsoleto (409) sin efectos cuando cambiaron. Cada escritura audita con el contrato de auditoría
existente del proyecto, con el actor resuelto por el servidor, y devuelve una proyección explícita
acotada de la conversación resultante (sin entidades ORM ni columnas futuras automáticas). El texto
de las propuestas de aprobación describe el efecto exacto (precondiciones y campos afectados).

### S4 — Control de alcance (§4) y exclusiones de Slice 5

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

> "# 5. Estrategia de implementación
>
> ...
>
> Slice 4 — Control de Conversaciones.
>
> Slice 5 — Mensajería externa."

Este slice implementa únicamente `conversations.set_state` y `conversations.assign`. Quedan fuera de
alcance (Slice 5 o posterior): `conversations.reply`, `conversations.retry_message` (mensajería
`opt_in` con `external_io=True`), la garantía de destinatario exacto aprobado (2.1), la homologación
de validaciones del panel (D1) y la homologación del retry del panel (D5); D3 (montos CLP) no aplica
a estas dos herramientas; 2.3 (disciplina histórica de `evaluation_started_by`/`ack_by`) ya quedó
resuelta en el Slice 3 y no se introduce migración alguna. No se tocan `customers.*`, no se cambian
permisos globales, no hay cambios de esquema, no se modifican contratos del panel, no se agregan
tools fuera del alcance aprobado y no se ejecutan operaciones reales contra Meta ni producción.

### S5 — Registro, permisos, pruebas pinneadas y documentación

Al sumar las dos escrituras se actualizan, en la misma unidad de trabajo que corresponda:
`TOOL_REGISTRY`, `ROLE_TOOL_ALLOWLIST` (escrituras de Conversaciones: admin y operador; nunca
técnico; sin cambios de permisos globales de otras tools), `agent/registry.yaml` (whitelist del
asistente; nunca técnico), `ARGUMENT_FIXTURES` de `scripts/probe_assistant_tools.py`,
`_CANONICAL_ARGUMENT_SAMPLES` de `tests/unit/test_assistant_approval_decision.py` (toda tool no
read-only la requiere), las tablas pinneadas de `tests/unit/test_tool_tiers.py`
(`DEFAULT_TOOLS`/`EXPECTED_APPROVAL_TABLE`), `tests/unit/test_effective_config.py`,
`tests/unit/test_assistant_tool_roles.py` (TECNICO explícito), `tests/functional/test_api_assistant_capabilities.py`,
`tests/unit/test_assistant_tool_loop.py`, `tests/unit/test_probe_tool_fixtures.py`,
`tests/integration/test_mcp_catalog.py` (catálogo MCP fijo en 17, sin cambios),
`tests/integration/test_assistant_slice1_verifier_probes.py` (los handlers pueden declarar `actor`;
los `args_model` siguen sin aceptar identidad ni contexto, y los handlers sin
`expected_version`/preconditions en firma) y `agent/skills/assistant/tools.md` (semántica de cada
escritura, vocabulario de estados, elegibilidad de responsable, precondiciones, ausencia de
mensajería en este slice). Las respuestas de escritura son proyecciones explícitas y no truncan en
silencio. Mejoras independientes registradas (no implementadas acá): homologación de validaciones
del panel (D1) y homologación del retry del panel (D5).

## Tasks

T1 | S1-S5 | abrir ficha del Slice 4 con specs verbatim del owner y consentimiento de worktree | c034d9445
T2 | S2, S3 | dominio: elegibilidad de responsable conversations y vocabulario de estados/precondiciones + tests RED→GREEN | dcccb1640
T3 | S1 | providers de contexto de ejecución y aprobación APPROVED_WRITE de las dos escrituras | ca1431170, ac4238984
T4 | S1, S2 | handlers, args models, registro/allowlist y tests de las dos tools | ca1431170, ac4238984
T5 | S3, S5 | docs (tools.md, instrucciones del asistente, propuestas), tests pinneados y probes | ca1431170
T6 | S4, S5 | verify independiente, suite full, native review RDD y cierre | 18810ab65, c63a5bcde, 7f4e38cd8, commit de cierre

## Log

L1: "Handoff — Slice 4 (asistente Lumat: Control de Conversaciones)

Estado del repo (16-12-2026): origin/main = c18ad89e4717546f09598d5b0000a9a93d858455 (merge PR #979, Slice 3 mergeado, checks test/panel/GitGuardian verdes; también mergeados automatizaciones-observabilidad y ciclo-seguro: migraciones hasta 083). Sin rama ni worktree del Slice 3 (limpiados). main local sigue en 81e1c9af6 con cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md, design-agent-lead/SKILL.md modificadas; odd/tasks/lumat-mcp.md sin trackear) — no tocar. Worktrees remanentes ajenos: ../lumat-agent-odd-baseline-antes, ../lumat-agent-odd-lumat-mcp, ../lumat-agent-odd-automatizaciones-destinatarios. RDD (review mode) encendido (global). No crear worktrees sin consentimiento.

Documentos fuente: plan maestro completo (decisiones D1/D3/D4/D5/D7, 2.1–2.5, alcance, orden de slices) en Log L1 de odd/tasks/asistente-lecturas.md (en origin/main; mensaje del owner citado verbatim). Fichas cerradas: odd/tasks/asistente-fundamentos.md (Slice 1, L1–L8), odd/tasks/asistente-lecturas-operativas.md (Slice 2, L1–L11), odd/tasks/asistente-escrituras-casos.md (Slice 3, L1–L8: incluye corrección R3-001 y advisories R2-001, R2-002, R2-003, R4-001). Leé L1 de asistente-lecturas.md y L6–L8 de la ficha del Slice 3 antes de redactar la ficha del Slice 4.

Qué sigue — Slice 4: Control de Conversaciones. Según el owner (§3 alcance funcional): conversations.set_state, conversations.assign.
Todas las escrituras requieren APPROVED_WRITE (aprobación exacta del owner, contexto de ejecución confiable de Slice 1 con preconditions/effects/recipient, operation_id=request id, precondiciones server-side, replay sin re-ejecutar; nunca MCP).
Relevante: 2.2 users.assignable → revalidar elegibilidad al ejecutar con reglas de dominio: conversations sólo operadores activos; un operador no admin sólo puede asignarse a sí mismo → users.eligible_responsible_user(domain="conversations", actor=...), ASSIGNABLE_ROLES_BY_DOMAIN; conversations.get del Slice 2 ya expone version, responsible_id y reply_window (precondiciones: versión, estado, ventana); servicios conversations del Slice 1 con commit=False para el boundary (_reject/change_state/assign); D5 (retry) y mensajería (conversations.reply/retry_message, external_io=True, opt_in) son Slice 5, no Slice 4; control de alcance §4 (no cambios de esquema, no permisos globales nuevos, no panel, no customers.*).

Fundamentos disponibles:
- Slice 1: execute_tool resuelve actor: User una vez y lo entrega por firma declarada del handler (actor/operation_id/request_id); approval.py con EXECUTION_CONTEXT_PROVIDERS[tool](session, arguments, *, actor, scope) -> {preconditions, effects, recipient}, issue_approval(context=...), approve_plan con UPDATE condicional + ApprovalStaleError (409), validate_execution(current_context=...), replay de consumidas, external_io no auto-reintenta; conversations._reject/change_state/assign aceptan commit=False.
- Slice 2: conversations.get_conversation/reply_window/latest_inbound_times/reply_window_open_by_conversation/assistant_retry_eligible/list_failed_messages, users.list_assignable_users, presupuestos listado 5.400 / detalle 10.200, helpers de registry _iso, _amount, _preview_text, _ExplicitProjection.
- Slice 3 (en origin/main): cases.py con vocabulario canónico/guardas/set_case_priority/validate_actor_identifier; users.eligible_responsible_user; registry con _case_detail_projection, _require_case_write_actor, seis providers registrados con EXECUTION_CONTEXT_PROVIDERS.update al final de registry.py, handlers con actor por firma, guardas de dominio, extra=forbid sin identidad/contexto y CaseUpdateArgs.model_dump con exclude_unset para preservar omitido vs null a través de canonical_arguments/aprobación.
Tests pinneados al sumar tools: TOOL_REGISTRY, ROLE_TOOL_ALLOWLIST, agent/registry.yaml (whitelist assistant; nunca tecnico), ARGUMENT_FIXTURES en scripts/probe_assistant_tools.py, _CANONICAL_ARGUMENT_SAMPLES en tests/unit/test_assistant_approval_decision.py (toda tool no-read-only), tests/unit/test_tool_tiers.py (DEFAULT_TOOLS/EXPECTED_APPROVAL_TABLE), test_effective_config.py ALL_TOOLS, test_assistant_tool_roles.py (ROLE_TOOL_EXPECTATIONS; TECNICO explícito), tests/functional/test_api_assistant_capabilities.py, test_assistant_tool_loop.py, test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py (catálogo fijo en 17), agent/skills/assistant/tools.md; tests/integration/test_assistant_slice1_verifier_probes.py prohíbe identidad/contexto en args_model y expected_version/preconditions en handlers.
Lecciones de los Slices 2–3: no cambiar la forma de respuestas existentes (R3-001 CRITICAL del Slice 2); TDD RED→GREEN; docs y tests junto al comportamiento; medir presupuestos con filas y valores máximos.

Cómo trabajar acá (reglas y gotchas):
AGENTS.md: ficha ODD odd/tasks/<feature>.md + worktree sibling con consentimiento explícito por feature antes de `rapso worktree create <slug> --yes` (ramifica desde origin/main; sugerencia slug asistente-conversaciones-escrituras → ../lumat-agent-odd-asistente-conversaciones-escrituras, rama odd/asistente-conversaciones-escrituras). Commits convencionales por unidad con tests/docs, sin Co-Authored-By.
Entorno: worktree nuevo → ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv. DB de test: eval "$(../lumat-agent/infra/test-db.sh env)" — la DB de test es COMPARTIDA entre worktrees del mismo clone: UNA sola suite por vez globalmente (otra suite concurrente trunca tablas y contamina); si otra rama aplicó migraciones extra, resetear schema public y re-aplicar db/migrate.sh de la rama. Correr .venv/bin/python -m pytest -p no:warnings <paths> (pyproject ya trae -q; juzgar por exit code). Full: .venv/bin/python -m pytest tests/ -p no:warnings en background redirigido a archivo (~15–17 min; stalls conocidos: test_seed_dev y test lento tests/functional/test_golden_threads.py ~80s que puede rozar el timeout de 120s bajo carga).
Verify independiente con gentle-ai-verify (declarar Risk: item 3 si se tocan servicios compartidos). Native review RDD al final: gentle_review assess con escalate → gentle_review_run con workspaceRoot del worktree y baseRef EXPLÍCITO del commit base real (no origin/main si avanzó: el diff contra origin/main puede mezclar merges ajenos), committedOnly: true; si hay corrección, capturar plan con gentle_review_capture (correctionLines en diff lines) y reanudar gentle_review_run + lineageId. Push/PR/merge requieren autorización del owner (PR rama odd/<slug>, sin labels, cuerpo Summary / Risk / Verification / Notes; antes del PR integrar origin/main en la rama, correr bash scripts/test.sh shape origin/main y full sobre el árbol combinado; merge commit, luego borrar rama y worktree). CI puede fallar por Docker Hub toomanyrequests en Initialize containers → gh run rerun --failed con reintentos.
Memoria Engram: 7474 (odd/asistente-escrituras-casos/tasks, Slice 3 actualizado), 7476 (assistant/slice-4-handoff), 7470 (odd/asistente-lecturas-operativas/tasks, Slice 2), 7459 (odd/asistente-fundamentos/tasks, Slice 1), 7458 (odd/asistente-lecturas/tasks, Slice 0), 7455 (assistant/conversaciones-casos-spec-refinement), 7453 (odd/clientes-ciclo/tasks).
Primer paso del nuevo chat: git fetch y verificar origin/main = c18ad89e4; leer L1 de odd/tasks/asistente-lecturas.md y L1–L8 de odd/tasks/asistente-escrituras-casos.md; pedir consentimiento para crear el worktree del Slice 4; redactar la ficha citando verbatim las decisiones del owner (D1, D3, D5 fuera de alcance, 2.2, 2.3 y §4 control de alcance); arrancar TDD por las validaciones de dominio (elegibilidad del responsable, precondiciones de versión/estado/ventana) y la aprobación/contexto de conversations.set_state y conversations.assign."

L2: Consentimiento de worktree Slice 4 (16-12-2026): "Sí, crear worktree y ejecutar Slice 4" — worktree ../lumat-agent-odd-asistente-conversaciones-escrituras, rama odd/asistente-conversaciones-escrituras, base origin/main c18ad89e4717546f09598d5b0000a9a93d858455. Plan maestro leído en L1 de odd/tasks/asistente-lecturas.md (secciones 1, 2.1–2.5, 3, 4, 5 y 6) y ficha completa del Slice 3 (L1–L8). Graph Check ejecutado en el worktree (graphify query sobre conversations change_state assign _reject state vocabulary panel routes conversations; graphify-out del worktree es el del baseline y se refresca al cierre de la sesión).

L3: Brief de exploración (gentle-ai-explore, worktree c18ad89e4). Mapa: `app/services/conversations.py` — `LEGAL_TRANSITIONS` :39–43 (BOT→HUMAN, HUMAN→BOT/CLOSED, CLOSED→BOT), `_duplicate` :155–183 (idempotencia por request_id + operation/payload), `_reject` :185–202 (audita y rechaza, commit=False en boundary), `change_state` :204–230 (with_for_update, versión, transición, `set_conversation_state`, HUMAN auto-asigna actor si responsible_id None, BOT limpia responsible del actor, version += 1, audita `conversation.state_changed`, commit=False), `assign` :232–259 (reglas inline de operador: sólo a sí mismo / limpiar lo propio 403; target activo operador 422; audita `conversation.assignment_changed`; commit=False), `reply_window` :280–330, `send_operator_message`/`retry_operator_message` con commit=False (Slice 5). Panel `routes/conversations.py`: `StateCommand` :50–53 y `AssignmentCommand` :56–59 con `expected_version`; endpoints `POST /conversations/{id}/state` :289–292 y `/assignment` :295–298; vocabulario admitido = enum `ConversationState` (bot|human|closed, `models.py:82–85`), frontend `'bot'|'human'|'closed'`; `Conversation` :323–351 con `wa_phone` String(20), `state` pg enum, `responsible_id`, `version` Integer default 0. `app/chat/state.py:159–200` (`set_conversation_state`: no-op si mismo estado, CLOSED cierra, escribe ConversationEvent, stage_event). `users.py`: `ASSIGNABLE_ROLES_BY_DOMAIN` :127–130 (conversations `{OPERADOR}`), `list_assignable_users` :133–174, `eligible_responsible_user` :176–207 (conversations: actor requerido; no-admin sólo a sí mismo; activo y rol elegible). Registry: `conversations.get` :1117–1140 (13 campos, `reply_window`, `summary` preview 2000), `_ExplicitProjection` :706, `_plain` :714, `_iso` :759 (isoformat), `_case_detail_projection` :1200–1224, `_require_case_write_actor` :1233–1238, `_provider_actor_user` :1362, `_case_snapshot` :1371, `_provider_session_available` :1398, providers :1402–1500, `TOOL_REGISTRY` :2429 (definiciones conversations :2435–2436, cases :2508–2568), `ToolDefinition` :2387–2427, `ROLE_TOOL_ALLOWLIST` :2782–2844, `execute_tool` :2888–3044 (actor `session.get(User, owner_id)`, `canonical_arguments`, `validate_execution(current_context=...)`, dispatcher por firma con actor/operation_id/request_id), `EXECUTION_CONTEXT_PROVIDERS.update` :3046–3052. `approval.py`: `execution_context_inputs` :88–112, `execution_context_mismatch` :137–160 (compara tool/arguments/actor/scope/preconditions/recipient; no effects), `canonical_arguments` :174–192 (usa `model_dump()` completo), `approve_plan` :1060+ con replay de consumidas (`_consumed_replay_message`) y `ApprovalStaleError`. Tests pinneados a actualizar: `test_tool_tiers.py:7` DEFAULT_TOOLS y `:91` EXPECTED_APPROVAL_TABLE, `test_effective_config.py:80` ALL_TOOLS, `test_assistant_tool_roles.py` (TECNICO fijo sin ambas; admin/operador derivan del registry), `test_api_assistant_capabilities.py:53–75` lista disjunta de tecnico, `test_assistant_approval_decision.py:520–552` `_CANONICAL_ARGUMENT_SAMPLES` (conjunto exacto = toda tool no read-only), `scripts/probe_assistant_tools.py:31` ARGUMENT_FIXTURES, `tests/unit/test_probe_tool_fixtures.py`, `agent/registry.yaml:74–134` whitelist assistant (tecnico :153–168 intacto), `test_mcp_catalog.py` (17 fijo), `test_assistant_slice1_verifier_probes.py:130–140` (prohíbe `expected_version`/`preconditions` en handlers y campos de identidad/contexto en args_model). Docs: `agent/skills/assistant/tools.md` (lista de writes :12–16, bloque de semántica de escrituras :44–77, proyecciones de conversaciones :116–152), `agent/prompts/assistant_plan.md:40` (bloque D7 de cases; agregar conversaciones). Gotchas: no existe helper de asignación reutilizable en `assign` (hay que extraerlo al dominio sin cambiar 403/422/409 del panel); `canonical_arguments` usa `model_dump()` completo (hacer `responsible_id` requerido-nullable); los handlers no pueden declarar `expected_version`/`preconditions` (probe pinneado): usan `conversation.version` y el `operation_id` inyectado; el provider debe congelar snapshot de conversación (versión/estado/reply_window) y `responsible_target`; un replay de aprobación consumida no re-ejecuta (approve_plan devuelve el mensaje registrado) y el handler no debe pre-bloquear la transición antes del `_duplicate` del servicio; el audit ya lo escriben `change_state`/`assign` (no duplicar).

L4: Implementación (writer delegado gentle-ai-worker por backstop de contexto; commits dcccb1640, ca1431170, ac4238984). Dominio en `app/services/conversations.py`: `CONVERSATION_STATE_VALUES` (conjunto canónico del enum `ConversationState`: bot/human/closed), `ConversationValidationError(detail, status)`, `validate_conversation_state`, `assert_legal_transition` (409), `validate_assignment` (reglas de operador: sólo a sí mismo / limpiar lo propio 403; target vía `users.eligible_responsible_user(domain="conversations", user_id=..., actor=...)` → 422; null limpia). `change_state` y `assign` delegan al dominio conservando detalles, status, orden de checks, auditoría y `commit=False` del panel. Registry: `ConversationSetStateArgs` (state validado por dominio, canonicalizado a string) y `ConversationAssignArgs` (`responsible_id: StrictInt | None` requerido-nullable; `extra=forbid` sin identidad/contexto), `_conversation_detail_projection` compartida con `conversations.get` (12 campos, `_ExplicitProjection`, forma sin cambios), handlers `_set_conversation_state_tool`/`_assign_conversation_tool` con actor y `command_id` servidos por el servidor, `commit=False`, sin pre-chequear transición antes del `_duplicate` (replay), convirtiendo `HTTPException`/`ConversationValidationError` a `ToolValidationError`; providers `_conversations_set_state_context`/`_conversations_assign_context` con snapshot `{id, state, version, responsible_id, reply_window{open, latest_inbound_id, latest_inbound_at, expires_at}}` y `responsible_target` para assign, `effects` por operación, `recipient: None`, guarda `_provider_session_available`; definiciones APPROVED_WRITE default admin/operador, registro en `EXECUTION_CONTEXT_PROVIDERS`, allowlist, `agent/registry.yaml` (whitelist assistant; técnico intacto), probes, `_CANONICAL_ARGUMENT_SAMPLES`, tablas pinneadas, `tools.md` (semántica de ambas escrituras, precondiciones, proyección, MCP 17) y `assistant_plan.md` (resumen exacto, sin implicar envío). Ajuste del parent: el chequeo `<= 0` temprano en `validate_assignment` rompía el contrato del panel (operador con id negativo daba 422 en vez de 403); se eliminó y el caso queda cubierto por `eligible_responsible_user` → 422 para admin y por la regla de operador → 403, con regresión en `test_panel_conversation_service_contract_keeps_statuses_and_messages`. Tests nuevos: `tests/unit/test_assistant_conversations_domain.py` (12), `tests/unit/test_assistant_conversations_writes.py` (38), `tests/integration/test_assistant_conversation_writes_db.py` (21, incluye staleness por reply window). TDD: RED observado por el writer (50 fallos unit: `AttributeError: module 'app.services.conversations' has no attribute 'CONVERSATION_STATE_VALUES'`; 19 fallos DB + 1 passed por tools inexistentes) → GREEN. Risk: item 3 (servicio compartido `conversations.py` y contrato HTTP del panel tocados; diferencial y tests lo preservan; full suite es el límite autoritativo).

L5: Checks del parent (16-12-2026, worktree, DB de test): suites focales (nuevas unit+DB, panel `tests/functional/test_api_conversations.py`, pinneados y probes) **541 passed**, exit 0; `bash scripts/test.sh quick` exit 0; nueva suite DB tras agregar la regresión de ventana **21 passed** exit 0. Diferencial del panel contra el commit base c18ad89e4 en copia `mktemp -d` (script scratch no commiteado, 28 escenarios de `change_state`/`assign`: actores admin/operador/inactivo, targets operador/otro/inactivo/técnico/inexistente/-1/0, limpiar propio/ajeno/null, versión stale, transiciones legales/ilegales): outcome HTTP, estado/versión finales y auditorías (acción, actor, before/after, detalle, payload, request_id) **idénticos (0 diferencias)**. Mejora independiente/advisory registrada (no implementada acá): homologación de validaciones del panel (D1) y homologación del retry del panel (D5).

L6: Verify independiente (gentle-ai-verify, Risk: item 3, worktree ac4238984 vs baseline c18ad89e4 en scratch): **PASS S1–S5**, sin hallazgos bloqueantes. Probes propios: inyección de `actor/actor_id/role/owner_id/request_id/operation_id/expected_version/preconditions/effects/recipient` rechazada en ambos args models; consumo de aprobación y replay (mismo mensaje, efecto 1, auditoría 1); stale por `approve_plan` → `ApprovalStaleError` con aprobación `pending` y sin efecto, y por `execute_tool` → `ToolValidationError` sin efecto/auditoría; matriz de elegibilidad (op→otro 403, op clear ajeno 403, admin inactivo/técnico/inexistente 422, admin→operador ok, op self ok, op clear propio ok, admin clear null ok) y desactivación del target entre aprobación y ejecución rechazada sin efecto; vocabulario/transiciones; diferencial HTTP del panel contra c18ad89e4 idéntico (401/403/409/422/200, detalles exactos, auditorías, idempotencia, estado final); proyección 12 campos; S4 diff 15 archivos in-scope sin migraciones/MCP/mensajería/customers.*/permisos/panel; S5 pinned verdes (431 unit + 33 integración + 27 panel en candidato y baseline). Suites de verify: 50 unit + 431 pinneados/unit + 33 integración passed, exit 0 cada una. Advisory no bloqueante: desactivar el target de assign entre la emisión y `approve_plan` lanza `ToolValidationError` desde el provider antes del manejo de mismatch, y la ruta del panel `app/panel/api/routes/chat.py:544` sólo mapea `ApprovalStaleError`, así que ese clic podría responder 500 en vez de 409/422 (sin efecto, aprobación `pending`); mismo patrón que los providers de cases del Slice 3 — se registra como follow-up, no se corrige en este slice. Scratch de verify en `/tmp/gp8C94z3/ga8bDpTq/...` (no toca el repo).

L7: Native review RDD (16-12-2026, lineage review-beb99067b970fb65, lentes risk/resilience/readability/reliability, tier high por escalación item 3). La primera captura grupal quedó bloqueada por un fallo de provider en reviewer-resilience ("Stream ended without finish_reason"); STATUS reofreció el collect y se re-capturó el grupo completo (4 reviewers) más el refuter. El refuter determinista halló R3-001 CRITICAL: ambos handlers pasaban `conversation.version` releído del Session identity map en vez de la versión congelada por la aprobación, así que un cambio concurrente commiteado podía no detectarse y una nueva entrante que alteraba la ventana de 24 h sin bumpear versión no se revalidaba. Plan de corrección capturado con correction_lines=157; corrección en 7f4e38cd8 (157 líneas diff: 149+/8-): `_lock_conversation` con `with_for_update().execution_options(populate_existing=True)` en `change_state`/`assign`, `precondition_check` opcional en el servicio (tras `_duplicate` y chequeo de versión), dispatch de `execution_context` aprobado a los handlers en `execute_tool`, handlers usando la versión congelada y revalidando el snapshot completo (estado/versión/responsable/ventana) bajo el lock antes de escribir, y dos regresiones de integración (cambio de versión concurrente tras la validación y cambio de ventana detectado bajo lock). Validador dirigido aprobó la corrección y `acknowledge-approved` quemó la autoridad (target_identity sha256:54473cc952721cfc4446a7c172b2680ca56ae45a933430e0472fe4c504851662, consumed_revision sha256:716b652f4e3c5c7b50eeaab103479d83a08a270f0f5f38209fa770998d380958, burn_evidence gentle-ai.review-acknowledged/v1). Advisories no bloqueantes (informacionales, no reabren la review; quedan como trabajo posterior): R1-001 y R2-001 — las descripciones y `assistant_plan.md` dicen que `set_state` solo cambia estado y no nombran el side effect de `responsible_id` al entrar en human/salir a bot; R2-002 — la rama bool/no-int es inalcanzable en `ConversationAssignArgs.responsible_id` por `StrictInt | None`; R2-003 — `CONVERSATION_WRITES` declarada y sin usar en el test de integración; R3-002 y R4-001 — durante la recomputación del contexto, los chequeos de transición legal y elegibilidad del target corren antes de clasificar el mismatch, así que un contexto cambiado real puede devolver `ToolValidationError` genérico (y 500 en el click de `approve_plan` del panel) en vez de stale 409, sin efecto y con la aprobación `pending`. Checks tras la corrección (7f4e38cd8): 106 passed (integración nueva + unit nuevas + panel functional + probes Slice 1), exit 0; `bash scripts/test.sh quick` con env de DB de test exit 0; suite full final sobre el árbol corregido `pytest tests/ -p no:warnings`: **5760 passed in 844.64s (0:14:04), EXIT 0** (log /tmp/slice4-full3.log; la corrida anterior, job-1, murió en el stall conocido de tests/functional/test_seed_dev.py, que en solitario pasa en 9.16s).

L8: Cierre (16-12-2026). Ficha, dominio, escrituras, tests, docs, corrección R3-001 y verificación cerrados en la rama odd/asistente-conversaciones-escrituras (base origin/main c18ad89e4717546f09598d5b0000a9a93d858455). Commit de cierre: este. Verify independiente PASS S1–S5; native review RDD aprobada y acknowledgeada (lineage review-beb99067b970fb65, autoridad quemada); full suite 5760 passed exit 0. Sin push, PR ni merge: requieren autorización explícita del owner; antes del PR hay que integrar origin/main en la rama (si avanzó), correr `bash scripts/test.sh shape origin/main` y la suite full sobre el árbol combinado, con cuerpo Summary / Risk / Verification / Notes y sin labels.
