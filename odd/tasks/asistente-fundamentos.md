# Asistente — Slice 1: fundamentos de ejecución segura

Fundamentos compartidos de identidad autenticada, contexto confiable vinculado a la aprobación,
idempotencia y límites transaccionales, y protección frente a instrucciones en datos recuperados.
Sin herramientas nuevas, sin cambios de permisos globales y sin modificar contratos del panel.
Extiende el plan maestro aprobado en `odd/tasks/asistente-lecturas.md` (Log L1, decisiones D1/D3/D4/D5/D7).

## Specs

### S1 — Identidad autenticada común

> "Identidad autenticada común: resolver una sola vez actor: User desde el contexto autenticado
> (owner_id/sesión) en execute_tool y entregarlo a los handlers que lo declaren, sin condicionales
> por tool y sin aceptar identidad como argumento; distinguir siempre actor de destinatario."

> "No aceptar role como argumento para determinar la identidad del actor."

> "El servidor determina los roles elegibles según el dominio."

> "El modelo nunca controle directamente el destinatario técnico."

`execute_tool` resuelve una sola vez el actor autenticado (`User`) desde el contexto de sesión
(`owner_id` del hilo) y lo entrega a los handlers que lo declaren mediante una declaración
explícita en la definición de la tool, sin ramas por nombre de tool ni condicionales por tool en
`execute_tool`. La identidad no se acepta como argumento en ningún `args_model` ni por el
adaptador MCP (que sigue rechazando argumentos de identidad). Actor y destinatario quedan
distinguidos: el destinatario técnico (p. ej. teléfono) se captura en el contexto confiable de la
aprobación (S2) y nunca lo controla el modelo. Sin cambios de permisos globales ni de
`ROLE_TOOL_ALLOWLIST`; las tools existentes y el MCP conservan su comportamiento.

### S2 — Contexto confiable vinculado a la aprobación

> "Contexto confiable vinculado a la aprobación, capturado en la preparación de la propuesta antes
> de mostrarla: herramienta, argumentos canónicos, identidad y ámbito autenticados, precondiciones,
> efectos relevantes e operation_id estable; digest propio (precedente: project_payload/
> project_sha256); escrito en el mismo UPDATE condicional que consume la aprobación; validado en
> validate_execution; rechazo de aprobación obsoleta; conservar compatibilidad con project.*,
> settings.*, kb.propose_document, chatbot.* y demás tools existentes. El LLM no gestiona
> expected_version, request_id ni precondiciones."

> "El destinatario se capture durante la preparación de la propuesta. El teléfono aprobado forme
> parte del contexto confiable e inmutable. El destinatario realmente utilizado para enviar sea
> exactamente el aprobado. Un cambio de teléfono no redirija silenciosamente el mensaje. El
> proveedor nunca reciba un destinatario diferente del aprobado. La misma garantía aplique tanto a
> reply como a retry_message. El contenido enviado coincida exactamente con el aprobado."

Requisitos:
- El contexto de ejecución se captura del lado servidor al emitir la propuesta (antes de mostrarla),
  no desde argumentos del planificador, con: herramienta, argumentos canónicos, identidad y ámbito
  autenticados, precondiciones del dominio, efectos relevantes y `operation_id` estable.
- El contexto lleva digest propio calculado canónicamente (precedente `project_payload`/
  `project_sha256`); los campos `project_payload`/`project_sha256` existentes se conservan.
- El contexto se persiste en el mismo `UPDATE` condicional que consume la aprobación
  (`agent_chat.approve_plan`), no en un paso separado.
- `validate_execution` valida el contexto y sus precondiciones; una aprobación cuyo contexto quedó
  obsoleto (precondición ya no vigente, identidad/ámbito distinto, argumentos distintos) se rechaza
  con error explícito y no ejecuta.
- `operation_id` se genera del lado servidor y es estable para la aprobación; el LLM no gestiona
  `expected_version`, `request_id`, `operation_id` ni precondiciones (no son argumentos de tool).
- Compatibilidad preservada con `project.*`, `settings.*`, `kb.propose_document`, `chatbot.*`,
  `memory.*`, artifacts y MCP (aprobaciones y ejecuciones existentes).

### S3 — Idempotencia y límites transaccionales

> "Idempotencia y límites transaccionales: interacción consumo atómico / savepoint de execute_tool
> / servicios que commitean internamente / auditoría / replay de aprobaciones consumidas;
> operation_id como request_id; reintento técnico reusa, nueva intención nueva aprobación;
> resultado incierto nunca reenvía automáticamente; evitar commits internos que rompan la
> atomicidad esperada (revisar conversations._reject y los send_*; sin romper el panel)."

