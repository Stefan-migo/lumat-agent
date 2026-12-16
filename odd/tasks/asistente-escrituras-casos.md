# Asistente — Slice 3: escrituras de Casos

Seis escrituras nuevas del asistente sobre Casos (`cases.create`, `cases.update`, `cases.archive`,
`cases.unarchive`, `cases.ack`, `cases.start_evaluation`) que requieren aprobación exacta del owner
(APPROVED_WRITE), con vocabulario canónico de dominio (D1), montos CLP (D3) y separación explícita
entre estados y operaciones de negocio (D7). Extiende el plan maestro aprobado en
`odd/tasks/asistente-lecturas.md` (Log L1: decisiones D1/D3/D4/D5/D7, puntos 2.1–2.5, alcance y
orden de slices) y reutiliza los fundamentos del Slice 1 (`odd/tasks/asistente-fundamentos.md`) y
los servicios del Slice 2 (`odd/tasks/asistente-lecturas-operativas.md`). Sin changes de esquema,
sin cambios de permisos globales, sin tocar contratos del panel, sin MCP y sin tocar `customers.*`.

## Specs

### S1 — Validaciones canónicas de dominio (D1)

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

Las reglas de vocabulario de estados, prioridades y responsables de Casos viven en un único módulo
de dominio y las consumen los handlers del asistente (sin duplicar la lista en el handler). El
vocabulario canónico refleja los valores que el dominio y el panel admiten hoy para Casos; no se
activa ninguna restricción nueva sobre otros consumidores (panel, servicios internos) y el contrato
HTTP del panel queda idéntico, verificado con prueba diferencial contra el código base. Los
registros históricos con valores fuera del vocabulario canónico siguen siendo legibles y
devolviéndose tal cual (sin normalizarlos ni rechazarlos al leerlos). Los valores canónicos y su
origen se documentan en la ficha (Log) y en `agent/skills/assistant/tools.md`. La homologación de
las validaciones del panel queda registrada como mejora independiente en el Log, sin implementarse
en este slice.

### S2 — Montos en CLP para las escrituras del asistente (D3)

> "## D3 — Montos
>
> Para las escrituras del asistente, amount representa pesos chilenos (CLP).
>
> Reglas:
>
> - Entero mayor o igual a cero.
> - Sin decimales.
> - Sin negativos.
> - Rechazar valores no finitos.
> - Rechazar booleanos y conversiones ambiguas.
> - No introducir un techo comercial arbitrario de 1.000.000.000 CLP.
> - Respetar los límites técnicos reales de almacenamiento y representación.
> - No redondear ni truncar silenciosamente valores inválidos.
>
> Preservar la semántica:
>
> - Campo omitido: mantener monto existente.
> - amount=null: eliminar monto.
> - amount=0: establecer monto cero.
>
> No modificar los montos históricos ni introducir restricciones nuevas en el panel dentro de esta iniciativa."

La validación de `amount` para las escrituras del asistente acepta únicamente enteros ≥ 0 dentro de
los límites reales de la columna (sin techo comercial arbitrario), rechaza decimales, negativos,
no finitos, booleanos, strings u otras conversiones ambiguas, y nunca redondea ni trunca en
silencio: un valor inválido es un error de tool explícito. En `cases.update`, `amount` omitido
conserva el monto existente, `amount=null` lo elimina y `amount=0` fija cero (la distinción
omitido/null/0 sobrevive al modelo de argumentos y a la ejecución). En `cases.create`,
`amount` omitido o `null` deja el monto sin valor y `amount=0` guarda cero. Los montos históricos no
se tocan y el panel no recibe restricciones nuevas.

### S3 — Estados frente a operaciones de negocio (D7)

> "## D7 — Estados frente a operaciones de negocio
>
> Mantener la distinción entre modificar un estado y ejecutar una operación de dominio.
>
> - cases.update(status="en_evaluacion") modifica únicamente el estado según el comportamiento actual del servicio.
> - cases.start_evaluation inicia formalmente la evaluación, registra actor y fecha, audita y recalcula el estado del cliente.
> - cases.update(status="escalado") no ejecuta un handoff real.
> - Cambiar priority a urgente no activa una emergencia.
>
> No introducir restricciones globales nuevas sobre combinaciones que actualmente admite el panel.
>
> Las descripciones de herramientas, instrucciones del asistente y propuestas de aprobación deben explicar claramente estas diferencias.
>
> Ejemplos:
>
> - "Iniciá la evaluación del caso" → cases.start_evaluation.
> - "Cambiá el estado del caso a en evaluación" → cases.update.
> - "Derivá el caso a un operador" → no simular una derivación mediante un simple cambio de estado.
>
> Si una intención requiere una operación de negocio que todavía no existe, informar la limitación en lugar de simular su ejecución.
>
> No incorporar una herramienta de handoff en esta iniciativa."

