# Asistente — Hardening del asistente LLM y MCP de Lumat

Endurece las escrituras aprobadas de Casos (concurrencia), la mensajería del asistente (replay,
destinatario y clasificación stale) y los contratos de respuesta/validación del MCP, sin
funcionalidades nuevas ni cambios de contrato público. Base `origin/main` `165c056d3` (PR #983,
cierre de los slices 0–6). Diagnóstico previo aprobado por el owner en Log L1.

## Specs

### S1 — Hardening de concurrencia en Casos (H1)

> "1. H1: acepto el patrón de bloqueo + populate_existing + revalidación
>    bajo lock. Antes de fijar el orden de locks, verificar todos los
>    caminos existentes que adquieren esas entidades para evitar
>    deadlocks. Cubrir individualmente las seis escrituras."

> "Garantizar que:
>
> - Las precondiciones relevantes se revaliden sobre datos actuales.
> - No exista una ventana entre validación y escritura que permita
>   sobrescribir una modificación concurrente incompatible.
> - Se utilice un mecanismo de bloqueo o control de concurrencia adecuado,
>   consistente con la arquitectura existente.
> - Se tenga en cuenta el identity map de SQLAlchemy al refrescar entidades.
> - Una aprobación obsoleta no produzca efectos de negocio.
> - Se mantengan las garantías de auditoría y rollback.
> - No se introduzcan deadlocks por un orden inconsistente de bloqueos."

Las seis escrituras (`cases.create`, `cases.update`, `cases.archive`, `cases.unarchive`,
`cases.ack`, `cases.start_evaluation`) revalidan sus precondiciones aprobadas bajo el mismo bloqueo
transaccional que protege la escritura, con el patrón de `conversations` (`with_for_update` +
`populate_existing` + `precondition_check` bajo lock). Antes de fijar el orden de bloqueos se
verifican todos los caminos existentes que toman esas entidades. Pruebas de integración con dos
sesiones independientes de PostgreSQL y sincronización determinista, sin limitarse a mocks.

Corrección posterior (18-12-2026, L10), concurrencia del responsable en `cases.update`:

> "1. Concurrencia del responsable en cases.update.
>
> current_case_responsible refresca User mediante populate_existing,
> pero no protege la fila frente a una desactivación o cambio de rol
> posterior a la validación y anterior a la escritura del caso.
>
> Investigar y reproducir con dos sesiones PostgreSQL independientes.
> Garantizar la consistencia de la elegibilidad durante la operación,
> verificando previamente el orden global de locks y posibles deadlocks."

La elegibilidad del responsable aprobado debe permanecer estable durante toda la operación de
`cases.update`: la fila `User` del responsable se bloquea y refresca (`FOR UPDATE` +
`populate_existing`) dentro de la misma transacción de la escritura, respetando el orden global de
locks verificado contra los demás caminos (incluida la baja/borrado de usuarios). Una desactivación
o cambio de rol posterior a la validación y anterior a la escritura no puede quedar aceptado; una
aprobación obsoleta no produce efectos.

### S2 — Idempotencia y replay de mensajería (H2)

> "2. H2: la reproducción actual demuestra el defecto mediante
>    redespacho directo de execute_tool, pero no demuestra todavía su
>    alcanzabilidad mediante resume_thread. Agregar una reproducción
>    end-to-end con interrupción realista, persistencia del estado del
>    hilo y recuperación mediante el mecanismo público. No fabricar
>    artificialmente un estado pending que el flujo real no produciría.
>    Corregir igualmente la idempotencia como defensa en profundidad."

> "Garantizar que:
>
> - Repetir una aprobación consumida no genere otro envío.
> - Redespachar la misma operación lógica no produzca un envío adicional
>   no autorizado.
> - Una operación fallida no se convierta silenciosamente en una nueva
>   autorización de retry.
> - Un retry intencional tenga su propia aprobación e identidad de operación.
> - Un replay devuelva el resultado registrado cuando corresponda.
> - Los estados SENT, FAILED, SENDING y UNKNOWN tengan semánticas explícitas.
> - Los escenarios de recuperación tras una interrupción sean seguros.
> - No se introduzcan reintentos automáticos ante resultados ambiguos
>   del proveedor."

Se documentan las garantías reales y sus límites (no se promete exactly-once frente a Meta si el
proveedor no lo ofrece).

Corrección posterior (18-12-2026, L10), replay de `conversations.retry_message` tras `SENT`:

> "2. Replay de conversations.retry_message tras SENT.
>
> El provider de contexto rechaza mensajes que ya no están FAILED
> antes de alcanzar la deduplicación del handler.
>
> Agregar una prueba mediante execute_tool con la misma aprobación
> consumida después de un retry exitoso.
>
> Debe devolver el resultado registrado sin llamadas adicionales al
> proveedor, sin nuevas auditorías ni incrementos de intentos.
>
> No debilitar la validación de nuevas operaciones, la identidad,
> los permisos ni las garantías de aprobación exacta."

El replay de una operación de `retry_message` ya registrada (mismo `operation_id` / audit
`message.retry_requested` y aprobación exacta consumida para el mismo actor, argumentos y scope)
devuelve el resultado registrado del mensaje sin llamar al proveedor, sin nuevas auditorías y sin
incrementar `delivery_attempts`, aun cuando el mensaje ya no esté en `FAILED`. Una operación nueva
(otra aprobación u `operation_id`) sobre un mensaje no elegible sigue rechazándose por la
validación de elegibilidad, y la identidad, permisos y validez exacta de la aprobación se mantienen.

Corrección posterior (18-12-2026, L15), interrupción entre la finalización de `deliver_message` y el
registro de `message.retry_outcome`:

> "Interrupción después de que deliver_message haya persistido el
> resultado, pero antes del commit de message.retry_outcome.
>
> Reproducir con inyección determinista de fallo y comprobar que:
>
> - No se genera un segundo envío.
> - No se atribuye a la operación original el resultado de un intento
>   posterior.
> - Si falta el resultado histórico, el sistema falla de forma
>   explícita y segura, sin reconstruirlo desde la fila mutable.
> - Evaluar si corresponde persistir el outcome atómicamente con
>   la finalización de la entrega.
>
> No introducir infraestructura adicional si no es necesaria."

