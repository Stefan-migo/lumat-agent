# automatizaciones-ciclo-seguro

Feature 1: ciclo de vida de las instalaciones, activación manual en todas las superficies, elegibilidad temporal por última activación, límites de frecuencia diferenciados por receta, deduplicación por ocurrencia, tratamiento de operaciones pendientes y previsualización. Trabajo local: no toca producción.

## Specs

- **S1** Ciclo de vida de las instalaciones.
- **S2** Activación manual en todas las superficies.
- **S3** Última activación y elegibilidad temporal.
- **S4** Prevención de recuperación histórica involuntaria.
- **S5** Límites diferenciados por receta.
- **S6** Deduplicación por ocurrencia.
- **S7** Cancelación y reprogramación de visitas.
- **S8** Tratamiento de operaciones pendientes.
- **S9** Previsualización de envíos cuando corresponda.
- **S10** Compatibilidad con instalaciones existentes.
- **S11** Pruebas de concurrencia, idempotencia y regresión.
- **S12** Reproducir con tests RED los problemas identificados antes de corregirlos, especialmente la ráfaga histórica de evaluaciones, el resumen semanal retroactivo y la activación automática desde el asistente.
- **S13** Configuración y activación manual separadas, incluyendo instalaciones realizadas mediante el asistente Lumat.
- **S14** No recuperar automáticamente envíos vencidos anteriores a la última activación.
- **S15** Las visitas reservadas con menos de 24 horas de anticipación no reciben un recordatorio inmediato redundante.
- **S16** La confirmación de reserva mantiene la condición `origin=panel`.
- **S17** La elegibilidad debe considerar cuándo ocurrió el evento y la última activación de la instalación, no solamente su estado cuando el worker lo procesa. Agregar pruebas específicas para este escenario.
- **S18** Límites de frecuencia diferenciados: NO un límite global de un mensaje cada 24 horas y tres semanales por cliente. Políticas: "Confirmación: una por reserva." "Cancelación: una por cancelación efectiva." "Recordatorio: uno por horario vigente de visita." "Evaluación: máximo una cada 90 días por cliente." "Mantención: una por ciclo de mantenimiento correspondiente." "Avisos internos: sin límite global, con deduplicación por evento." "Seguimientos: uno por ocurrencia correspondiente." "Resúmenes: uno por período y destinatario."
- **S19** "Las comunicaciones operativas no deben bloquearse por límites comerciales." "Preservar estas garantías frente a concurrencia, reintentos y cambios de programación."
- **S20** Esta autorización comprende exclusivamente el desarrollo y las verificaciones locales de las features 0 y 1. NO incluye: Modificar producción. Ejecutar migraciones en el VPS. Cambiar configuraciones de producción. Enviar mensajes o correos reales. Publicar o eliminar templates en Meta. Activar automatizaciones reales. Modificar el crontab del VPS. Hacer push, abrir PR, mergear o desplegar sin mi autorización. Comenzar las siguientes features sin mi aprobación.
- **S21** Una automatización nunca debe provocar que el chatbot intervenga automáticamente en una conversación bajo control humano. (límite de diseño que esta feature no debe abrir; F6 lo implementará)
- **S22** Los destinatarios configurables no deben alterar el destinatario dinámico de las recetas dirigidas al cliente. (límite de diseño para F2; F1 no introduce destinatarios configurables)

## Tasks

