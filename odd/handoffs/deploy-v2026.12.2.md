# Deploy v2026.12.2 — plan de preparación

Preparado el 2026-12-04 sobre `main` = `378c80d70`. **No ejecutado.** Este documento es el plan; el
deploy lo decide y lo corre el owner, con acceso SSH como `deploy` (runbook: `docs/ops.md` §2.1).

## Qué entra

Veinte PR fusionados desde `v2026.12.1`, 83 commits. No es una release de panel: mueve esquema.

| Bloque | PR | Qué |
|---|---|---|
| Equipo | #928 | equipo físico vs mención en conversación, confirmación y vínculo con identidad explícita |
| Avisos | #929 | preferencias de aviso interno por usuario y evento |
| Automatizaciones | #930 | desactivar o quitar cancela lo encolado y conserva rastro |
| Estado del cliente | #931, #932 | estado derivado de hechos vigentes; iniciar evaluación y motivo de rechazo |
| Ficha | #926, #924, #925, #933, #934 | edición del caso, datos capturados, memo sin procedencia inventada, tipos canónicos, 320 px |
| Notificaciones | #927 | pestañas Todas / No leídas en la página |
| Chat | #917, #919, #920, #922, #923 | cierre con rechazo, vista previa como respuesta, comuna sin cobertura, hora escrita, pin como dirección |
| Panel varios | #916, #918, #921 | navegación del asistente, acceso a cerradas, cierre fuera de la banda de vencidas |
| Release prep | #915 | registro operativo de `v2026.12.1` |

Superficies que un deploy de panel no arrastra y esta release sí:

1. **Cinco migraciones**: `072_equipment_identity`, `073_equipment_mention_uniqueness`,
   `074_notification_preferences`, `075_automation_logical_removal`, `076_customer_state_facts`.
   Producción está en `071_simulation_isolation` desde `v2026.11.18` (ops.md, fila §2.9).
2. **Base de conocimiento**: `#917` cambia `docs/kb/lumat-servicios.md`. Primer deploy desde
   `v2026.11.24` que exige reporte de drift y, si hay deriva, reseed.
