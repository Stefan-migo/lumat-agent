# Panel Respaldos F2 — análisis no mutante de integración y estrategia de PRs encadenados

Análisis de solo lectura contra la referencia local `origin/main` (`c98985cac`). **No se ejecutó
merge, rebase ni push.** Cifras al HEAD `a35b93b57` (antes del commit de documentación de esta fase).

> Nota posterior: el owner autorizó después el merge local de `origin/main` sobre la rama. El
> merge se ejecutó (commit `4553c44ea`) con referencia `backup/f2-pre-merge-origin-main`; la
> evidencia y el estado final están en `docs/panel-respaldos-cierre-integracion-evidencia.md`.
> Este documento conserva el análisis previo al merge como registro histórico.

## Estado de ramas

| Dato | Valor |
|---|---|
| Rama | `odd/panel-respaldos-f2` (worktree `../lumat-agent-odd-panel-respaldos-f2`) |
| Merge-base con `origin/main` | `9a9917692` (2026-12-21) |
| Adelante / atrás vs `origin/main` | **48 adelante / 70 atrás** |
| Diff vs `origin/main` (merge-base…HEAD) | **112 archivos, +20 779 / −79** |
| Migración propia de F2 | `db/migrations/089_backup_owner.sql` |

De los 48 commits, 43 son la cadena F2 original y 5 la estabilización (`076d968e6`, `5a828e082`,
`cf599c784`, `08d621c8e`, `a35b93b57`); más el commit de documentación de esta fase. Los 70 commits
de `origin/main` posteriores al merge-base son las iniciativas ya mergeadas de Automatizaciones/
Notificaciones (087/088) y `asistente-consistencia-f1` (090). Ningún commit ajeno a F2 está dentro
de la rama F2: los tests de Automatizaciones que aparecen en el árbol vienen del merge-base.

## Archivos modificados en ambas ramas (8)

`app/models.py`, `infra/monitor.sh`, `tests/integration/test_migrations.py`, `web/DESIGN_SYSTEM.md`,
`web/src/api.ts`, `web/src/components/pages/Settings.test.tsx`,
`web/src/components/pages/Settings.tsx`, `web/src/types.ts`.

### Conflictos textuales reales (1 archivo)

- **`tests/integration/test_migrations.py`** — conflicto en la lista esperada de migraciones: F2
  agrega `("089_backup_owner",)` y `origin/main` agrega `("087_notification_recipients",)`,
  `("088_automation_multichannel",)` y `("090_message_recipient_phone",)`. Resolución esperada:
  conservar las cuatro en orden (087, 088, 089, 090).
- Los otros 7 archivos fusionan **sin conflicto textual** (verificado con `git merge-file` sobre los
  tres lados: base, HEAD y `origin/main`, rc 0 y cero marcadores). El riesgo es **semántico**.

### Riesgos semánticos por archivo (auto-merge limpio, revisión manual necesaria)

| Archivo | F2 cambia | `origin/main` cambia | Riesgo semántico |
|---|---|---|---|
| `app/models.py` | `User.backup_owner` (migración 089) | `Message.recipient_phone`, `AutomationInstallation.send_modality`/`primary_channel` con constraints, `NotificationRecipient` | Bajo: entidades distintas, sin solapamiento de columnas/índices; verificar que la lista de migraciones y el seed sigan coherentes |
| `infra/monitor.sh` | validación de tamaño/SHA-256/gzip y manejo de manifiesto sin intento | liveness de worker/sweep y destinatarios de alerta sincronizados (+156 líneas) | **Alto**: script shell con lógica compartida de `alert()` y códigos de salida; el auto-merge no garantiza que ambas semánticas convivan. Requiere ejecución manual de `check-backup`/monitor sobre fixtures antes de integrar |
| `tests/integration/test_migrations.py` | lista de migraciones (conflicto textual) | lista 087/088/090 | Conflicto real; resolver preservando las cuatro |
| `web/DESIGN_SYSTEM.md` | sección Configuración → Respaldos | documentación de Configuración de notificaciones/automatizaciones | Medio: mismas secciones; revisar que las entradas de página no se dupliquen ni queden huérfanas |
| `web/src/api.ts`, `web/src/types.ts` | `backup*` endpoints/tipos y `postJson` | tipos y endpoints de notificaciones/automatizaciones | Medio: colisiones de nombres y del helper compartido `postJson`; correr `tsc -b` tras integrar |
| `web/src/components/pages/Settings.tsx`, `Settings.test.tsx` | sección Respaldos + stories | sección de destinatarios/entrega multicanal | **Medio-alto**: mismo componente y mock de API en tests; verificar orden de secciones, lista de claves mockeadas y cobertura de stories |

## Migraciones 087–090

| Archivo | Rama | Toca |
|---|---|---|
| `087_notification_recipients.sql` | `origin/main` | `CREATE TABLE notification_recipients` |
| `088_automation_multichannel.sql` | `origin/main` | `ALTER TABLE automation_installations` |
| `089_backup_owner.sql` | **F2** | `ALTER TABLE users ADD COLUMN backup_owner` + índice único parcial |
| `090_message_recipient_phone.sql` | `origin/main` | `ALTER TABLE messages` |