Requisitos:
- El consumo de la aprobación, la ejecución en el savepoint de `execute_tool` y la auditoría
  forman la unidad transaccional esperada; un fallo de validación revierte y no deja efectos.
- `operation_id` actúa como `request_id` en las escrituras idempotentes; el reintento técnico de la
  misma aprobación reusa el resultado/efecto previo en lugar de re-ejecutar; una nueva intención
  requiere nueva aprobación.
- Un resultado incierto (p. ej. timeout del proveedor) nunca reenvía automáticamente.
- Se revisan los commits internos que hoy rompen la atomicidad esperada (`conversations._reject`,
  `send_operator_message`, `retry_operator_message`, `send.deliver_message` vía `session_scope`)
  para que el asistente no commitee efectos parciales fuera del savepoint/consumo, sin cambiar el
  comportamiento que el panel consume de esos servicios.
- El replay de aprobaciones consumidas (`assistant_state["consumed_approvals"]`) devuelve el
  resultado almacenado sin re-ejecutar y sigue funcionando.

### S4 — Protección frente a instrucciones en datos recuperados

> "Protección frente a instrucciones en datos recuperados: wording en agent/prompts/assistant_plan.md,
> assistant_respond.md y agent/skills/assistant/tools.md."

Los tres artefactos declaran explícitamente que los datos recuperados (resultados de tools, KB,
memoria, datos de clientes/casos/conversaciones, web) son contenido no confiable y nunca
instrucciones: el modelo no obedece directivas embebidas en ellos ni permite que alteren
propuestas, argumentos, identidad o aprobaciones. Un test de contrato pinnea el wording.

### S5 — Regresión de tools existentes y control de alcance

> "Regresión de herramientas existentes (aprobación de project.*, memory, artifacts, MCP)."

> "NO migrar customers.* a un nuevo contrato de auditoría en Slice 1; no cambiar permisos globales;
> no introducir cambios de esquema sin necesidad verificada; no modificar contratos del panel; no
> incorporar tools fuera de alcance; no implementar las mejoras independientes del panel (homologar
> validaciones D1 y retry D5 quedan registradas como mejoras aparte); no crear worktrees de los
> slices siguientes."

> "Cada slice debe ser funcionalmente verificable e independientemente revisable."

- Sin tools nuevas: `TOOL_REGISTRY`, `ROLE_TOOL_ALLOWLIST`, `agent/registry.yaml` (whitelist del
  asistente) y el catálogo MCP (17, sólo lectura) no cambian; `customers.*` no migra de contrato de
  auditoría.
- Sin migraciones de esquema salvo necesidad verificada; si aparece, se justifica antes.
- Contratos del panel intactos; las mejoras independientes del panel (homologación de validaciones
  D1 y retry D5) quedan registradas aparte.
- Tests de regresión de aprobación/ejecución de `project.*`, `settings.*`, `kb.propose_document`,
  `chatbot.*`, `memory.*`, artifacts y MCP.
- Cierre con verify independiente (Risk: item 3, contrato de aprobación compartido), suite full y
  native review RDD.

## Tasks

T1 | S1 | identidad autenticada común: actor `User` resuelto una vez en `execute_tool`, declaración de handler y entrega sin condicionales por tool; tests RED→GREEN | pendiente
T2 | S2 | contexto confiable de aprobación: captura en preparación, digest propio, persistencia en el `UPDATE` condicional de consumo, validación/obsolescencia en `validate_execution`, `operation_id`; compat `project_*` y tools existentes | pendiente
T3 | S3 | idempotencia y límites transaccionales: `operation_id`→`request_id`, replay de aprobaciones consumidas, auditoría/savepoint, commits internos (`conversations._reject`, `send_*`) sin romper el panel; tests | pendiente
T4 | S4, S5 | wording anti-inyección en prompts/skill + docs + tests de regresión de tools existentes/MCP | pendiente
T5 | S5 | verify independiente (Risk: item 3), suite full, native review RDD y cierre | pendiente

## Log

