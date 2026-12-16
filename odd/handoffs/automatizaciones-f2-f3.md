# Handoff — publicar F2 y arrancar F3 (Automatizaciones)

Fecha de cierre de sesión: 2026-12-16. Mirror en Engram: `handoff/automatizaciones-f2-f3` (id 7480); resumen de sesión: id 7481; ficha F2: `odd/automatizaciones-destinatarios/tasks` (id 7475).

## Estado

- **F0** (`automatizaciones-observabilidad`): mergeada en `main` — PR #977.
- **F1** (`automatizaciones-ciclo-seguro`): mergeada en `main` — PR #978.
- **F2** (`automatizaciones-destinatarios`): implementada y verificada **localmente**, sin publicar.
  - Worktree: `/home/stefan/repos/lumat-agent-odd-automatizaciones-destinatarios`
  - Branch: `odd/automatizaciones-destinatarios`, base `9447d61a0`
  - Ficha: `odd/tasks/automatizaciones-destinatarios.md` (Specs S1–S22, Tasks T1–T4, Log L1–L4)
  - Commits: `8b7f40e2a` doc · `8db6a32ec` T1 · `b2b19bf3a` T2 · `a1c6566aa` T3 · `cf804ff5c` T4 · `523627018` docs · `6d919c651` test-fix · `381ac1b8d` docs · (+ este handoff)
  - Verificación: verify independiente S1–S22 MET sin blockers; RDD assess `reviewDue=false` (medium, under_budget); frontend `npm ci` → `npm run build` (tsc -b) → `npm test` 1705 passed; backend `scripts/test.sh gate` exit 0, unit 2769 passed, focales verdes; full suite en base aislada 5583 passed + 4 errors solo de tests (dependían del placeholder `+56912345678`; corregidos en `6d919c651`; re-run afectado 104 passed). Todo commiteado; worktree limpio.
- Sin push, sin PR, sin merge, sin limpieza: **pendientes de autorización del owner** (al cierre estaba insinuada).

## Paso 1 — Publicar F2