El resultado registrado de cada operación de `retry_message` (`message.retry_outcome`) se persiste
en la **misma transacción** que finaliza la entrega del intento (`deliver_message` recibe
`on_finalized` y lo ejecuta dentro de la transacción que fija el resultado del intento: rechazo por
destinatario, SENT, FAILED o UNKNOWN); si la persistencia del outcome falla, la finalización se
revierte completa (la entrega no se persiste sin su resultado). Si una operación registrada no
tiene outcome válido (estado histórico o interrupción previa), el replay falla explícitamente con
`recorded retry outcome is missing; manual reconciliation required`, sin reconstruir desde la fila
mutable ni atribuirle un intento posterior, y sin proveedor ni audits/intentos nuevos.

### S3 — Consistencia transaccional del destinatario (H3)

> "3. H3: garantizar que una finalización corresponda al intento de
>    entrega que la originó. Una guarda basada exclusivamente en
>    SENDING no es suficiente si existe un intento posterior.
>    Evaluar reutilizar delivery_attempts como identificador de
>    generación antes de proponer cambios de esquema."

> "Garantizar que:
>
> - Un cambio de destinatario impida el envío.
> - La detección y persistencia del rechazo sean atómicas cuando corresponda.
> - Una finalización tardía no sobrescriba un estado más reciente.
> - El proveedor reciba exclusivamente el destinatario aprobado.
> - No se mantengan transacciones ni conexiones de base de datos abiertas
>   durante llamadas de red externas."

Pruebas de concurrencia y de interrupción entre etapas.

### S4 — Clasificación stale de aprobación en el endpoint real (unidad B)

> "4. Incorporar la clasificación incorrecta de elegibilidad
>    (ToolValidationError → HTTP 500) dentro de la unidad B.
>    Exigir una prueba de integración mediante el endpoint real
>    de aprobación y verificar 409, rollback y ausencia de efectos."

El supuesto defecto `ApprovalStaleError → HTTP 500` ya está corregido en
`app/panel/api/routes/chat.py:544-548` (verificado, no se modifica); el hueco real es el
`ToolValidationError` de elegibilidad que escapa de `approve_plan`. La prueba usa el endpoint real
de aprobación y verifica 409, rollback y ausencia de efectos.

### S5 — Contratos de respuesta MCP y validaciones de lectura (H4 + H5)

> "5. H4: mantenerlo como mejora preventiva. No introducir
>    complejidad innecesaria ni modificar el contrato público MCP."

> "### H4 — Truncamiento de respuestas MCP [MEDIA]
>
> ...
>
> Garantizar que:
>
> - Se respete siempre el presupuesto máximo de bytes.
> - Se conserven filas completas cuando sea posible.
> - No se pierdan metadatos relevantes de paginación y contexto.
> - El consumidor pueda distinguir una respuesta vacía de una truncada.
> - Los indicadores de truncamiento sean coherentes y veraces.
> - No se expongan campos adicionales ni información sensible.
> - Se preserve la compatibilidad del contrato MCP existente.
>
> No implementar un truncador recursivo genérico sin justificar que
> respeta la semántica de cada respuesta."

> "### H5 — Validación de fechas límite [BAJA]
>
> Revisar FailedMessagesArgs y conversations.failed_messages.
>
> La entrada date_to=9999-12-31 puede provocar un OverflowError al sumar
> un día para construir el límite superior exclusivo.
>
> Corregir la validación o el cálculo del intervalo y agregar pruebas de
> límites, incluyendo la zona horaria del negocio.
>
> Una entrada inválida debe producir un error de validación controlado,
> no una excepción interna."

### S6 — Advisories funcionales y cosméticos separados

> "6. Incluir los advisories funcionales. Dejar los cosméticos en
>    un commit independiente al final."

Funcionales: contradicciones de `assistant_plan.md` sobre escrituras y mensajería; omisión de
`policy.text_only` en `needs_conversation`; duplicación de la política de vencimiento de 24 horas;
clasificación incorrecta de precondiciones obsoletas frente a errores de elegibilidad (ya cubierta
en S4); descripciones incompletas de los efectos sobre `responsible_id`. Cosméticos (commit
independiente al final): desalineación `CASE_LIST_FIELDS` / `_case_list_row`; `CUSTOMER_MEMORY_READ_FIELDS`
sin usar; clasificación imprecisa de `WRITES` en los tests del Slice 6.

### S7 — Restricciones de alcance y registro de iniciativa posterior

> "7. Registrar como iniciativa posterior la revisión de las demás
>    escrituras aprobadas que actualmente no tienen providers de
>    precondiciones. No ampliar esta feature silenciosamente."

> "## 4. Restricciones de alcance
>
> - No agregar herramientas nuevas.
> - No habilitar escrituras por MCP.
> - Mantener el catálogo MCP cerrado de 21 lecturas.
> - No relajar permisos, aprobaciones ni políticas opt_in.
> - No cambiar silenciosamente los contratos del panel.
> - No modificar las decisiones de producto D1/D5 pendientes de
>   homologación del panel.
> - No introducir migraciones, dependencias o infraestructura adicional
>   sin demostrar su necesidad y discutirlas previamente.
> - No realizar envíos reales a Meta.
> - No operar contra producción.
> - No tocar worktrees ni cambios locales ajenos.
> - No hacer push, abrir PR ni mergear sin autorización explícita."

## Tasks

