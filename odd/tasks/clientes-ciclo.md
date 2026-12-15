# Clientes: ciclo de vida de ficha para el asistente

Primer slice de P1 del backlog de herramientas: el asistente hoy sólo lee clientes
(`customers.search`, `customers.list`, `customers.operational_history`). Los servicios de backend
para crear, editar, cambiar estado, archivar/restaurar y fusionar ya existen (rutas del panel); esta
ficha los expone como tools tipadas con aprobación exacta.

## Specs

### S1 — `customers.create`

> "P1 Clientes: crear, editar, cambiar estado, archivar/restaurar, fusionar con otro cliente (caso
> real: Marcela Fuentes duplicada; backend merge-preview + merge existen)"

> "S1 customers.create, customers.update, customers.set_state, customers.archive, customers.unarchive"

Nueva tool `customers.create` en `TOOL_REGISTRY`: `tier="default"`, `read_only=False`,
`approval=ApprovalClass.APPROVED_WRITE` (con justificación), roles `admin` y `operador` (nunca
`tecnico`). Argumentos: `phone` obligatorio, `name`, `email`, `comuna`, `address` opcionales.
Delega en `customers.create_customer(session, ..., actor="assistant")`. Un teléfono que ya existe
(`customers.PhoneAlreadyExists`) devuelve `ToolValidationError` legible con el `customer_id`
existente; un teléfono no normalizable a E.164 devuelve `ToolValidationError`. Devuelve la ficha
creada en una proyección acotada (`id`, `name`, `phone_e164`, `state`, `consent_status`, `email`,
`comuna`, `address`, `archived_at`), nunca la fila ORM completa.

### S2 — `customers.update`

> "P1 Clientes: crear, editar, cambiar estado, archivar/restaurar, fusionar con otro cliente (caso
> real: Marcela Fuentes duplicada; backend merge-preview + merge existen)"

Nueva tool `customers.update`: mismo tier/aprobación/roles que S1. Argumentos: `customer_id`
(`gt=0`) y al menos uno de `name`, `email`, `comuna`, `address`. Sin campos → `ToolValidationError`.
Un campo de texto vacío o sólo espacios → `ToolValidationError` con el mensaje del panel
(`profile fields cannot be empty`). Sólo se escriben los campos provistos en los argumentos (misma
semántica que `PATCH /clients/{id}`: `model_fields_set`), y los `None` explícitos no borran un
campo. Delega en `customers.update_captured_data` y registra auditoría `customer.profile_updated`
con `actor="assistant"` y `before`/`after` sólo de los campos que cambiaron, igual que la ruta del
panel. Devuelve la ficha actualizada con la misma proyección de S1. Un `customer_id` inexistente →
`ToolValidationError` "customer not found".

### S3 — `customers.set_state`

> "P1 Clientes: crear, editar, cambiar estado, archivar/restaurar, fusionar con otro cliente (caso
> real: Marcela Fuentes duplicada; backend merge-preview + merge existen)"

Nueva tool `customers.set_state`: mismo tier/aprobación/roles. Argumentos: `customer_id` (`gt=0`),
`state` restringido a los valores de `CustomerState` (`nuevo`, `contactado`, `pendiente`,
`agendado`, `en_evaluacion`, `finalizado`, `cancelado`, `postventa`), `reason` opcional acotado en
largo. Delega en `customers.set_customer_state(..., actor="assistant", reason=...)`. Una transición
inválida (`customers.InvalidStateTransition`) o un cierre con trabajo abierto devuelve
`ToolValidationError` con el mensaje del servicio (incluido "No se puede cerrar el cliente mientras
existan casos abiertos o visitas reservadas sin resolver."). Devuelve `{"customer_id", "state"}` con
el estado resultante.

### S4 — `customers.archive` y `customers.unarchive`

> "P1 Clientes: crear, editar, cambiar estado, archivar/restaurar, fusionar con otro cliente (caso
> real: Marcela Fuentes duplicada; backend merge-preview + merge existen)"

Dos tools nuevas, ambas `tier="default"`, `APPROVED_WRITE`, roles `admin` y `operador`:
`customers.archive` llama `customers.archive_customer(..., actor="assistant")`; `customers.unarchive`
llama `customers.unarchive_customer(..., actor="assistant")`. Argumento único `customer_id` (`gt=0`).
Son idempotentes como el servicio (archivar dos veces conserva el primer `archived_at`; desarchivar
un cliente activo no cambia nada). Devuelven `{"customer_id", "archived_at"}`. Un `customer_id`
inexistente → `ToolValidationError` "customer not found".

