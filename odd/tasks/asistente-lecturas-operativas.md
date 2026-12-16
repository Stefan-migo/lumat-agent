# Asistente — Slice 2: lecturas operativas nuevas y ampliaciones

Lecturas nuevas (`conversations.get`, `conversations.failed_messages`, `cases.get`,
`users.assignable`), ampliaciones de lecturas existentes (`customers.operational_history`,
`conversations.list`) y presupuestos de evidencia, sin escrituras nuevas, sin cambios de permisos
globales, sin cambios de esquema, sin tocar contratos del panel y sin ampliar el catálogo MCP.
Extiende el plan maestro aprobado en `odd/tasks/asistente-lecturas.md` (Log L1: decisiones D1/D3/D4/
D5/D7, puntos 2.1–2.5, alcance y orden de slices).

## Specs

### S1 — `conversations.get`

> "Lecturas nuevas
>
> - conversations.get"

> "conversations.get (incluye version/responsible_id/reply_window para las escrituras de Slice 4)."

> "Detalles dentro del presupuesto de 10.200 caracteres."

`conversations.get` es una lectura nueva, read-only y `tier="default"`, que devuelve el detalle
operativo de una conversación identificada por `id` dentro del ámbito autenticado del actor, con
proyección explícita de campos permitidos (sin entidades ORM ni columnas internas; las columnas
futuras no aparecen automáticamente). Incluye `version`, `responsible_id` y `reply_window`, que
serán las precondiciones/ventana que usen las escrituras de Conversaciones del Slice 4: `version`
es el contador de versión que incrementan `change_state` y `assign`; `responsible_id` el operador
responsable actual; `reply_window` la ventana de atención de 24 horas calculada con la zona horaria
del negocio y el último mensaje entrante relevante (la misma lógica que usan
`conversations.reply`/`retry_message` del panel) expuesta de forma determinista (p. ej. estado y
vencimiento en UTC/ISO y minutos restantes) sin prometer precisión que el modelo no guarda. La
respuesta entra en el presupuesto de detalle (≤ 10.200 caracteres con valores de longitud máxima).
Una conversación inexistente o fuera del ámbito del actor devuelve el error de tool estándar sin
filtrar datos de otro ámbito.

### S2 — `conversations.failed_messages` con intervalos temporales explícitos

> "## 2.4 Consultas temporales de mensajes fallidos
>
> El escenario "Mostrame los mensajes que fallaron ayer" no queda correctamente resuelto mediante since_hours=24.
>
> Ampliar el diseño de conversations.failed_messages para admitir intervalos temporales explícitos.
>
> Evaluar un contrato equivalente a:
>
> conversations.failed_messages(
>     conversation_id?: int,
>     customer_id?: int,
>     date_from?: date,
>     date_to?: date,
>     since_hours?: int,
>     limit?: int
> )
>
> Reglas:
>
> - Utilizar la zona horaria configurada para el negocio.
> - Distinguir días calendario de ventanas móviles.
> - Definir límites inclusivos/exclusivos sin ambigüedad.
> - Respetar cambios de horario de verano.
> - Evitar combinaciones contradictorias de filtros temporales.
> - Mantener consultas acotadas.
> - Preservar el límite máximo de consulta justificado por el proyecto.
>
> Para "mensajes que fallaron ayer", utilizar la fecha del intento fallido cuando el modelo de datos permita identificarla correctamente, no necesariamente la fecha de creación del mensaje.
>
> Verificar si last_attempt_at y delivery_status permiten responder esa consulta con precisión.
>
> Si solamente se puede identificar mensajes actualmente fallidos cuyo último intento ocurrió ayer, documentar esa semántica explícitamente.
>
> No prometer un historial completo de intentos si no existe evidencia persistida para reconstruirlo.
>
> Distinguir mensajes fallidos de mensajes efectivamente reintentables."

> "conversations.failed_messages con intervalos temporales explícitos (2.4: date_from/date_to, since_hours, zona horaria de negocio, días calendario vs ventana móvil, DST, combinaciones contradictorias, límite acotado; usar fecha del intento fallido cuando el modelo la permita — revisar last_attempt_at/delivery_status; documentar semántica si sólo cubre actualmente fallidos y distinguir fallidos de reintentables)."

`conversations.failed_messages` es una lectura nueva, read-only y `tier="default"`, con el contrato
`conversation_id?`, `customer_id?`, `date_from?`, `date_to?`, `since_hours?`, `limit?` (se evalúa y
se documenta el contrato final; no se aceptan argumentos de identidad). Reglas observables:
- `date_from`/`date_to` son días calendario en la zona horaria configurada del negocio; el rango es
  inclusivo en ambos extremos (`date_from` ≤ fecha local del intento ≤ `date_to`), con
  `date_from` solo = desde ese día y `date_to` solo = hasta ese día; `date_from` > `date_to` es un
  argumento inválido, no una lista vacía.