T0 | S1-S7 | abrir ficha con diagnóstico aprobado, specs verbatim y consentimiento de worktree | pendiente
T1 | S1 | unidad A: hardening de concurrencia en las seis escrituras de Casos + tests de dos sesiones | 3665aa970
T2 | S2, S3, S4 | unidad B: replay/resume de mensajería, generación de entrega del destinatario y clasificación stale 409 | d9e3053fd
T3 | S5 | unidad C: cap_payload preventivo para dicts anidados y validación de date_to | ca5b3f625
T4 | S6 | unidad D: advisories funcionales; cosméticos en commit independiente final | c0a8c8b6f, 2c4742a13
T5 | S7 | verify independiente, quick+shape+full, native review RDD y cierre | 730dea114, b16e9544d
T6 | S1 | corrección final: lock del User responsable en cases.update + reproducción dos sesiones | 5fb034cfc
T7 | S2 | corrección final: replay de conversations.retry_message tras SENT devuelve resultado registrado | 16dfac860
T8 | S2 | escenario de interrupción outcome atómico + falta de resultado histórico explícita | c3c518719

## Log

L1: Pedido del owner (17-12-2026) — aprobación del alcance de las unidades A–D con las precisiones
1–7 transcriptas verbatim en S1–S7, más las secciones "1. Investigación previa obligatoria",
"2. Hallazgos que debemos abordar" (H1–H5), "3. Revisar advisories pendientes", "5. Estrategia de
ejecución", "6. Criterios de aceptación" y "7. Primer entregable" del mensaje del owner. Diagnóstico
presentado y aprobado: H1 confirmado en las seis escrituras de Casos (sin lock ni revalidación bajo
lock; identity map obsoleto reproduce lost update en dos sesiones); H2 confirmado (replay/resume de
la aprobación consumida tras FAILED reenvía; verificado además que el POST duplicado de aprobación
normal no reenvía); H3 confirmado (detección y finalización en transacciones separadas; finalize
tardío pisa SENT); H4 mecanismo confirmado y alcance actual latente (cap_payload descarta todo
resultado dict >32 KiB y pierde metadatos; las 21 respuestas actuales están acotadas muy por debajo
de 32 KiB); H5 confirmado (`date_to=9999-12-31` devuelve error interno "date value out of range").
Advisory `ApprovalStaleError → 500` descartado: `app/panel/api/routes/chat.py:544-548` ya devuelve
409 en `165c056d3`; el hueco real es `ToolValidationError` de elegibilidad que escapa de
`approve_plan` hacia el endpoint (sin handler global). Advisories funcionales y cosméticos
clasificados en S6.

L2: Consentimiento de worktree (17-12-2026): "Sí: crear worktree y ejecutar hardenings A–D" —
worktree `../lumat-agent-odd-asistente-hardening`, rama `odd/asistente-hardening`, base `origin/main`
`165c056d31d2bcbe54d845d3f3302208beb5e80b`. Graph Check ejecutado en el worktree con el
graphify-out del baseline: `graphify query "cases archive unarchive ack start_evaluation update_case
lock"`, `graphify query "approval replay resume_thread deliver_message delivery_attempts"`,
`graphify query "cap_payload truncation failed_messages date_to"` → nodos `update_case()`,
`deliver_message()`, `resume_thread()`, `approval.py`, `registry.py`, `tests/integration`.

L3: Unidad A (H1/S1) implementada en `3665aa970`. `app/services/cases.py` suma `get_current_case`,
`lock_customer`, `lock_case` (con `populate_existing=True`) y `current_case_responsible` (refresca el
usuario antes de validar elegibilidad); los contratos públicos del panel no cambian. Los seis handlers
de escritura de Casos en `registry.py` declaran `execution_context`, toman los snapshots aprobados
(`_approved_case_snapshot`, `_approved_customer_snapshot`, `_approved_responsible_target`),
bloquean y refrescan antes de escribir, y rechazan stale con
`ToolValidationError("preconditions are no longer satisfied")` (o `approval preconditions are
required`) sin efectos. Orden de locks verificado contra `merge_customers` (Customers ordenados por
id → UPDATE Case): `cases.create` y `cases.start_evaluation` y `cases.update` que recalcula cliente
(estado resultante `cerrado`/`closed`) bloquean Customer → Case con `_locked_case_with_customer`
(rechaza caso movido por merge); `update` sin recálculo y `archive`/`unarchive`/`ack` bloquean sólo
Case (sin ciclo con merge). TDD: RED observado en
`tests/integration/test_assistant_cases_concurrency.py` (9 failed, todos `DID NOT RAISE
ToolValidationError` sobre las handlers base); GREEN `tests/integration/test_assistant_cases_concurrency.py`
+ `test_assistant_cases_writes_db.py` + `tests/unit/test_assistant_cases_writes.py`: 144 passed;
re-verificado por el padre en concurrency + unit: 108 passed; `bash scripts/test.sh quick` exit 0
(unit 2988 passed). Tests nuevos con dos sesiones PostgreSQL deterministas cubren las seis
escrituras, identity map obsoleto, target de responsable desactivado/cambiado, merge que mueve el
caso y archivado concurrente del cliente.