- **T1** — S1, S2, S10, S12, S13 (RED incluido): tests RED que reproducen la activación automática desde el asistente (`app/chat/assistant/tools/registry.py:963-970` instala con `enabled=True`) y las superficies de activación inconsistentes (reglas legacy `app/services/automation.py:79` crean `enabled=True`, y `set_rule_enabled` cambia `rule.enabled` sin tocar la instalación); luego migración `db/migrations/083_automation_activation.sql` con `activated_at` nullable + backfill para instalaciones activas existentes (`enabled` y sin `removed_at` → `updated_at`, fallback `created_at`), columna en el modelo, `install()` siempre crea inactiva (sin parametro que active), `set_enabled(True)` sella `activated_at = ahora`, `set_enabled(False)` conserva la última activación, `uninstall()` no cambia semántica; y `POST /panel/api/automation-rules/{id}/enable|disable` rechaza (409) reglas cuya instalación manda, mientras las reglas legacy siguen existiendo pero crean inactivas. Route: writer. Commit: `feat(automations): separate configuration from manual activation on every surface`
- **T2** — S3, S4, S6, S7, S14, S15, S16, S17: elegibilidad temporal y ocurrencia. (a) `app/services/time_triggers.py` usa la última activación (`activated_at`, fallback `created_at`) como piso/ventana de todos los evaluadores en vez de `created_at`: evaluación (`ends_at + días` due ≥ última activación), mantención, resumen diario y semanal (fix del resumen semanal retroactivo al habilitarse a mitad de semana), y recordatorio exige que el instante `starts_at − 24 h` caiga entre la última activación y ahora; (b) `evaluate_event` registra ejecución `skipped` con motivo `disabled`/`removed` y `before_activation` cuando `event.occurred_at < activated_at` (hoy hay un `continue` en `app/services/automation.py:131` que no deja fila), de modo que un evento generado durante una pausa y procesado después de reactivar nunca dispara; (c) claves de deduplicación por ocurrencia: recordatorio `appointment:{id}:reminder:{starts_at}`, reprogramación `appointment:{id}:rescheduled:{nuevo starts_at}` (dos reprogramaciones distintas generan dos eventos), conservando las demás claves terminales por visita; (d) cancelar/reprogramar una visita cancela operaciones `pending`/`retryable` de recordatorio ligadas a esa visita y su horario viejo. Tests RED antes de cada fix, incluyendo la ráfaga histórica (13 visitas completadas al activar → 0 envíos) y el resumen semanal. Route: writer. Commit: `fix(automations): gate eligibility and dedupe on last activation and occurrence`
- **T3** — S5, S18, S19: políticas de frecuencia por receta. `RecipeDefinition` declara política explícita y cada receta de `app/services/recipes.py` declara la suya; la evaluación de `app/services/automation.py` aplica cooldown con alcance por cliente para `appointment_review_request` (máximo una cada 90 días por cliente, independiente de visitas), mantiene sin límite global los avisos internos y los seguimientos (dedupe por evento/ocurrencia), y garantiza que una confirmación y su cancelación posterior, o un recordatorio, nunca se bloqueen entre sí. Tests: dos evaluaciones separadas 89/90 días, dos clientes independientes, operativas mismo día todas pasan, resúmenes uno por período. Route: writer. Commit: `feat(automations): per-recipe frequency policies instead of global caps`
- **T4** — S8, S9, S11: tratamiento de operaciones pendientes + previsualización + concurrencia. (a) tests de desactivar/eliminar (pending y retryable canceladas, `sending` intacto, reactivar no resucita, re-instalar no duplica); (b) `preview_pending(session, installation, now=None)` en `app/services/` que devuelve lo que se encolaría si se activara ahora, sin escribir, expuesto por `GET /panel/api/automation-installations/{id}/preview` (admin) con tests de que no muta estado y coincide con el envío real posterior; (c) pruebas de concurrencia e idempotencia (dos workers reclaman el mismo evento, dos sweeps, doble enable) y regresión de flujos compartidos (legacy rules, notificaciones de casos, resúmenes, alertas de técnicos). Route: writer. Commit: `test(automations): pending ops, preview endpoint and concurrency regression`

## Log

- **L1** (mensaje del owner, verbatim):

  > ## 1. Correcciones técnicas obligatorias
  >
  > ### Eventos durante la pausa
  >
  > Revisar tu afirmación sobre `skipped/disabled`.
  >
  > En app/services/automation.py:131, cuando una instalación está desactivada, existe un `continue` anterior al registro de la ejecución.
  >
  > Esto implica que debemos contemplar también eventos generados durante una pausa pero procesados después de reactivar.
  >
  > La elegibilidad debe considerar cuándo ocurrió el evento y la última activación de la instalación, no solamente su estado cuando el worker lo procesa.
  >
  > Agregar pruebas específicas para este escenario.
  >
  > ### Límites de frecuencia diferenciados
  >
  > NO apruebo un límite global de un mensaje cada 24 horas y tres semanales por cliente.
  >
  > Ese límite podría impedir comunicaciones operativas legítimas, como una cancelación posterior a una confirmación.
  >
  > Aplicar las siguientes políticas:
  >
  > - Confirmación: una por reserva.
  > - Cancelación: una por cancelación efectiva.
  > - Recordatorio: uno por horario vigente de visita.
  > - Evaluación: máximo una cada 90 días por cliente.
  > - Mantención: una por ciclo de mantenimiento correspondiente.
  > - Avisos internos: sin límite global, con deduplicación por evento.
  > - Seguimientos: uno por ocurrencia correspondiente.
  > - Resúmenes: uno por período y destinatario.
  >
  > Las comunicaciones operativas no deben bloquearse por límites comerciales.
  >
  > Preservar estas garantías frente a concurrencia, reintentos y cambios de programación.
  >
  > ## 2. Decisiones definitivas de producto
  >
  > 2. Configuración y activación manual separadas, incluyendo instalaciones realizadas mediante el asistente Lumat.
  > 3. No recuperar automáticamente envíos vencidos anteriores a la última activación.
  > 4. Las visitas reservadas con menos de 24 horas de anticipación no reciben un recordatorio inmediato redundante.
  > 5. La confirmación de reserva mantiene la condición `origin=panel`.
  > 13. Una automatización nunca debe provocar que el chatbot intervenga automáticamente en una conversación bajo control humano.
  > 14. Los destinatarios configurables no deben alterar el destinatario dinámico de las recetas dirigidas al cliente.
  >
  > ## 4. Inicio de implementación — Feature 1
  >
  > ### Feature 1 — automatizaciones-ciclo-seguro
  >
  > - Ciclo de vida de las instalaciones.
  > - Activación manual en todas las superficies.
  > - Última activación y elegibilidad temporal.
  > - Prevención de recuperación histórica involuntaria.
  > - Límites diferenciados por receta.
  > - Deduplicación por ocurrencia.
  > - Cancelación y reprogramación de visitas.
  > - Tratamiento de operaciones pendientes.
  > - Previsualización de envíos cuando corresponda.
  > - Compatibilidad con instalaciones existentes.
  > - Pruebas de concurrencia, idempotencia y regresión.
  >
  > Reproducir con tests RED los problemas identificados antes de corregirlos, especialmente la ráfaga histórica de evaluaciones, el resumen semanal retroactivo y la activación automática desde el asistente.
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