- `since_hours` es una ventana móvil (últimas N horas desde "ahora"), distinta de los días
  calendario; `since_hours` debe ser positivo y acotado; combinar `since_hours` con
  `date_from`/`date_to` es contradictorio y se rechaza explícitamente.
- La conversión a fecha local respeta los cambios de horario de verano (se calcula con la zona del
  negocio, no con un offset fijo).
- La fecha del intento fallido es `last_attempt_at` cuando el modelo la permite identificar; si sólo
  existe evidencia del estado actual `delivery_status` fallido y su último intento, la semántica se
  documenta explícitamente como "mensajes actualmente fallidos cuyo último intento ocurrió en el
  rango" y no se promete un historial completo de intentos.
- La respuesta distingue mensajes fallidos de mensajes efectivamente reintentables (según la regla
  de reintento: estado HUMAN y ventana de 24 horas, texto), sin ejecutar reintentos.
- `limit` acotado al máximo justificado del proyecto; la respuesta usa proyección explícita y
  entra en el presupuesto de listado (≤ 5.400 caracteres), con indicación explícita de resultados
  adicionales cuando corresponda.
- Se verifica el comportamiento con la zona horaria del negocio y con pruebas de límites
  inclusivos/exclusivos, DST, combinaciones contradictorias y filas con valores de longitud máxima.

### S3 — `cases.get`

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

> "cases.get:
>
> - Detalle operativo completo.
> - Resumen ampliado.
> - Monto.
> - Fechas relevantes.
> - Evaluación.
> - Reconocimiento de emergencia.
> - Archivo.
> - Responsable.
> - Demás campos justificados.
>
> Definir las proyecciones finales a partir de los flujos reales y del presupuesto medido, no solamente de estimaciones.
>
> Garantizar:
>
> - Listados dentro del presupuesto de 5.400 caracteres.
> - Detalles dentro del presupuesto de 10.200 caracteres."

> "cases.get (detalle operativo completo: resumen ampliado, monto, fechas, evaluación, ack, archivo, responsable; evaluation_started_by: string | null, sin objetos ficticios ni migraciones — 2.3; ack_by con la misma disciplina histórica)."

`cases.get` es una lectura nueva, read-only y `tier="default"`, que devuelve el detalle operativo
completo de un caso identificado por `id` dentro del ámbito autenticado, con proyección explícita
de campos permitidos que cubre, como mínimo: identificación y vínculos (id, customer_id,
conversation_id, origin_case_id si corresponde al contrato operativo), resumen ampliado,
clasificación y estado (status, priority, emergency), monto (`amount`), fechas relevantes
(created_at, closed_at, escalated_at, evaluation_started_at, archived_at, notified_at,
acknowledged_at), evaluación (`evaluation_started_at`, `evaluation_started_by`), reconocimiento de
emergencia, archivo (`archived_at`) y responsable (`responsible_id`). `evaluation_started_by` se
representa como `string | null` (nunca un objeto `{id, username}`, sin inventar ids ni resolver
username); `ack_by` sigue la misma disciplina histórica (valor literal almacenado o `null`, sin
objeto ficticio). No hay migraciones ni cambios de esquema; los valores históricos se preservan.
La respuesta usa proyección explícita (sin entidades ORM, `bundle` ni columnas futuras
automáticas), acota longitudes de texto libre de forma explícita y documentada cuando el
presupuesto lo requiera (sin truncamiento silencioso engañoso) y entra en el presupuesto de
detalle (≤ 10.200 caracteres con valores de longitud máxima). Un caso inexistente o fuera del
ámbito devuelve el error de tool estándar.

### S4 — `users.assignable`

> "## 2.2 Reemplazar operators.list por users.assignable
>
> La herramienta propuesta devuelve potencialmente administradores, operadores y técnicos, por lo que operators.list no representa correctamente su responsabilidad.
>
> Utilizar:
>
> users.assignable(
>     domain: "cases" | "conversations",
>     query?: string,
>     limit?: int
> )
>
> Comportamiento:
>
> domain="conversations":
> - Únicamente operadores activos elegibles para conversaciones.
> - Respetar también las restricciones del actor autenticado.
> - Un operador no debe recibir candidatos que no pueda asignar.
>
> domain="cases":
> - Usuarios activos elegibles como responsables de casos.
> - Admin, operador y técnico según las reglas confirmadas del dominio.
>
> Respuesta mínima:
>
> {
>   "users": [
>     {
>       "id": 12,
>       "username": "carlos",
>       "name": "Carlos",
>       "role": "tecnico"
>     }
>   ]
> }
>
> Incluir name únicamente si existe realmente en el modelo.
>
> Excluir emails, información privada, permisos internos, último acceso, credenciales y cualquier dato innecesario.
>
> - No aceptar role como argumento para determinar la identidad del actor.
> - El servidor determina los roles elegibles según el dominio.
> - No ampliar permisos mediante la herramienta.
> - Revalidar elegibilidad al ejecutar la escritura.
> - Resolver ambigüedades de nombres antes de proponer una asignación.
>
> Clasificación:
>
> - read-only.
> - tier="default".
> - Admin y operador como ejecutores.
> - Candidata a MCP en Slice 6.
>
> No crear simultáneamente operators.list y users.assignable."

