# panel-live-progress-lock

El turno del panel muere a los ~180 s cuando un tool de artefacto deja lockeada la fila del hilo y
`publish_live` —que corre entre nodos, en su propia sesión— se queda esperando ese mismo lock: el
turno queda `idle in transaction` y PostgreSQL le corta la conexión. Riesgo: alto por alcance
compartido (el turno lo usan todos los hilos del panel y toca el camino de fallo) sin migraciones.

## Specs

**S1 — El progreso en vivo nunca espera el lock del propio turno.**
`publish_live` es best-effort por contrato ("Best-effort short transaction for progress visible to SSE
clients") y no puede bloquearse detrás del lock que el turno sostiene sobre `internal_chat_threads`.
Toma la fila con `nowait`; si el lock no está disponible, no publica y vuelve sin loguear traceback. La
publicación normal (lock libre) no cambia: el estado `live` se sigue actualizando. Caso medido en
producción: `artifact.save` toma `SELECT … FOR UPDATE` en `assistant_artifacts.save_or_append`
(`services/assistant_artifacts.py:196`) dentro de la transacción del turno, y `on_stage` llama a
`publish_live` antes de que ese borde commitee.

**S2 — El fallo registra la causa real, no el enmascarado.**
El texto que ve el operador no cambia: el mensaje queda `failed` con
`"El agente no pudo procesar este mensaje. Reinténtalo."` y el panel muestra
`"El stream del asistente falló; la ejecución es recuperable."`. Lo que cambia es el diagnóstico
guardado: cuando la sesión del turno quedó en `PendingRollbackError`, el camino de fallo hace
`rollback` primero y escribe el desenlace en una transacción viva, de modo que
`internal_chat.run_failed` y `assistant_state.live.reason` nombran la causa raíz
(`IdleInTransactionSessionTimeout: terminating connection due to idle-in-transaction timeout`) en vez de
`PendingRollbackError: [details redacted]`. El `run_id` y la redacción del texto del operador se
mantienen.

**S3 — El próximo atasco se atribuye solo.**
Todo despacho de tool deja una fila `audit_log(action="internal_chat.execution_started")` con `run_id`,
`tool` y `arguments_sha256` **antes** de ejecutar, no sólo los marcados `external_io`: en producción no
hay una sola fila de esas en 7 días, y por eso el turno que colgó el 2026-11-28 no se pudo atribuir.
Además, la espera **entre** nodos deja de ser invisible: `run_assistant` mide cada super-step (nodo más
`on_stage`) y loguea `Slow assistant step …` por encima del umbral, que es exactamente el hueco donde
ocurrió esta espera — ningún nodo tardó más de 30 s y el turno igual murió a los 180 s.

**S4 — Sin regresión en los caminos que ya funcionan.**
El turno que reanuda una escritura aprobada sigue sin liberar la transacción
(`test_resume_path_never_commits_or_publishes_mid_execution` pasa sin cambios); los tools marcados
`external_io` siguen liberando antes de despachar y conservan su fila `execution_started` propia; los
tests que fijaban el contrato anterior (fila `execution_started` sólo para `external_io`) se actualizan
en este cambio porque S3 los reemplaza a propósito; `quick` y `full` pasan.

## Tasks

| ID | Spec | Route | Commit |
| --- | --- | --- | --- |
| T1 | S1 | test · `tests/integration/test_assistant_live_progress.py` (RED) | `745c827c2` |
| T2 | S1 | backend · `publish_live` con `nowait` + skip | `745c827c2` |
| T3 | S2 | test · `tests/unit/test_agent_chat_failure_reason.py` + `tests/integration/test_assistant_failure_recording.py` (RED) | `745c827c2` |
| T4 | S2 | backend · rollback del turno fallido + causa raíz en `_failed_run_reason` | `745c827c2` |
| T5 | S3 | test + backend · `execution_started` por tool + `Slow assistant step` | `4d41995bb` |
| T6 | S4 | verificación · focused + `quick` + `full`, tests del contrato anterior actualizados | sin commit propio (evidencia en L4-L6) |

## Log

**L1 — pedido del owner (2026-11-28), verbatim:**

> hey chat despues del ultimo deploy en el asistente lumat cuando intenta utilizar las herramientas que aun no se han testeado sigue con errores. puedes entrar al vps y revisar la ultima conversacion del proyecto test del agente. ahi muestra que vuelve a falla el stream: "El stream del asistente falló; la ejecución es recuperable."

**L2 — autorización del owner (2026-11-28), verbatim:** "si procede" — sobre el plan S1-S4
(`publish_live` sin esperar el lock del turno, causa real en el registro del fallo, atribución de todo
tool y de la espera entre nodos, verificación sin regresión).

**L3 — diagnóstico medido (2026-11-28, read-only sobre producción `v2026.11.23` = `3f3ed64a`).**
- Hilo 66 (`test-del-agente`), mensajes 336 y 337 ("Si continúa"): 13:31:56 → 13:35:04 (188 s) y
  21:38:44 → 21:41:51 (187 s). Las dos filas `internal_chat.run_failed` con
  `"PendingRollbackError: [details redacted]"`; mensajes 330 y 333 (hilos 64 y 65, 2026-11-24/27) con la
  misma firma: cuatro turnos muertos, todos ~180-192 s.
- `docker logs lumat-db-1`: `FATAL: terminating connection due to idle-in-transaction timeout` a las
  21:41:51.651; el commit del turno falla a las 21:41:51.719 (68 ms después).
- `psql: show idle_in_transaction_session_timeout` → `3min` (`source = database`), de la migración
  `070_session_safety.sql`.
- Traza: `graph.py:115 wrapped` → `db.py:60 release_transaction` → `commit` → flush →
  `INSERT INTO audit_log (… action='internal_chat.execution' …)` → `PendingRollbackError`; LangGraph
  reporta `During task with name 'tool_loop_head'`.
- `grep -c "Slow assistant node"` en 72 h → **0**, con umbral 30 s: la espera no ocurrió dentro de un
  nodo, ocurrió en `on_stage` entre nodos.
- `audit_log` en 7 días: **0** filas `internal_chat.execution_started` (sólo se escriben para
  `external_io`, y los 5 tools marcados no corrieron).
- La fila pendiente del flush fallido tenía `after` con repr de 182 caracteres =
  `169 + len(tool)` sin claves auditables ⇒ tool de 13 caracteres: `artifact.save`.
- `assistant_artifacts` en 3 días: **0** filas ⇒ el artefacto se escribió y se rollbackeó con el turno.
- Mecanismo: `artifact.save` → `save_or_append` toma `SELECT … FOR UPDATE` sobre el hilo y no commitea
  hasta el borde del nodo siguiente; `on_stage` → `_publish_stage_or_stop` → `publish_live` abre otra
  sesión y actualiza `internal_chat_threads.assistant_state` (misma fila) ⇒ espera al turno; el turno
  queda `idle in transaction` ⇒ el guard lo mata a los 180 s.
- El fix desplegado en `v2026.11.23` (`82ecd5ca7`, `7ebaacd57`, `7157477cf`, `odd/tasks/panel-turn-tool-transaction.md`)
  cubre I/O externo: no cubre este orden de locks.
- Grafo consultado (Graph Check): nodos `publish_live()` (`app/services/agent_chat.py:383`),
  `_run_agent_turn_session()` (`:408`), `_publish_stage_or_stop()` (`:570`), `run_agent_turn()` (`:582`),
  `_now_iso()` (`:87`); `graphify path save_or_append → publish_live` no encuentra arista dirigida, que
  es el punto: el acoplamiento es el lock de la fila, no una llamada.

**L4 — RED medido por el orquestador, revirtiendo sólo la implementación (`git stash push -- <archivo>`
y `stash pop` para restaurar), porque los writers no pudieron correr tests hasta tener el entorno del
worktree.**
- S1: `bash scripts/test.sh db tests/integration/test_assistant_live_progress.py
  tests/integration/test_assistant_failure_recording.py` → `DB_EXIT=1`.
- S2: unit → `assert 'OperationalE...ils redacted]' == 'IdleInTransa...ction timeout'`; integración → el
  `UPDATE internal_chat_messages` del camino de fallo muere con `PendingRollbackError …
  (psycopg.errors.InFailedSqlTransaction) current transaction is aborted`, que es la firma medida en
  producción.
- S3a: `assert ['handler', '…execution'] == ['internal_ch…execution_started', …]` → sin fila de arranque.
- S3b: `assert 0 == 1` sobre las líneas `Slow assistant step`.

**L5 — regresión encontrada por el `full` y corregida dentro del mismo trabajo.** El primer `full` con el
fix de S2 falló en `tests/integration/test_assistant_chat.py::test_stream_disconnect_keeps_known_usage_and_failed_request`:
desaparecía `:response` de `cost_calls`, porque un `rollback` incondicional tira el uso ya medido del
turno cuando el fallo es del proveedor y la sesión está sana. `session.is_active` no alcanza (un error
crudo de `execute()` aborta la transacción del servidor sin marcar la sesión, que es justo el caso del
test de S2), así que el predicado final es `isinstance(exc, SQLAlchemyError) or not session.is_active`.

**L6 — verificación (comandos reales, en el worktree).**
- `bash scripts/test.sh db tests/integration/test_assistant_failure_recording.py tests/integration/test_assistant_live_progress.py tests/integration/test_assistant_tool_transaction.py tests/integration/test_assistant_harness_guardrails.py "tests/integration/test_assistant_chat.py::test_stream_disconnect_keeps_known_usage_and_failed_request"` → 35 passed.
- `bash scripts/test.sh unit` → passed.
- `bash scripts/test.sh quick` → passed.
- `bash scripts/test.sh shape` → exit 0 (ninguna superficie de forma tocada).
- `bash scripts/test.sh full` → exit 0, cero `FAILED`/`ERROR`, con `full` obligatorio por ser cierre de
  feature.
- `bash scripts/test.sh db tests/functional/test_seed_dev.py` → **timeout a los 120 s con la caché del
  embedder fría en el worktree recién provisionado** (123 s) y **pasa en 13 s con la caché tibia**, con y
  sin los cambios del feature: es entorno, no regresión. Queda anotado porque un checkout limpio paga lo
  mismo.

**L7 — frontera de entrega.** El feature cerró en los dos commits de código (`745c827c2`, `4d41995bb`)
más el commit de este documento, **412 líneas autoradas** sobre `origin/main` en 11 archivos: el harness marca el límite de ~400 al
cerrarlo, así que cualquier trabajo adicional sobre este camino va en su propio slice y PR. Nada se
pusheó: push, PR y deploy son decisión del owner, y el deploy además tiene que correr con la base en
`3min` de guard para que el efecto sea observable en producción. Los cuatro turnos muertos del hilo 66
siguen en `failed` y son recuperables desde el panel después del deploy.
