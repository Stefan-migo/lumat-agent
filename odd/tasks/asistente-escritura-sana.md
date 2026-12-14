# Asistente: escritura sana y aprobaciones sin fantasmas

Los tres hallazgos reales del reporte de testeo de herramientas del 14-12-2026: dos 500 por
`IntegrityError` que envenena la sesión SQLAlchemy y un error visible al aprobar una escritura que
ya se aplicó. Sale del triaje de `review-testeo-herramientas.md` (hilo panel 71).

## Specs

### S1 — `project.create` no devuelve 500

> "1. **`project.create` — internal server error.** No crea proyecto. El proyecto que apareció en la
> primera prueba era huérfano y quedó archivado."

Crear un proyecto cuyo slug normalizado ya existe para el mismo owner devuelve un error de
herramienta legible (nombre del slug en conflicto), no un interna server error. La respuesta HTTP del
plan de aprobación es 200 con el error de la herramienta en la evidencia, nunca 500.

### S2 — `project.merge` no devuelve 500

> "2. **`project.merge` — internal server error.** Falla antes de ejecutar; no fusiona."

Fusionar un proyecto cuyo slug ya existe como alias del target (o repetir el merge) devuelve un error
de herramienta legible, no un 500. Ningún proyecto ni alias queda a medio escribir.

### S3 — La sesión no queda envenenada por una herramienta

> "**Error real confirmado** | `project.create`, `project.merge`"

Cualquier excepción de base de datos dentro de un handler de herramienta se revierte a un savepoint:
la sesión queda usable para el resto del request (auditoría, estado del mensaje, flush de
`approve_plan`). El mensaje del error no filtra texto crudo del driver.

### S4 — Aprobar una escritura no muestra error si ya se aplicó

> "6. **Error cosmético al aprobar escrituras en el panel:** en algunos casos muestra error pero la
> escritura sí se aplica (visto en `project.create`). Riesgo de duplicados por reintentos de
> aprobación."

Un POST duplicado de la misma aprobación ya consumida (mismo `run_id` y token ya registrado) responde
éxito idempotente y no re-ejecuta la escritura; un token inválido, expirado o de otro run sigue
respondiendo 409. En el panel, aprobar no permite doble submit mientras está en vuelo y un replay de
la aprobación consumida no pinta el 409 como error ni vuelve a habilitar botones sobre una decisión
ya tomada.

### S5 — `chatbot.simulation_enabled` con toggle admin en el panel

> "El que dice activar chatbot simulate enabled. no lo ecnuentro en la configuracion del panel. al
> parecer no esta expuesto al frontend."

> "`chatbot.simulate` / `chatbot.eval_regression` — bloqueadas. Requieren
> `chatbot.simulation_enabled`, que no es escribible por el agente; debe activarse desde el panel."

Decisión del owner (L6): el panel expone un control (solo admin) en Configuración → Integraciones →
Capacidades que prende y apaga `chatbot.simulation_enabled`; el guardado pasa por una ruta del panel
que registra auditoría (`settings.change`) y `GET /panel/api/settings` expone el estado actual. El
contrato S19 (`tests/functional/test_invariant_contract.py`) incorpora un allowlist explícito y
documentado con esa única clave: ningún otro switch puede escribirse desde el panel y el test falla
si el allowlist crece o si la clave permitida deja de ser la de simulación. El asistente sigue sin
poder escribirla (`ASSISTANT_WRITABLE_SETTINGS` no cambia).

## Tasks

T1 | S1-S3 | writer | 2ed29400a
T2 | S4 | writer | 27fd79cd3
T3 | S5 | writer | bba15a712
Doc | — | — | e645887dd

## Log

L1: "El que dice activar chatbot simulate enabled. no lo ecnuentro en la configuracion del panel. al
parecer no esta expuesto al frontend." (adjunto: review-testeo-herramientas.md)

L2: Reporte de testeo, hallazgos verbatim:
"1. **`project.create` — internal server error.** No crea proyecto. El proyecto que apareció en la
primera prueba era huérfano y quedó archivado.
2. **`project.merge` — internal server error.** Falla antes de ejecutar; no fusiona.
3. **`chatbot.simulate` / `chatbot.eval_regression` — bloqueadas.** Requieren
`chatbot.simulation_enabled`, que no es escribible por el agente; debe activarse desde el panel. La
regresión además necesita baseline en `odd/evals/`.
4. **`automation.create_rule` — falla esperada.** Hoy es solo un instalador de recetas disponibles y
ya están todas instaladas; no es bug.
5. **`tone.style` solo acepta** `cercano`, `formal` o `directo`. Valores fuera de esa lista se
rechazan antes de escribir.
6. **Error cosmético al aprobar escrituras en el panel:** en algunos casos muestra error pero la
escritura sí se aplica (visto en `project.create`). Riesgo de duplicados por reintentos de
aprobación.
7. **Loop de reintentos en `project.rename`:** se ejecutó 5 veces por no detenerse al primer
resultado. Regla adoptada: un rename por pedido; si el resultado es dudoso, preguntar antes de
reintentar."

L3: Decisión del owner: «Arreglar los bugs del testeo primero» — "Savepoint/rollback por tool +
unicidad en projects.create/merge, toggle de chatbot.simulation_enabled y guarda de aprobación.
Ficha ODD corta, con tests."