> "users.assignable(domain: "cases" | "conversations", query?, limit?) (2.2: conversations sólo operadores activos elegibles y respetando restricciones del actor; cases admin/operador/técnico según reglas del dominio; respuesta mínima {users:[{id,username,name,role}]} con name sólo si existe; excluir emails/privados/permisos/último acceso/credenciales; nunca aceptar role como argumento; el servidor determina elegibles; read-only tier default, admin y operador; candidata MCP sólo se incorpora en Slice 6; no crear operators.list)."

`users.assignable` es una lectura nueva, read-only, `tier="default"`, ejecutable por admin y
operador (nunca por técnico), con argumentos `domain: "cases" | "conversations"`, `query?`, `limit?`
(ningún argumento `role` ni de identidad). El servidor determina los elegibles según el dominio:
`conversations` devuelve únicamente operadores activos elegibles para conversaciones aplicando
además las restricciones del actor autenticado (un operador no recibe candidatos que no pueda
asignar); `cases` devuelve usuarios activos elegibles como responsables de casos (admin, operador y
técnico según las reglas del dominio). La respuesta es `{"users": [{"id", "username", "name",
"role"}]}` con `name` incluido únicamente si el modelo lo tiene realmente (sin inventar campos),
excluyendo emails, datos privados, permisos internos, último acceso, credenciales y cualquier dato
innecesario; `query` filtra por nombre/username de forma determinista y `limit` está acotado. La
herramienta no amplía permisos: la elegibilidad se revalida al ejecutar las escrituras de los
slices siguientes con las reglas del dominio. No se crea `operators.list`. Se documenta como
candidata MCP para Slice 6 y no entra al catálogo MCP en este slice.

### S5 — Ampliaciones de lecturas existentes

> "Lecturas existentes a ampliar
>
> - customers.operational_history
> - cases.list
> - conversations.list"

> "cases.list ya quedó en Slice 0."

> "Ampliar customers.operational_history (amount/archived_at/responsible_id) y conversations.list (cases.list ya quedó en Slice 0)."

> "no tocar customers.* fuera de la ampliación de operational_history."

`customers.operational_history` amplía su proyección explícita de casos con `amount`,
`archived_at` y `responsible_id` (campos permitidos; las columnas futuras siguen sin aparecer
automáticamente), preservando los campos, argumentos y la estructura de respuesta existentes y la
compatibilidad con `memory.read` y el resto de `customers.*`, que no se tocan. `conversations.list`
amplía su proyección explícita con los campos operativos definidos desde los flujos reales y el
presupuesto medido (p. ej. responsable y ventana/último entrante cuando corresponda al flujo de
selección), preservando argumentos y estructura `{"fields", "rows"}` existentes. `cases.list` no
cambia en este slice (quedó en Slice 0). Ambas ampliaciones entran en el presupuesto de listado
(≤ 5.400 caracteres con cantidad máxima de filas y valores de longitud máxima).

### S6 — Presupuestos de evidencia y presupuestos medidos

> "## 2.5 Presupuesto de evidencia de cases.list
>
> La proyección propuesta para cases.list contiene demasiados campos para una herramienta de búsqueda y podría superar el presupuesto de evidencia actual.
>
> Separar responsabilidades:
>
> cases.list:
> - Identificación.
> - Clasificación resumida.
> - Estado.
> - Prioridad.
> - Responsable.
> - Indicadores operativos necesarios.
> - Información mínima para seleccionar un caso.
>
> cases.get:
> - Detalle operativo completo.
> - Resumen ampliado.
> - Monto.
> - Fechas relevantes.
> - Evaluación.
> - Reconocimiento de emergencia.
> - Archivo.
> - Responsable.
> - Demás campos justificados.
>
> Definir las proyecciones finales a partir de los flujos reales y del presupuesto medido, no solamente de estimaciones.
>
> Garantizar:
>
> - Listados dentro del presupuesto de 5.400 caracteres.
> - Detalles dentro del presupuesto de 10.200 caracteres.
> - Respeto del límite global de evidencia.
> - Pruebas con cantidad máxima de filas y valores de longitud máxima.
> - Ningún truncamiento silencioso que produzca información engañosa.
> - Paginación o indicación explícita de resultados adicionales cuando corresponda.
>
> Verificar también los presupuestos de conversaciones, historial operativo y mensajes fallidos."