- **Sin colisión de numeración** (089 está libre en `origin/main`) y **sin solapamiento de objetos**
  (089 solo toca `users`).
- `db/migrate.sh` aplica cada `.sql` en orden léxico de nombre, en transacción propia, registrando
  el stem en `schema_migrations`; en un entorno donde 087/088/090 ya corrieron, agregar 089 la
  aplica sola. `IF NOT EXISTS` hace la re-ejecución segura.
- Arriesgado solo en bases locales antiguas que hubieran aplicado un `087_backup_owner.sql`
  intermedio (documentado en `docs/panel-respaldos-operacion.md` §4.1/§6.3: reparación manual del
  registro).
- Rollback: 089 es aditiva; se recomienda dejar columna e índice. El SQL reverso comentado está en
  el propio archivo.

## Estrategia de PRs encadenados revisada

La cadena debe entregar slices **funcionales y verificables** y respetar las dependencias reales:
la autorización del propietario (migración 089 + `backup_owner` + endpoints internos) es prerequisito
del gateway; el gateway es prerequisito del panel; los scripts de verificación y la documentación
van al final; el hardening operativo del respaldo (nivel A) es independiente.

1. **PR1 — Base de datos y autorización del propietario.** Migración 089, `User.backup_owner`,
   CLI `provision_backup_owner`, revocación de sesiones/remember y endpoint interno de autorización
   (`app/panel/*`, tests funcionales/integración de auth). Verificable por pytest sin gateway.
2. **PR2 — Endurecimiento operativo del respaldo (nivel A).** `infra/backup.sh`,
   `infra/restore-test.sh`, `infra/monitor.sh`, `infra/backup_manifest.py` y sus tests unitarios.
   Independiente de PR1; verificar convivencia con el `monitor.sh` de `origin/main`.
3. **PR3 — Servicio backup-gateway.** `app/backup_gateway/*`, `infra/Dockerfile.backup-gateway`,
   `infra/backup-gateway/*`, compose dev/prod, snippet nginx, `scripts/f2_keygen_recovery.mjs`,
   tests unitarios del gateway. Depende de PR1 (verificación de autorización viva del panel) y de
   PR2 (manifest/checksum).
4. **PR4 — Sección Respaldos del panel.** `BackupsPanel*`, `backupsAgeKey*`, `web/src/api.ts`,
   `types.ts`, `Settings*`, stories/tests, `DESIGN_SYSTEM.md`. Depende de PR3 (contrato HTTP y
   cookies del gateway).
5. **PR5 — Verificación y documentación.** `scripts/verify_f2_recovery.py`,
   `scripts/verify_f2_containers.py` (con los arreglos de aislamiento), `web/scripts/capture-backups-storybook-evidence.mjs`,
   `docs/panel-respaldos-*.md`, `docs/evidence-f2/*`, ficha ODD. Pasivo; depende de todos.

Cada PR debe (a) integrar `origin/main` sobre su base antes de abrirse (hoy la rama está 70 commits
atrás), (b) correr `scripts/test.sh gate` + tests del slice + `npm run build`/`npm test` si toca
`web/`, (c) declarar qué `S#` cubre y (d) pasar la evaluación/revisión nativa del rango comprometido
bajo el switch RDD, porque las aprobaciones quemadas de la estabilización cubren los SHAs actuales
y cambiarán al re-slicear. La rama auxiliar `review/panel-respaldos-f2-slices` (`64596fa86`) es
solo de revisión y no se mergea.

## Riesgos de despliegue, compatibilidad y rollback

- **Nuevo sidecar `backup-gateway`**: read-only, tmpfs `/tmp`, `cap_drop ALL`, UID 10001, sin puertos
  publicados; la API pierde el mount `backups:ro`; nginx enruta `/panel/api/backups/` al gateway con
  resolver perezoso (falla solo en rutas de respaldo si el sidecar cae).
- **Credenciales/env**: `BACKUP_GATEWAY_AUDIT_TOKEN` debe existir en API y gateway; si falta, las
  rutas protegidas devuelven 503 fail-closed. El gateway es mono-worker y guarda sesiones/tickets en
  memoria: un reinicio invalida ambos y exige reautenticación (las cuotas 5/h y 1 concurrente sí son
  persistentes).
- **Custodia**: la clave privada age vive solo en el navegador; perderla vuelve irrecuperables los
  `.age` existentes. Perder el volumen `backup-gateway-state` obliga a re-aprovisionar passphrase y
  clave pública.
- **Migración**: 089 aditiva; dejarla aplicada en un rollback.
- **Rollback de la ruta de descarga**: revertir compose/nginx elimina la descarga por completo (no
  hay fallback por la API); el respaldo/manifest/monitor de nivel A siguen funcionando. Conservar
  `lumat_backups` y `backup-gateway-state`.
- **Ventana de integración**: 70 commits de `origin/main` por detrás; el merge debe hacerse y
  re-verificarse (`full` + `shape origin/main` + frontend build/test) antes de publicar.