`cases.update` sólo cambia los campos pedidos con la semántica del servicio actual (no ejecuta
handoff aunque el estado pase a `escalado`, no activa emergencia aunque la prioridad pase a
`urgente`, no inicia ni audita evaluación aunque el estado pase a `en_evaluacion`).
`cases.start_evaluation` ejecuta la operación de dominio completa: registra actor y fecha en la
evaluación, audita, recalcula el estado del cliente y aplica el estado de caso que corresponde.
Las descripciones de las tools, las instrucciones del asistente y el texto de las propuestas de
aprobación explican estas diferencias; no existe tool de handoff ni simulación de derivación por
cambio de estado. No se agregan restricciones globales sobre combinaciones que el panel ya admite.

### S4 — Seis escrituras de Casos con APPROVED_WRITE

> "## Escrituras de Casos
>
> - cases.create
> - cases.update
> - cases.archive
> - cases.unarchive
> - cases.ack
> - cases.start_evaluation"

> "Todas las escrituras requieren APPROVED_WRITE."

> "Ninguna escritura se incorpora al MCP."

> "Revalidar elegibilidad al ejecutar la escritura."

Las seis escrituras se registran como tools del asistente no read-only, con la clasificación de
aprobación APPROVED_WRITE del Slice 1: toda ejecución exige una aprobación exacta del owner cuyo
contexto de ejecución confiable (`preconditions`, `effects`, `recipient` cuando corresponda) se
calcula server-side en la preparación con el actor resuelto por el servidor y el argumento
`operation_id` provisto por la plataforma, jamás por el modelo. Los `args_model` no aceptan
identidad, `role`, `owner_id`, `request_id`, `operation_id` ni precondiciones/contexto: el servidor
los inyecta. Al ejecutar se revalidan las precondiciones server-side (existencia y ámbito del
caso, versión/estado cuando aplique, elegibilidad del responsable con las reglas de dominio
reutilizadas de `users.list_assignable_users`, cliente y conversación vinculados dentro del ámbito
del actor) y una ejecución con contexto cambiado se rechaza como obsoleta (409 / `ApprovalStaleError`
del Slice 1) sin efectos. La aprobación se consume exactamente una vez: un replay de una aprobación
ya consumida devuelve el resultado registrado sin re-ejecutar el efecto ni auditar dos veces; una
escritura no es `external_io` y no se auto-reintenta. Cada escritura:
- `cases.create`: crea un caso abierto manual para un `customer_id` existente con `service`
  (obligatorio, no vacío, ≤ 100) y `summary` opcional (≤ 6000), sin conversación, con la misma
  semántica que `create_manual_case` del panel (origen y recálculo del cliente) y auditado como
  `case.created` con el actor resuelto por el servidor.
- `cases.update`: modifica `status`, `priority`, `responsible_id` y/o `amount` (CLP) con la
  semántica de S1/S2/S3 sobre el servicio actual (mismo contrato que la actualización del panel),
  distinguiendo omitido de null y sin escribir auditorías vacías cuando sólo cambia `priority`.
- `cases.archive`: archiva el caso (semántica del servicio/panel actual) y audita.
- `cases.unarchive`: desarchiva el caso y audita.
- `cases.ack`: reconoce el caso registrando `ack_by`/`acknowledged_at` con actor crudo según S5.
- `cases.start_evaluation`: ejecuta la operación de dominio de S3/S5.
Todas auditan con el contrato de auditoría existente del proyecto y devuelven una proyección
explícita acotada del caso resultante (sin entidades ORM ni columnas futuras automáticas). No se
crean tools fuera del alcance aprobado, no se cambian permisos globales, no hay cambios de
esquema, no se tocan contratos del panel ni `customers.*`, y ninguna escritura entra al catálogo
MCP (sigue exclusivamente de lectura, 17 herramientas).

### S5 — Disciplina histórica de `evaluation_started_by` / `ack_by` (2.3)

