# Asistente — Providers de precondiciones para las escrituras aprobadas sin provider

Lleva las 14 escrituras aprobadas del asistente que hoy no tienen provider de precondiciones
(`customers.*`, `kb.propose_document`, `settings.update/revert`, `project.*`,
`automation.create_rule`) al mismo contrato de contexto de ejecución que ya tienen `cases.*` y
`conversations.*`: snapshot de precondiciones al emitir la aprobación, rechazo stale antes de
consumir y revalidación bajo lock en el handler, sin funcionalidades nuevas ni cambios de contrato
público. Base `origin/main` `8160f5801` (merge de PR #987).

## Specs

### S0 — Contrato común de providers (paridad con `cases.*` y `conversations.*`)

Contrato MUST vigente en `openspec/specs/assistant-tools/spec.md:460-474`:

> "Issuing an approval MUST capture a server-side execution context — tool, canonical arguments,
> authenticated actor and thread scope, server-derived preconditions, relevant effects, recipient
> when applicable and a stable `operation_id` — with its own canonical digest."

> "execution validation MUST reject an approval whose context no longer matches the current
> authenticated actor, scope, preconditions or recipient; an obsolete approval is refused without
> consuming or executing."

Cada una de las 14 escrituras registra su provider en `EXECUTION_CONTEXT_PROVIDERS[tool_id]`
(`app/chat/assistant/tools/registry.py`) con la firma vigente
`provider(session, arguments, *, actor=None, scope=None) -> {"preconditions", "effects", "recipient"}`
(el `arguments` recibido es el dict canónico ya validado). El provider deriva sus `preconditions`
solo de los argumentos canónicos, del actor/scope autenticados y del estado del servidor, y es
determinista: el mismo estado produce el mismo objeto `preconditions` byte a byte (el digest del
contexto lo exige). El handler reconstruye el snapshot aprobado desde
`execution_context["preconditions"]` y lo revalida dentro de la transacción de escritura, con los
locks de fila consistentes con el orden global vigente (Customer → Case → User), antes de cualquier
mutación o auditoría:

- snapshot ausente o malformado → `ToolValidationError("approval preconditions are required")`;
- snapshot que ya no se cumple bajo lock → `ToolValidationError("preconditions are no longer satisfied")`,
  sin efectos ni auditoría;
- contexto stale al emitir/consumir → `ApprovalStaleError` (no se consume ni ejecuta).

Los errores esperables de carrera de esos dominios (conflicto de unicidad, receta ya instalada,
transición ilegal, proyecto archivado, etc.) pasan a este camino stale, no a un error genérico del
handler ni a un efecto parcial.

### S1 — `customers.*` (6 escrituras)

> "revisar escrituras aprobadas sin providers de precondiciones: customers.create/update/set_state/archive/unarchive/merge"

`customers.create`, `customers.update`, `customers.set_state`, `customers.archive`,
`customers.unarchive` y `customers.merge` capturan al emitir:

- `customers.create`: teléfono normalizado E.164 y ausencia de cliente con ese teléfono.
- `customers.update`: cliente existente y snapshot de los campos que el plan asume (identidad,
  teléfono, nombre, estado), de modo que un borrado/merge/edición concurrente invalide la aprobación.
- `customers.set_state`: cliente existente, estado actual y ausencia de trabajo abierto (casos
  abiertos / visitas agendadas) que habilitaba la transición.
- `customers.archive` / `customers.unarchive`: cliente existente y estado de archivo que el plan
  asumió; una aprobación ya obsoleta (archivado/desarchivado en medio) no produce efectos.
- `customers.merge`: snapshot de ambos clientes y de la resolución aprobada (superviviente y
  absorbido, según la resolución vigente al aprobar). La escritura usa la resolución aprobada: si la
  resolución viva difiere, la aprobación es stale y no se mergea.

### S2 — `kb.propose_document`, `settings.update`, `settings.revert`

> "kb.propose_document, settings.update/revert"

- `kb.propose_document`: ausencia de documento activo con el mismo título plegado (misma clave que
  usa el chequeo de duplicados actual), revalidada en la transacción de escritura (no hay índice
  único de título); si el duplicado apareció en medio → stale, sin insertar.
- `settings.update`: clave en `ASSISTANT_WRITABLE_SETTINGS`, valor validado, y snapshot del valor
  vigente (`before`) que el owner aprobó; si el valor cambió (panel u otra aprobación) antes de
  ejecutar → stale, sin escribir.
- `settings.revert`: clave, versión a restaurar y snapshot del valor vigente que el owner vio; si el
  valor vigente cambió antes de ejecutar → stale, sin escribir.

### S3 — `project.create/rename/archive/merge`, `automation.create_rule`

> "project.create/rename/archive/merge, automation.create_rule"

- `project.create`: nombre/slug normalizado y ausencia de conflicto al aprobar (slug, propósito
  normalizado y candidato semántico que resuelve `projects.create`); si apareció un proyecto en
  conflicto antes de ejecutar → stale, sin crear.
- `project.rename`: snapshot del proyecto (slug, nombre, estado de archivo), target libre y alias
  únicos; un renombrado/archivado concurrente o un alias tomado en medio → stale.
- `project.archive`: snapshot del proyecto y de su estado de archivo; ya archivado o reactivado en
  medio → stale.
- `project.merge`: snapshot de source/target (estado, nombres, alias y conflictos de memoria del
  merge) y de la resolución aprobada; un cambio en el estado o en las colisiones → stale.
- `automation.create_rule`: receta existente no instalada al aprobar y parámetros validados; una
  instalación/remoción concurrente → stale con resultado stale (no error genérico del handler), sin
  auditar instalación.

### S4 — Registro, permisos, pruebas y documentación

- Test unitario que afirma provider registrado en `EXECUTION_CONTEXT_PROVIDERS` para las 14
  escrituras (paridad con `tests/unit/test_assistant_cases_writes.py:371` y
  `tests/unit/test_assistant_conversations_writes.py:109`) y tabla de contrato que rechaza
  preconditions ausentes/malformadas con `"approval preconditions are required"`.
- Pruebas de integración con PostgreSQL real y dos sesiones independientes con sincronización
  determinista (no solo mocks) por cada escritura con superficie de carrera: afirman el rechazo
  stale, que los datos almacenados no cambian, que no se emiten auditorías y que no hay efectos;
  una prueba de contexto stale rechazado al emitir/consumir (`ApprovalStaleError`, nada consumido).
- Regresión: los 10 providers existentes (`cases.*`, `conversations.*`) siguen igual; argumentos,
  esquemas, catálogo MCP y contratos públicos de tools sin cambios; sin migraciones.
- Documentación: actualizar `agent/skills/assistant/tools.md` / prompt solo si el texto describe el
  comportamiento de precondiciones de estas herramientas; registrar evidencia en esta ficha.

### S5 — Control de alcance y entrega

> "No ampliar alcance sin consentimiento; ficha nueva + worktree."

- No tocar `D1` ni `D5` (homologaciones de panel), ni los cosméticos del hardening, ni ninguna de
  las 10 escrituras que ya tienen provider.
- Sin funcionalidades nuevas, sin cambios de contrato público, sin migraciones de esquema.
- Commits convencionales por dominio (sin `Co-Authored-By`), ~≤400 líneas authored; push, PR y merge
  solo con autorización explícita del owner.

## Tasks

T0 | S0-S5 | abrir ficha con diagnóstico (providers existentes: 10 claves; 14 escrituras sin provider) y consentimiento de worktree | be24e1c0c
T1 | S0, S1, S4, S5 | `customers.*` (6 escrituras): providers, snapshot aprobado, revalidación bajo lock, tests unit/integración/concurrencia | 605e78918, 4fe13ff35
T2 | S0, S2, S4, S5 | `kb.propose_document`, `settings.update`, `settings.revert`: providers, revalidación pre-estado, tests | a624e8bf6, 683b9dbce
T3 | S0, S3, S4, S5 | `project.create/rename/archive/merge`, `automation.create_rule`: providers, snapshot de resolución/conflictos, tests | b50906cf1, 25ae205d2; fixes 5e87fea87, 5e0d8d50d
T4 | S4, S5 | docs, verify independiente, quick+shape+full sobre árbol combinado, native review RDD y cierre | cerrado: full 6317 passed; reviews `review-b49998a88e82abff` y `review-167380d644d79ffe` (ver L13)

## Log

L1: Handoff del owner (18-12-2026) — pendiente 1: "Iniciativa posterior registrada en
odd/tasks/asistente-hardening.md L8: revisar escrituras aprobadas sin providers de precondiciones:
customers.create/update/set_state/archive/unarchive/merge, kb.propose_document,
settings.update/revert, project.create/rename/archive/merge, automation.create_rule. No ampliar
alcance sin consentimiento; ficha nueva + worktree." Elección del owner en la pregunta de
pendientes: "L8: escrituras aprobadas sin providers" con descripción "Revisar y llevar a providers
de precondiciones customers.*, kb.propose_document, settings.*, project.*, automation.create_rule.
Ficha nueva + worktree desde origin/main." Consentimiento de worktree: "Sí, creá el worktree al
confirmar". Registro original en `odd/tasks/asistente-hardening.md` L8: "revisión de las demás
escrituras aprobadas que actualmente no tienen providers de precondiciones
(`customers.create/update/set_state/archive/unarchive/merge`, `kb.propose_document`,
`settings.update/revert`, `project.create/rename/archive/merge`, `automation.create_rule`)".

L2: Worktree sibling `../lumat-agent-odd-asistente-escrituras-precondiciones` creado con `rapso
worktree create asistente-escrituras-precondiciones --yes` sobre `origin/main` `8160f5801`
(`.venv` enlazado a `/home/stefan/repos/lumat-agent/.venv`). `main` local (81e1c9af6) y worktrees
ajenos sin tocar.

L3: Diagnóstico (explorer read-only, worktree en `8160f5801`): `EXECUTION_CONTEXT_PROVIDERS`
(`app/chat/assistant/approval.py:23`, consumido en `execution_context_inputs` `A:88-110`) tiene 10
claves registradas en `app/chat/assistant/tools/registry.py:3800-3811` (4 `conversations.*` + 6
`cases.*`). Ninguna de las 14 escrituras de L1/L8 tiene entrada: `execute_tool` (`R:3744-3770`)
resuelve `preconditions` = `{}` en ambos lados, así que `execution_context_mismatch` (`A:140-158`)
solo puede reportar diferencias de tool/arguments/actor/scope/recipient. Handlers sin
`precondition_check` bajo lock: `customers.*` (`R:973-1106`), `kb.propose_document` (`R:2149-2193`),
`settings.update/revert` (`R:2239-2310`), `project.*` (`R:2647-2664`), `automation.create_rule`
(`R:2597-2606`). Contrato de provider vigente: `A:88-110` (`allowed` args canónicos, actor, scope;
retorno `preconditions`/`effects`/`recipient`), rechazo stale en `approve_plan` (`AC:1088-1116`:
`ToolValidationError` previo → `ApprovalStaleError`, mismatch de digest → `ApprovalStaleError`),
`ApprovalStaleError` → HTTP 409 en `app/panel/api/routes/chat.py:533-548`. Patrón de referencia:
`_conversations_set_state_context` (`R:1792-1813`) + `_set_conversation_state_tool` (`R:1696-1725`,
snapshot `R:1757-1773`, `precondition_check` bajo lock en `app/services/conversations.py:275-317`) y
`_cases_update_context` (`R:1581-1616`) + `_case_for_write`/`_locked_case_with_customer`
(`R:1329-1354`). Strings canónicos: `"approval preconditions are required"` y `"preconditions are
no longer satisfied"` (`R:1299-1439`). Huecos de dominio detectados en el diagnóstico:
`customers.create` (unicidad de teléfono sin snapshot), `customers.update` (sin lock, sin
snapshot), `customers.set_state` (trabajo abierto re-chequeado sin lock), `customers.archive`/
`unarchive` (idempotencia silenciosa), `customers.merge` (resolución superviviente recalculada al
ejecutar por actividad viva), `kb.propose_document` (chequeo de título duplicado sin índice único),
`settings.update`/`revert` (valor aplicado sin pre-estado verificado), `project.create`
(conflictos recalculados al ejecutar), `project.rename` (proyecto/alias sin snapshot), `project.archive`
(estado previo sin snapshot), `project.merge` (status/colisiones sin snapshot),
`automation.create_rule` (`RecipeAlreadyInstalled` ValueError → error genérico de handler).

L4: T1 (`customers.*`) implementado por gentle-ai-worker y commiteado en `605e78918` (comportamiento:
`app/chat/assistant/tools/registry.py`, `app/services/customers.py`, `agent/skills/assistant/tools.md`,
`tests/unit/test_assistant_customers_writes.py` y adaptación de `tests/unit/test_assistant_tools.py`)
y `4fe13ff35` (`tests/integration/test_assistant_customers_writes_db.py`,
`tests/integration/test_assistant_customers_concurrency.py`, helper de
`tests/integration/test_assistant_customer_tools.py`). Seis providers registrados en
`EXECUTION_CONTEXT_PROVIDERS`; cada handler reconstruye el snapshot aprobado desde
execution_context["preconditions"], bloquea/recarga filas Customer → Case → User y revalida antes de
cualquier mutación o auditoría; snapshot ausente/malformado → `approval preconditions are required`;
race/stale → `preconditions are no longer satisfied` sin efectos ni auditoría. `merge_customers`
suma `expected_survivor_id` opcional y conserva la resolución superviviente/absorbido aprobada (si
la viva difiere → stale). Superficies ampliadas a `tests/unit/test_assistant_tools.py` y
`tests/integration/test_assistant_customer_tools.py` porque afirmaban handler directo sin contexto
y aprobación emitida sin contexto; cobertura preservada adaptando los snapshots/helper. Evidencia
del worker: RED 39 fallas unit + 5 fallas integración antes de implementar; GREEN focal 270 passed
(`tests/unit/test_assistant_customers_writes.py`, `tests/unit/test_assistant_tools.py`,
`tests/integration/test_assistant_customers_writes_db.py`, `..._concurrency.py`,
`test_assistant_customer_tools.py`); regresión 99 passed (`test_customers.py`,
`test_assistant_cases_writes_db.py`, `test_assistant_conversation_writes_db.py`);
`bash scripts/test.sh quick` exit 0 con env de test-db del worktree. Advisory: en create concurrente
el duplicado de teléfono (`PhoneAlreadyExists`/`IntegrityError`) se mapea al camino stale, mientras
que a nivel provider el duplicado al emitir sigue mostrando el mensaje legible. Slice acumulado
~2110 líneas authored en 3 commits (por encima de ~400): registrar la frontera y elegir forma de
entrega al publicar.

L5: T2 (`kb.propose_document`, `settings.update`, `settings.revert`) implementado por gentle-ai-worker y commiteado en `a624e8bf6` (comportamiento: `registry.py`,
`app/services/kb.py`, `app/services/settings.py`, `agent/skills/assistant/tools.md` y unit tests)
y `683b9dbce` (suites de integración/concurrencia y adaptaciones legacy). Nueve providers nuevos
registrados (19 claves en `EXECUTION_CONTEXT_PROVIDERS`). KB: snapshot = ausencia de documento
activo con el mismo título plegado (`_kb_title_key`), revalidada en la transacción de escritura
(sin índice único de título) con `LOCK TABLE kb_documents IN SHARE ROW EXCLUSIVE MODE`;
`app/services/kb.py` suma la búsqueda por título plegado y el lock de tabla. Settings: snapshot del
valor efectivo vigente (estado ausente vs presente distinto) y de la versión a restaurar;
`set_setting`/`delete_setting` suman `expected_before` opcional y `SettingPreconditionError` que el
handler mapea a stale sin efectos ni auditoría; comportamiento por defecto sin cambios. Evidencia
del worker: RED 30/35 unit y 15/16 integración antes de implementar; GREEN focal nuevo 51 passed;
focal ampliado 257 passed; regresión cases/conversations/customers DB+concurrency 80 passed;
concurrency repetido 3x 3/3; `scripts/test.sh quick` exit 0 con env de test-db. Superficies de
tests ampliadas a `tests/unit/test_assistant_*.py`, `tests/integration/test_assistant_*.py` y
`tests/functional/test_assistant_*.py`; se adaptaron `test_assistant_approval_decision.py`,
`test_assistant_kb_propose.py`, `test_assistant_settings_{widened,revert,write}.py` y 9 archivos
`test_assistant_write_chain*` / `test_assistant_write_reentry_probes.py` (capturaban aprobaciones
sin contexto de ejecución), cobertura preservada. Advisory de lock: el `LOCK TABLE` de KB serializa
brevemente otras escrituras de documentos KB mientras commitea el insert aprobado (correcto frente
a inserts concurrentes, ventana corta) — revisar en lente de resiliencia. Slice acumulado ~3840
líneas authored en 6 commits.

L6: T3 (`project.create/rename/archive/merge`, `automation.create_rule`) implementado por
gentle-ai-worker y commiteado en `b50906cf1` (comportamiento: `registry.py`,
`app/services/projects.py`, `app/services/automation_installations.py`,
`agent/skills/assistant/tools.md` y unit tests) y `c4e1d8a0c` (suites de integración/concurrencia y
adaptaciones legacy). 24 claves en `EXECUTION_CONTEXT_PROVIDERS` (4 conversations.* + 6 cases.* + 6
customers.* + kb.propose_document + settings.update/revert + 4 project.* + automation.create_rule) y
aserción unitaria global de los 14 tools de S4; `app/chat/assistant/approval.py` no se modificó.
Snapshots: `project.create` (nombre/slug normalizado + ausencia de conflictos que resuelve
`projects.create`, preservando `_ApprovedProjectDecision`), `project.rename` (snapshot del proyecto
+ target libre + alias únicos), `project.archive` (snapshot + estado de archivo), `project.merge`
(source/target, alias, colisiones de memoria y resolución), `automation.create_rule` (receta
existente, parámetros validados, no instalada). Locks: orden de filas de proyectos vigente +
locks breves de tabla (`projects`, `project_aliases`, `automation_installations`) para serializar la
revalidación; `_lock_projects(refresh=True)` opcional preserva el comportamiento por defecto.
Evidencia del worker: RED 45/50 unit + 27/28 integración antes de implementar; GREEN nuevos 50 unit
+ 28 integración; focal combinado 304 passed; `tests/unit/test_assistant_*.py` 1256 passed;
regresión proyectos/automatizaciones 190 passed con 1 falla previa al fix de refresh de lock,
corregida y revalidada (`tests/spec/test_projects_spec.py::test_agent_context_and_merge_require_project_owner`
+ suites DB/concurrency: 29 passed); `scripts/test.sh quick` exit 0 con env de test-db. Advisory:
`project.create` provider llama `kb.embed_texts` al capturar conflictos (misma dependencia que la
creación); locks breves de tabla en projects/aliases/automation_installations a revisar en lente de
resiliencia; el worker dejó `/tmp/t3_quick.log` fuera del worktree — eliminado por el padre.

L7: Merge de `origin/main` en la rama: `origin/main` avanzó a `d09fb8ae6` (merge PR #988,
automatizaciones-panel, sesión ajena) durante la feature; integrado con merge commit `0172a5bae`
sin conflictos (12 archivos, 1511 inserciones del panel ajeno). Frontera de slice: ~6962 líneas
authored en 9 commits (docs+comportamiento+tests por dominio); forma de entrega a decidir con el
owner al publicar (probable PRs encadenados por dominio: customers / kb+settings /
project+automation).

L8: Verify independiente (gentle-ai-verify, task mxte9mcq-6-6cfo, Risk item 4 con item 3 en el
alcance, rango origin/main..HEAD): **S0–S5 MET**, sin blockers. Evidencia: nuevas suites (9
archivos) 196 passed; unit focal 440 passed; `tests/unit/test_assistant_*.py` 1256 passed;
regresión 11 archivos 180 passed (incluye `tests/spec/test_projects_spec.py`, DB/concurrency de
project/automation, customers/cases/conversations/messaging); `bash scripts/test.sh quick` exit 0;
probes propios (scratch) 21 passed con asserts reales de lock-wait (`pg_stat_activity.wait_event_type='Lock'`:
el handler bloquea en `FOR UPDATE`/table lock y luego rechaza stale sin tocar datos ni auditar)
para settings.update, customers.update/archive/set_state, kb.propose_document,
project.create/archive/rename, automation.create_rule, más contrato exact-string
`approval preconditions are required` para los 14 tools × 3 contextos; probe de default callers
baseline `d09fb8ae6` vs candidato: ambos 3 passed, digests idénticos para panel
`set_setting`/`delete_setting`, `merge_customers` default y `_lock_projects`/`rename`/`archive`
default. Diferencia no pedida evaluada como mejora de corrección: `merge_customers` default ahora
usa `populate_existing=True` al lockear (sin caller que dependa de estado viejo; probe
baseline/candidato idéntico); `projects.rename` extrae `rename_preconditions_snapshot` (queries
booleanas equivalentes + `order_by(id)`) y `_semantic_candidates` agrega desempate `(slug, id)`
para snapshots byte-estables. Advisories no bloqueantes: (1) `_require_exact_execution` aplica el
string canónico stale solo a los 5 tools de T3; los otros 9 conservan
`"approval does not match exact tool arguments"` genérico (comportamiento baseline
cases/conversations preservado); (2) el pre-chequeo post-consumo puede mostrar texto de dominio
(duplicado de slug/receta/título KB) en vez del string stale, pero `approve_plan` convierte a
`ApprovalStaleError` y el handler devuelve stale bajo lock, sin efectos; (3)
`cases.create_manual_case`/`scheduling.book` no bloquean la fila del customer: carrera estrecha
preexistente con la revalidación de trabajo abierto de `customers.set_state`; (4) locks de tabla
de KB/projects/automation cubren revalidación/embedding (resiliencia); (5) cobertura:
stale-at-consume directo solo para `customers.update` entre los 6 de customers, el resto depende de
`approve_plan` compartido + determinismo de providers; probes de lock-wait eran scratch
(`/tmp/vfy-esc-KJ4lRh`) — el padre delega su incorporación durable como tests del repo.

L9: Correcciones nativas sobre T3 y reescritura de la cola de la rama:
- `081f28249` (R3-001 + R4-001, 198 líneas diff): `lock_project_namespace_for_write` en
  `app/services/projects.py` toma `LOCK TABLE projects IN SHARE ROW EXCLUSIVE MODE` y luego
  `LOCK TABLE project_aliases IN SHARE ROW EXCLUSIVE MODE`, usado en create/rename/archive/merge
  antes de locks de fila; `embed_purpose` calcula el embedding de `project.create` antes de
  cualquier table lock y `_ApprovedProjectDecision.purpose_embedding` lo pasa a `projects.create`.
- `7618f4193` (R1-001, 131 líneas diff): `merge_preconditions_snapshot(..., lock=False)` relee
  `Memory` con `populate_existing=True` y orden `ORDER BY memories.id`; el handler `_project_merge`
  pasa `lock=True` (FOR UPDATE) después de namespace y fila.
- Sucesora `review-f1fd96f0a081ebeb` (`6df64ac22`..`7618f4193`): approved + authority burned tras
  targeted validation (1 run, R1-001). El plan de corrección de R1-001 se capturó por la ruta
  nativa (`gentle-ai sync` tras `managed_assets_outdated` + `gentle-ai review
  capture-correction-plan` con los argumentTokens exactos; Pi `gentle_review_capture` rechazaba
  con "collectBinding belongs to a different registered route" por un hint local retenido).
- Rebase de la cola con `--rebase-merges` sobre `7618f4193`:
  - `b94504aea` — tests T3: suite completa de `c4e1d8a0c` fusionada con los tests de las
    correcciones (helpers renombrados `_corr_*`, import `projects` agregado); 34 passed en los dos
    archivos de integración de project/automation.
  - `3f0d5912e` — merge de `origin/main` `d09fb8ae6` (PR #988) preservado como merge real.
  - `ff0f1455c` (docs ficha T3+merge), `7538775f8` (docs verify), `772b8444f` (probes durables).
  SHAs antiguos `c4e1d8a0c`, `0172a5bae`, `b4b2c9674`, `f3c36b39f`, `35e3fbcee` quedaron
  reescritos; A/B (`be24e1c0c`..`6df64ac22`) conservan SHA.

L10: Reviews nativas encadenadas (RDD) y bloqueo:
- A `be24e1c0c..21042a4c7` (customers.*): approved + burned, lineage `review-ab11b52ea4f5668c`.
- B `21042a4c7..6df64ac22` (kb+settings): approved + burned, lineage `review-e438e4d625eb0852`.
- C1 `6df64ac22..7618f4193` (T3 + correcciones): correction_required (`review-78875672be590c72`,
  R3-001/R4-001) → fix `081f28249` → recover nativo `scope_changed` (aprobado por UI) → sucesora
  `review-f1fd96f0a081ebeb` → correction_required R1-001 → fix `7618f4193` → targeted validation →
  approved + burned.
- C2 `7618f4193..b94504aea` (tests T3): lineage `review-8bd4b506eb2332a6` terminó en STOP
  (`native_stop_required`), estado `escalated`, causa `unknown_causality`, finding R3-001
  (reliability CRITICAL en `tests/integration/test_assistant_project_approval_decision.py:389`,
  luego `downgraded` por `unverified_location`) y R3-002 `inconclusive` ("probe unavailable on
  pi"). El claim de R3-001 ("deterministically fails") no se reproduce: en `b94504aea`
  `test_assistant_project_approval_decision.py` + `test_assistant_tools.py` +
  `test_assistant_tool_owner_isolation.py` dan 15 passed. Advisories no bloqueantes C2: R2-001..003,
  R4-001..002 (informativos). Sin continuación ofrecida por el proveedor; decisión del owner.
- Decisión del owner (19-12-2026): "Frenar acá y dejar handoff" — no correr más reviews ni suites.
- Pendiente al reanudar: (1) resolver la escalada de C2 — mantener/crear candidato nuevo y
  re-revisar, o invocar `gentle-ai review mode disable --scope clone` con autorización explícita;
  (2) candidato D = `3f0d5912e..772b8444f` (docs + probes, 819 líneas) sin review RDD; (3) `full`
  sin correr: falló al instante por `Missing infra/.env` — primero
  `cp ../lumat-agent/infra/.env infra/.env`, luego `eval "$(../lumat-agent/infra/test-db.sh env)" &&
  bash scripts/test.sh full` en background; (4) `git fetch` y verificar `origin/main` (`d09fb8ae6` al
  frenar); (5) push/PR/merge requieren autorización explícita (forma de entrega a decidir: probable
  PRs encadenados por dominio o candidato único); (6) registrar evidencia de cierre en la ficha.

L11: Cierre de la escalada C2, merge de `origin/main` y gates de T4 (19-12-2026):
- Investigación de C2 (`review-8bd4b506eb2332a6`, rango `7618f4193..b94504aea`). Ninguno de los
  dos CRITICAL de reliability reproduce su claim: `tests/integration/test_assistant_project_approval_decision.py`
  da 11 passed en `b94504aea`. La colisión posterior a la emisión se rechaza en la captura de
  contexto que `execute_tool` rehace al ejecutar (`_project_create_context` lanza
  `ToolValidationError("project slug 'e2e-temporal' already exists")`; `_project_merge_context`
  lanza `project alias 'source-old' already exists`), así que el handler nunca llega a
  `projects.create`/`projects.merge` y el mensaje legible es el de dominio, no el stale. R3-001 y
  R3-002 quedan como hallazgos no reproducidos (origen del `escalated`/`unknown_causality`).
- Hallazgos reales de C2 corregidos (R4-001, R4-002, R2-001, R2-002, R2-003) en `5e87fea87`:
  el test de savepoint vuelve a ejecutar un INSERT fallido real dentro del savepoint del handler
  (el lambda anterior no escribía nada y dejaba `failing_create` muerto), pinea el rechazo stale
  sin texto de driver, el test HTTP afirma el detalle legible del 409 (`e2e-temporal` /
  `already exists`, sin `psycopg`/`uq_projects`) y se limpian imports duplicados y nombres
  `_corr_*`. RED observado: quitando ambos savepoints (`_project_create` y `execute_tool`) el
  test falla con `PendingRollbackError` por la UniqueViolation; revertido → GREEN.
- Probe durable roto por el rename de `081f28249`: `test_assistant_precondition_verifier_probes.py`
  llamaba `projects.lock_projects_for_write` (hoy `lock_project_namespace_for_write`) → `5e0d8d50d`;
  28 probes passed.
- `origin/main` avanzó a `cc0715094` (PR #989 y #991 del workstream Automatizaciones; 21 commits,
  sin solape con los archivos de esta rama). Integrado.
- Cola no revisada re-apilada para dejar un candidato limpio: `622686436` = merge de `7618f4193`
  + `cc0715094`; encima los commits propios con el mismo árbol (diff vacío contra el HEAD
  anterior): `25ae205d2` (tests T3), `8d35ef3e0` y `de7286c6a` (docs ficha), `71d7a3031` (probes
  durables), `8033a56e6` (handoff docs), `5e87fea87` (fix C2), `5e0d8d50d` (fix probe). A/B/C1
  conservan SHA (`be24e1c0c`..`7618f4193`). Candidato de review = `622686436..HEAD`.
- Entorno de test aislado del worktree (`lumat-test-lumat-agent-odd-asistente-escrituras-precondiciones`,
  puerto 6091, contenedor db-test propio): el archivo de entorno de infraestructura no se copió
  porque el harness bloquea leer esa ruta sensible; la DB se creó con la contraseña por defecto
  de compose y el env exportado desde `tests/_testdb.py`. Sin tocar la DB del worktree de
  Automatizaciones.
- Gates: focalizados DB 171 passed (customers/kb+settings/project+automation writes, concurrency,
  approval_decision, tools, owner_isolation, probes, write_chain); unit focal 327 passed;
  `tests/unit/test_assistant_*.py` 1256 passed; `bash scripts/test.sh quick` exit 0;
  `bash scripts/test.sh shape origin/main` exit 0. `full` en curso.

L12: `full`, regresiones corregidas y review nativa del candidato de cola (19-12-2026):
- `full` sobre el árbol combinado (DB aislada del worktree): 6313 passed, 4 failed en 16m45s.
  Fallas: (a) `tests/spec/test_projects_spec.py::test_create_has_no_ambiguity_bypass_parameter`:
  `inspect.signature(projects.create)` resuelve la anotación `list[float] | None` (PEP 649) contra
  el helper `def list(...)` que sombrea el builtin en `app/services/projects.py` →
  `TypeError: 'function' object is not subscriptable`; (b)
  `tests/integration/test_automation_activation.py::test_assistant_tool_creates_inactive_installation`
  emitía la aprobación de `automation.create_rule` sin contexto de ejecución → stale; (c) dos
  probes de `tests/integration/test_t6_cross_pause_probes.py` (F6, mergeado de origin/main) emitían
  la aprobación de `settings.update` sin contexto → stale.
- Corregidas en `ffb5a099e`: anotación entrecomillada en `projects.create` y emisión con
  `execution_context_inputs` en las dos suites legacy. Revalidado: 26 passed en los tres archivos.
- Review nativa del candidato de cola `622686436..310b489ee` (7 archivos, 2501 líneas; lenses
  resilience/readability/reliability, escalate item 4): lineage `review-b49998a88e82abff` →
  **approved + burned**. Advisories no bloqueantes: R2-001 (tabla de Tasks con SHAs viejos,
  corregido en este commit), R2-002 (`_approve_with_scope` vs `_approve`), R2-003 (`STALE` sin uso
  en los probes), R2-004 (test parametrizado con tres ramas por tool).
- Nota de ruta: el `acknowledge-approved` exige que el snapshot vivo coincida con el candidato
  revisado; se hizo en detached HEAD sobre `310b489ee` y se volvió a la rama.
- Candidato de cierre: `310b489ee..HEAD` = `ffb5a099e` + esta ficha. `full` re-ejecutado en curso.

L13: Cierre de T4 (19-12-2026):
- `full` re-ejecutado sobre el árbol combinado con las cuatro correcciones: **6317 passed, 2
  warnings, 0 failed** en 17m10s (DB aislada del worktree, puerto 6091).
- Review nativa del candidato de cierre `310b489ee..397ca32dc` (4 archivos, 71 líneas; lenses
  readability/reliability): lineage `review-167380d644d79ffe` → **approved + burned**. Advisories
  no bloqueantes: R2-001 (comentar la anotación entrecomillada de `projects.create` para que un
  cleanup no la deshaga), R2-002 (`_thread` escribe `assistant_state` dos veces en
  `test_t6_cross_pause_probes.py`).
- `assess` del candidato de cierre: riesgo medio, sin verifier independiente requerido; el verify
  independiente S0–S5 MET de L8 cubre el cuerpo de la feature.
- Cadena RDD completa: A `review-ab11b52ea4f5668c`, B `review-e438e4d625eb0852`, C1
  `review-78875672be590c72` → `review-f1fd96f0a081ebeb`, C2 `review-8bd4b506eb2332a6` (escalated,
  hallazgos no reproducidos), cola `review-b49998a88e82abff`, cierre `review-167380d644d79ffe`.
  Todas las aprobadas quedaron quemadas; la autoridad escalada de C2 no ofrece continuación y su
  contenido quedó cubierto por la review de la cola.
- T4 cerrado. Entrega pendiente de decisión del owner (push/PR/merge requieren autorización).