### S5 — `customers.merge_preview`

> "fusionar con otro cliente (caso real: Marcela Fuentes duplicada; backend merge-preview + merge
> existen)"

Nueva tool de lectura `customers.merge_preview`: `tier="default"`, `read_only=True`, sin aprobación,
roles `admin` y `operador`. Argumentos: `customer_id` y `other_customer_id` (ambos `gt=0`, distintos).
Delega en `customers.preview_customer_merge` y devuelve el diccionario del servicio
(`survivor_id`, `loser_id`, `moved`, `memory_conflicts`, `scalar_conflicts`) sin modificar datos.
Cliente inexistente, fusión consigo mismo o con un tombstone → `ToolValidationError` con el mensaje
del servicio.

### S6 — `customers.merge`

> "fusionar con otro cliente (caso real: Marcela Fuentes duplicada; backend merge-preview + merge
> existen)"

Nueva tool `customers.merge`: `tier="default"`, `APPROVED_WRITE` con justificación que nombra el
efecto irreversible (el perdedor queda tombstone y sale de todas las listas), roles `admin` y
`operador`. Mismos argumentos que S5. Ejecuta `preview_customer_merge` y luego
`merge_customers(..., actor="assistant")` (el servicio audita `customer.merged` y mueve actividad,
notas, equipos, visitas, casos, conversaciones y memorias del cliente). Devuelve
`{"survivor": <proyección S1>, "moved": <dict>}` igual que `POST /clients/{id}/merge`. Errores del
servicio → `ToolValidationError`. La aprobación exacta de los argumentos es la confirmación; la tool
no puede fusionar sin aprobación consumida (mismo mecanismo `validate_execution` que el resto de
`APPROVED_WRITE`).

### S7 — Cableado, allowlists y contrato

> "Cada tool nueva: TOOL_REGISTRY (app/chat/assistant/tools/registry.py) + ROLE_TOOL_ALLOWLIST +
> agent/registry.yaml whitelist admin + fixture en scripts/probe_assistant_tools.py
> ARGUMENT_FIXTURES (si no, rompe tests/unit/test_probe_tool_fixtures.py) + tests pinneados
> (test_tool_tiers, test_effective_config, test_assistant_tool_roles,
> test_api_assistant_capabilities, test_assistant_tool_loop) + agent/skills/assistant/tools.md"

Las siete tools nuevas (`customers.create`, `customers.update`, `customers.set_state`,
`customers.archive`, `customers.unarchive`, `customers.merge_preview`, `customers.merge`) quedan
`tier="default"`, en `ROLE_TOOL_ALLOWLIST` sólo para `admin` y `operador`, en
`agent/registry.yaml` (`assistant.tools_whitelist`; el `tecnico` no las recibe), en
`ARGUMENT_FIXTURES` de `scripts/probe_assistant_tools.py`, y documentadas en
`agent/skills/assistant/tools.md` (escrituras aprobadas por el owner con argumentos exactos).
Todas las listas pinneadas quedan verdes: `tests/unit/test_tool_tiers.py` (`DEFAULT_TOOLS`,
`EXPECTED_APPROVAL_TABLE`, `UNPAUSED_WRITES`), `tests/unit/test_effective_config.py`,
`tests/unit/test_assistant_tool_roles.py`, `tests/functional/test_api_assistant_capabilities.py`,
`tests/unit/test_assistant_tool_loop.py` (presupuesto de evidencia) y
`tests/unit/test_probe_tool_fixtures.py`. `assistant.capabilities` y el MCP (`CATALOG_NAMES`) no
suman estas tools: el catálogo del MCP sigue en sus 17.

## Tasks

T1 | S1, S2 | writer | 3dbce3092
T2 | S3, S4 | writer | 9ad6ac4a4
T3 | S5, S6 | writer | efddc4acb
T4 | S7 | verify | (cierre en el commit de esta línea)

## Log