> "## 2.3 Corregir evaluation_started_by
>
> El modelo actual almacena evaluation_started_by como String(100), no como clave foránea.
>
> Por tanto, cases.get y las respuestas relacionadas deben representar:
>
> evaluation_started_by: string | null
>
> No devolver un objeto ficticio {id, username}.
>
> - No inventar identificadores.
> - No inferir relaciones inexistentes.
> - No añadir consultas de resolución ambiguas por username.
> - Preservar los valores históricos.
> - No introducir migraciones para solucionar esta representación.
>
> Mantener la misma disciplina para otros campos históricos como ack_by, que pueden contener identificadores de origen distintos de un usuario."

Las escrituras que registran actor en `evaluation_started_by` (`cases.start_evaluation`) y en
`ack_by` (`cases.ack`) escriben un string crudo (p. ej. el username/identificador del actor
resuelto por el servidor) o `null`, nunca un objeto ficticio, y se ajustan a lo que admite la
columna real (`String(100)`): si el identificador excede el límite de la columna se rechaza con un
error explícito en lugar de truncarse en silencio. Las respuestas de las escrituras representan
esos campos como `string | null` con la misma disciplina que `cases.get`. Sin migraciones; los
valores históricos se preservan sin reinterpretarlos.

### S6 — Registro, permisos, pruebas pinneadas, documentación y control de alcance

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

> "Todas las escrituras requieren APPROVED_WRITE.
>
> Las dos herramientas de mensajería son opt_in y external_io=True.
>
> Ninguna escritura se incorpora al MCP."

Al sumar las seis escrituras se actualizan, en la misma unidad de trabajo que corresponda:
`TOOL_REGISTRY`, `ROLE_TOOL_ALLOWLIST` (escrituras de Casos: admin y operador; nunca técnico; sin
cambios de permisos globales de otras tools), `agent/registry.yaml` (whitelist del asistente; nunca
técnico), `ARGUMENT_FIXTURES` de `scripts/probe_assistant_tools.py`,
`_CANONICAL_ARGUMENT_SAMPLES` de `tests/unit/test_assistant_approval_decision.py` (toda tool no
read-only la requiere), las tablas pinneadas de `tests/unit/test_tool_tiers.py`
(`DEFAULT_TOOLS`/`EXPECTED_APPROVAL_TABLE`), `tests/unit/test_effective_config.py`,
`tests/unit/test_assistant_tool_roles.py`, `tests/functional/test_api_assistant_capabilities.py`,
`tests/unit/test_assistant_tool_loop.py`, `tests/unit/test_probe_tool_fixtures.py`,
`tests/integration/test_mcp_catalog.py` (catálogo MCP fijo en 17, sin cambios),
`tests/integration/test_assistant_slice1_verifier_probes.py` (los handlers pueden declarar
`actor`; los `args_model` siguen sin aceptar identidad ni contexto) y
`agent/skills/assistant/tools.md` (semántica de cada escritura, D1/D3/D7, límites y ausencia de
handoff). Los embeddings de `formas de respuesta` no cambian: las escrituras devuelven proyecciones
explícitas y no truncan en silencio. Mejoras independientes registradas (no implementadas acá):
homologación de validaciones del panel (D1) y homologación del retry del panel (D5).

## Tasks

T1 | S1-S6 | abrir ficha del Slice 3 con specs verbatim del owner y consentimiento de worktree | 0c369bad6, 4af22bbf3
T2 | S1, S2 | vocabulario canónico de dominio y validación CLP en el dominio + tests RED→GREEN | da02a1631
T3 | S4, S5 | providers de contexto de ejecución y aprobación APPROVED_WRITE de las seis escrituras | da02a1631
T4 | S4 | handlers, args models, registro/allowlist y tests de las seis tools | da02a1631
T5 | S3, S6 | docs (tools.md, instrucciones del asistente, propuestas), tests pinneados y probes | da02a1631
T6 | S6 | verify independiente, suite full, native review RDD y cierre | bc6618f01, f7c32c769, 16e03800d, commit de cierre

## Log