> "Presupuestos (2.5): listados ≤5.400 y detalles ≤10.200 caracteres, pruebas con cantidad máxima de filas y valores de longitud máxima, sin truncamiento silencioso engañoso, paginación/indicación explícita de resultados adicionales, verificar también presupuestos de conversaciones, historial operativo y mensajes fallidos."

Todas las proyecciones (listados `conversations.list`, `customers.operational_history`,
`conversations.failed_messages` y el existente `cases.list`; detalles `conversations.get` y
`cases.get`) se definen y verifican contra los presupuestos reales: listados ≤ 5.400 caracteres,
detalles ≤ 10.200 caracteres, con pruebas de cantidad máxima de filas y valores de longitud máxima
por columna. Ninguna respuesta trunca texto en silencio de forma engañosa: si un campo de texto
libre se acota, la cota es explícita y documentada (marca/indicador reconocible); si hay más
resultados que el límite, la respuesta lo indica explícitamente (paginación o indicación de
resultados adicionales) en lugar de recortar filas en silencio. Se respeta el límite global de
evidencia existente.

### S7 — Registro, permisos, pruebas pinneadas, documentación y control de alcance

> "Al sumar tools: TOOL_REGISTRY + ROLE_TOOL_ALLOWLIST + agent/registry.yaml (whitelist assistant; nunca tecnico) + ARGUMENT_FIXTURES en scripts/probe_assistant_tools.py + _CANONICAL_ARGUMENT_SAMPLES en tests/unit/test_assistant_approval_decision.py (sólo no-read-only) + tests pinneados (test_tool_tiers.py DEFAULT_TOOLS/EXPECTED_APPROVAL_TABLE, test_effective_config.py, test_assistant_tool_roles.py, tests/functional/test_api_assistant_capabilities.py, test_assistant_tool_loop.py, test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py catálogo fijo en 17) + agent/skills/assistant/tools.md; CATALOG_NAMES de MCP no cambia salvo Slice 6."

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
> - No realizar operaciones reales contra Meta ni producción."

> "Control de alcance: no incorporar tools fuera del alcance aprobado; no cambiar permisos globales; no introducir cambios de esquema sin necesidad verificada; no modificar contratos del panel; no implementar las mejoras independientes del panel (homologar validaciones D1 y retry D5 quedan como mejoras aparte); no crear worktrees de slices siguientes; no tocar customers.* fuera de la ampliación de operational_history."

Al sumar las cuatro lecturas nuevas se actualizan, en la misma unidad de trabajo que corresponda:
`TOOL_REGISTRY`, `ROLE_TOOL_ALLOWLIST` (lecturas nuevas: admin y operador; `users.assignable` no
para técnico; sin cambios de permisos globales de otras tools), `agent/registry.yaml` (whitelist
del asistente; nunca técnico), `ARGUMENT_FIXTURES` de `scripts/probe_assistant_tools.py`,
`_CANONICAL_ARGUMENT_SAMPLES` de `tests/unit/test_assistant_approval_decision.py` (sólo tools no
read-only; las lecturas nuevas no lo requieren), los tests pinneados listados
(`test_tool_tiers.py` con `DEFAULT_TOOLS`/`EXPECTED_APPROVAL_TABLE`, `test_effective_config.py`,
`test_assistant_tool_roles.py`, `tests/functional/test_api_assistant_capabilities.py`,
`test_assistant_tool_loop.py`, `test_probe_tool_fixtures.py`,
`tests/integration/test_mcp_catalog.py` con el catálogo fijo en 17) y
`agent/skills/assistant/tools.md` (semántica de cada lectura, presupuestos, campos excluidos,
semántica de mensajes fallidos vs reintentables y candidata MCP futura de `users.assignable`). El
`CATALOG_NAMES` del MCP no cambia en este slice (sólo lectura, 17 tools; las lecturas nuevas no se
incorporan hasta Slice 6). Esta ficha se abre antes del primer cambio de código; su Log registra
consentimiento de worktree, brief de exploración, evidencia TDD, verify, suite full y review RDD.

## Tasks

