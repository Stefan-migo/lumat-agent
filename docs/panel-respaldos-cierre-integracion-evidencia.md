# Panel Respaldos F2 — evidencia del cierre de cobertura e integración local

Registro sanitizado de la fase autorizada tras el informe diferencial de estabilización.
Publicación continúa en estado NO-GO; sin push/PR/merge a main/rebase/deploy/VPS ni operaciones
remotas. Sin credenciales reales ni recursos de producción.

## Estado de la rama

| Dato | Valor |
|---|---|
| Rama / worktree | `odd/panel-respaldos-f2` en `../lumat-agent-odd-panel-respaldos-f2` |
| HEAD | `235feaadcc32cc053d4b5c89c496cbe69d073932` |
| `origin/main` | `c98985cacc9f184fac999f0d44336398c0cd382a` (referencia local, sin fetch) |
| Adelante / atrás vs `origin/main` | **54 adelante / 0 atrás** (merge local incorporado) |
| Diff vs `origin/main` | 124 archivos, +22 332 / −80 |
| HEAD previo al merge | `c247ff5dfb23c7adff9b6daf6484f5189984aca1` |
| Referencia local de recuperación | rama `backup/f2-pre-merge-origin-main` → `c247ff5dfb23c7adff9b6daf6484f5189984aca1` |
| Rama auxiliar de revisión | `review/panel-respaldos-f2-slices` (`64596fa86`) sin tocar |

### Commits de la fase

| Commit | Contenido |
|---|---|
| `776ec060d` | `test(backups): cover S17 authorization scenarios 2, 8 and 9` |
| `c247ff5df` | `docs(odd): record coverage phase and mark S17 scenarios 2, 8 and 9 covered` |
| `4553c44ea` | `Merge origin/main into odd/panel-respaldos-f2` |
| `498e8cc8d` | `test(infra): align merged monitor fixtures with backup and ops checks` |
| `235feaadc` | `fix(f2-recovery): isolate merged monitor ops checks in verification harness` |

## Etapa 1 — cobertura S17.2 / S17.8 / S17.9

Diagnóstico previo (read-only): los tres escenarios eran **ausencia de cobertura, no defecto
funcional** (el contrato S17 ya se cumplía en `app/backup_gateway/app.py`, `access.py`,
`internal_audit.py`, `state.py`, `cli.py`, `users.py`). No se modificó código productivo ni la
política de autenticación.

Tests deterministas nuevos en `tests/integration/test_backup_gateway_authorization_lifecycle.py`
(panel + gateway + DB reales, verificador de acceso real vía ASGI):

| Escenario | Test |
|---|---|
| S17.2 | `test_live_gateway_session_without_valid_panel_session_is_denied_and_revokes_pending_ticket` |
| S17.8 | `test_new_owner_registers_own_credentials_and_public_key_after_transfer` |
| S17.9 (cambio de contraseña) | `test_owner_password_change_revokes_other_devices_gateway_and_pending_ticket` |
| S17.9 (recuperación administrativa) | `test_administrative_passphrase_recovery_invalidates_gateway_session_and_ticket` |

Resultado: `bash scripts/test.sh db tests/integration/test_backup_gateway_authorization_lifecycle.py`
exit 0, **7 passed** (9.4 s). Verificación independiente (`gentle-ai-verify`): PASS en los cuatro
tests, sin aserciones tautológicas, matriz de `docs/panel-respaldos-advisories.md` actualizada
(filas 2, 8 y 9 = COVERED). Brechas residuales informadas: S17.8 usa `StateStore.transfer_owner`
directo (no el CLI `transfer-owner`, cubierto por unit tests) y el detalle 403 de S17.9b se infiere
de `auth_generation`.

## Etapa 2 — merge local de `origin/main`

- Conflicto textual real único: `tests/integration/test_migrations.py` (lista esperada de
  migraciones). Resuelto conservando `087_notification_recipients`, `088_automation_multichannel`,
  `089_backup_owner`, `090_message_recipient_phone` en orden; paridad verificada contra
  `db/migrations/*.sql` (89 archivos) y contra ambos padres.
- 8 archivos modificados en ambas ramas fusionaron sin conflicto textual; verificación semántica
  confirmó que ambas ramas conservan sus funcionalidades: `app/models.py` (`backup_owner` +
  `recipient_phone`/constraints/`NotificationRecipient`), `infra/monitor.sh` (check de respaldo
  vía `backup_manifest.py` + contenedor ops/heartbeats/snapshot de destinatarios),
  `web/DESIGN_SYSTEM.md` (Notificaciones + Respaldos), `web/src/api.ts`, `web/src/types.ts`,
  `web/src/components/pages/Settings.tsx` (`BackupsPanel` + `NotificationRecipientsSection`),
  `Settings.test.tsx`.