L1: "Handoff — Slice 3 (asistente Lumat: escrituras de Casos)
Estado del repo (16-12-2026): origin/main = f7a22cc67529134bbdac1b49d7ee9419460e6067 (merge PR #976, Slice 2 mergeado, checks test/panel/GitGuardian verdes; sin rama ni worktree del Slice 2). main local sigue en 81e1c9af6 con cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md, design-agent-lead/SKILL.md modificadas; odd/tasks/lumat-mcp.md sin trackear) — no tocar. Worktrees remanentes ajenos: ../lumat-agent-odd-baseline-antes, ../lumat-agent-odd-lumat-mcp, ../lumat-agent-odd-automatizaciones-ciclo-seguro, ../lumat-agent-odd-automatizaciones-observabilidad. RDD (review mode) encendido (global). No crear worktrees sin consentimiento.
Documentos fuente: plan maestro completo (decisiones D1/D3/D4/D5/D7, 2.1–2.5, alcance, orden de slices) en Log L1 de odd/tasks/asistente-lecturas.md (en origin/main; mensaje del owner citado verbatim). Fichas cerradas: odd/tasks/asistente-fundamentos.md (Slice 1, L1–L8) y odd/tasks/asistente-lecturas-operativas.md (Slice 2, L1–L11). Leé L1 de asistente-lecturas.md y el L9 de la ficha del Slice 2 (advisories) antes de redactar la ficha del Slice 3.
Qué sigue — Slice 3: Escrituras de Casos. Según el owner:
cases.create, cases.update, cases.archive, cases.unarchive, cases.ack, cases.start_evaluation.
Todas las escrituras requieren APPROVED_WRITE (aprobación exacta del owner, contexto de ejecución confiable de Slice 1, operation_id=request id, precondiciones server-side, replay sin re-ejecutar; nunca MCP).
D1: vocabulario canónico de estados/prioridades/responsables centralizado en el dominio, sin duplicar lógica en handlers, preservando el contrato HTTP y comportamiento actual del panel (registrar homologación como mejora independiente); compatibilidad de lectura con históricos.
D3 — Montos: para escrituras del asistente amount son pesos chilenos (CLP): entero ≥0, sin decimales, sin negativos, rechazar no finitos, rechazar booleanos y conversiones ambiguas, sin techo comercial arbitrario (respetar límites reales de almacenamiento/representación), no redondear/truncar en silencio; semántica: campo omitido mantiene monto existente, amount=null elimina, amount=0 establece cero; no tocar montos históricos ni restringir el panel.
D7 — Estados vs operaciones: cases.update(status="en_evaluacion") sólo cambia estado; cases.start_evaluation inicia formalmente la evaluación (registra actor y fecha, audita, recalcula estado del cliente); cases.update(status="escalado") no ejecuta handoff real; cambiar priority a urgente no activa emergencia; no introducir restricciones globales nuevas ni un tool de handoff (informar la limitación si se pide derivar). Descripciones de tools, instrucciones del asistente y propuestas de aprobación deben explicar estas diferencias.
2.3: disciplina histórica para evaluation_started_by/ack_by (string crudo o null, no objetos ficticios, sin migraciones).
Control de alcance: no incorporar tools fuera del alcance aprobado; no cambiar permisos globales; no introducir cambios de esquema sin necesidad verificada; no modificar contratos del panel; no implementar mejoras independientes del panel; no realizar operaciones reales contra Meta ni producción; no tocar customers.*.
Fundamentos disponibles:
Slice 1: execute_tool resuelve actor: User una vez y lo entrega por firma declarada del handler (actor/operation_id/request_id); approval.py con EXECUTION_CONTEXT_PROVIDERS[tool](session, arguments, *, actor, scope) -> {preconditions, effects, recipient}, issue_approval(context=...), approve_plan con UPDATE condicional + ApprovalStaleError (409), validate_execution(current_context=...), replay de consumidas, escrituras external_io no auto-reintentan; servicios de conversaciones con commit=False para el boundary.
Slice 2 (en origin/main): servicios nuevos cases.get_case, conversations.get_conversation/reply_window/latest_inbound_times/reply_window_open_by_conversation/assistant_retry_eligible/list_failed_messages, users.list_assignable_users (reglas de elegibilidad por dominio/actor reutilizables al revalidar escrituras); helpers de registry _iso, _amount, _preview_text, _ExplicitProjection; presupuestos de listado 5.400 / detalle 10.200; agent/skills/assistant/tools.md documenta proyecciones y topes.
Tests pinneados al sumar tools: TOOL_REGISTRY, ROLE_TOOL_ALLOWLIST, agent/registry.yaml (whitelist assistant; nunca tecnico), ARGUMENT_FIXTURES en scripts/probe_assistant_tools.py, _CANONICAL_ARGUMENT_SAMPLES en tests/unit/test_assistant_approval_decision.py (toda tool no-read-only), tests/unit/test_tool_tiers.py (DEFAULT_TOOLS/EXPECTED_APPROVAL_TABLE), test_effective_config.py, test_assistant_tool_roles.py, tests/functional/test_api_assistant_capabilities.py, test_assistant_tool_loop.py, test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py (catálogo fijo en 17), agent/skills/assistant/tools.md. Ojo con tests/integration/test_assistant_slice1_verifier_probes.py (ya permite handlers que declaren actor, prohíbe identidad/contexto en args_model).
Lecciones del Slice 2: no cambiar la forma de respuestas existentes (R3-001 CRITICAL en review); medir presupuestos con filas y valores máximos de columna (incluidas columnas String largas como timezone); TDD RED→GREEN; docs y tests junto al comportamiento; un solo pytest por worktree (dos suites concurrentes bloquean TRUNCATE) y guardar el log completo de la full a archivo (no pipe a tail).
Cómo trabajar acá (reglas y gotchas):
AGENTS.md: ficha ODD odd/tasks/asistente-escrituras-casos.md + worktree sibling con consentimiento explícito por feature antes de rapso worktree create asistente-escrituras-casos --yes (ramifica desde origin/main; sugerencia ../lumat-agent-odd-asistente-escrituras-casos, rama odd/asistente-escrituras-casos). Commits convencionales por unidad con tests/docs, sin Co-Authored-By.
Entorno: worktree nuevo → ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv. DB de test: eval "$(../lumat-agent/infra/test-db.sh env)". Correr .venv/bin/python -m pytest -p no:warnings <paths> (pyproject ya trae -q: no sumar otro -q; juzgar por exit code; una suite por vez). Full: .venv/bin/python -m pytest tests/ -p no:warnings en background (~15 min; redirigir a archivo; stall conocido en test_seed_dev → relanzar).
Verify independiente con gentle-ai-verify (declarar Risk: item 3 si cambia contrato compartido). Native review RDD al final: gentle_review assess con escalate → gentle_review_run con workspaceRoot del worktree, baseRef: origin/main, committedOnly: true; si una corrección queda pendiente, reanudar con gentle_review_run + lineageId (deja que el host maneje los bindings; no retipear collectBindings largos de STATUS). Push/PR/merge requieren autorización del owner (PR rama odd/<slug>, sin labels, cuerpo Summary / Risk / Verification / Notes; merge commit, luego borrar rama y worktree).
Memoria Engram: 7453 (odd/clientes-ciclo/tasks), 7455 (assistant/conversaciones-casos-spec-refinement), 7458 (odd/asistente-lecturas/tasks, Slice 0), 7459 (odd/asistente-fundamentos/tasks, Slice 1), 7462 (handoff Slice 2→3), 7470 (odd/asistente-lecturas-operativas/tasks, Slice 2).
Primer paso del nuevo chat: git fetch y verificar origin/main = f7a22cc67; leer L1 de odd/tasks/asistente-lecturas.md y L1–L11 de odd/tasks/asistente-lecturas-operativas.md; pedir consentimiento para crear el worktree del Slice 3; redactar la ficha citando verbatim las decisiones del owner (D1/D3/D7 y control de alcance); arrancar TDD por las validaciones canónicas del dominio y la aprobación/contexto de las escrituras de Casos."

L2: Consentimiento de worktree Slice 3 (16-12-2026): "Sí, crear worktree y ejecutar Slice 3" — worktree ../lumat-agent-odd-asistente-escrituras-casos, rama odd/asistente-escrituras-casos, base origin/main f7a22cc67529134bbdac1b49d7ee9419460e6067. Plan maestro leído en L1 de odd/tasks/asistente-lecturas.md (D1/D3/D4/D5/D7, 2.1–2.5, alcance y orden de slices) y ficha completa del Slice 2 (L1–L11, incluido L9 advisories). Graph Check ejecutado en el worktree (graphify query sobre cases write tools approval preconditions validation domain; el reporte de graphify-out está construido desde 81e1c9af y se refresca al cierre de la sesión).

L3: Brief de exploración (gentle-ai-explore, worktree f7a22cc67). Mapa: `app/services/cases.py` sin validación de vocabulario (`update_case` acepta cualquier status/responsible/amount; `start_case_evaluation` :294 valida abierto e idempotente, audita y recalcula cliente; `archive_case` :40 sólo cerrados; `unarchive_case` :51 no-op si no archivado; `create_manual_case` :150 crea sin conversación y recalcula cliente); `notify.acknowledge_case` :345 sólo emergencia no reconocida (no-op bool); panel `routes/cases.py` `CaseUpdateBody` :44 (status/responsible/amount/priority, sin validación de vocabulario, `_set_priority` con auditoría propia :64) y rutas archive/unarchive/evaluation/ack; vocabulario evidenciado en UI/panel: status `abierto, en_evaluacion, escalado, cerrado` (`ClientFicha.tsx:1105`) + cierres de dominio `closed, finalizado, cancelado` (`CLOSING_CASE_STATUSES` :33) + `pendiente` usado en tests/seed; prioridades `baja, media, alta, urgente` (`ClientFicha.tsx:199`); responsable de casos = usuarios activos admin/operador/tecnico (`users.ASSIGNABLE_ROLES_BY_DOMAIN` :127). `Case.amount` es `Numeric` (`models.py:480`) y el serializador documenta exactitud integral de float bajo 2**53; `Case.status/priority` String(50)/String(20); `evaluation_started_by/ack_by` String(100). `approval.py` sin providers registrados todavía (`EXECUTION_CONTEXT_PROVIDERS` :23; forma en `execution_context_inputs` :88 y `execution_context_mismatch` :137); `issue_approval(context=)` :320, `validate_execution(current_context=)` :497, replay de consumidas en `agent_chat.approve_plan` :1031. `execute_tool` :2477 valida args con `extra=forbid`, resuelve `actor: User` y entrega por firma `actor/operation_id/request_id`; `canonical_arguments` usa `model_dump()` completo (por eso el args de `cases.update` debe preservar omitido vs null en su `model_dump` con `exclude_unset`). `ToolDefinition` :2041 exige `justification` en todo write; `ROLE_TOOL_ALLOWLIST` :2377 y allowlists derivadas. Pinned tests enumerados en el handoff confirmados (`test_tool_tiers`, `test_effective_config`, `test_assistant_tool_roles`, `test_api_assistant_capabilities`, `test_probe_tool_fixtures`, `test_assistant_approval_decision._CANONICAL_ARGUMENT_SAMPLES`, `scripts/probe_assistant_tools.ARGUMENT_FIXTURES`, `agent/registry.yaml` assistant whitelist, `tool_slices1_verifier_probes` prohíbe identidad en args_model y expected_version/preconditions en handlers). Mejora independiente registrada (no se implementa acá): homologación de las validaciones de vocabulario del panel (D1) y homologación del retry del panel (D5).

L4: Implementación (writer delegado gentle-ai-worker por backstop de contexto; commit da02a1631). Dominio en app/services/cases.py: CASE_STATUS_VALUES (abierto, pendiente, en_evaluacion, escalado, cerrado, closed, finalizado, cancelado), CASE_PRIORITY_VALUES (baja, media, alta, urgente), MAX_CLP_AMOUNT=2**53-1, CaseValidationError, validate_case_status/priority/clp_amount/case_amount, validate_actor_identifier (≤100 chars para columnas String(100)), validate_case_responsible vía users.eligible_responsible_user (reglas ASSIGNABLE_ROLES_BY_DOMAIN), guardas assert_case_archivable/unarchivable/acknowledgeable/evaluation_startable y set_case_priority (movido de la ruta del panel; misma auditoría y no-op). Panel: ruta update delega prioridad al dominio, contrato HTTP intacto. notify.acknowledge_case valida ack_by crudo. registry: CaseCreateArgs (customer_id, service 1..100 no blanco, summary ≤6000, amount CLP opcional) y CaseUpdateArgs (case_id + status/priority/responsible_id/amount con StrictInt y al menos un campo; model_dump con exclude_unset para preservar omitido vs null a través de canonical_arguments/aprobación); _case_detail_projection compartida con cases.get (21 campos _ExplicitProjection); seis handlers con actor por firma (nunca expected_version/preconditions); seis providers en EXECUTION_CONTEXT_PROVIDERS con preconditions JSON (snapshot de caso/customer/responsible_target), guardas de dominio y efectos; seis definiciones APPROVED_WRITE tier default con descripciones D1/D3/D7; ROLE_TOOL_ALLOWLIST admin+operador (nunca técnico). Pinned: agent/registry.yaml, ARGUMENT_FIXTURES, _CANONICAL_ARGUMENT_SAMPLES, test_tool_tiers, test_effective_config, test_assistant_tool_roles, test_api_assistant_capabilities, tools.md (escrituras, vocabulario canónico, CLP, D7, strings crudos, MCP 17 read-only). Prompts assistant_plan/respond revisados y sin contradicción D7 (no editados). Tests nuevos: tests/unit/test_assistant_cases_writes.py (86) y tests/integration/test_assistant_cases_writes_db.py (35) cubriendo S1–S6 (D7 efectos, recalculo real de cliente, D3 omitido/null/0 e inválidos sin escritura, D1 vocabulario/legado/responsable, stale, replay sin re-ejecutar, guardas, rol técnico denegado, actor crudo y >100 rechazado). TDD: RED de ambas suites nuevas (AttributeError CASE_STATUS_VALUES / MAX_CLP_AMOUNT, exit 2) → GREEN 86 + 35; suite focalizada 661 passed exit 0; `bash scripts/test.sh quick` exit 0; probes extra 140 passed exit 0. Diferencial del panel (arbol base origin/main en mktemp -d + mismo tests/functional/test_api_cases.py con 2 regresiones nuevas: status legado aceptado por panel y prioridad con una auditoría / null limpia): 27 passed en base y en el cambio, exit 0. Desviaciones justificadas: amount opcional aceptado en cases.create (S2: omitido/null deja sin monto, 0 fija cero; panel ManualCaseBody sin cambios); providers devuelven {} con sesiones sin get (fake de la matriz de roles; sesiones reales siempre calculan); dos regresiones extra de prioridad en el panel. Risk: item 3 (servicios compartidos y ruta del panel tocados; contrato preservado y testeado; full suite es el límite autoritativo).

L5: Verify independiente (gentle-ai-verify, Risk: item 3): PASS S1–S6. Probes independientes: centralización probada mutando CASE_STATUS_VALUES/CASE_PRIORITY_VALUES en memoria; rechazo de en_atencion/critica sin escritura/auditoría; fila histórica leída intacta; elegibilidad de responsable revalidada (inactivo/mal rol/desactivado entre aprobación y ejecución rechazado sin efecto); panel diferencial (candidato 27 passed vs baseline 25 passed; probe HTTP standalone idéntico: status/priority legado aceptado, float 1500.5 aceptado, técnico inactivo aceptado, archive abierto 409, resto 200/409/idempotente); CLP acepta 0/1/1500/2**53-1 y rechaza bool/float/str/Decimal/nan/inf/negativo/2**53; omitido/null/0 sobreviven issue_approval→consume_approval→execute_tool con digests distintos; D7 verificado (update en_evaluacion/escalado/urgente sin efectos de dominio; start_evaluation actor crudo, auditoría y recálculo customer.state_derived; sin tool de handoff; descripciones+tools.md explican D7); seis tools APPROVED_WRITE default admin/operador, técnico denegado, fuera de CATALOG_NAMES (17), args sin identidad/contexto, handlers sin expected_version/preconditions, precondiciones obsoletas rechazadas en approve_plan (ApprovalStaleError) y ejecución sin efecto, replay de consumida devuelve mismo mensaje con efecto/auditoría=1, guardas en propuesta y ejecución, proyección 21 campos (respuesta máxima medida 6882/6961 chars ≤ 10.200), sin escrituras parciales; S5 strings crudos y >100 rechazado sin escritura (100 aceptado); S6 diff de 17 archivos in-scope sin migraciones ni MCP/customers.*/prompts. Suites de verify: 428 unit + 35 DB + 103 pinned/probes passed, exit 0. Advisory no bloqueante: D7 en herramientas y tools.md; prompts/PlanCard no lo explicitaban → atendido agregando la instrucción D7 al prompt del planner (summary de propuesta) en commit posterior; PlanCard es UI del panel y muestra tool+args (sin cambios de contrato). Aviso de setup de verify: su scratch necesitó wrapper local de .venv (el symlink no se copia); sin blocker. Rutas scratch de verify en /tmp/gpZ9dPi7... (no tocan el repo).

L6: Native review RDD (lineage review-f984c3db8302448f, lentes risk/resilience/readability/reliability, tier high por escalación item 3). Reviewers + refuter determinista hallaron R3-001 CRITICAL: el handler de cases.update pasaba status=None explícito a update_case en updates sólo de amount/responsible; aunque el contrato de dominio conserva status cuando es None, se eliminó la ambigüedad armando un dict `updates` sólo con los campos provistos (status omitido nunca llega al servicio). Plan de corrección capturado con correction_lines=45 (diff real 44 líneas: 24 en registry.py + 20 en la regresión); corrección en 16e03800d con test de regresión test_cases_update_amount_only_and_responsible_only_preserve_status. Validador dirigido aprobó la corrección; acknowledge-approved quemó la autoridad (target_identity sha256:9bff87487ae06e8980f3259e66b7b5b832667c1b2aa36b28ee97fea93b857b18, consumed_revision sha256:512a49784c39164fb6bce1ce01459b37e6533568d77db23e5b1286a26fdd080e, burn_evidence gentle-ai.review-acknowledged/v1). Nota: origin/main avanzó a 4a58d04484d011c0df4e0d6c8c6fd19c25ad4a7e (merge ajeno con ops/automatizaciones-observabilidad) durante el slice; la review y su reanudación usaron baseRef explícito f7a22cc67529134bbdac1b49d7ee9419460e6067, base real de la rama. Advisories no bloqueantes (informacionales, no reabren la review): R2-001 effects.fields del provider de update lista status aunque venga null explícito y no se escriba; R2-002 el registry usa el sentinel privado cases._UNSET; R2-003 los providers devuelven {} si la sesión no tiene get; R4-001 la protección de precondiciones no es atómica (sin lock/update condicional) ante dos aprobaciones concurrentes del mismo caso. Suite full: primera corrida (job-1) terminó con timeout en test_seed_dev (stall conocido, además con colisión de la DB compartida contra la suite del worktree hermano automatizaciones-ciclo-seguro); relanzada tras la corrección (job-3).

L7: Cierre (16-12-2026). Verify independiente PASS S1–S6; native review RDD aprobada y acknowledgeada (lineage review-f984c3db8302448f, autoridad quemada) tras la corrección R3-001 y la validación dirigida. Suite full final sobre la DB de test restaurada al esquema de la rama: `eval "$(../lumat-agent/infra/test-db.sh env)" && .venv/bin/python -m pytest tests/ -p no:warnings` → **5585 passed in 1019.28s (0:16:59), EXIT 0** (log /tmp/slice3-full4.log). Corridas intermedias de la full: job-1 timeout en test_seed_dev (stall conocido + colisión con la suite del worktree hermano automatizaciones-ciclo-seguro sobre la DB compartida); job-3 con 2 fallos sólo de tests/integration/test_migrations.py por contaminación de la DB compartida (migraciones 082_ops_heartbeats y 083_automation_activation de ramas hermanas; tabla ops_heartbeats extra), resuelto reseteando el esquema público y re-aplicando db/migrate.sh de la rama (test_migrations.py 44 passed tras el reset); job-4 timeout en tests/functional/test_golden_threads.py (test lento preexistente, 6 passed en 79.56s en solitario; no tocado por el diff). Commits del slice en odd/asistente-escrituras-casos (base f7a22cc67): 0c369bad6 (ficha), 4af22bbf3 (evidencia de exploración), da02a1631 (escrituras de Casos, dominio, providers, registro, docs y tests), bc6618f01 (evidencia de implementación), c94be6a76 (prompt D7 del planner), f7c32c769 (evidencia de verify), 16e03800d (corrección R3-001), y este commit de cierre. origin/main avanzó durante el slice a 4a58d04484d011c0df4e0d6c8c6fd19c25ad4a7e (merge ajeno de automatizaciones-observabilidad); la rama sigue sobre f7a22cc67. Sin push, PR ni merge: requieren autorización del owner; antes de abrir PR hay que integrar origin/main en la rama (lo que re-exige la suite full sobre el árbol combinado).

L8: Publicación (16-12-2026). origin/main avanzó a 9447d61a0 (merges ajenos de automatizaciones-observabilidad y ciclo-seguro, migraciones 082/083); merge limpio de origin/main en odd/asistente-escrituras-casos (commit 84d32fada). `bash scripts/test.sh shape origin/main` marcó superficies de prompt/registry (esperado) y la suite full sobre el árbol fusionado dio **5678 passed in 917.49s (0:15:17), EXIT 0** (log /tmp/slice3-merged-full.log). Push de la rama, PR y merge commit autorizados explícitamente por el owner.
