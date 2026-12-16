# automatizaciones-observabilidad

Feature 0 de la mejora integral de Automatizaciones: infraestructura reproducible de cron, salud de worker y sweep, detección de procesos detenidos, alertas y comportamiento ante cambios de horario. Sin purgas de datos. Trabajo local: no toca producción.

## Specs

- **S1** Bootstrap reproducible de los cron.
- **S2** Corrección de documentación operativa.
- **S3** Salud del worker y sweep.
- **S4** Última ejecución, pendientes y fallos.
- **S5** Detección de procesos detenidos.
- **S6** Alertas y comportamiento ante cambios de horario.
- **S7** Sin implementar todavía purgas de datos.
- **S8** Esta autorización comprende exclusivamente el desarrollo y las verificaciones locales de las features 0 y 1. NO incluye: Modificar producción. Ejecutar migraciones en el VPS. Cambiar configuraciones de producción. Enviar mensajes o correos reales. Publicar o eliminar templates en Meta. Activar automatizaciones reales. Modificar el crontab del VPS. Hacer push, abrir PR, mergear o desplegar sin mi autorización. Comenzar las siguientes features sin mi aprobación.
- **S9** No implementar eliminación automática de registros históricos sin definir previamente qué información debemos conservar para auditoría, diagnóstico, métricas e idempotencia. La purga queda pendiente de una decisión explícita.
- **S10** Estos insumos no deben bloquear el trabajo local independiente de ellos.

## Tasks

- **T1** — S1, S2, S8: bootstrap versionado e idempotente de los tres cron del host (`app.ops.worker`, `app.ops.sweep`, `app.ops.transcribe`) que preserva el crontab existente y no duplica entradas al repetirse, con test que usa un `crontab` falso; y corrección de `docs/ops.md` §2.8.2 (hoy afirma que las recetas por evento se evalúan en el pipeline de la API, es falso: el único evaluador es `app.ops.worker`) documentando el bootstrap, el orden real de la cadena y sin tocar el crontab del VPS. Route: writer. Commit: `feat(ops): version cron bootstrap and correct worker docs`
- **T2** — S3, S4, S5, S6, S7, S9: heartbeat persistente de worker y sweep (`db/migrations/082_ops_heartbeats.sql` + modelo), snapshot de salud con última ejecución por proceso, pendientes/failed/leased de `domain_events` y operaciones, detección de proceso detenido con umbral configurable, alerta de panel única por episodio (sin spam), endpoint de solo lectura `GET /panel/api/ops/health` (admin), registrado en `main()` de worker y sweep con captura de error. Sin purgas. Route: writer. Commit: `feat(ops): persist worker and sweep health with stale alerts`
- **T3** — S6: comportamiento determinista de los horarios locales de los resúmenes programados (`admin_daily_summary`, `admin_weekly_summary`) ante cambios de horario de `America/Santiago`: resolución de hora local ambigua (DST) y de hora inexistente (gap), sin doble disparo y conservando la deduplicación por período; tests sobre transiciones reales de la zona. Route: writer. Commit: `fix(schedules): resolve local DST gap and fold deterministically`

## Log

- **L1** (mensaje del owner, verbatim):

  > ## 4. Inicio de implementación
  >
  > Autorizo comenzar el desarrollo LOCAL de las siguientes features:
  >
  > ### Feature 0 — automatizaciones-observabilidad
  >
  > - Bootstrap reproducible de los cron.
  > - Corrección de documentación operativa.
  > - Salud del worker y sweep.
  > - Última ejecución, pendientes y fallos.
  > - Detección de procesos detenidos.
  > - Alertas y comportamiento ante cambios de horario.
  > - Sin implementar todavía purgas de datos.
  >
  > ## 6. Límites de autorización
  >
  > Esta autorización comprende exclusivamente el desarrollo y las verificaciones locales de las features 0 y 1.
  >
  > NO incluye:
  >
  > - Modificar producción.
  > - Ejecutar migraciones en el VPS.
  > - Cambiar configuraciones de producción.
  > - Enviar mensajes o correos reales.
  > - Publicar o eliminar templates en Meta.
  > - Activar automatizaciones reales.
  > - Modificar el crontab del VPS.
  > - Hacer push, abrir PR, mergear o desplegar sin mi autorización.
  > - Comenzar las siguientes features sin mi aprobación.
  >
  > ## 2. Decisiones definitivas de producto (aplicables a esta feature)
  >
  > 7. "Los envíos de prueba estarán inicialmente restringidos a destinatarios autorizados del equipo, sin contactar clientes reales." (no aplica al alcance local de F0; se registra para no contradecirlo)
  >
  > ## 3. Insumos externos pendientes
  >
  > Estos insumos no deben bloquear el trabajo local independiente de ellos.
  >
  > ## Retención y purga (corrección técnica)
  >
  > Separar la política de retención de datos del trabajo inicial de observabilidad. No implementar eliminación automática de registros históricos sin definir previamente qué información debemos conservar para auditoría, diagnóstico, métricas e idempotencia. La purga queda pendiente de una decisión explícita.

- **L2** (evidencia y decisiones de diseño, no del owner):
  - Graph Check (2026-12-16, worktree `odd/automatizaciones-observabilidad`): `graphify query "automation installation lifecycle enable disable worker sweep heartbeat"` → nodos `worker.py`, `sweep.py`, `AutomationRecipesPage.tsx`, `api.ts`, `types.ts`, comunidades `AutomationRule` y `sweep_due_operations`; `graphify path evaluate_time_triggers AutomationInstallation` sin camino dirigido. Grafo raíz `graphify-out/graph.json` presente.
  - Evidencia de producción (solo lectura, 16/12): crontab de `deploy` ya contiene `*/5` para `app.ops.sweep`, `app.ops.worker` y `app.ops.transcribe`; logs `/home/deploy/lumat-worker.log` (18.290 ciclos) y `lumat-sweep.log` siguen creciendo. El problema no es que falten los cron; el bootstrap versionado evita perderlos en un VPS nuevo.
  - `docs/ops.md:584` afirma que las recetas por evento «se evalúan en el pipeline de la API»; verificado falso: el único llamador de `evaluate_event` es `app/ops/worker.py:26`.
  - `app/services/time_triggers.py:129-139` arma `datetime.combine(date, time, tzinfo=ZoneInfo("America/Santiago"))` sin `fold` ni manejo de hueco DST; `hours.timezone` es `America/Santiago` por defecto (`app/services/settings.py:627`, `get_hours_timezone`).
  - Numeración de migración: el branch base (634810a8d) ya trae hasta `081_idle_transaction_timeout.sql`; esta feature usa `082_ops_heartbeats.sql` y Feature 1 usará `083_automation_activation.sql`.
  - Feature 1 (`automatizaciones-ciclo-seguro`) editará `app/services/time_triggers.py` (elegibilidad por última activación). Esta feature no cambia la semántica de `created_at` del saneamiento de resúmenes; sólo resuelve la ambigüedad/hueco de hora local.