T1 | S1-S7 | abrir ficha del Slice 2 con specs verbatim del owner y consentimiento de worktree | e15b67d5c
T2 | S1 | `conversations.get` (proyección explícita, version/responsible_id/reply_window) + registro/allowlist/tests | 38230d697
T3 | S2 | `conversations.failed_messages` con intervalos temporales (zona de negocio, días calendario vs ventana móvil, DST, contradicciones, semántica fallidos/reintentables) + registro/tests | 38230d697
T4 | S3 | `cases.get` (detalle operativo 21 campos, `evaluation_started_by: string | null`, `ack_by` histórico, sin migraciones) + registro/tests | 38230d697
T5 | S4 | `users.assignable(domain, query?, limit?)` (elegibles por dominio y actor, minimización, sin `operators.list`) + registro/tests | 38230d697
T6 | S5 | ampliar `customers.operational_history` (amount/archived_at/responsible_id, secciones posicionales con has_more) y `conversations.list` (responsible_id/version/reply_window_open) | 38230d697
T7 | S6 | presupuestos medidos listado ≤5.400 / detalle ≤10.200 con filas y valores máximos, sin truncamiento silencioso, indicación de resultados adicionales | 38230d697
T8 | S7 | docs (`agent/skills/assistant/tools.md`), tests pinneados y probes de fixtures | 38230d697
T9 | S7 | verify independiente, suite full, native review RDD y cierre | a70241260, 4bc067922, b4451818d, 26f16b13b, commit de cierre

## Log

L1: "Handoff — Slice 2 (asistente Lumat: lecturas operativas y ampliaciones)