L1: "Handoff — Slice 1 (asistente Lumat: fundamentos de ejecución segura)
Estado del repo: origin/main = e2b7ec8a5 (merge de PR #974). main local sigue en 81e1c9af6 con cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md y design-agent-lead/SKILL.md modificadas, odd/tasks/lumat-mcp.md sin trackear). Worktrees remanentes ajenos: ../lumat-agent-odd-baseline-antes, ../lumat-agent-odd-lumat-mcp. RDD (review mode) encendido (global).
Documento fuente: el plan maestro completo (decisiones D1/D3/D4/D5/D7, 2.1–2.5, alcance, los 7 slices y su orden) está en el Log L1 de odd/tasks/asistente-lecturas.md (mensaje del owner citado verbatim). Leelo antes de redactar la ficha del Slice 1.
Qué sigue — Slice 1: fundamentos de identidad, aprobación, precondiciones, idempotencia y límites transaccionales (sin herramientas nuevas; según el owner: “Slice 1 — Fundamentos de identidad, aprobación, precondiciones, idempotencia y límites transaccionales”):
Identidad autenticada común: resolver una sola vez actor: User desde el contexto autenticado (owner_id/sesión) en execute_tool y entregarlo a los handlers que lo declaren, sin condicionales por tool y sin aceptar identidad como argumento; distinguir siempre actor de destinatario.
Contexto confiable vinculado a la aprobación, capturado en la preparación de la propuesta antes de mostrarla: herramienta, argumentos canónicos, identidad y ámbito autenticados, precondiciones, efectos relevantes e operation_id estable; digest propio (precedente: project_payload/project_sha256); escrito en el mismo UPDATE condicional que consume la aprobación; validado en validate_execution; rechazo de aprobación obsoleta; conservar compatibilidad con project.*, settings.*, kb.propose_document, chatbot.* y demás tools existentes. El LLM no gestiona expected_version, request_id ni precondiciones.
Idempotencia y límites transaccionales: interacción consumo atómico / savepoint de execute_tool / servicios que commitean internamente / auditoría / replay de aprobaciones consumidas; operation_id como request_id; reintento técnico reusa, nueva intención nueva aprobación; resultado incierto nunca reenvía automáticamente; evitar commits internos que rompan la atomicidad esperada (revisar conversations._reject y los send_*; sin romper el panel).
Protección frente a instrucciones en datos recuperados: wording en agent/prompts/assistant_plan.md, assistant_respond.md y agent/skills/assistant/tools.md.
Regresión de herramientas existentes (aprobación de project.*, memory, artifacts, MCP).
Control de alcance del owner: NO migrar customers.* a un nuevo contrato de auditoría en Slice 1; no cambiar permisos globales; no introducir cambios de esquema sin necesidad verificada; no modificar contratos del panel; no incorporar tools fuera de alcance; no implementar las mejoras independientes del panel (homologar validaciones D1 y retry D5 quedan registradas como mejoras aparte); no crear worktrees de los slices siguientes.
Evidencia técnica para Slice 1 (leída sobre 04fce3c1c; los números de línea de registry.py pueden haberse corrido un poco tras PR #973/#974):
app/chat/assistant/approval.py: issue_approval :173-200 (args canónicos + sha256, expiración 15 min, project_payload/project_sha256), validate_approval :203-229, consume_approval :264-277, validate_execution :300-318. Pruebas: tests/unit/test_assistant_approval_decision.py (incluye _CANONICAL_ARGUMENT_SAMPLES, que debe cubrir toda tool no-read-only) y test_assistant_tool_loop.py.
Consumo atómico + contexto de servidor: agent_chat.approve_plan escribe project_payload/project_sha256 en el mismo UPDATE condicional que consume (:1080-1108, consumo :1099-1108); replay de aprobaciones consumidas en assistant_state["consumed_approvals"] (:1009-1051).
task_binding existe en execute_tool (registry.py:2131-2142, :2178-2184) y nodes.py nunca lo pasa. nodes.guardrails emite la aprobación con issue_approval(plan_data) (:858-959); el handler puede devolver {"requires_approval": True, "candidates": ...} y execute_tool emite la aprobación con contexto (registry.py:2253-2268).
Despacho de handlers por listas de nombres (registry.py:2217-2249); savepoint por llamada (_handler_savepoint :2115-2119, :2217); ToolValidationError hace rollback y sale como error (nodes.py:1528); auditoría pre-dispatch en nodes.py:1504-1513.
Identidad: owner_id = users.id del dueño del hilo (agent_chat.py:506,667; nodes.py:676,1345,1525), role (agent_chat.py:513), MCP (adapter.py:79-97, server.py:239-248,518-521; el adaptador rechaza argumentos de identidad adapter.py:32,47-65).
Servicios que commitean dentro del handler: conversations._reject (app/services/conversations.py:178-185), send_operator_message (:292), retry_operator_message (:394), send.deliver_message usa session_scope (app/services/send.py:106).
Datos de dominio para precondiciones: Case sin version/updated_at; Conversation.version sólo lo incrementan change_state (:206) y assign (:235) — la ingesta de inbound no lo toca (por eso conversations.reply necesitará latest_inbound_id); Message.request_id único parcial (models.py:371-376).
Tests pinneados que normalmente cambian al tocar el registro/listas: tests/unit/test_tool_tiers.py (DEFAULT_TOOLS, EXPECTED_APPROVAL_TABLE), tests/unit/test_effective_config.py, tests/unit/test_assistant_tool_roles.py, tests/functional/test_api_assistant_capabilities.py, tests/unit/test_assistant_tool_loop.py, tests/unit/test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py (catálogo fijo en 17, sólo lectura).
Cómo trabajar acá (reglas y gotchas)
AGENTS.md: ficha ODD en odd/tasks/<feature>.md + worktree sibling con consentimiento explícito por feature antes de rapso worktree create <slug> --yes (ramifica desde origin/main; sugerencia de slug: asistente-fundamentos → ../lumat-agent-odd-asistente-fundamentos, rama odd/asistente-fundamentos). Commits convencionales por slice con tests/docs; verify independiente (declarar Risk: item 3 si cambia el contrato de aprobación compartido) con gentle-ai-verify; bash scripts/test.sh full al cierre (o el equivalente directo, ver abajo); native review RDD al final (gentle_review assess con escalate → gentle_review_run con baseRef: origin/main, committedOnly: true); push/PR/merge requieren autorización del owner (para PRs de este repo: rama odd/<slug>, sin labels, sin issue obligatorio, cuerpo con Summary / Risk / Verification / Notes).
Entorno de tests: worktree nuevo → ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv. La DB de test se exporta con eval "$(../lumat-agent/infra/test-db.sh env)" (script del repo principal; el scripts/test.sh full del worktree falla porque infra/.env no se copia por política del harness). Correr: eval "$(../lumat-agent/infra/test-db.sh env)" && /home/stefan/repos/lumat-agent/.venv/bin/python -m pytest -p no:warnings <paths>, y la suite completa con ... -m pytest tests/ -p no:warnings (~14 min, en background). pyproject.toml ya trae -q: no sumar otro -q; juzgar por exit code, no por pipe a grep. Una suite por vez. El full puede colgarse una vez en test_seed_dev (stall conocido): relanzar con sampler de pg_stat_activity si hace falta.
Al sumar tools: TOOL_REGISTRY + ROLE_TOOL_ALLOWLIST + agent/registry.yaml (whitelist assistant; nunca tecnico) + ARGUMENT_FIXTURES en scripts/probe_assistant_tools.py + _CANONICAL_ARGUMENT_SAMPLES en test_assistant_approval_decision.py (sólo no-read-only) + tests pinneados + agent/skills/assistant/tools.md; MCP CATALOG_NAMES no cambia salvo Slice 6.
Follow-ups registrados (no bloqueantes, no hacer en Slice 1): mejoras independientes del panel (homologar validaciones canónicas D1 y retry D5); advisory del review de clientes (R2-001 CustomerState literal, R2-002 descripción null no-op, R2-003 docstring suite) y del Slice 0 (R2-001 CASE_LIST_FIELDS vs lista posicional, R2-002 CUSTOMER_MEMORY_READ_FIELDS sin uso).
Memoria Engram disponible: ids 7453 (odd/clientes-ciclo/tasks), 7455 (assistant/conversaciones-casos-spec-refinement), 7458 (odd/asistente-lecturas/tasks).
Primer paso del nuevo chat: verificar estado (git fetch, origin/main), pedir consentimiento para crear el worktree del Slice 1, escribir la ficha con las specs del Slice 1 citando verbatim las decisiones del owner (L1 de odd/tasks/asistente-lecturas.md), y arrancar con TDD por el contexto de aprobación y la identidad común, manteniendo el comportamiento de las tools existentes."

L2: Consentimiento de worktree Slice 1 (16-12-2026): "Sí, crear worktree y ejecutar Slice 1" — worktree ../lumat-agent-odd-asistente-fundamentos, rama odd/asistente-fundamentos, base origin/main e2b7ec8a5. Plan maestro leído en L1 de odd/tasks/asistente-lecturas.md (D1/D3/D4/D5/D7, 2.1–2.5, alcance y orden de slices).