3. **Cinco claves nuevas de reply-texts**: `capture_address_unverified`, `capture_address_pin_offer`
   (#919), `availability_ask_commune_day`, `availability_ask_commune` (#920), `booking_pick_offered`
   (#922), `capture_location_ack` (#923).

## Estado de producción de partida

`v2026.12.1` · `eb84da09` · 2026-12-02 · esquema `071` · dump previo
`/home/deploy/lumat-predeploy-20261202T161006Z.sql.gz`. La release anterior reemplazó ambas
imágenes sin repetir la trampa de nginx (ops.md §2.9, última fila).

## Pasos

### 0. Preparación (este commit)

- `pyproject.toml` → `2026.12.2`, `uv.lock` regenerado (`uv lock --check` limpio), `CHANGELOG.md` con
  la sección `[2026.12.2] - 2026-12-04`.
- Rama `chore/release-2026.12.2`, PR y merge. **El tag se crea sobre `main` ya mergeado**, no acá.

### 1. Tag

```bash
git checkout main && git pull --ff-only
git tag -a v2026.12.2 -m "2026.12.2"
git push origin v2026.12.2
```

### 2. Dump previo y su verificación

```bash
sudo -u deploy docker exec lumat-db-1 pg_dump -U lumat lumat | gzip > /home/deploy/lumat-predeploy-$(date -u +%Y%m%dT%H%M%SZ).sql.gz
gzip -t /home/deploy/lumat-predeploy-*.sql.gz
```

### 3. Build y arranque

```bash
cd /opt/lumat
sudo -u deploy git fetch origin main && sudo -u deploy git checkout v2026.12.2
GIT_SHA="$(sudo -u deploy git rev-parse --short HEAD)"     # exportar en CADA llamada a compose
sudo -u deploy docker build -f infra/nginx/Dockerfile -t lumat-nginx:prod .
sudo -u deploy env GIT_SHA="$GIT_SHA" docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d --build
```

### 4. Trampa de nginx (el riesgo número uno de esta release)

El SPA vive en la imagen de nginx, y `up -d --build` ya dejó nginx en la imagen vieja dos veces
documentadas (2026-11-27 y 2026-11-29). Comparar y, si difiere, recrear:

```bash
sudo -u deploy docker inspect lumat-nginx-1 --format '{{.Image}}'
sudo -u deploy docker image inspect lumat-nginx:prod --format '{{.Id}}'
# si no coinciden:
sudo -u deploy env GIT_SHA="$GIT_SHA" docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d --force-recreate --no-deps nginx
```

### 5. Gate de configuración, dentro del contenedor nuevo

```bash
sudo -u deploy docker exec -T lumat-nginx-1 nginx -t
```

### 6. Migraciones (072 → 076) y seed

El arranque ya las aplica antes de uvicorn (`infra/docker-compose.prod.yml:105-110`). Repetir de
forma explícita para leer el resultado:

```bash
sudo -u deploy docker exec -T lumat-api-1 sh -c \
  'DATABASE_URL=postgresql://lumat:$POSTGRES_PASSWORD@db:5432/lumat db/migrate.sh'
sudo -u deploy docker exec -T lumat-api-1 db/seed.sh
```

Esperado: cinco `applying <version>` y `migrations up to date`; seed sin pisa del `admin`.

### 7. Base de conocimiento

```bash
# reporte primero, dentro de la imagen
sudo -u deploy docker exec -T lumat-api-1 python scripts/seed_kb_docs.py
# solo si hay deriva
sudo -u deploy docker exec -T lumat-api-1 python scripts/seed_kb_docs.py --apply --force
```

Esperado: `kb · consistente con docs/kb`, exit 0. `#917` movió un documento, así que un reporte sin
deriva sería sospechoso y hay que revisarlo antes de seguir.

### 8. Smoke

- `/health` → `version: 2026.12.2`, `commit: <sha del tag>`.
- webhook verify con el `VERIFY_TOKEN` del servidor → 200; token equivocado → 403; POST sin firma → 403.
- Panel en **`panel.lumat.cl`** (no `agente.lumat.cl`, que da 404 por diseño): `/panel/app/`,
  `manifest.webmanifest`, `sw.js`, un asset hasheado de `/panel/app/assets/` y el deep link
  `/panel/app/settings` → 200. `/panel/api/kpis` sin sesión → 401.
- Las cinco claves de reply nuevas presentes: `get_reply_texts` debe devolverlas.
- `docker logs --since 20m lumat-api-1` → 0 líneas de error o traceback.
- Conteos de datos iguales antes y después (clientes, conversaciones, mensajes, visitas, casos,
  settings), y las filas nuevas: `schema_migrations` con 072–076 y `customer_equipment`
  con `identification_status` poblado.
- `monitor.sh` **no** se corre como `deploy`: sus dos sondas se hacen a mano y la frescura de backups
  se lee del volumen (ops.md §2.1.2, incidente de 2026-11-26).

### 9. Registro

Fila en `docs/ops.md` §2.9 con tag, sha, fecha, evidencia y rollback reference (ids de imagen de api
y nginx antes del deploy), más el reasoning de por qué el rollback es de código.

## Riesgos y mitigaciones

1. **Primera migración en cinco releases.** `072` hace un `UPDATE` de toda `customer_equipment` para
   marcar `unverified` y luego `SET NOT NULL`; `073` intercambia el índice único. Cada archivo corre en
   su propia transacción (`db/migrate.sh`), y el contenedor de api arranca con
   `db/migrate.sh && exec uvicorn`: si una migración falla, **el api no levanta** y nginx queda sirviendo
   el SPA anterior. Mitigación: dump verificado antes del paso 3 y probar 072–076 contra una copia de
   producción (nunca contra la base viva) antes de mover el tag.
2. **`073` no puede fallar por duplicados**, y esto está verificado leyendo el SQL: el índice que se
   elimina (`uq_customer_equipment_source_conversation`) ya garantizaba una fila por conversación, así
   que no puede haber dos menciones pendientes de la misma conversación y tipo. El riesgo residual es
   de bloqueo, no de unicidad, y la tabla es pequeña.
3. **`074` crea `notification_preferences` sin filas**: la ausencia de fila significa aviso activo, así
   que el comportamiento por defecto no cambia. Verificarlo en el smoke, no asumirlo.
4. **KB**: si el reporte del paso 7 no queda en exit 0, el deploy queda a medias en un punto visible
   para el cliente. `docs/kb/drift-baseline.json` no se regeneró en `#917`; si el reporte nombra deriva
   tolerada, anotarlo en §2.9 en lugar de forzar el reseed.
5. **Service worker**: una pestaña abierta con el worker viejo necesita una recarga; el worker nuevo
   solo se registra cuando la página renderiza.
6. **Rollback = código, esquema adelante.** `ops.md` §2.2 lo prohíbe explícitamente: se vuelve a
   `v2026.12.1` (`eb84da09`) reconstruyendo imágenes, nunca deshaciendo 072–076. Las cinco son aditivas
   por DDL (columnas nuevas, un `CREATE TABLE`, un índice), y ese es todo el argumento: el código viejo
   ignora las columnas nuevas. Si el deploy falla **durante** la migración, la transacción de ese
   archivo se revierte y el esquema queda donde estaba, pero los archivos anteriores ya aplicados se
   quedan.

## Fuera del alcance de este plan

- Ejecutar: requiere SSH como `deploy` y autorización explícita del owner por cada paso.
- La decisión de partirlo en dos etapas (api primero, nginx después), que ya se usó el 2026-11-26 para
  que un fallo de build no tocara el servicio en marcha. Con migraciones de por medio es la variante
  conservadora.