L4: Triaje read-only (explorer, 15-12-2026): causas raíz confirmadas —
- `execute_tool` (`app/chat/assistant/tools/registry.py:1682-1692`) captura la excepción y devuelve
  error sin rollback; `projects.create` (`app/services/projects.py:147-190`) no valida unicidad de
  slug antes del `flush` → `IntegrityError` de `uq_projects_owner_normalized_slug`
  (`app/models.py:197-206`); `projects.merge` agrega `ProjectAlias(alias=source.slug)`
  (`projects.py:598`) contra `UniqueConstraint(owner_id, alias)` (`models.py:226-235`);
  `approve_plan` (`app/services/agent_chat.py:1029-1036`) flush/commit sobre la sesión envenenada →
  `PendingRollbackError` → 500.
- Aprobación: `web/src/components/pages/AgentChat.tsx:964-977` sin guarda de doble submit; el
  segundo POST recibe 409 `"approval is invalid, expired, or already consumed"`
  (`app/panel/api/routes/chat.py:543`); `handleEvent` (`AgentChat.tsx:629-641`) re-emite la
  aprobación pendiente desde los eventos persistidos; `approve_plan` marca el mensaje `failed` si
  el estado no es `completed` (`agent_chat.py:1029`).
- `chatbot.simulation_enabled`: sin UI ni ruta que la escriba; fuera de
  `ASSISTANT_WRITABLE_SETTINGS` (`app/services/settings.py:1508-1540`); única lectora
  `registry.py:711-718`; contrato `tests/functional/test_invariant_contract.py:139`.

L5: Bloqueo de contrato para S5: `test_no_panel_settings_route_writes_a_toggle_key` escanea
`app/panel/api/routes/settings.py` y falla si una ruta guarda una clave con segmento de switch.
Precedente `hours.closure_enabled` en `docs/ops.md:488-517` (panel muestra, operador prende).
Decisión pendiente del owner.

L6: Decisión del owner para S5: «Toggle admin en el panel, excepción al contrato» — "Agrego el
switch en Configuración (solo admin), ruta POST /settings/simulation, y amplío el contrato con un
allowlist explícito y documentado para este flag de diagnóstico. Cumple lo que pediste: lo activás
vos desde el panel."

L7: Entrega del 15-12-2026 en la branch odd/asistente-escritura-sana, desde origin/main a98369f04:
commits e645887dd (doc), 2ed29400a (T1), 27fd79cd3 (T2), bba15a712 (T3). 1205 líneas autoradas en 4
slices (T1 ~450, T2 ~330, T3 ~420); para publicar, evaluar PR encadenado por slice.

Verificación: verifier independiente (mxnjy6pd-a-c7q1) devolvió pass/met en S1-S5 sin regresiones.
Tests observados — funcionales: 25 passed (test_invariant_contract + test_api_settings);
test_api_projects duplicate slug 1 passed; integración: test_assistant_project_approval_decision 11
passed, test_assistant_chat -k approv 10 passed, test_assistant_harness_compatibility -k "approval
or replay" 2 passed, write_chain_reject probes 5 passed; unit+spec: 138 passed; web: tsc -b +
vite build ok y vitest 192 passed (Settings, Settings.stories, AgentChat). Probes independientes:
7 passed. Baselines preservados: duplicate-slug 409 y toggle guard.
Nota de entorno: el worktree no tiene infra/.env local; los tests con DB corrieron contra la DB de
test del worktree principal con `eval "$(../lumat-agent/infra/test-db.sh env)"` y el python del
principal. Para el gate estándar falta copiar el env local (bloqueado por la política del harness).

L8: Full suite de cierre (15m): 3 fallos, todos corregidos en fa7a8bc53 (fix sobre T3/T2):
`tests/functional/test_api_kb_settings.py::test_settings_get_returns_all_sections_and_snapshot`
no esperaba la clave `chatbot` en GET /settings (expectativa actualizada con el assert del estado
inicial); `test_assistant_write_chain_verifier_probes.py::test_s2_second_approval_binds_step_two_args_and_spent_token_rejected`
y `test_assistant_write_chain_timeline_verifier_probes.py::test_s2_spent_token_cannot_authorize_an_identical_next_write`
revelaron que el replay idempotente de S4 respondía con un token gastado aunque el hilo estuviera
estacionado en una aprobación nueva pendiente del mismo run: `_consumed_replay_message` ahora
rechaza el replay si `assistant_state.approval.status == "pending"`. Los 23 probes de cadena de
escritura, los 23 tests de aprobación compat/chat/decision y el test de GET /settings pasan.
Candidato nuevo → requiere re-assess/review con RDD on.

L9: Cierre del 15-12-2026. Re-assess + native review del candidato nuevo (base a98369f04..6a8cc5eb9):
aprobada y acknowledgeada, lineage review-8280f9154cabeab3, authority burned, 7 hallazgos advisory
no bloqueantes (sin corrección). Full suite de cierre: `pytest tests/ -q -p no:warnings` con
pipefail, exit 0, 0 FAILED/ERROR, progreso hasta 100% (log
/tmp/gpX78pP0/full-asistente-escritura.log). Commits finales de la branch: e645887dd, 2ed29400a,
27fd79cd3, bba15a712, 1573b0fa6, fa7a8bc53, 6a8cc5eb9. Push/PR queda a decisión del owner.