L4: Unidad B (H2/H3/S4) implementada en `d9e3053fd`. `retry_operator_message_outcome` informa si el
llamado creó el audit de retry (la firma pública `retry_operator_message` queda igual para el panel);
el handler del asistente en replay devuelve la proyección del mensaje registrado sin commit, envío ni
audit nuevo. `conversations.reply` mantiene las ramas seguras por estado sin doble proveedor. En
`app/services/send.py` el rechazo por destinatario cambiado fija `FAILED` + error + audit dentro de
la misma transacción y lock que detecta el mismatch (sin incrementar `delivery_attempts` ni llamar a
Meta), y toda finalización (`SENT`, `FAILED`, `UNKNOWN` y guardado de `meta_media_id`) queda cercada
por `(delivery_status == SENDING, delivery_attempts == attempt)` tomando lock de fila con
`populate_existing`. `approve_plan` convierte `ToolValidationError` de `execution_context_inputs` en
`ApprovalStaleError` cuando la aprobación ya tiene `execution_context` → HTTP 409 con rollback y sin
efectos. `agent/skills/assistant/tools.md` documenta estados explícitos, replay y límites (sin
promesa exactly-once frente a Meta). Tests nuevos:
`tests/integration/test_assistant_messaging_hardening.py` (14: replay de retry, interrupción realista
con estado persistido real `execution_status=running`, rechazo inmediato seguro vía GET público,
replay por `create_run_message` + GET público sin segundo envío, estados de reply, duplicado del
panel, rechazo atómico de destinatario, finalización tardía de intento viejo sobre SENT/FAILED/UNKNOWN/
SENDING, teléfono aprobado, propuesta) y `tests/functional/test_api_assistant_messaging_hardening.py`
(3 paramétricos por el endpoint real `/panel/api/chat/threads/{id}/approval`: 409, rollback, sin
efectos para estado/ventana/recipient). RED observado en base: 8/11 fallos en hardening (segundo
envío en replay e interrupciones; audit de mismatch sin lock; finalización tardía pisando estado
nuevo) y 3/3 HTTP 500 en endpoint. GREEN: 14 passed + 3 passed; suites de mensajería/panel/Slice 4:
81 passed; re-verificado por el padre (hardening integración+funcional + messaging db + conversation
writes): 51 passed; unit 2988 passed; `bash scripts/test.sh quick` exit 0. Nota de alcanzabilidad
honesta: la interrupción real deja `execution_status=running` (el claim se commitea en el mismo commit
del handler), el GET inmediato no reanuda, y el replay se alcanza cuando un mensaje nuevo real
(`create_run_message`, mismo camino que el POST público de mensajes) vuelve a dejar
`execution_status=pending` con `stage=executing`; el fix impide el segundo envío igualmente.

L5: Unidad C (H4/H5) implementada en `ca5b3f625`. `app/mcp/limits.py`: `cap_payload` mantiene
intacto el camino de result lista y suma manejo explícito por forma para los dicts conocidos con
colecciones de filas: `{fields, rows, ...}` (conversations.list/search, cases.list,
conversations.failed_messages) poda filas completas desde el final conservando `timezone`/`fields`/
`has_more` (marcándolo `True` si se dropearon filas) y agrega el mismo marcador top-level que el
camino lista (`truncated`, `byte_limit`, `original_bytes`, `returned`, `available`), devolviendo la
forma con `rows: []` + marcador si ninguna fila cabe (distinguible de respuesta vacía sin truncar);
`customers.operational_history` poda determinísticamente appointments y luego cases manteniendo
`has_more` por sección veraz y contadores totales. Otras formas dict conservan `_truncation_only`
(`result=None`, `returned=0`, note) como fallback seguro; sin truncador recursivo genérico y sin
campos extra en respuestas no truncadas. `FailedMessagesArgs` rechaza `date_to >= date.max` con
mensaje de validación controlado (`invalid arguments for conversations.failed_messages` vía
`execute_tool`/MCP), manteniendo válido `date_to=9999-12-30` y `date_from=9999-12-31` solo. RED
observado (6 failed: truncación dict devolvía `result=None`, faltaba marcador `available` en
zero-row/history, `date_to=9999-12-31` no fallaba validación en modelo/asistente/MCP); GREEN 12
focalizados; re-verificado por el padre en los 4 archivos: 99 passed. `bash scripts/test.sh quick`
exit 0 (unit 2990).

L6: Unidad D (advisories funcionales de S6) implementada en `c0a8c8b6f`. `agent/prompts/assistant_plan.md`
acota la regla de "no implicar envío" a escrituras de estado/asignación (`conversations.set_state`,
`conversations.assign`) y mantiene la regla de mensajería real para reply/retry; descripción de
`conversations.set_state` en `registry.py` y bullet en `agent/skills/assistant/tools.md` nombran
`responsible_id` (asignación al operador actuante en `human` si estaba sin asignar; limpieza en
`bot` sólo si era su propia asignación). `app/services/conversations.py`: `needs_conversation`
incluye `policy.text_only`; se extrajo `reply_window_rejection` compartido entre
`reply_eligibility_detail` y `retry_policy_rejection` conservando mensajes, normalización de zona y
límite exacto de 24 h. Tests nuevos/actualizados: `test_assistant_messaging_policy.py` (límites y
equivalencia del helper), `test_assistant_prompt_contract.py` (prompt no contradictorio),
`test_assistant_tool_descriptions.py` (registry y tools.md nombran `responsible_id`),
`test_assistant_messaging_hardening.py` (política sólo-texto rechaza IMAGE con 422 sin audit ni
efectos). RED 10 failed/28 passed; GREEN 38 new/changed y 77 en la suite focal; re-verificado por el
padre: 66 passed; unit 2999 passed; `bash scripts/test.sh quick` exit 0. Cosméticos siguen sin
tocarse en este commit.

L7: Cosméticos en commit independiente `2c4742a13` (S6): `CASE_LIST_COLUMN_SPECS` es la única
declaración de campos y extractores de `cases.list` (`CASE_LIST_FIELDS` derivado y `_case_list_row`
recorriendo los mismos extractores, sin cambio de salida); `_customer_memory_projection` construye su
dict desde `CUSTOMER_MEMORY_READ_FIELDS`; en `tests/integration/test_mcp_slice6_verifier_probe.py`
la constante `WRITES` se renombró a `EXCLUDED_NAMES` (comentario aclara que incluye
`customers.merge_preview` read-only fuera del catálogo) y el test a
`test_catalog_is_21_read_only_default_and_excluded_names_never_execute`. Re-verificado por el padre:
22 passed en read projections + slice 6 probe + slice2 reads db; `bash scripts/test.sh quick` exit 0.