- **Riesgos semánticos resueltos tras el merge (los detectaron los tests, no Git):**
  1. `infra/monitor.sh` fusionado añade checks de ops container y heartbeats; las fixtures de
     `tests/unit/test_backup_manifest.py` y `tests/integration/test_infra.py` no los satisfacían →
     se extendieron los stubs/fixtures (`498e8cc8d`) preservando las aserciones de ambas ramas
     (respaldo F2 + checks de main).
  2. `scripts/verify_f2_recovery.py` ejecuta `monitor.sh` real en entorno aislado; el monitor
     fusionado exige docker inspect/heartbeats → se añadió un shim de `docker` aislado en
     `temp_root/monitor-bin` y assertions de ops/heartbeats OK (`235feaadc`).
- La rama auxiliar de revisión no fue modificada ni integrada.

## Etapa 3 — verificaciones sobre el árbol integrado

Entorno local comprobado antes de correr: Docker 29.10.2 / compose v5.8.1, node v22.22.2 /
npm 10.9.7, imágenes base locales (`ghcr.io/astral-sh/uv:python3.14-bookworm-slim`,
`python:3.12-slim-bookworm`, `nginx:1.27-alpine`, `pgvector/pgvector:pg16`), `web/node_modules` y
`web/storybook-static` presentes, 54 GB libres en `/home`, 7.3 GB en `/tmp`, 6 GB de RAM
disponible. Descargas externas autorizadas por el owner: `docker pull node:22.22.2-alpine` y
descarga del binario oficial `age v1.4.0` + checksums desde GitHub. `npm ci --offline` no usó red.

| Verificación | Resultado | Detalle |
|---|---|---|
| `bash scripts/test.sh shape origin/main` | **exit 3** | Esperado: cambiaron `app/models.py` y `db/migrations/089_backup_owner.sql` → `full` obligatorio |
| `bash scripts/test.sh quick` | **exit 0** | gate + unit |
| `bash scripts/test.sh db tests/integration/test_backup_gateway_authorization_lifecycle.py` | **exit 0** | 7 passed (9.4 s) |
| `bash scripts/test.sh focused tests/integration/test_infra.py` | **exit 0** | 28 passed |
| `bash scripts/test.sh focused tests/unit/test_backup_manifest.py` | **exit 0** | 22 passed |
| `npm ci --offline` (en `web/`) | **exit 0** | 0 vulnerabilidades; sin red |
| `npm run build` (tsc -b + vite) | **exit 0** | construido |
| `npm test` (vitest) | **exit 0** | 134 archivos, 1873 tests (184.3 s) |
| `docker compose` dev config (env sintético) | **exit 0** | `--env-file` sintético |
| `docker compose` prod overlay config (env sintético) | **exit 0** | `GIT_SHA` sintético |
| `scripts/verify_f2_recovery.py` | **exit 0** | 20.7 s; age oficial v1.4.0 con checksum verificado; 10/10 queries; 5/5 constraints; cleanup 0; monitor OK (backup + ops/heartbeats) |
| `scripts/verify_f2_containers.py` | **exit 0** | 198.4 s; proyecto aislado `lumatf2c-2717831-c4b2f04f`; 4 servicios; 131 filas auditoría; 41 secretos sin fuga; cleanup 0 |
| `bash scripts/test.sh full` | **exit 0** (corrida 3) | 22m12s; suite completa al 100 %, sin fallos ni errores |

### Corridas del full

1. Corrida 1 (`12m02s`, en paralelo con la suite frontend): abortada por timeout (120 s) de
   `tests/functional/test_seed_dev.py::test_dev_seed_populates_dashboard_and_composer`, atribuible
   a carga concurrente; ese test pasa aislado en 16 s.
2. Corrida 2 (`22m30s`, sola): 1 fallo en
   `tests/functional/test_conversation_flows.py::test_cm2_complete_capture_persists_consent_and_ficha`
   (`NoResultFound` en la conversación); el mismo test pasa aislado en 59.6 s y el flujo de
   conversación no fue tocado por F2 (solo cambió en `origin/main`, con CI propia verde) → no
   relacionado con el merge F2; apariencia de flakiness bajo carga.
3. Corrida 3 (sola, de confirmación): **exit 0** en 22m12s, suite completa al 100 %, sin `FAILED`/`ERROR`; confirma que el fallo de la corrida 2 era flaky y ajeno al merge.

## Verificación independiente y RDD

- `gentle-ai-verify` (resolución del merge y adaptaciones): **PASS** en los 5 ítems (lista de
  migraciones, 8 archivos fusionados, commits de adaptación sin debilitar aserciones, refs de
  recuperación y rama auxiliar, árbol limpio y sin marcadores de conflicto). Nota: la rama auxiliar
  `review/panel-respaldos-f2-slices` tiene dos movimientos de reflog previos al merge (12:51 y
  13:20) sobre la ficha; sin cambios desde el merge.
- `gentle-ai-verify` (tests S17 nuevos): **PASS** en los cuatro tests y en la matriz.
- RDD sobre el delta post-merge (`4553c44ea..235feaadc`, 3 archivos, 64 líneas): lineage
  `review-8847f932ebace710`, lentes risk + reliability, **aprobada y autoridad quemada**
  (`consumed_revision: sha256:2b3e8ad876cf1d6d5f65a8a8070ea88352a6a454b2caef84d645d09750ccc114`),
  sin advisories. La integración completa (124 archivos vs `origin/main`) excede el presupuesto de
  lentes de una sola lineage; su revisión nativa corresponde por slice/PR en la publicación
  (mismo criterio que las aprobaciones históricas S1–S14).