L1: "Handoff — herramientas del asistente Lumat (estado 15-12-2026)
Estado del repo: origin/main = 97253d647. main local = 81e1c9af6 (desfasado; tiene cambios preexistentes sin resolver: .agents/skills/component-adapter/SKILL.md y design-agent-lead/SKILL.md modificadas, y odd/tasks/lumat-mcp.md sin trackear con contenido distinto al de origin). Worktrees remanentes ajenos: lumat-agent-odd-baseline-antes, lumat-agent-odd-lumat-mcp. RDD (review mode) encendido.
Hecho en la sesión anterior (mergeado)
PR #970 (448df71d6, ficha odd/tasks/asistente-escritura-sana.md): savepoint en execute_tool (un IntegrityError ya no envenena la sesión ni da 500), pre-validación de slug/alias en projects.create/merge, replay idempotente de aprobaciones consumidas + guarda de doble submit en el panel, y toggle admin de chatbot.simulation_enabled en Configuración → Integraciones → Capacidades (POST /panel/api/settings/simulation) con allowlist única documentada en el contrato S19.
PR #972 (97253d647, ficha odd/tasks/herramientas-fase-1.md): tool settings.read (read-only, default, admin-only; lee las 26 claves de ASSISTANT_WRITABLE_SETTINGS, filtro por key, devuelve {\"count\",\"settings\":\"key: <json>\"}) y fix de assistant.capabilities por MCP (ahora pasa la whitelist de la conexión desde server.py por adapter.call_tool a execute_tool: informa 17, no 41; CATALOG_NAMES sigue en 17). Extra: fix de flake en AgentChat.test.tsx + guard result.message.
Otra sesión mergeó odd/tasks/asistente-review-fixes.md en main. Verify independiente PASS, 3 native reviews aprobadas, full suite 5197 passed, web 1698 passed.
Pendiente 1 — Backlog de tools (lo principal)
La tabla lumat-tools-backlog de Gentle UI tiene las 51 filas; resumen priorizado:
P1 Clientes: crear, editar, cambiar estado, archivar/restaurar, fusionar con otro cliente (caso real: Marcela Fuentes duplicada; backend merge-preview + merge existen), consentimiento, export CSV de clientes y casos (/panel/export/clients.csv, /cases.csv), notas CRUD, equipos CRUD + confirmar/vincular/ver menciones, memorias del cliente (leer/agregar/fijar/eliminar — ojo: memory.* es memoria del agente, no del cliente), relaciones pendientes, historial completo.
P1 Conversaciones: tomar/devolver/cerrar (POST /conversations/{id}/state), responder texto/media, asignar responsable (backend /assignment existe, sin UI), reintentar mensaje fallido, reconocer emergencia (POST /cases/{id}/ack).
P1 Casos: crear, editar estado/responsable/prioridad, monto, archivar/desarchivar, ack (cases.list hoy solo abiertos).
P2 Visitas: crear, reprogramar, cancelar, cerrar, cierre masivo de vencidas, retry sync calendario, avisos de terreno del técnico.
P2 KB: subir archivo multipart, editar/versionar/deshabilitar/eliminar (ya existen kb.retrieve y kb.propose_document).
P2 MCP v2: escrituras con aprobación (v1 es solo lectura). Cuidado con _TOOL_EVIDENCE_LIMIT=12_000 (app/chat/assistant/budgets.py) y _plain cortando dicts/listas a MAX_ITEMS=20.
Config: faltan versiones/diff de settings, techo de tools del proyecto (tool_policy), horarios de técnicos, preferencias de notificaciones, meta pricing, sesiones/dispositivos. SMTP y API keys no exponer.
Pendiente 2 — Deploy y operación (decisión del owner)
Deploy a prod con docs/ops.md §2.1 (tag + compose up -d --build, migraciones auto, nginx -t en la red) y validación con cliente real.
En prod: activar el toggle chatbot.simulation_enabled (Configuración → Capacidades) y correr chatbot.simulate para generar un baseline; recién ahí chatbot.eval_regression tiene run_tag (no lee el flag).
Sincronizar main local (decidir qué hacer con los cambios locales preexistentes).
Pendiente 3 — Follow-ups advisory (no bloqueantes)
WARNING: settings.read usa json.dumps(..., ensure_ascii=False) → U+2028/U+2029/U+0085 rompen el framing por líneas; y default=str coacciona en silencio.
Tests faltantes: override guardado para clave getter-backed en settings.read; respuesta de aprobación sin message (guard AgentChat.tsx:1170-1176); mock catch-all de AgentChat.test.tsx debería rechazar URLs desconocidas.
De #970: TOCTOU de slug/alias (projects.py:174-182, 579-590 — una carrera concurrente puede dar 500 en la ruta del panel), log de SQLAlchemyError solo registra el nombre de clase (registry.py:1700-1701), estado local del toggle de simulación en Settings.tsx al remontar Capacidades, reconciliación duplicada de aprobación en AgentChat.tsx, _consumed_replay_message ambiguo (agent_chat.py:1045-1049), guarda tautológica de allowlist en settings.py:720-721.
Pendiente 4 — Propuesta abierta
Skill guía de tools: generarla desde TOOL_REGISTRY (schema, descripción, tier, allowlists, ASSISTANT_WRITABLE_SETTINGS) con test de frescura, y además enriquecer los schemas de las tools (ej.: tone.style acepta solo cercano/formal/directo) porque el asistente del panel lee schemas, no skills.
Cómo trabajar acá (reglas y gotchas)
AGENTS.md: ficha ODD en odd/tasks/<feature>.md + worktree sibling con consentimiento explícito (rapso worktree create <slug> --yes), commits por slice con tests/docs, bash scripts/test.sh full al cierre y tras mergear origin/main (con strict la rama debe estar al día; mergear main puede requerir repetir gates y review).
Cada tool nueva: TOOL_REGISTRY (app/chat/assistant/tools/registry.py) + ROLE_TOOL_ALLOWLIST + agent/registry.yaml whitelist admin + fixture en scripts/probe_assistant_tools.py ARGUMENT_FIXTURES (si no, rompe tests/unit/test_probe_tool_fixtures.py) + tests pinneados (test_tool_tiers, test_effective_config, test_assistant_tool_roles, test_api_assistant_capabilities, test_assistant_tool_loop) + agent/skills/assistant/tools.md.
Entorno: worktree nuevo → symlink .venv a /home/stefan/repos/lumat-agent/.venv; tests con DB con eval \"$(../lumat-agent/infra/test-db.sh env)\" y /home/stefan/repos/lumat-agent/.venv/bin/python -m pytest ... (copiar infra/.env local lo bloquea la política del harness; rapso worktree provision no lo crea). Una suite por vez.
pyproject.toml ya trae addopts=\"-q\": no sumar otro -q (suprime el resumen); usar -p no:warnings y mirar el exit code, no un pipe a grep."