- **L2** (evidencia y decisiones de diseño, no del owner):
  - Graph Check (2026-12-16, worktree `odd/automatizaciones-ciclo-seguro`): `graphify query "automation installation lifecycle enable disable worker sweep heartbeat"` → nodos `worker.py`, `sweep.py`, `AutomationRecipesPage.tsx`, `api.ts`, comunidades `AutomationRule` y `sweep_due_operations`; `graphify path evaluate_time_triggers AutomationInstallation` sin camino dirigido (probar `--undirected`). Grafo `graphify-out/graph.json` presente.
  - Corrección del owner verificada en código: `app/services/automation.py:131` hace `continue` cuando la instalación falta, está `removed_at` o `not enabled`, **antes** de `execution_key`; no se registra ejecución. Por eso además del caso «evento pending procesado después de reactivar» hay que registrar omisiones con motivo (`disabled`/`removed`/`before_activation`).
  - Superficies de activación relevadas: panel `install()` (default `enabled=False`, correcto), asistente `app/chat/assistant/tools/registry.py:963-970` (`enabled=True`), reglas legacy `app/services/automation.py:79` (`create_rule` crea `enabled=True`) y `app/panel/api/routes/automation_rules.py` (`set_rule_enabled` no toca la instalación). Las filas `skipped/disabled` observadas en producción (39) son consistentes con la regla legacy desincronizada.
  - Evidencia de prod de la ráfaga: instalación 6 (`appointment_review_request`) creada 2026-10-17 18:04 UTC; las 10 instalaciones se habilitaron 2026-12-05 01:17-01:18 UTC (audit `automation.installation.enable`); en el tick 01:20 UTC se emitieron 13 eventos `appointment.review_due` para visitas completadas con `ends_at` del 16/10 al 17/11 (payload `customer_id: 2` en 11 de ellos) y el 8/12 uno más (appointment 26) → 12 mensajes al mismo número. Claves `appointment:{id}:review`.
  - Evidencia del resumen semanal retroactivo: 2 emails `admin_weekly_summary` (5/12 y 7/12); instalación habilitada 5/12 01:18 UTC (viernes 4/12 22:18 hora local) y `weekday=1`; `app/services/time_triggers.py:136-139` calculó el lunes de la semana ISO en curso (30/11) y el guard sólo comparaba contra `installation.created_at` (20/10).
  - Numeración: el branch base (634810a8d) ya trae hasta `081_idle_transaction_timeout.sql`; F0 toma `082_ops_heartbeats.sql` y esta feature `083_automation_activation.sql`.
  - Decisión de implementación: `activated_at` (nullable) reemplaza a `created_at` como piso de elegibilidad con fallback `created_at`; al activar se sella `ahora`; desactivar conserva la última activación; re-instalar crea una instalación nueva. El cooldown por cliente de evaluación (90 días) se calcula por cliente del payload (`customer_id`) y no por entidad-visita.
  - F0 (`automatizaciones-observabilidad`) toca `app/services/time_triggers.py` (DST) y agrega `077_ops_heartbeats.sql`; antes de implementar esta feature se integra el branch de F0 para evitar conflictos.