## Riesgos residuales y bloqueantes

- Publicación: NO-GO vigente (decisión del owner). Bloqueante de publicación: ninguno técnico
  abierto tras las verificaciones; queda la revisión nativa por PR y la decisión de entrega.
- Deuda registrada por decisión del owner: S4 R4-005 (política de auth actual sin cambios),
  STAB-4 (allowlist sin proxies/`DOCKER_DEFAULT_PLATFORM`), STAB-5 (close sin shield en la rama
  `Exception`; el slot igual se libera).
- Brechas de cobertura residual menores informadas por el verificador (no bloqueantes): S17.8 no
  ejercita el CLI `transfer-owner` desde el test de integración; detalle 403 de S17.9b inferido.
- Flakiness observada en `test_conversation_flows.py::test_cm2_complete_capture_persists_consent_and_ficha`
  bajo carga (preexistente al merge; fuera del alcance F2; registrar para el backlog del proyecto).
- `verify_f2_recovery.py` descarga el binario `age` de GitHub en runtime (checksum fijado,
  fail-closed); en entornos sin red requiere autorización o un espejo local.

## Propuesta definitiva de división en PRs

La rama ya está integrada con `origin/main` (`c98985cac`); para publicación se propone una cadena
de PRs por área construida desde `main` con el contenido de los archivos agrupados (el árbol final
de la rama es la fuente de verdad; los archivos del corte se copian tal cual, manteniendo el
conflicto de migraciones ya resuelto):

| PR | Alcance (archivos) | Depende de | Validación |
|---|---|---|---|
| PR1 — Respaldo operativo nivel A | `infra/backup.sh`, `infra/restore-test.sh`, `infra/monitor.sh` (parte F2 sobre el monitor de main), `infra/backup_manifest.py`, `tests/unit/test_backup_manifest*.py`, `tests/integration/test_infra.py` | — | `shape`/`full` (toca `infra/`), focused unit+integration, revisión nativa RDD del slice |
| PR2 — Capacidad owner + revocación + migración 089 | `db/migrations/089_backup_owner.sql`, `app/models.py` (`backup_owner`), `app/panel/provision_backup_owner.py`, `app/panel/deps.py`, `app/panel/api/routes/{auth,users,internal_audit}.py`, `app/services/panel_sessions.py`, tests funcionales/integración de auth (incluidos los 7 tests S17), `tests/integration/test_migrations.py`, `tests/functional/test_auth.py` | — (puede ir primero) | `shape`/`full` (migración + `models.py`), focused auth/S17, revisión nativa del slice |
| PR3 — Backup gateway | `app/backup_gateway/*`, `infra/Dockerfile.backup-gateway`, `infra/backup-gateway/*`, `infra/nginx/snippets/backup-gateway-pass.conf`, `infra/nginx/panel.lumat.cl.conf` (ruta backups), `infra/docker-compose.yml`/`.prod.yml` (servicio y wiring), `tests/unit/test_backup_gateway*.py`, `tests/functional/test_backup_gateway_internal_audit.py` | PR1 (manifest/checksum), PR2 (owner/auth) | focused gateway unit/functional, `docker compose config` dev/prod, revisión nativa del slice |
| PR4 — Panel Respaldos | `web/src/components/pages/BackupsPanel.*`, `web/src/components/pages/backupsAgeKey.*`, `web/src/api.ts`, `web/src/types.ts`, `web/src/components/pages/Settings.tsx`, `Settings.test.tsx`, `web/src/stories/pages/Settings.stories*`, `web/DESIGN_SYSTEM.md` (sección Respaldos), `tests` frontend asociados | PR3 (contrato HTTP/cookies) | `npm ci` → `npm run build` (tsc -b) → `npm test`, revisión nativa del slice |
| PR5 — Verificación y documentación | `scripts/verify_f2_recovery.py`, `scripts/verify_f2_containers.py`, `scripts/f2_keygen_recovery.mjs`, `web/scripts/capture-backups-storybook-evidence.mjs`, `tests/unit/test_verify_f2_*`, `docs/panel-respaldos-*.md`, `docs/evidence-f2/*`, `odd/tasks/panel-respaldos-*.md` | Todos | `gate` + tests unitarios de scripts; pasivo en runtime; revisión nativa del slice |

Notas de entrega: (1) cada PR debe correr `quick` + tests de su área y `full`/`frontend` cuando
corresponda (AGENTS: `full` obligatorio en cierre de feature y antes de PR; CI del repo corre
`test` + `panel`); (2) cada slice requiere su propia evaluación/revisión nativa bajo el switch RDD
(las aprobaciones quemadas de esta fase cubren SHAs que cambiarán al re-cortar); (3) la rama
auxiliar `review/panel-respaldos-f2-slices` no se mergea; (4) el orden real de dependencias es
PR1/PR2 (paralelos) → PR3 → PR4 → PR5; (5) migración 089 entre 087/088 y 090 sin conflicto de
objetos.