L8: Verify independiente (gentle-ai-verify, task mxsaylru-8-7gdi, Risk: item 4 con item 2/3 en el
alcance, rango 165c056d3..24498b931): **PASS S1–S6** con probes propios (S1 9 checks incluyendo
orden SQL de locks y contención real; S2/S3 4 checks; S5 9 checks; S6 4 checks; baseline/candidate
sin cambios de contrato salvo la descripción de `conversations.set_state`; 372 passed en 18
archivos focales; quick exit 0 con 2999 unit; `shape 165c056d3` exit 3 por
`agent/prompts/assistant_plan.md` → full obligatoria, ejecutada por el padre). S7 quedó observado
únicamente porque la iniciativa posterior no estaba registrada en la ficha; **subsanado en este
mismo commit**: iniciativa posterior registrada (fuera de esta feature, sin cambios acá): revisión de
las demás escrituras aprobadas que actualmente no tienen providers de precondiciones
(`customers.create/update/set_state/archive/unarchive/merge`, `kb.propose_document`,
`settings.update/revert`, `project.create/rename/archive/merge`, `automation.create_rule`). Probes
durables entregados por el verify incorporados como
`tests/integration/test_assistant_hardening_verifier_probes.py` (S1/S2/S3/S5).

L9: Cierre (17-12-2026). Re-chequeo del verify independiente: **S7 MET** (L8 registra la iniciativa
posterior; delta posterior a 24498b931 sólo docs + archivo de probes; probes 3 passed exit 0; S1–S6
sin afectación). Native review RDD lineage `review-8c6782ee75657bba`, lentes en orden canónico
risk/readability/reliability/resilience, tier high por escalación item 4, baseRef explícito
`165c056d31d2bcbe54d845d3f3302208beb5e80b`, committedOnly: **aprobada y `acknowledge-approved`**
(authority burned; target_identity
`sha256:d62e1e7ff4dab62c1b138483cbbc3d8d81a0162db0aac63ff196755f8964a4a9`, consumed_revision
`sha256:86411ae07e801c7bb1fbe563064642594394d459ce651599ebb8e1cdad5b9549`, burn_evidence
`gentle-ai.review-acknowledged/v1`). El primer START rebotó con `lens_context_budget_exceeded` porque
el `requestContextPath` (esta ficha) excedía el presupuesto de contexto de lentes; el proveedor
indicó reintentar sin `--request-context` (sin autoridad creada) y el reintento sin ese archivo
aprobó. Advisory findings informacionales (no bloquean ni reabren): R2-001 (el predicado
`{"cerrado","closed"}` de `_update_case_recalculates_customer` duplica la regla del servicio de
Casos y controla el orden de locks; convendría predicado canónico compartido); R2-002 (la guarda de
generación de entrega se repite en tres caminos de finalización de `send.py`; convendría helper
nombrado); R3-001 (el reviewer afirma que el test de replay UNKNOWN no puede pasar porque el replay
retornaría antes del guard de estado; refutado por ejecución: la validación del provider ocurre en
`execute_tool` antes del handler y el test pasa en las corridas focales y la full). Suite full sobre
el árbol de la rama: **5937 passed in 927.54s (0:15:27), EXIT=0** (log `/tmp/hardening_full.log`).
`bash scripts/test.sh shape 165c056d3` exit 3 (superficie `agent/prompts/assistant_plan.md`). Commits
de la rama (base 165c056d3): 1295ea02a (ficha), 3665aa970 (unidad A), 663cce110 (docs), d9e3053fd
(unidad B), 527c66d46 (docs), ca5b3f625 (unidad C), 1d0562859 (docs), c0a8c8b6f (unidad D),
331eab56f (docs), 2c4742a13 (cosméticos), 24498b931 (docs), 730dea114 (probes del verify + registro
L8) y este commit de cierre. `origin/main` avanzó durante la feature a `1c5efe228` (PR #984 ajeno,
`automatizaciones-templates`); la rama sigue basada en `165c056d3` y no se integró. Riesgos
residuales documentados: la interrupción real deja `execution_status=running` y el replay se alcanza
vía `create_run_message` + GET público; no hay promesa exactly-once frente a Meta (SENDING/UNKNOWN
quedan para reconciliación manual); las demás escrituras aprobadas sin providers de precondiciones
quedan como iniciativa posterior registrada en L8. Sin push, PR ni merge: requieren autorización
explícita del owner; antes de abrir PR hay que integrar `origin/main` en la rama y correr `shape` y
`full` sobre el árbol combinado.

L10: Pedido del owner (18-12-2026) — última ronda de correcciones sobre la misma rama
`odd/asistente-hardening`, antes de publicar: "Antes de publicar, realizá una última ronda de
correcciones sobre la misma rama odd/asistente-hardening." Dos posibles brechas de una revisión
independiente: (1) `current_case_responsible` refresca `User` con `populate_existing` pero no
protege la fila frente a desactivación/cambio de rol posterior a la validación y anterior a la
escritura del caso; investigar y reproducir con dos sesiones PostgreSQL independientes, garantizar
consistencia de elegibilidad durante la operación verificando orden global de locks y deadlocks;
(2) replay de `conversations.retry_message` tras `SENT`: el provider de contexto rechaza mensajes
que ya no están `FAILED` antes de la deduplicación del handler; agregar prueba mediante
`execute_tool` con la misma aprobación consumida después de un retry exitoso que devuelva el
resultado registrado sin llamadas adicionales al proveedor, sin nuevas auditorías ni incrementos de
intentos, sin debilitar validación de nuevas operaciones, identidad, permisos ni garantías de
aprobación exacta. Para ambos: confirmar/descartar con evidencia reproducible, RED→GREEN, actualizar
ficha, verificación independiente y native review aplicable; integrar `origin/main` antes de la
verificación final cuando esté autorizado y correr `full` sobre el árbol combinado; no ampliar
alcance ni incorporar herramientas; no hacer push, PR ni merge todavía.

