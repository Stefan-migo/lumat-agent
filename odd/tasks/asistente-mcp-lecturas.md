# Asistente — Slice 6: Incorporación selectiva de lecturas al MCP

Incorpora al catálogo MCP read-only (hoy fijo en 17 herramientas) solamente las lecturas del
asistente que superen la revisión previa de privacidad, permisos, aislamiento y minimización de
datos, con proyección explícita y pruebas de presupuesto. Plan maestro en L1 de
`odd/tasks/asistente-lecturas.md` (§2.2, §2.5, §3, §4, §5, §6); base `origin/main` `02bc3e06e`
(merge PR #982, Slice 5).

## Specs

### S1 — Revisión previa de cada lectura candidata (condición del owner)

> "## Alcance MCP de usuarios asignables
>
> Apruebo su elegibilidad para MCP en Slice 6, condicionada a que supere la revisión de privacidad, permisos, aislamiento y minimización de datos.
>
> No incorporar automáticamente la herramienta al catálogo MCP antes de esa revisión.
>
> El MCP continúa siendo exclusivamente de lectura."

> "Las dos herramientas de mensajería son opt_in y external_io=True.
>
> Ninguna escritura se incorpora al MCP."

Candidatas a revisar: las lecturas nuevas del §3 (`users.assignable`, `conversations.get`,
`conversations.failed_messages`, `cases.get`) y las ampliaciones (`customers.operational_history`,
`cases.list`, `conversations.list`). Cada candidata se evalúa, antes de tocar el catálogo, contra
cuatro ejes:

- **Privacidad**: sólo campos operativos mínimos; nunca emails, credenciales, permisos internos,
  último acceso, embeddings, bundles, metadatos técnicos ni columnas ORM no pedidas.
- **Permisos**: el actor MCP sólo ve lo que su rol ya puede ver en el asistente; la incorporación no
  amplía permisos globales ni la allowlist de roles (`users.assignable` es read-only, tier default,
  admin y operador como ejecutores, nunca técnico; sin `role` como argumento; servidor determina
  elegibilidad por dominio).
- **Aislamiento**: el filtrado y scope por actor/negocio del MCP se conserva; ninguna candidata
  puede exponer datos de otro usuario, cliente o conversación fuera de su scope.
- **Minimización**: proyección explícita, textos acotados, presupuestos de listado (5.400) y
  detalle (10.200) medidos, y `cap_payload` de 32 KiB sin truncamiento silencioso que produzca
  información engañosa (indicación explícita o paginación cuando corresponda).

La decisión por candidata (entra al MCP o queda fuera, con motivo y proyección) se registra en el
Log de esta ficha y en la documentación del catálogo. Una candidata que no supere los cuatro ejes
no se incorpora.

### S2 — Catálogo MCP read-only actualizado de 17 a N

El catálogo MCP sigue siendo exclusivamente de lectura. Sólo las candidatas que superan S1 se
suman al catálogo, con los mismos nombres, argumentos y contrato que la herramienta del asistente
(las ampliaciones no alteran la forma de respuesta existente del asistente). El MCP no gana
argumentos nuevos, bypass de permisos ni herramientas de escritura: toda escritura (incluidas
`conversations.reply` y `conversations.retry_message`) queda fuera del catálogo. El catálogo
actualizado se pinea en `tests/integration/test_mcp_catalog.py` y
`tests/integration/test_mcp_read_projections.py`, con aserciones de ausencia para las escrituras y
las candidatas excluidas.

### S3 — Proyecciones, presupuestos y pruebas en el borde MCP

Para cada candidata incorporada: la respuesta del MCP conserva exactamente la proyección explícita
de S1 (campos permitidos, ausencia de campos excluidos y de columnas ORM futuras); pruebas con
cantidad máxima de filas y valores de longitud máxima dentro de los presupuestos (5.400 listado /
10.200 detalle); prueba de comportamiento del `cap_payload` de 32 KiB (sin filas vacías ni
truncamiento engañoso); pruebas de aislamiento y permisos por actor/rol sobre la superficie MCP
(`tests/integration/test_mcp_isolation.py`, `test_mcp_limits.py`); y compatibilidad del catálogo
fijo. Las pruebas existentes de cada tool del asistente siguen verdes sin cambiar su contrato.

### S4 — Documentación y control de alcance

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

La documentación que describe el catálogo MCP (openspec, docs, skills del asistente) se actualiza
en la misma unidad de trabajo que el catálogo, con la decisión por candidata y los campos
permitidos/excluidos. Quedan fuera: cambios de esquema, permisos globales nuevos, cambios de
contrato del panel, migraciones de auditoría de `customers.*`, las mejoras independientes (D1
validaciones del panel, D5 retry del panel) y los advisories de los Slices 4 y 5, y cualquier
operación real contra Meta o producción.

## Tasks

T1 | S1 | abrir ficha del Slice 6 con specs verbatim del owner y consentimiento de worktree | af4fbd14f
T2 | S1 | revisión de privacidad, permisos, aislamiento y minimización de cada candidata; decisión registrada | 813f4f7b6
T3 | S2, S3 | catálogo MCP 17 → N con proyección explícita y TDD RED→GREEN de proyección/presupuesto/aislamiento | 813f4f7b6
T4 | S3, S4 | pruebas pinneadas, aislamiento y límites; documentación del catálogo | 813f4f7b6
T5 | S1-S4 | verify independiente, quick+shape+full, native review RDD y cierre | 56a5b7828, commit de cierre

## Log

L1: "Handoff — Slice 6 (asistente Lumat: incorporación selectiva de lecturas al MCP)

 Estado del repo (17-12-2026): origin/main = 02bc3e06e06d25d541835033d94dbeb6954d9190 (merge PR #982, Slice 5 mergeado;
 checks test/panel/GitGuardian verdes). Sin rama ni worktree del Slice 5 (limpiados). main local sigue en 81e1c9af6 con
 cambios preexistentes sin resolver (.agents/skills/component-adapter/SKILL.md, design-agent-lead/SKILL.md modificadas;
 odd/tasks/lumat-mcp.md sin trackear) — no tocar. Worktrees remanentes ajenos: ../lumat-agent-odd-automatizaciones-templates,
 ../lumat-agent-odd-baseline-antes, ../lumat-agent-odd-lumat-mcp. RDD (review mode) encendido (global). No crear worktrees
 sin consentimiento.

 Documentos fuente: plan maestro completo en Log L1 de odd/tasks/asistente-lecturas.md (D1/D3/D4/D5/D7, puntos 2.1–2.5,
 §3 alcance funcional, §4 control de alcance, §5 orden de slices, §6). Fichas cerradas: odd/tasks/asistente-lecturas.md
 (Slice 0), asistente-fundamentos.md (Slice 1), asistente-lecturas-operativas.md (Slice 2), asistente-escrituras-casos.md
 (Slice 3), asistente-conversaciones-escrituras.md (Slice 4), asistente-mensajeria.md (Slice 5, L1–L8). Leé §3 y §4
 (\"Alcance MCP de usuarios asignables\") de L1 antes de redactar la ficha del Slice 6.

 Qué sigue — Slice 6: incorporación selectiva de lecturas al MCP. Owner: \"Apruebo su elegibilidad para MCP en Slice 6,
 condicionada a que supere la revisión de privacidad, permisos, aislamiento y minimización de datos. No incorporar
 automáticamente la herramienta al catálogo MCP antes de esa revisión. El MCP continúa siendo exclusivamente de lectura.\"
 Candidatas: users.assignable (read-only, tier default, admin+operador), conversations.get, conversations.failed_messages,
 cases.get, y las ampliaciones customers.operational_history / cases.list / conversations.list; decidir cuáles entran y con
 qué proyección y pruebas de presupuesto. El catálogo MCP está fijo en 17 herramientas read-only en
 tests/integration/test_mcp_catalog.py y tests/integration/test_mcp_read_projections.py (este último ya nombra por
 ausencia conversations.reply / conversations.retry_message).

 Fundamentos disponibles en main: MCP read-only con cap_payload 32 KiB y catálogo fijo en 17; proyecciones explícitas del
 asistente (_ExplicitProjection, presupuestos 5.400 listado / 10.200 detalle); users.list_assignable_users y
 eligible_responsible_user; conversations.get/failed_messages; cases.get (21 campos); aprobaciones y
 EXECUTION_CONTEXT_PROVIDERS (Slices 1–5); mensajería opt_in external_io del Slice 5 (fuera del MCP).

 Pendientes adicionales registrados: advisories del Slice 5 (R2-001 assistant_plan.md:40 reglas contradictorias; R2-002
 needs_conversation omite text_only; R2-003 vencimiento 24h duplicado; R3-001 replay de aprobación consumida tras retry
 exitoso devuelve error; R3-002 providers rechazan elegibilidad antes del mismatch stale; R3-003/R4-001 finalización FAILED
 del destinatario cambiado no atómica) y advisories del Slice 4 (R1-001/R2-001 descripciones de set_state sin nombrar el
 side effect de responsible_id; R2-002 rama inalcanzable; R2-003 constante sin usar; R3-002/R4-001 stale classification);
 mejoras independientes: homologación de validaciones del panel (D1) y homologación del retry del panel (D5).

 Cómo trabajar acá: AGENTS.md — ficha ODD odd/tasks/<feature>.md + worktree sibling con consentimiento explícito por
 feature antes de rapso worktree create <slug> --yes (sugerencia slug asistente-mcp-lecturas); ln -sfn
 /home/stefan/repos/lumat-agent/.venv <worktree>/.venv; DB de test COMPARTIDA entre worktrees: una sola suite por vez
 globalmente, eval \"$(../lumat-agent/infra/test-db.sh env)\"; .venv/bin/python -m pytest -p no:warnings <paths>;
 bash scripts/test.sh quick (con env) y bash scripts/test.sh shape origin/main; full ~16 min en background (stall conocido
 tests/functional/test_seed_dev.py: en solitario 10,7 s; si aborta por Timeout, relanzar). Graph Check con graphify query
 antes de tocar código. Verify independiente con gentle-ai-verify (declarar Risk: item N). Native review RDD: gentle_review
 assess con escalate → gentle_review_run con workspaceRoot, baseRef EXPLÍCITO del commit base real, committedOnly: true,
 lentes en ORDEN CANÓNICO 4R [risk, readability, reliability, resilience] y lensesReason CORTO (una frase; orden no canónico
 o reason largo dan lenses-invalid); relay del forecast y de los advisory findings con sus claims; si hay correction_required
 capturar el plan con correctionLines en líneas diff. Si se agrega un fix DESPUÉS de una review aprobada, el recibo cubre
 sólo hasta ese commit: correr assess del rango completo y, si reviewDue, otra gentle_review_run. Push/PR/merge requieren
 autorización explícita del owner: PR rama odd/<slug>, sin labels, cuerpo Summary / Risk / Verification / Notes; antes del PR
 integrar origin/main si avanzó, correr shape y full sobre el árbol combinado; merge commit, luego borrar rama local, remota y
 worktree. CI puede fallar por Docker Hub toomanyrequests → gh run rerun --failed.

 Memoria Engram: 7485 (assistant/slice-6-handoff), 7484 (odd/asistente-mensajeria/tasks), 7483 (slice-5-handoff), 7479
 (Slice 4 tasks), 7476 (slice-4-handoff), 7474 (Slice 3 tasks), 7470 (Slice 2 tasks), 7459 (Slice 1 tasks), 7458 (Slice 0
 tasks), 7455 (conversaciones-casos-spec-refinement), 7453 (clientes-ciclo).

 Primer paso del nuevo chat: git fetch y verificar origin/main = 02bc3e06e; leer L1 de odd/tasks/asistente-lecturas.md (§3,
 §4 alcance MCP) y la ficha del Slice 5 (L1–L8); pedir consentimiento para crear el worktree del Slice 6; redactar la
 ficha citando verbatim §4 (revisión de privacidad, permisos, aislamiento y minimización antes de sumar al MCP) y §3;
 arrancar TDD por la revisión de privacidad/permisos/aislamiento/minimización de cada lectura candidata y la actualización
 del catálogo MCP (17 → N) con pruebas de presupuesto y proyección."

L2: Consentimiento de worktree Slice 6 (17-12-2026): "Sí: crear worktree y ejecutar Slice 6 completo" — worktree
../lumat-agent-odd-asistente-mcp-lecturas, rama odd/asistente-mcp-lecturas, base origin/main
02bc3e06e06d25d541835033d94dbeb6954d9190 (merge PR #982). Graph Check ejecutado con graphify-out del baseline en el
worktree: `graphify query "mcp server tools catalog cap_payload"` → app/mcp/{adapter,catalog,limits,server}.py, registry.py
(`ToolDefinition`, `execute_tool`, `tool_schemas`, `get_tool`), tests/integration/test_mcp_*.py.

L3: Decisión de la revisión S1 (cuatro ejes) — catálogo MCP read-only 17 → 21. Decisión registrada verbatim:
"Admit ALL FOUR new read tools into the read-only MCP catalog (17 → 21): `users.assignable`, `conversations.get`,
`conversations.failed_messages`, `cases.get`. All are read-only, tier `default`, allowlist admin+operador (técnico
excluded from ROLE_TOOL_ALLOWLIST and assistant whitelist), explicit/bounded projections, already covered by assistant
budget tests (5.400 listing / 10.200 detail) and `cap_payload` 32 KiB. Ampliaciones already in the catalog
(`customers.operational_history`, `cases.list`, `conversations.list`) pass the four-axis review unchanged (explicit
projections, previews, has_more, listing budgets) and their contract does not change. The MCP stays exclusively
read-only: every write (including `conversations.reply`, `conversations.retry_message`) stays out. No schema changes,
no global permission changes, no panel changes, no Meta/production operations."

Revisión por candidata contra los cuatro ejes:
- `users.assignable`: privacidad OK (sólo id, username, name opcional y role; excluye email, phone, position,
  password_hash, mcp_enabled y active); permisos OK (read-only default, admin+operador, técnico excluido de
  ROLE_TOOL_ALLOWLIST y de la whitelist, sin argumento `role` — lo rechaza el gate de identidad del adaptador — y
  dominio/actor resueltos por el servidor); aislamiento OK (conversations: sólo operadores activos y un operador sólo
  se ve a sí mismo, sin actor falla cerrado; cases: sólo admins/operadores/técnicos activos); minimización OK (username
  a 40 y name a 60, limit máx 20, presupuesto de listado 5.400 cubierto, 20 filas máximas caben en cap_payload 32 KiB
  sin truncar).
- `conversations.get`: privacidad OK (12 campos explícitos; excluye captured_data, bundle, turn_count, simulated y
  columnas futuras); permisos OK (read-only default, admin+operador); aislamiento OK (mismo contrato del asistente por
  conversation_id); minimización OK (summary 2.000 chars, reply_window acotado, presupuesto de detalle 10.200,
  cap_payload sin truncar).
- `conversations.failed_messages`: privacidad OK (10 campos explícitos; excluye request_id, wamid, author_id, media y
  payloads); permisos OK (read-only default, admin+operador); aislamiento OK (filtros por conversation_id/customer_id,
  contrato idéntico al asistente); minimización OK (text 48, delivery_error 30, has_more explícito, limit máx 20,
  presupuesto de listado 5.400, cap_payload sin truncar con 20 filas máximas).
- `cases.get`: privacidad OK (21 campos explícitos; excluye bundle, simulated y columnas futuras; evaluation_started_by y
  ack_by crudos); permisos OK (read-only default, admin+operador); aislamiento OK (mismo contrato del asistente por
  case_id); minimización OK (summary 6.000, amount numérico o null, presupuesto de detalle 10.200, cap_payload sin
  truncar).
- Ampliaciones `customers.operational_history`, `cases.list` y `conversations.list`: superan los cuatro ejes sin cambios
  de contrato (proyecciones explícitas, previews acotados, has_more, presupuestos de listado 5.400) y permanecen en el
  catálogo.
- Escrituras: todas fuera del catálogo, incluidas `conversations.reply` y `conversations.retry_message` (opt_in y
  external_io). Sin cambios de esquema, de permisos globales, del panel ni operaciones reales contra Meta/producción.

L4: Implementación y verificación (T3/T4). Catálogo MCP read-only 17 → 21 en `app/mcp/catalog.py`: se insertan
`conversations.get` y `conversations.failed_messages` tras `conversations.list`, `cases.get` tras `cases.list` y
`users.assignable` al final; todas las entradas siguen siendo `read_only` y `tier == "default"`. Documentación
`agent/skills/assistant/tools.md` actualizada (21 herramientas; las cuatro lecturas nuevas marcadas como parte del
catálogo read-only; `users.assignable` ya no figura como candidata). Test pinneados actualizados a 21 y nuevos tests
MCP de proyección, permisos/aislamiento y `cap_payload` en: `tests/integration/test_mcp_catalog.py`,
`tests/integration/test_mcp_read_projections.py`, `tests/integration/test_mcp_adapter.py`,
`tests/integration/test_mcp_server.py`, `tests/integration/test_mcp_closure_seams.py`,
`tests/functional/test_isolation_matrix.py`, `tests/unit/test_assistant_slice2_reads.py`.
TDD: RED observado antes de editar `app/mcp/catalog.py` con
`eval "$(../lumat-agent/infra/test-db.sh env)" && .venv/bin/python -m pytest -p no:warnings tests/integration/test_mcp_catalog.py tests/integration/test_mcp_read_projections.py tests/integration/test_mcp_adapter.py tests/integration/test_mcp_server.py tests/unit/test_assistant_slice2_reads.py`
→ 20 failed, 82 passed in 25.21s (fallos por catálogo aún fijo en 17). GREEN tras el cambio con el mismo comando →
102 passed in 8.86s. `bash scripts/test.sh quick` (con env de test DB) → exit 0 (gate + unit). Focales adicionales
sobre superficies editadas/afectadas: `tests/integration/test_mcp_closure_seams.py tests/functional/test_isolation_matrix.py`
→ 37 passed in 10.44s; `tests/integration/test_mcp_limits.py tests/integration/test_mcp_isolation.py` → 26 passed in 7.55s.
Sin cambios de esquema, permisos globales, panel ni operaciones Meta/producción; no se debilitó ningún test de
presupuesto del asistente (5.400/10.200).

L5: Verify independiente (gentle-ai-verify, task mxrzuyv0-3-o4sg, Risk: item 2, rango 02bc3e06e..813f4f7b6):
**PASS S1–S4**, sin hallazgos bloqueantes. Evidencia: probe independiente vía `app.mcp.adapter.call_tool` (21
entradas read-only default; 24 nombres de escritura ausentes de `list_tools` y rechazados por `call_tool` con
`not part of the MCP catalog`; `tool_names_for(role="tecnico")` excluye las cuatro lecturas nuevas y admin las
incluye; `role` como argumento rechazado en las cuatro; proyecciones exactas de cada lectura con previews
2000/6000/48/30, `has_more` en `limit=1` con 2 fallos, sin campos internos; `cap_payload` con 20 filas de longitud
máxima sin truncar). Focused pytest de 8 archivos: exit 0, 158 passed; `bash scripts/test.sh quick` exit 0; `bash
scripts/test.sh shape origin/main` exit 0 (sin superficies shape). `git diff 02bc3e06e..HEAD -- app/chat app/services
app/models app/panel` vacío; tests de presupuesto del asistente (5.400/10.200) intactos. Advisory no bloqueante: los
tests nuevos de proyección/presupuesto viven en `tests/integration/test_mcp_read_projections.py` en vez de
`test_mcp_limits.py`/`test_mcp_isolation.py` (que siguen verdes sin cambios). Probe durable del verify incorporado como
`tests/integration/test_mcp_slice6_verifier_probe.py`.

L6: Native review RDD (17-12-2026, lineage review-78d369601d24dcb6, lentes en orden canónico risk/readability/reliability,
tier high por escalación item 2, baseRef explícito 02bc3e06e, committedOnly, requestContextPath
odd/tasks/asistente-mcp-lecturas.md): aprobada y `acknowledge-approved` quemó la autoridad (target_identity
sha256:6e8ec386f92d84f9941ebbde341392262cb1bd2cc402586be152e416b096edcc, consumed_revision
sha256:2fe98e678fed84621a03651c2d7f10761abb42e3c33ac665c58de7b0c5d5808c, burn_evidence
gentle-ai.review-acknowledged/v1). Advisory no bloqueante (informacional, no reabre la review): R2-001 — en
`tests/integration/test_mcp_slice6_verifier_probe.py:28-35` la constante `WRITES` agrupa nombres que sólo prueba ausentes
del catálogo (incluye `customers.merge_preview`, que no es escritura) y no verifica que cada literal sea una escritura
registrada; conviene renombrarla a `EXCLUDED_NAMES` o separar/afirmar la clasificación de escritura, como trabajo
posterior.

L7: Suite full y cierre (17-12-2026). Corrida 1 (/tmp/slice6_full.log, job-1): abortada por pytest-timeout en
`tests/functional/test_seed_dev.py` (stall conocido; en solitario 1 passed in 10.50s). Corrida 2 (/tmp/slice6_full2.log,
job-2, árbol final): **5873 passed in 913.62s (0:15:13), EXIT=0**. Slice 6 completo en la rama
odd/asistente-mcp-lecturas (base origin/main 02bc3e06e), commits: af4fbd14f (ficha), 813f4f7b6 (catálogo MCP 17 → 21,
tests pinneados, pruebas MCP de proyección/permisos/aislamiento/`cap_payload`, docs), 56a5b7828 (probe del verify + L5) y
este commit de cierre. Verify independiente PASS S1–S4 sin bloqueantes; native review RDD aprobada y quemada; suite
full 5873 passed exit 0; sin cambios de esquema, sin permisos globales nuevos, sin panel tocado, sin operaciones Meta ni
producción; MCP continúa exclusivamente de lectura (21 herramientas). Sin push, PR ni merge: requieren autorización
explícita del owner; antes del PR hay que integrar origin/main si avanzó, correr `bash scripts/test.sh shape origin/main`
y la suite full sobre el árbol combinado, con cuerpo Summary / Risk / Verification / Notes y sin labels.