Estado del repo (16-12-2026): origin/main = 634810a8d (merge de PR #975, Slice 1 mergeado). main local sigue en 81e1c9af6 con cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md y design-agent-lead/SKILL.md modificadas, odd/tasks/lumat-mcp.md sin trackear) — no tocar. Worktrees remanentes ajenos: ../lumat-agent-odd-baseline-antes, ../lumat-agent-odd-lumat-mcp. RDD (review mode) encendido (global). Sin worktree ni rama del Slice 1 (limpiados); no crear worktrees de slices siguientes sin consentimiento.

Documento fuente: el plan maestro completo (decisiones D1/D3/D4/D5/D7, 2.1–2.5, alcance, orden de slices) está en el Log L1 de odd/tasks/asistente-lecturas.md (mensaje del owner citado verbatim). Leelo antes de redactar la ficha del Slice 2. Ficha cerrada del Slice 1 (evidencia, commits, advisories): odd/tasks/asistente-fundamentos.md.

Qué sigue — Slice 2: lecturas operativas nuevas y ampliaciones (sin escrituras nuevas). Según el owner: Slice 2 — Lecturas operativas nuevas y ampliaciones.
- conversations.get (incluye version/responsible_id/reply_window para las escrituras de Slice 4).
- conversations.failed_messages con intervalos temporales explícitos (2.4: date_from/date_to, since_hours, zona horaria de negocio, días calendario vs ventana móvil, DST, combinaciones contradictorias, límite acotado; usar fecha del intento fallido cuando el modelo la permita — revisar last_attempt_at/delivery_status; documentar semántica si sólo cubre actualmente fallidos y distinguir fallidos de reintentables).
- cases.get (detalle operativo completo: resumen ampliado, monto, fechas, evaluación, ack, archivo, responsable; evaluation_started_by: string | null, sin objetos ficticios ni migraciones — 2.3; ack_by con la misma disciplina histórica).
- users.assignable(domain: "cases" | "conversations", query?, limit?) (2.2: conversations sólo operadores activos elegibles y respetando restricciones del actor; cases admin/operador/técnico según reglas del dominio; respuesta mínima {users:[{id,username,name,role}]} con name sólo si existe; excluir emails/privados/permisos/último acceso/credenciales; nunca aceptar role como argumento; el servidor determina elegibles; read-only tier default, admin y operador; candidata MCP sólo se incorpora en Slice 6; no crear operators.list).
- Ampliar customers.operational_history (amount/archived_at/responsible_id) y conversations.list (cases.list ya quedó en Slice 0).
- Presupuestos (2.5): listados ≤5.400 y detalles ≤10.200 caracteres, pruebas con cantidad máxima de filas y valores de longitud máxima, sin truncamiento silencioso engañoso, paginación/indicación explícita de resultados adicionales, verificar también presupuestos de conversaciones, historial operativo y mensajes fallidos.
- Al sumar tools: TOOL_REGISTRY + ROLE_TOOL_ALLOWLIST + agent/registry.yaml (whitelist assistant; nunca tecnico) + ARGUMENT_FIXTURES en scripts/probe_assistant_tools.py + _CANONICAL_ARGUMENT_SAMPLES en tests/unit/test_assistant_approval_decision.py (sólo no-read-only) + tests pinneados (test_tool_tiers.py DEFAULT_TOOLS/EXPECTED_APPROVAL_TABLE, test_effective_config.py, test_assistant_tool_roles.py, tests/functional/test_api_assistant_capabilities.py, test_assistant_tool_loop.py, test_probe_tool_fixtures.py, tests/integration/test_mcp_catalog.py catálogo fijo en 17) + agent/skills/assistant/tools.md; CATALOG_NAMES de MCP no cambia salvo Slice 6.
- Control de alcance: no incorporar tools fuera del alcance aprobado; no cambiar permisos globales; no introducir cambios de esquema sin necesidad verificada; no modificar contratos del panel; no implementar las mejoras independientes del panel (homologar validaciones D1 y retry D5 quedan como mejoras aparte); no crear worktrees de slices siguientes; no tocar customers.* fuera de la ampliación de operational_history.

Fundamentos ya disponibles del Slice 1:
- execute_tool resuelve actor: User una vez desde owner_id/sesión y despacha kwargs por firma declarada del handler (declarar actor/operation_id/request_id los entrega).
- approval.py: EXECUTION_CONTEXT_PROVIDERS[tool](session, arguments, *, actor, scope) -> {preconditions, effects, recipient}; issue_approval(context=...); context_sha256; approve_plan rechaza ApprovalStaleError (409) y persiste contexto/digest/operation_id en el UPDATE condicional; validate_execution(current_context=...) rechaza obsoleto; replay de consumidas sin re-ejecutar; external_io no auto-reintenta; conversations._reject/change_state/assign/send_* aceptan commit=False.
- Follow-ups/advisories no bloqueantes del Slice 1 en ficha L7 (R2-001..R4-002 y los del verify), incluidos normalizar actor hacia providers y comparar effects antes de introducir providers reales.

Cómo trabajar acá (reglas y gotchas):
- AGENTS.md: ficha ODD en odd/tasks/<feature>.md + worktree sibling con consentimiento explícito por feature antes de `rapso worktree create <slug> --yes` (ramifica desde origin/main; sugerencia slug asistente-lecturas-operativas → ../lumat-agent-odd-asistente-lecturas-operativas, rama odd/asistente-lecturas-operativas). Commits convencionales por unidad con tests/docs, sin Co-Authored-By.
- Entorno: worktree nuevo → ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv. DB de test: eval "$(../lumat-agent/infra/test-db.sh env)". Correr .venv/bin/python -m pytest -p no:warnings <paths> (pyproject ya trae -q: no sumar otro -q; juzgar por exit code, no por pipe que lo enmascare; una suite por vez). Full: .venv/bin/python -m pytest tests/ -p no:warnings en background (~14 min; puede colgarse una vez en test_seed_dev, stall conocido: relanzar).
- Verify independiente con gentle-ai-verify (declarar Risk: item 3 si cambia contrato compartido). Native review RDD al final: gentle_review assess con escalate → gentle_review_run con baseRef origin/main, committedOnly: true; usar bindings exactos copiados del STATUS fresco (no retipear de memoria; si se rechaza por binding, pedir STATUS nuevo y re-colectar). Push/PR/merge requieren autorización del owner (PR rama odd/<slug>, sin labels, sin issue obligatorio, cuerpo Summary / Risk / Verification / Notes; merge commit, luego borrar rama y worktree).
- Memoria Engram: 7453 (odd/clientes-ciclo/tasks), 7455 (assistant/conversaciones-casos-spec-refinement), 7458 (odd/asistente-lecturas/tasks), 7459 (odd/asistente-fundamentos/tasks), 7462 (assistant/slice-2-handoff).

Primer paso del nuevo chat: git fetch y verificar origin/main (634810a8d); leer L1 de odd/tasks/asistente-lecturas.md; pedir consentimiento para crear el worktree del Slice 2; redactar la ficha con las specs del Slice 2 citando verbatim las decisiones del owner; arrancar TDD por las lecturas nuevas, sus presupuestos y proyecciones."

L2: Consentimiento de worktree Slice 2 (16-12-2026): "Sí, crear worktree y ejecutar Slice 2" — worktree ../lumat-agent-odd-asistente-lecturas-operativas, rama odd/asistente-lecturas-operativas, base origin/main 634810a8d. Plan maestro leído en L1 de odd/tasks/asistente-lecturas.md (D1/D3/D4/D5/D7, 2.1–2.5, alcance y orden de slices).

L3: Consentimiento de worktree Slice 2 (16-12-2026): "Sí, crear worktree y ejecutar Slice 2" — worktree ../lumat-agent-odd-asistente-lecturas-operativas, rama odd/asistente-lecturas-operativas, base origin/main 634810a8d. Plan maestro leído en L1 de odd/tasks/asistente-lecturas.md (D1/D3/D4/D5/D7, 2.1–2.5, alcance y orden de slices). Graph Check ejecutado en el worktree (graphify query sobre tool registry, failed messages/delivery_status, case detail y users assignable; el reporte de graphify-out está construido desde 81e1c9af y se refresca al cierre de la sesión).

L4: Exploración (gentle-ai-explore). Mapa verificado: registry.py con ToolDefinition(name,args_model,read_only,handler,description,tier,external_io,approval,justification,self_scoped), TOOL_REGISTRY literal, ROLE_TOOL_ALLOWLIST, execute_tool con actor User y despacho por firma; budgets.py _TOOL_EVIDENCE_LIMIT=12_000 con shares 0.45 (5_400) y 0.85 (10_200) aplicadas en nodes._render_tool_evidence; casos/servicio sin getter de caso individual; Conversation.version sólo en change_state/assign; ventana 24h en send_operator_message vía _latest_inbound; Message.last_attempt_at se escribe en send.deliver_message; delivery_status FAILED/UNKNOWN separados; retry_operator_message no chequea HUMAN/24h (el asistente debe exigir D5); User con active/role/name; operador sólo puede asignarse a sí mismo en conversations.assign; cases no valida rol de responsable; zona horaria de negocio en settings `hours.timezone` (get_hours_timezone, default America/Santiago); catálogo MCP literal CATALOG_NAMES con 17 nombres (no derivado); tests pinneados en test_tool_tiers.py, test_effective_config.py, test_assistant_tool_roles.py, test_api_assistant_capabilities.py, test_assistant_tool_loop.py, test_probe_tool_fixtures.py, test_mcp_catalog.py, test_agent_registry.py.

L5: Implementación (writer delegado gentle-ai-worker por backstop de contexto; commit 38230d697). Servicios: conversations.get_conversation/reply_window/latest_inbound_times/reply_window_open_by_conversation/assistant_retry_eligible/list_failed_messages (ASSISTANT_REPLY_WINDOW=24h, attempt_at=coalesce(last_attempt_at,created_at), cotas inclusiva/exclusiva, sólo delivery_status FAILED), cases.get_case, users.list_assignable_users (ASSIGNABLE_ROLES_BY_DOMAIN, operador sólo a sí mismo, sin actor falla cerrado en conversations, LIKE escapado, load_only sin columnas privadas). registry: cuatro tools read-only default admin/operador, args sin identidad ni role (FailedMessagesArgs rechaza date_from>date_to y since_hours combinado con fechas, since_hours 1..744), proyecciones explícitas (conversations.get con version/responsible_id/reply_window; cases.get 21 campos vía _ExplicitProjection para que _plain no corte en 20; failed_messages con timezone/fields/rows/has_more; users.assignable con name sólo si existe); ampliaciones conversations.list/search (+responsible_id, version, reply_window_open, preview de nombre 40) y customers.operational_history (secciones posicionales anidadas cases/appointments con fields/rows, amount/archived_at/responsible_id, previews 30/12/16/60, tope 10 filas por sección y has_more). Registro en ROLE_TOOL_ALLOWLIST, agent/registry.yaml (whitelist assistant; tecnico intacto), ARGUMENT_FIXTURES y _tool_args de scripts/probe_assistant_tools.py, docs en agent/skills/assistant/tools.md; MCP CATALOG_NAMES sin cambios (17). Tests nuevos tests/unit/test_assistant_slice2_reads.py (46) y tests/integration/test_assistant_slice2_reads_db.py (9: elegibilidad por dominio/actor, reply window, casos con evaluation_started_by/ack_by crudos, failed_messages con DST America/Santiago 2026-09-06, fallback last_attempt_at→created_at, retryable HUMAN+24h+texto). TDD: RED unit (24 failed: unknown assistant tool / seams ausentes) y RED DB (9 failed: KeyError tools nuevas); GREEN unit 46 passed y DB 9 passed; suite focalizada 651 passed (unit group + pinned + capabilities + slice2 DB + MCP catálogo + proyección conversaciones de test_assistant_chat.py); tests/unit y tests/functional completos exit 0. Actualizado tests/integration/test_assistant_chat.py (expectativa vieja de campos de conversations.list) con autorización del padre vía ampliación de surfaces; fuera de eso sólo superficies permitidas.

L6: Verify independiente pasada 1 (gentle-ai-verify, Risk: item 3): PASS S1-S4 y S7; FAIL S5/S6 por presupuesto de customers.operational_history. Con fixture de valores máximos (10 casos + 10 citas, limit=20, timezone America/Santiago) renderizaba 5.344 ≤5.400, pero con IANA válido largo (America/Argentina/Buenos_Aires 30 → 5.484; America/Argentina/ComodRivadavia 32 → 5.504) o columna String(100) (6.184) excedía el share de listado: Appointment.timezone se emitía sin cota. Probes independientes de verify: DST fall-back y spring-forward (2026-04-05/2026-09-06), retryable/UNKNOWN, elegibilidad/actor/escape de users.assignable, evaluation_started_by/ack_by crudos, reply_window y MCP cerrado en 17 con rechazo del adapter — todos PASS. Advisories no bloqueantes: attempt_at en minuto UTC sin offset (documentado ahora), cambio de forma de operational_history (esperado, Risk 3), previews de username/name en users.assignable (documentados, id exacto).

L7: Corrección del blocker (commit fix de ops history): topes explícitos OPERATIONAL_HISTORY_SERVICE_PREVIEW_CHARS=24, SUMMARY=50, TIMEZONE=24 con `_preview_text` (marcador `…`) y docs actualizadas; tests de regresión: budget de operational_history parametrizado por timezone (America/Santiago, America/Argentina/Buenos_Aires, "T"*100), día DST de retroceso 2026-04-05 en la integración DB, rechazo del adapter MCP para las cuatro lecturas nuevas con catálogo en 17. Suites focales: 82 passed (test_assistant_slice2_reads 47 + evidence_budget + slice2_db 10), exit 0.

L8: Verify independiente pasada 2 (gentle-ai-verify, Risk: item 3): PASS S1-S7. Budgets medidos con valores máximos: operational_history 5.124 (Santiago) / 5.204 (America/Argentina/Buenos_Aires, America/Argentina/ComodRivadavia, "T"*100), conversations.list 4.468, failed_messages 4.534, users.assignable 3.613, conversations.get 2.841, cases.get 7.299. Suites focales 245 passed exit 0. Regressiones añadidas: timezone America/Argentina/ComodRivadavia en el parametrize y cota ≤24 con `…` en appointments.rows[i][6]. Advisories no bloqueantes: cambio de forma de operational_history (esperado, Risk 3), previews de username/name en users.assignable (documentados, id exacto).

L9: Native review RDD (lineage review-472865accb4327d2, lentes risk/resilience/readability/reliability, tier high por escalación item 3). Reviewers + refuter determinista hallaron R3-001 CRITICAL introducido: customers.operational_history había cambiado su contrato de arrays de objetos por secciones {fields, rows}. Plan de corrección capturado con correction_lines=200; corrección en b4451818d (200 líneas de diff): restaura arrays de objetos por fila con has_more aditivo, topes explícitos de preview (service 16, priority 12, status 16, summary 24, timezone 16) y tope de 8 filas por sección para entrar en el share de listado de 5.400 con valores máximos, preservando timestamps ISO y proyección independiente de columnas ORM. Validador dirigido aprobó la corrección; acknowledge-approved quemó la autoridad (burn evidence gentle-ai.review-acknowledged/v1, consumed_revision sha256:2ab23ff0880ec180106a1fc0faa28cd6496050ca6930d3c2ec9ddecaacac3654). Advisories no bloqueantes (informacionales, no reabren el review): R2-001 el comentario de ASSISTANT_REPLY_WINDOW afirma que el panel ya exige la ventana de 24h para envíos y reintentos, pero retry_operator_message no chequea HUMAN ni 24h (el asistente aplica D5 por su cuenta); R2-002 el rechazo por actor ausente en conversations está dividido entre el handler (operador) y el servicio (lista vacía) para el mismo invariante; R2-003 conversations.list lee responsible_id/version con getattr(..., None) mientras el detalle usa atributos directos; R2-004 los tests de presupuesto duplican aserciones entre test_assistant_slice2_reads.py y test_assistant_evidence_budget.py.

L10: La primera suite full (job-1) falló por colisión de DB con una corrida focal concurrente lanzada por error (TRUNCATE bloqueado); la segunda (job-2) mostró una F en tests/integration/test_assistant_slice1_verifier_probes.py (el probe de Slice 1 exigía que ningún handler declarara `actor`; users.assignable declara el actor resuelto por el servidor según Slice 1 S1) y un timeout en un worker de voz. Corregido el probe en 26f16b13b: permite `actor` y mantiene que ningún args_model acepte identidad ni contexto de ejecución (actor, role, owner_id, request_id, operation_id, expected_version, preconditions); el archivo pasa 6/6.

L11: Cierre (16-12-2026). Verify independiente segunda pasada PASS S1-S7 (budgets medidos: operational_history 5.124-5.204, conversations.list 4.468, failed_messages 4.534, users.assignable 3.613, conversations.get 2.841, cases.get 7.299). Native review aprobada y acknowledgeada (lineage review-472865accb4327d2, autoridad quemada) tras la corrección R3-001 y la validación dirigida. Suite full final sobre el árbol con el probe actualizado: `pytest tests/ -p no:warnings` → 5436 passed in 887.57s, EXIT 0. Commits del slice en odd/asistente-lecturas-operativas: e15b67d5c (ficha), 38230d697 (lecturas nuevas, ampliaciones, registro, docs y tests), 864283f9f (evidencia de implementación en ficha), a70241260 (fix budget timezone tras verify), 1700e4d8c (evidencia verify/regresión en ficha), 4bc067922 (regresión timezone máximo), b4451818d (corrección R3-001), 26f16b13b (probe Slice 1), y este commit de cierre. Sin push, PR ni merge: requieren autorización del owner.