L11: Hallazgo 1 (concurrencia del responsable en `cases.update`) **confirmado** y corregido en
`5fb034cfc`. `app/services/cases.py` `current_case_responsible` agrega `.with_for_update()` al
refresco del `User` aprobado (junto con `populate_existing`), sosteniendo el lock hasta el commit de
la escritura del caso; solo lo usa el handler de escritura del asistente (la captura de contexto de
propuesta/aprobación sigue read-only vía `validate_case_responsible`/`eligible_responsible_user`).
Orden global de locks verificado y documentado: Customer → Case → User (consistente con
`merge_customers` Customer→Case, `delete_user` que actualiza filas Case/Conversation y luego borra
User al flush, y los endpoints de usuario que solo tocan User; ningún camino bloquea User antes de
Case). RED observado con dos sesiones PostgreSQL deterministas (pausa `before_flush` en A +
observación `pg_stat_activity`/`wait_event_type='Lock'` en B): antes del fix las carreras de
desactivación/cambio de username/cambio de rol completaban la transacción B antes del commit del
caso (`completed` en vez de `blocked`) y el test de orden de locks veía solo `['cases']`; GREEN tras
el fix: 149 passed en concurrency + cases writes DB + unit cases; re-verificado por el padre: 149
passed; `bash scripts/test.sh quick` exit 0. Tests nuevos: carreras de desactivación/username/rol
serializadas por el lock del User, rechazo previo de cambio de rol sin efectos, y captura filtrada
de SQL con orden `['cases','users']` y `['customers','cases','users']`.

L12: Hallazgo 2 (replay de `conversations.retry_message` tras `SENT`) **confirmado** y corregido en
`16dfac860`. `registry.py` agrega `_recorded_retry_message_replay`, acotado a
`conversations.retry_message` y evaluado en `execute_tool` después de validar argumentos,
rol/whitelist/costo/owner y resolver el actor, y antes de capturar el contexto del provider. Solo
actúa si la aprobación es exacta y consumida (`validate_execution` sin contexto actual: status,
expiración, digests de argumentos/contexto, tool/arguments/operation_id), el actor y scope
aprobados coinciden con los actuales, existe un audit `message.retry_requested` para el mismo
`operation_id` y `conversation_id`, y el mensaje existe, pertenece a la conversación y es outbound;
entonces devuelve la proyección almacenada con el mismo envelope que un handler. Devuelve sin
llamada al proveedor, sin audit nuevo y sin incrementar `delivery_attempts`, para cualquier estado
registrado (SENT/UNKNOWN/SENDING/FAILED). Si algo no coincide cae al camino normal: una operación
nueva sobre un mensaje SENT/UNKNOWN sigue rechazada por el provider (`only failed outbound messages
can be retried`), y aprobaciones pendientes/vencidas/de otro actor/scope/argumentos/mensaje no toman
el atajo. RED observado: 2 failed (SENT y UNKNOWN devolvían `only failed outbound messages can be
retried`); GREEN 4 passed focalizados; suite focal amplia (hardening + messaging db + verifier
probes + hardening verifier probes + api conversations): 84 passed en el worker; re-verificado por el
padre (sin conversation writes db): 61 passed; `bash scripts/test.sh quick` exit 0. Tests
actualizados/nuevos: replay SENT vía `execute_tool` con la misma aprobación consumida devuelve
proyección igual a la registrada (misma sesión y sesión nueva), 1 llamada al proveedor en total, 1
audit de retry, 1 de delivery_sent, attempts=1; replay UNKNOWN devuelve proyección registrada;
nueva aprobación sobre SENT rechazada; y rechazos de replay con aprobación pendiente/vencida, otro
actor/scope/argumentos, otro mensaje/conversación sin efectos.

L13: Native review RDD de la ronda de correcciones (lineage `review-e0a4bf4ac878375c`, lentes
risk/readability/reliability/resilience, baseRef `730dea1148de4e746262455a5d5e7d5d66840fb0`, tier
high por escalación item 4): `correction_required` con hallazgo CRITICAL confirmado **R4-001**:
`_recorded_retry_message_replay` devolvía la proyección de la fila `Message` viva en vez del
resultado registrado de la operación; si una aprobación posterior B reintentaba el mismo mensaje y
lo dejaba SENT/attempts=2, el replay de la aprobación A devolvía SENT/attempts=2 en lugar de su
FAILED/attempts=1 registrado. Plan de corrección capturado con `correction_lines=170`. Corrección:
el handler `_retry_conversation_message_tool` registra durablemente el resultado de la operación en
un audit `message.retry_outcome` (mismo `request_id`, `conversation_id` y `result` acotado; sin
cambio de esquema) en su propia transacción corta tras finalizar `deliver_message`;
`_recorded_retry_message_replay` exige el `retry_requested` y el `retry_outcome` de ese mismo
`operation_id` y devuelve el `result` almacenado reconstruido en el orden de contrato
`MESSAGE_WRITE_FIELDS` (sin leer campos mutables de la fila viva). Test de regresión nuevo: retry A
falla (FAILED/attempts=1), aprobación B posterior envía (SENT/attempts=2), replay de A devuelve
exactamente el resultado grabado de A (FAILED/attempts=1) sin llamadas extra al proveedor ni
audits/intentos nuevos, con 2 `retry_outcome` y la fila viva en SENT/attempts=2.