1. `cd /home/stefan/repos/lumat-agent && git fetch origin` — al cierre `origin/main` = `c18ad89e4` (PR #979 ajeno).
2. En el worktree F2, mergear `origin/main` en la rama y resolver conflictos si aparecen.
3. Correr la full suite sobre el árbol combinado (AGENTS lo exige tras mergear `origin/main`) usando la **base de test aislada** (nunca la compartida `lumat`; otras sesiones corren suites allí y colisionan `TRUNCATE`):
   ```bash
   cd /home/stefan/repos/lumat-agent && eval "$(PYTHON=/home/stefan/repos/lumat-agent/.venv/bin/python infra/test-db.sh env)"
   export DATABASE_URL="${DATABASE_URL%/*}/lumat_automatizaciones_destinatarios"
   export TEST_ADMIN_DB_URL="${TEST_ADMIN_DB_URL%/*}/lumat_automatizaciones_destinatarios"
   cd /home/stefan/repos/lumat-agent-odd-automatizaciones-destinatarios
   .venv/bin/python -m pytest tests/ -o addopts="" -q 2>&1 | tail -10
   ```
   Correr en background (~16 min), un solo pytest a la vez.
4. `git push -u origin odd/automatizaciones-destinatarios`
5. Abrir PR: `gh pr create --base main --head odd/automatizaciones-destinatarios` — repo sin labels ni template; body con `## Summary`, `## Risk`, `## Verification`, `## Notes` (mismo estilo que #977/#978).
6. `gh pr checks <n> --watch --interval 20` (requeridos: `test` y `panel`).
7. Cuando CI esté verde y la rama al día: `gh pr merge <n> --merge` (merge commit; nunca `--admin`).
8. Limpieza: `rapso worktree cleanup automatizaciones-destinatarios --remote` (borra worktree + ramas local y remota).
9. Opcional: dropear la base `lumat_automatizaciones_destinatarios` del contenedor de test (`lumat-test-lumat-agent-db-test-1`, puerto 5986).

Nota: `main` local (`/home/stefan/repos/lumat-agent`) está atrasado en `81e1c9af6`; `git pull --ff-only origin main` aborta porque existe `odd/tasks/lumat-mcp.md` sin trackear y con contenido distinto al de origin. No borrarlo sin decisión del owner (respaldar/mover si se autoriza). No bloquea: `rapso worktree create` crea desde `origin/main`.

## Paso 2 — Arrancar F3 (`automatizaciones-templates`)

1. `rapso worktree create automatizaciones-templates --yes` desde main actualizado; `ln -sfn /home/stefan/repos/lumat-agent/.venv <worktree>/.venv`; crear base de test aislada propia (p. ej. `lumat_automatizaciones_templates`) o reutilizar la aislada.
2. Escribir `odd/tasks/automatizaciones-templates.md` (Specs/Tasks/Log) y commitear.
3. Alcance F3: matriz definitiva 12 recetas × template (nombre Meta exacto, idioma, categoría, variables y orden, estado de aprobación, registro local, renderer); 5 renderers nuevos (`appointment_confirmation`, `appointment_cancellation`, `appointment_no_show`, `appointment_review_request`, `customer_maintenance`) + contrato verificado de los 3 ya cableados (`appointment_reminder_24h`, `appointment_followup`, `appointment_followup_no_show`); metadata Meta en el registro local y UI de estado de templates (sin `curl` ni SQL manual); retirar receta `appointment_rescheduled` tras comprobar cobertura (no borrar su template Meta); crear template `case_new_request` (publicarlo en Meta requiere autorización del owner); no romper `arrived`/`en_route`/emergencia. Sin código de F4/F5/F6 salvo dependencias mínimas.
4. Insumos del owner para F3: cuerpos exactos de los templates de Meta (3 cableados + 5 pendientes); nombre completo de `appointment_followup_no_show` (la captura corta en `_no_sh`); código de idioma exacto (`es`); categorías/recategorización (varios Marketing; recomendado Utility para recordatorio y cancelación); credenciales Graph API read-only por canal seguro (nunca en chat); decisión/creación del template `case_new_request`.

## Resto del roadmap

- **F4** entrega verificable: estados de proveedor, correlación wamid→operación, callbacks idempotentes/tardíos, Resend SMTP vs API (insumos: logs de Resend de `emergencias@lumat.cl`, verificación de buzón/dominio, decisión API HTTP).
- **F5** panel: enviar prueba (inactiva, solo destinatarios del equipo), última/próxima ejecución, historial, estado por destinatario, motivo de fallo/omisión, reintento manual seguro.
- **F6a** plantillas operador: ventana 24 h, selección/preview/envío de templates, registro en historial.
- **F6b** continuidad chat: saliente como `Message`/conversation, origen, contexto de respuesta, sin «Hola, soy Max» si hay contexto, no intervenir en conversaciones humanas.
- **F7** aceptación integral: matriz 12 recetas × 12 puntos, validación con proveedores reales/prod, estados implementado/test/proveedor/prod/owner.

## Límites vigentes

Nada de producción/VPS/migraciones reales/templates/envíos reales/activaciones/crontab sin autorización explícita; push, PR, merge y deploy solo con autorización.

## Fichas y memoria

- `odd/tasks/automatizaciones-observabilidad.md`
- `odd/tasks/automatizaciones-ciclo-seguro.md`
- `odd/tasks/automatizaciones-destinatarios.md`
- `odd/handoffs/automatizaciones-f2-f3.md` (este archivo)
- Engram: `odd/automatizaciones-observabilidad/tasks` (7471), `odd/automatizaciones-ciclo-seguro/tasks` (7472), `odd/automatizaciones-destinatarios/tasks` (7475), `handoff/automatizaciones-f2-f3` (7480), session summary (7481).
