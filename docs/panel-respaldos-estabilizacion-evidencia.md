# Panel Respaldos F2 — evidencia de la estabilización previa a integración

Registro sanitizado y reproducible de la fase de estabilización autorizada por el owner
(NO-GO a publicación en el estado auditado; solo correcciones acotadas, evidencia y análisis).
Sin push/PR/merge/rebase/deploy/VPS. Todas las salidas abajo son resúmenes; no se guardan
credenciales, rutas internas de producción ni contenido de respaldos.

## Commits de la estabilización (rama `odd/panel-respaldos-f2`)

| Commit | Mensaje | Alcance |
|---|---|---|
| `076d968e6` | `fix(backup-gateway): release download slot on setup cancellation` | S3 R3-002: handler `BaseException` en la ruta de descarga + test de cancelación |
| `5a828e082` | `fix(f2-containers): isolate synthetic env and guard volume cleanup` | S11 R1-003/R1-002: allowlist de entorno, helpers de aislamiento/limpieza de volúmenes + tests |
| `cf599c784` | `docs(odd): record F2 stabilization scope and Etapa 1 reconciliation` | Ficha `odd/tasks/panel-respaldos-estabilizacion.md` |
| `08d621c8e` | `fix(backup-gateway,f2-containers): close residual isolation and cancellation gaps` | `--env-file` vacío controlado (bloquea autocarga de `infra/.env`), allowlist TLS, liberación síncrona del slot + tests que fijan los call sites |
| `a35b93b57` | `fix(backup-gateway): close cancelled stream without releasing a newer slot` | Corrección nativa R4-001: `close_stream()` sin lógica de limiter en la ruta de cancelación |

## Comandos ejecutados y resultados

| Comando | Resultado | Nota |
|---|---|---|
| `bash scripts/test.sh gate` | exit 0 | Colección/import de todo el backend; incluye los tests unitarios nuevos |
| `bash scripts/test.sh focused tests/unit/test_backup_gateway_download.py tests/unit/test_backup_gateway_api.py tests/unit/test_verify_f2_containers_isolation.py` | exit 0 — 34 passed | HEAD final `a35b93b57` (33 passed antes de la corrección nativa) |
| `bash scripts/test.sh unit` | exit 0 — 3331 tests | Reportado por el worker sobre `5a828e082`; no re-ejecutado en el HEAD final |
| `cd web && node scripts/capture-backups-storybook-evidence.mjs` | exit 0 — 4 PNG 539×923 | Capturas mobile `error`, `history`, `rotation`, `locked` (Storybook estático local, datos sintéticos) |

### Lo que NO se ejecutó (por restricción del owner)

- `scripts/verify_f2_containers.py`: **no ejecutado** en esta fase. El aislamiento y la limpieza se
  demostraron con tests unitarios y sondas independientes sobre copias sintéticas; ejecutarlo
  requiere la autorización del owner.
- `scripts/verify_f2_recovery.py`: **no ejecutado** en esta fase (sin cambios en ese script).
- Suite backend `full` y suite frontend `npm test` / `npm run build`: no re-ejecutadas; las
  correcciones de esta fase solo tocan el gateway, un script de verificación y tests unitarios.

## Revisiones nativas (RDD) durante la estabilización

| Lineage | Candidato | Resultado |
|---|---|---|
| `review-8b1f92e80e7a423c` | `d0ee91427..cf599c784` (primer pase: 076d968e6 + 5a828e082) | Aprobado y autoridad quemada (`consumed_revision: sha256:ff13fc848c08f6ca88b8f660de63532ad2e7a2b5e9950a38af815468dcfca8dc`). 4 advisories no bloqueantes: allowlist sin `DOCKER_TLS_VERIFY`/`DOCKER_CERT_PATH` (R1-001/R3-002/R4-001, corregidos en `08d621c8e`) y doble cancelación (R3-001, atenuado en `08d621c8e`) |
| `review-2df153f503a16f25` | `d0ee91427..08d621c8e` | `correction_required` por **R4-001 CRITICAL** (posible doble liberación del slot al cancelar y reintentar). Plan de corrección 118 líneas (presupuesto 200); corrección `a35b93b57`; validador dirigido aprobado y autoridad quemada (`consumed_revision: sha256:eba514c33bb4f1267566447c6a5d9fcc02a16c65540716af9a0742207c2bf504`). Advisories no bloqueantes: R3-001 (allowlist sin proxy/`DOCKER_DEFAULT_PLATFORM`) y R3-002 (cancelación en la rama `Exception`, preexistente) |

Las aprobaciones no autorizan publicación; la entrega sigue la política ordinaria del repositorio y
la decisión del owner.

## Verificación independiente

Verificador read-only (`gentle-ai-verify`) sobre el diff de la estabilización:

1. Primer pase (`076d968e6` + `5a828e082`): S4 (S3 R3-002) PASS; S3/S6 **FAIL parcial** porque
   `docker compose` seguía autocargando `infra/.env` desde el directorio de los compose files, y
   los tests solo ejercitaban helpers puros.
2. Segunda pasada (`08d621c8e`): S3 PASS (sonda con `.env` sintético: credenciales ficticias
   ausentes del `api.environment` resuelto; `--env-file` vacío controlado; 7/7 volúmenes con prefijo
   de proyecto; fallo de `load_config` deja `volume_isolation_confirmed=False` y `down` sin `-v`),
   S4 PASS (release síncrono + guard idempotente; test de doble cancelación falla en baseline),
   S6 PASS (focused 33 passed; gate exit 0; RED baseline 3 fallos).
3. Re-verificación posterior a la corrección `a35b93b57`: registrada en la entrada A20 de la ficha.

Riesgos residuales informados por el verificador: los `docker run` directos (helpers) heredan el
env del CLI sin forwarding `-e`/`--env-file`; `DOCKER_CONFIG`/`DOCKER_CERT_PATH` apuntan a rutas
locales del host; los tests no fijan los call sites `alt_env` y entorno de keygen de node.

## Evidencia de Etapa 3

- Registro consolidado de advisories: `docs/panel-respaldos-advisories.md` (60 filas deduplicadas,
  estado, severidad, claim verbatim cuando existe, evidencia y disposición individual; incluye
  STAB-1..5 y la correlación de los 12 escenarios S17).
- Contradicciones documentales corregidas: `docs/panel-respaldos-arquitectura.md` §8, roll-up de
  A19 en la ficha, aclaración 1789 vs 1790 tests y desambiguación de los dos "F1".
- Capturas mobile nuevas (539×923, Storybook estático local con fixtures sintéticos):
  `docs/evidence-f2/mobile-light-error.png`, `mobile-light-history.png`,
  `mobile-light-rotation.png`, `mobile-light-locked.png`; script reproducible
  `web/scripts/capture-backups-storybook-evidence.mjs`.
- Evaluación de scroll y accesibilidad con mediciones (320/375/539 px): `docs/panel-respaldos-evaluacion-ux-accesibilidad.md`.
- Propuesta conceptual (sin implementación) de GUI de recuperación externa:
  `docs/panel-respaldos-recuperacion-externa.md`.