L2: Selección del owner: "Clientes: ciclo de vida de ficha — tools para crear/editar cliente, cambiar estado, archivar/restaurar y fusionar con otro (merge-preview + merge ya existen en backend; caso real Marcela Fuentes duplicada)."

L3: Consentimiento de worktree y alcance: "Slice completo Clientes (6-7 tools) en una ficha — Una feature, dos slices: S1 customers.create, customers.update, customers.set_state, customers.archive, customers.unarchive; S2 customers.merge_preview + customers.merge (con preview obligatorio). Todas write con aprobación, admin+operador." Worktree `../lumat-agent-odd-clientes-ciclo`, rama `odd/clientes-ciclo` desde `origin/main` 97253d647.

L5: Cierre (15-12-2026). Verify independiente (mxotze4h-5-8509): PASS en S1-S7. Suite completa (`pytest tests/` con el env de test DB del repo principal): 5300 passed, exit 0. Native review RDD (lineage review-fc0fbef17823d093, 4 lentes, high risk por escalación item 1): aprobada y acknowledgeada; autoridad quemada. Finding advisory no bloqueantes: R2-001 (CustomerSetStateArgs re-enumera CustomerState en vez de derivarlo del enum), R2-002 (la descripción de customers.update no dice que null explícito es no-op), R2-003 (docstring de tests/integration/test_assistant_customer_tools.py dice S1-S2 y cubre S1-S6). No bloquean ni reabren el review; quedan como trabajo posterior. Nota de entorno: `scripts/test.sh full` exige `infra/.env` en el worktree (no se copia por política); el full se corrió con `eval "$(../lumat-agent/infra/test-db.sh env)" && .venv/bin/python -m pytest tests/`.

L4: Brief de exploración (verificado en el worktree sobre origin/main 97253d647): patrón de escritura `settings.update` (registry.py:782, APPROVED_WRITE con `validate_execution` sobre `{"tool", "arguments"}`), `_plain` (registry.py:539) trunca dicts a 20 claves y listas a 20 items, `execute_tool` (registry.py:1780) despacha handlers como `(session, parsed)` y convierte excepciones en `status=error` salvo `ToolValidationError`. Servicios: `create_customer` (app/services/customers.py:186), `set_customer_state` (:231), `preview_customer_merge` (:361), `merge_customers` (:400, audita `customer.merged`), `archive_customer` (:871), `unarchive_customer` (:887), `update_captured_data` (:1079). Rutas espejo en app/panel/api/routes/clients.py:194-405. `CustomerState` en app/models.py:65 con 8 valores. Listas pinneadas relevadas: tests/unit/test_tool_tiers.py:7,44,73, tests/unit/test_effective_config.py:15,52,62, tests/unit/test_assistant_tool_roles.py:12, tests/functional/test_api_assistant_capabilities.py:108, tests/unit/test_assistant_tool_loop.py:765, scripts/probe_assistant_tools.py:31, agent/registry.yaml:74-115, agent/skills/assistant/tools.md.