L14: Cierre de la ronda final de correcciones (18-12-2026). La native review del delta
`730dea114..HEAD` (`review-e0a4bf4ac878375c`, baseRef `730dea1148de4e746262455a5d5e7d5d66840fb0`,
lentes risk/readability/reliability/resilience, tier high por escalación item 4) aprobó la
corrección R4-001 previa validación dirigida: el plan de corrección 170 líneas se aplicó en
`e00bcf6b8` (diff 169 líneas), el validador dirigido (forecast `transport=pi_host_relay`,
`model_runs=1`, `roles=[review-validator]`) devolvió `approved` y `acknowledge-approved` quemó la
autoridad (`target_identity sha256:96517ecd5616c337c9118e4778b710940a24e35a2e16461152ae36c9c0723e1f`,
`consumed_revision sha256:56b449c676e41470028ac43434d70a330d98a77dc7bc544c419a2dac3ee75709`,
`burn_evidence gentle-ai.review-acknowledged/v1`). La corrida previa de review sobre el rango
completo `165c056d3..HEAD` había rebotado en preflight con `lens_context_budget_exceeded` (sin
autoridad creada); la review de la ronda final se hizo como candidato encadenado delta
`730dea114..HEAD`, cubriendo el recibo previo `review-8c6782ee75657bba` el rango anterior. Verify
independiente de la corrección R4-001: **PASS** (red reproducida en el padre `16dfac860` y en el
baseline; candidato confirma replay A = FAILED/attempts=1 exacto aunque B deje la fila
SENT/attempts=2, replay B = SENT/attempts=2, sin proveedor/audits/intentos extra, field order
exacto; nuevas aprobaciones sobre SENT/UNKNOWN rechazadas; aprobaciones pendientes/vencidas/ajenas/
scope/args/mismatch rechazadas sin efectos; 62 passed focales; `bash scripts/test.sh quick` exit 0,
2999 unit). Suite `full` final sobre el árbol de la rama (código en `e00bcf6b8`): **5945 passed in
870.86s (0:14:30), EXIT=0** (log `/tmp/hardening_full_final.log`). Advisories informacionales del
validador (no bloquean ni reabren): R2-001 (el helper de replay se documenta/nombra como resultado
registrado pero releía la fila viva; atendido por el almacenamiento de `retry_outcome`), R2-002
(`_for_update_tables` tiene una rama de matching `UPDATE` inalcanzable porque sólo captura SQL con
`for update`; nota cosmética de test), R3-001 (el replay no devolvía el resultado registrado de la
operación; atendido por `retry_outcome`). Commits de la ronda final en `odd/asistente-hardening`
(base `165c056d3`): `5fb034cfc` (lock User responsable), `16dfac860` (replay `retry_message`),
`ae50e0eac` (docs), `e00bcf6b8` (R4-001 resultado registrado) y este commit de cierre. `origin/main`
sigue en `1c5efe228` (PR #984 ajeno) sin integrar: no hay merge autorizado todavía. Sin push, PR ni
merge; antes de publicar, el owner debe autorizar la integración de `origin/main` en la rama y
correr `shape` + `full` sobre el árbol combinado.

L15: Pedido del owner (18-12-2026): verificar escenario de interrupción después de que
`deliver_message` haya persistido el resultado pero antes del commit de `message.retry_outcome`;
reproducir con inyección determinista y comprobar: no segundo envío; no atribuir a la operación
original el resultado de un intento posterior; si falta el resultado histórico fallar de forma
explícita y segura sin reconstruir desde la fila mutable; evaluar persistir el outcome atómicamente
con la finalización de la entrega; sin infraestructura adicional innecesaria. Luego integrar la
versión actual de `origin/main` en la rama, ejecutar gates sobre el árbol combinado y presentar el
resultado final antes de publicar; no push, PR ni merge a main todavía. Confirmado en RED (tests
nuevos en `tests/integration/test_assistant_messaging_hardening.py`): con outcome ausente y un
intento posterior fallido, el replay devolvía la proyección viva del intento B (atribución); y al
inyectar fallo del `message.retry_outcome` tras `deliver_message`, la finalización SENT quedaba
persistida sin outcome (no atómica). Decisión: persistir el outcome atómicamente con la
finalización (callback `on_finalized` dentro de la misma transacción de `deliver_message`; sin
esquema ni infraestructura nueva) y fallar explícitamente si falta el resultado histórico.

L16: Verify independiente del escenario L15 (Risk item 2 + item 4): **PASS S2/L15**. Confirmó el
callback `on_finalized` dentro de las tres transacciones de finalización (`send.py`: rechazo por
destinatario FAILED, SENT, FAILED/UNKNOWN con fence), rollback completo ante falla del callback
(fila SENDING/attempts=1 sin audits de entrega ni outcome; 7 probes propios: 7 passed candidato, 7
failed baseline), rechazo explícito de outcome ausente/malformado antes del provider/handler (sin
atribución de intento posterior), handler `not created` explícito y sin reenvío; 92 passed focales +
quick exit 0. Probes durables del verify incorporados a
`tests/integration/test_assistant_messaging_hardening.py` (finalization rollback FAILED/UNKNOWN,
outcome malformado, handler duplicate, mismatch rollback) en `888a59112`; re-verificado por el
padre: 25 passed en el archivo. Advisories no bloqueantes: la validación del audit sólo comprueba
forma y campos exactos (no tipos; requeriría edición admin corrupta), y en no-ops tempranos de
`deliver_message` el handler devuelve la proyección viva sin outcome (un replay posterior falla
explícito).

L17: Native review RDD del delta `e00bcf6b8..HEAD` (lineage `review-edd8cedd93e9b480`, lentes
risk/readability/reliability/resilience, tier high por escalación item 2): `correction_required` con
dos CRITICAL confirmados **R1-001** y **R3-001** — `on_finalized` no se invocaba en los retornos
no-op tempranos de `deliver_message` (SENT/SENDING/UNKNOWN ya finalizados por otra operación, rama
media stale y retorno final tras fence): el handler devolvía éxito sin registrar
`message.retry_outcome` y el replay posterior fallaba por outcome ausente en carreras de dos
aprobaciones. Plan capturado `correction_lines=190`; corregido en `11ff8a171` con `notify_finalized`
idempotente que invoca el callback exactamente una vez dentro de la transacción de cada retorno
no-op/terminación (incluidos early SENT/SENDING/UNKNOWN, media stale y retorno final) además de las
finalizaciones ya cubiertas; si el callback falla, la transacción se revierte y el error se
propaga. Tests nuevos: carrera determinista de dos aprobaciones (B bloqueada antes de su
`deliver_message`, A finaliza SENT, B toma no-op SENT y registra su outcome: 1 sola llamada al
proveedor, 2 outcomes, replays A/B devuelven lo registrado sin fallo de outcome ausente) y callback
en retornos no-op SENT/SENDING/UNKNOWN con rollback ante falla. Diff de corrección 157 líneas de
código/tests + esta ficha (≤190). Advisories no bloqueantes del review: R2-001 (callback opcional
ocultaba omisión en no-op; atendido por `notify_finalized`), R2-002 (mensaje de error para outcome
malformado dice `missing`; cosmético), R2-003 (prefijo `test_verifier_` en probes; cosmético),
R4-001 (si el callback falla tras aceptación de Meta se pierde el SENT/WAMID y se requiere
reconciliación; documentado en `send.py` y tools.md; transacción atómica deliberada).

L18: Verify independiente del fix R1-001/R3-001 sobre el árbol combinado (`b08629e2b` merge de
`origin/main` 1bf957a9a): 101 passed focales + quick exit 0 (3005 unit); **S2/L15/L17 PARCIAL**:
R1-001/R3-001 resueltos (carrera de dos aprobaciones determinista, replays A/B registrados, 1 envío,
2 outcomes; callbacks en no-ops SENT/SENDING/UNKNOWN; fence final; rollback atómico), pero la rama
media stale invocaba `notify_finalized` dentro del `try` externo: una excepción del callback era
capturada por `except Exception`, finalizaba UNKNOWN falsamente y el retorno final volvía a invocar
el callback (2 invocaciones, log engañoso). Corregido en `f11f3feef` (señal interna
`_DeliveryAttemptSuperseded` lanzada desde el `try` y manejada en un `except` propio fuera del
manejador de errores del proveedor, con callback único y propagación de la excepción). Tests nuevos
en `tests/integration/test_assistant_messaging_hardening.py`: early no-op SENT/SENDING/UNKNOWN,
retorno final tras fence, media stale exitoso y falla de callback media stale (RED confirmado: 2
invocaciones; GREEN 35 passed en el archivo).

L19: Cierre provisional de la iniciativa (18-12-2026), rama `odd/asistente-hardening` (base
`165c056d3`). Re-verificación independiente del fix media-stale (`f11f3feef`, task
mxt1t0ls-g-k25d): **PASS** — 17 probes independientes (baseline falla con callback duplicado y log
falso; candidato 17 passed), 107 passed focales, quick exit 0 (3005 unit). Probes durables agregados
en `ae9196878` (39 passed en el archivo; también probes de finalización sent/failed/unknown).
Native review RDD del delta post-merge (`review-d6519e0baf3b5e87`, baseRef `b08629e2b`, 3 archivos,
213 líneas, lentes risk/readability/reliability/resilience, escalación item 2): **aprobada y
`acknowledge-approved`** (authority burned; target_identity
`sha256:b9867a371047f5187e67b3e60ff57e2c7265683ce98fca39ce293c6cff7d3a8d`, consumed_revision
`sha256:1bcd7091676871ab2a03bafd2ead7e53916c5a37b0ceb2c5f5138c8281502a8e`, burn_evidence
`gentle-ai.review-acknowledged/v1`; forecast `pi_host_relay`, model_runs 4, lentes
[review-risk, review-resilience, review-readability, review-reliability]). Advisories informacionales
(no bloquean ni reabren): R2-001 (el `except` de `_DeliveryAttemptSuperseded` no explica en código la
invariante de mantener la finalización fuera del try; vive en la ficha); R2-002 (nombre/contrato
amplio del fixture `_seed_media_attempt`); R2-003 (test de falla media-stale con log/audit duplica
en parte el test anterior). `origin/main` se integró dos veces durante el cierre: primero `1bf957a9a`
(PR #985) en merge `b08629e2b`, y luego `38b745577` (PR #986) en merge limpio `f2523f26d` (HEAD de
código final; `origin/main` actual `38b745577`). Gates sobre el árbol combinado definitivo:
`bash scripts/test.sh shape origin/main` exit 3 (superficie `agent/prompts/assistant_plan.md`) →
`full` obligatoria; primera corrida combinada (con `1bf957a9a`): 6033 passed in 961.58s exit 0; `full`
final sobre el árbol combinado con `38b745577`: **6042 passed in 891.96s (0:14:51), EXIT=0** (log
`/tmp/hardening_full_combined_final2.log`). Sin push, PR ni merge a main: pendiente autorización
explícita del owner para publicar.

L20: Autorización de push/PR (owner): "Autorizo el push de odd/asistente-hardening y la creación
del PR contra main, utilizando la sesión autenticada de GitHub para Stefan-migo/lumat-agent. Sin
labels y sin merge. Antes del merge, verificar puntualmente si la respuesta inicial de
retry_message puede diferir de su outcome registrado cuando otro intento autorizado modifica el
mensaje entre la finalización y la relectura final de deliver_message. Si se confirma, devolver la
misma proyección capturada durante la finalización y agregar una prueba de regresión determinista.
No ampliar el alcance ni iniciar otra auditoría general. Esperar los checks obligatorios del PR y
presentarme el resultado antes de solicitar autorización para mergear." Verificación puntual
**confirmada en RED** (`tests/integration/test_assistant_messaging_hardening.py` nuevo test
determinista con dos aprobaciones y pausa `after_commit` tras la finalización de A): A falla
(FAILED/attempts=1), B reintenta autorizado y deja la fila en SENT/attempts=2 antes de la relectura
final de `deliver_message`; la respuesta inicial de A devolvía `sent`/attempts=2 (fila viva) mientras
su outcome registrado era `failed`/attempts=1. Corregido en `d7a3accac`: `deliver_message` conserva
la fila finalizada (snapshot de la transacción de finalización) y la devuelve en lugar de releer la
fila viva cuando hubo finalización propia; para el caso sin finalización/fence saltado mantiene la
relectura final con callback único. Así la respuesta inicial de `retry_message` coincide exactamente
con el outcome registrado; el replay A devuelve `failed`/attempts=1 y la fila viva queda
SENT/attempts=2. Pruebas: 40 passed en hardening; 115 passed en la suite focal de mensajería/panel/
conversaciones; `bash scripts/test.sh quick` exit 0. Sin cambio de esquema ni ampliación de alcance.