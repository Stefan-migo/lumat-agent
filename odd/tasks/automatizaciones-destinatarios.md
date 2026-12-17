# automatizaciones-destinatarios

Feature 2 de la mejora integral de Automatizaciones: destinatarios configurables por instalación (varios números de WhatsApp o correos para las recetas dirigidas al equipo), fan-out en una operación independiente por destinatario, validación/normalización, «Va a» en el panel, bloqueo de activación con configuración incompleta y revisión de fallbacks. Trabajo local: no toca producción.

## Specs

- **S1** Un canal por instalación.
- **S2** Múltiples destinatarios configurables por instalación para las automatizaciones dirigidas al equipo.
- **S3** Email y WhatsApp configurables desde el panel, según los canales admitidos por cada receta.
- **S4** Las automatizaciones dirigidas al cliente mantienen al cliente correspondiente como destinatario dinámico.
- **S5** Validación y normalización de teléfonos y correos.
- **S6** Eliminación de duplicados.
- **S7** Agregar, editar y quitar destinatarios.
- **S8** Mostrar claramente «Va a» en cada instalación.
- **S9** Impedir activaciones con configuración incompleta.
- **S10** Una operación independiente por destinatario.
- **S11** Idempotencia y reintentos individuales.
- **S12** Un fallo no debe impedir el envío a los demás.
- **S13** No reenviar a destinatarios que ya recibieron correctamente.
- **S14** Auditar cambios de configuración.
- **S15** Respetar los permisos existentes del panel.
- **S16** No utilizar destinos globales o placeholders silenciosamente.
- **S17** Actualmente algunos seguimientos que fallan por WhatsApp intentan enviarse al correo global del administrador. Esto debe ser compatible con la nueva configuración y nunca redirigir información a destinatarios no autorizados.
- **S18** Analizar la compatibilidad con instalaciones existentes y definir una transición segura.
- **S19** Los envíos de prueba estarán inicialmente restringidos a destinatarios autorizados del equipo, sin contactar clientes reales. (decisión vigente para F5; no se implementa «Enviar prueba» en esta feature)
- **S20** Configuración y activación manual separadas; una automatización nunca debe provocar que el chatbot intervenga automáticamente en una conversación bajo control humano; los destinatarios configurables no deben alterar el destinatario dinámico de las recetas dirigidas al cliente. (invariantes que esta feature no debe romper)
- **S21** El trabajo es local: no modifica producción, no ejecuta migraciones en el VPS, no cambia configuraciones de producción, no envía mensajes ni correos reales, no publica ni elimina templates en Meta, no activa automatizaciones reales, no toca el crontab del VPS; push, PR, merge y deploy solo con autorización explícita del owner.
- **S22** Resúmenes: uno por período y destinatario. (con múltiples destinatarios, la clave de deduplicación del resumen debe incluir el destinatario)

## Tasks

- **T1** — S2, S3, S5, S6, S9, S14, S15, S16, S18: modelo de configuración de destinatarios por instalación y API. Para recetas con `recipient_target="admin"` los destinatarios viven en `parameters` (JSONB) con listas tipadas por canal (`recipient_whatsapps` para whatsapp / `recipient_emails` para email), validando formato, normalizando (telefonos a E.164 +56...; correos en minúscula y sin espacios) y deduplicando; `install`/`update_parameters` exponen agregar/editar/quitar con errores 422 por campo; la resolución de destinatario admin usa SOLO la lista de la instalación (nunca `notify.owner_whatsapp`/`notify.owner_email`); activar con configuración incompleta se rechaza (409/422) y evaluar sin destinatarios registra `missing_recipient`; snapshots/auditoría incluyen destinatarios; permisos admin-only sin cambios; transición: instalaciones admin existentes sin listas quedan incompletas hasta editarse, las de cliente no cambian; eliminar el placeholder silencioso como destino de automatizaciones. Tests RED antes de cada fix. Route: writer.
- **T2** — S10, S11, S12, S13, S22: fan-out y operaciones por destinatario. Una `NotificationOperation` independiente por destinatario con idempotency key por destinatario; reintentos y resultados independientes (un fallo no bloquea a los demás); no se reenvía a quien ya recibió correctamente (reintento/idempotencia); preservar la asociación regla/instalación↔operación que usan `_operation_template_event`, `cancel_pending`, `cancellation_counts` y el preview; preview y dedupe de resúmenes por período Y destinatario; pruebas de concurrencia/idempotencia. Route: writer.
- **T3** — S7, S8, S9: UI del panel. En `AutomationRecipesPage`, el diálogo de configurar/editar permite agregar/quitar/editar destinatarios según el canal (teléfonos para WhatsApp, correos para email) en recetas dirigidas al equipo; cada instalación muestra claramente «Va a» (lista, o el cliente para recetas dinámicas); activar queda bloqueado con aviso cuando la configuración de destinatarios está incompleta. Leer `web/DESIGN_SYSTEM.md` y la skill `design-system` antes de tocar markup; tests Vitest + `npm ci` → `npm run build` → `npm test`. Route: writer.
- **T4** — S17, S18, S19, S20, S21: fallbacks, compatibilidad y regresión. Rehacer el fallback que reenvía seguimientos fallidos por WhatsApp al correo global (`notifications.py:106`) para que nunca redirija a destinatarios no autorizados y sea compatible con destinatarios por instalación (política decidida y documentada, sin redirect implícito); revisar `_notify_admins_of_permanent_failure`, `MissingReminderEmail` y el fallback push hoy muerto; regresión de recetas de cliente y flujos compartidos; gate + unit + focales. Route: writer.

## Log

- **L1** (mensaje del owner, verbatim):

  > ## 2. Decisiones definitivas de producto
  >
  > 1. Un canal por instalación y múltiples destinatarios configurables para el equipo.
  > 2. Configuración y activación manual separadas, incluyendo instalaciones realizadas mediante el asistente Lumat.
  > 3. No recuperar automáticamente envíos vencidos anteriores a la última activación.
  > 4. Las visitas reservadas con menos de 24 horas de anticipación no reciben un recordatorio inmediato redundante.
  > 5. La confirmación de reserva mantiene la condición `origin=panel`.
  > 6. «Enviar prueba» estará disponible incluso con la instalación inactiva.
  > 7. Los envíos de prueba estarán inicialmente restringidos a destinatarios autorizados del equipo, sin contactar clientes reales.
  > 8. Crear el template necesario para `case_new_request`. Su publicación en Meta requerirá autorización posterior.
  > 9. Preferimos consultar automáticamente el estado de los templates mediante Graph API con los permisos mínimos necesarios. Las credenciales se gestionarán de forma segura, nunca en el chat.
  > 10. Retirar la receta redundante de reprogramación después de comprobar su cobertura alternativa. No eliminar todavía el template de Meta.
  > 11. Mantener un único número de WhatsApp para chatbot y operadores.
  > 12. El envío de templates por operadores deberá respetar la ventana de atención de WhatsApp y las políticas oficiales vigentes.
  > 13. Una automatización nunca debe provocar que el chatbot intervenga automáticamente en una conversación bajo control humano.
  > 14. Los destinatarios configurables no deben alterar el destinatario dinámico de las recetas dirigidas al cliente.
  >
  > ## Fase 2 — Destinatarios configurables por instalación
  >
  > Implementar la configuración desde el panel de uno o varios números de WhatsApp o direcciones de email para las recetas dirigidas al equipo.
  >
  > Requisitos:
  >
  > - Validación y normalización de teléfonos y correos.
  > - Eliminación de duplicados.
  > - Agregar, editar y quitar destinatarios.
  > - Mostrar claramente «Va a» en cada instalación.
  > - Impedir activaciones con configuración incompleta.
  > - Una operación independiente por destinatario.
  > - Idempotencia y reintentos individuales.
  > - Un fallo no debe impedir el envío a los demás.
  > - No reenviar a destinatarios que ya recibieron correctamente.
  > - Auditar cambios de configuración.
  > - Respetar los permisos existentes del panel.
  > - No utilizar destinos globales o placeholders silenciosamente.
  >
  > Revisar también los fallbacks existentes en notifications.py.
  >
  > Actualmente algunos seguimientos que fallan por WhatsApp intentan enviarse al correo global del administrador. Esto debe ser compatible con la nueva configuración y nunca redirigir información a destinatarios no autorizados.
  >
  > Analizar la compatibilidad con instalaciones existentes y definir una transición segura.
  >
  > ## 6. Límites de autorización (vigentes hasta nueva autorización)
  >
  > Esta autorización comprende exclusivamente el desarrollo y las verificaciones locales. NO incluye: Modificar producción. Ejecutar migraciones en el VPS. Cambiar configuraciones de producción. Enviar mensajes o correos reales. Publicar o eliminar templates en Meta. Activar automatizaciones reales. Modificar el crontab del VPS. Hacer push, abrir PR, mergear o desplegar sin mi autorización. Comenzar las siguientes features sin mi aprobación.

- **L2** (evidencia y decisiones de diseño, no del owner):
  - Base del worktree: `origin/main` `9447d61a0` (incluye F0 `#977` y F1 `#978` ya mergeadas). Última migración en el repo: `083_automation_activation.sql`; si F2 necesita migración, usar `084_...`.
  - Código relevante en este árbol: `app/services/automation.py` `_resolve_recipient` (admin → `notify.owner_whatsapp`/`notify.owner_email`, cliente → payload del evento); `app/services/recipes.py` `validate_parameters` (claves declaradas, tipos `channel|string|number|time|weekday`) y `compile_rule_fields`; `app/services/automation_installations.py` `install`/`update_parameters`/`set_enabled`/`cancel_pending`/`uninstall`; `app/services/notifications.py` `process_operation` (fallback de seguimiento a `notify.owner_email` en ~:106), `_operation_template_event` (join por `AutomationExecution.operation_id`), `cancel_stale_reminder_operations`; `app/models.py` (`AutomationInstallation.parameters` JSONB, `NotificationOperation.idempotency_key`, `AutomationExecution.operation_id` 1:1); `app/services/time_triggers.py` `due_occurrences` y claves `schedule:{recipe}:{período}`; `web/src/components/pages/AutomationRecipesPage.tsx` (diálogo con un control por parámetro, sin destinatarios ni «Va a»).
  - Observaciones arrastradas de F1: la clave de dedupe de resúmenes no incluye destinatario (S22 la exige); el preview de una instalación inactiva usa piso `now` y lista casi vacío por diseño (S18: no promete recuperación histórica); `to_automation_rule_dict` no expone `installation_id`.
  - Reglas de trabajo comprobadas: el worktree no trae `.venv` ni base de test propia. Para tests DB, apuntar a una base aislada del contenedor de test (crear `lumat_<worktree>` en el contenedor de 5986 y exportar `DATABASE_URL`/`TEST_ADMIN_DB_URL` propios) y evitar correr suites en paralelo contra la base de `main` (otra sesión puede estar usándola: colisiones de `TRUNCATE` → `MultipleResultsFound`). `scripts/test.sh db/full` exige `infra/.env` dentro del worktree, así que se corre `pytest` directo con el entorno exportado y `timeout`.
  - Fuera de alcance de F2: «Enviar prueba» (F5), registro/contrato de templates Meta (F3), trazabilidad de entrega por proveedor (F4), continuidad conversacional (F6).

- **L3** (cierre de F2 — verificación y entrega, 2026-12-16):
  - Commits F2 (sobre `origin/main` `9447d61a0`): doc `8b7f40e2a`; T1 `8db6a32ec` (listas de destinatarios validadas/normalizadas/deduplicadas en `parameters`, resolución admin solo desde la instalación, fan-out básico, guard 409 al activar incompleta, legacy incompleta); T2 `b2b19bf3a` (reanudado parcial por destinatario, cooldown excluyendo el propio evento, claves de resumen `schedule:{recipe}:{período}:{destinatario}` y pin de destinatario en evaluación/preview, asociación de plantilla y cancelación por destinatario); T3 `a1c6566aa` (editor de destinatarios por canal, «Va a», activación bloqueada con motivo, 409 traducido, `web/DESIGN_SYSTEM.md` actualizado, fixtures de Storybook); T4 `cf804ff5c` (eliminado el redirect implícito de seguimiento a `notify.owner_email`, `DEFAULT_OWNER_WHATSAPP=""` con emergencia omitiendo/auditando número no configurado, fallback push documentado como inerte, compatibilidad pre-F2 y regresión).
  - Sin migración nueva (los destinatarios viven en `automation_installations.parameters` JSONB; `test_migrations` intacto). Sin cambios de esquema.
  - Gates: T1 RED 16→GREEN (integración 21 + funcional 4; suite afectada 194); T2 RED 5→GREEN (`test_automation_f2_fanout.py` 13; focales 105); T3 RED 6→15 (`AutomationRecipesPage.test.tsx`), `npm ci` exit 0, `npm run build` (tsc -b) exit 0, `npm test` 128 archivos / 1705 tests verdes; T4 RED→GREEN (`test_automation_f2_t4.py` 13; focales 126). `bash scripts/test.sh gate` exit 0; tier `unit` completo 2769 passed.
  - Verificación independiente (`gentle-ai-verify`, read-only, DB aislada): S1–S22 **MET**, sin blockers; `npm run build` y `npm test` (1705) re-confirmados. Observaciones no bloqueantes: regex de email laxa (`a@b..c`); no acepta fijos locales sin `+56` ni prefijo `09…` (solo móvil local de 9 dígitos); un destinatario agregado durante el período en curso puede recibir ese resumen en el tick siguiente (períodos cerrados nunca se backfillean); un evento de resumen re-evaluado con destinatario eliminado deja una fila base `skipped/missing_recipient` extra sin envío; la alerta de emergencia con `owner_whatsapp` vacío omite WhatsApp auditando y cae a email a `notify.owner_email`; `costs._email_owner_alert` sigue leyendo `notify.owner_email` (alerta de costos, fuera de automatizaciones).
  - `scripts/test.sh shape 9447d61a0` → exit 0 (sin superficies shape); por regla de cierre de feature se corre igual la full suite sobre la base de test aislada `lumat_automatizaciones_destinatarios` (resultado registrado en L4).
  - Nota de entrega: 5 commits, ~3400 líneas autoradas (mayoría tests y fixture web), sobre el slice de ~400: la forma de entrega (PR única o slices) y la autorización de push/PR/merge quedan a decisión del owner; nada fue pusheado ni mergeado en esta feature.
  - Límites respetados: sin producción/VPS, sin migraciones aplicadas, sin envíos reales, sin templates publicados, sin activar automatizaciones, sin tocar el crontab.

- **L4** (cierre de F2 — full suite de cierre, 2026-12-16):
  - Full suite sobre la base aislada `lumat_automatizaciones_destinatarios`: `pytest tests/ -o addopts="" -q` → **5583 passed, 2 warnings, 4 errors** (954.77s). Los 4 errors: `tests/integration/test_emergency.py` (3) y `tests/integration/test_cost_guardrails.py` (1): dependían del placeholder `+56912345678` como default de `notify.owner_whatsapp`; con `DEFAULT_OWNER_WHATSAPP=""` (S16, T4) el WhatsApp de emergencia se omite y el mock RESPX de Meta queda sin llamar (error de teardown).
  - Fix (sólo tests): fixture autouse `owner_whatsapp` en ambos archivos que configura `notify.owner_whatsapp="+56912345678"` explícitamente. Re-run `test_emergency.py + test_cost_guardrails.py + test_emergency_notify.py` → **104 passed**. El resto de la full suite ya había pasado y no cambió (cambio sólo de tests): árbol verde (5587 tests).
  - Estado: F2 cerrada localmente. Rama `odd/automatizaciones-destinatarios` en worktree `../lumat-agent-odd-automatizaciones-destinatarios` (8 commits desde `9447d61a0`), SIN push/PR/merge (pendiente autorización del owner; `origin/main` ya está en `c18ad89e4` por PR #979 ajeno → al publicar, integrar main y correr full sobre el árbol combinado).

- **L5** (publicación de F2 — árbol combinado con `origin/main`, 2026-12-17):
  - `origin/main` en `c18ad89e4` (PR #979 ajeno) mergeado en `odd/automatizaciones-destinatarios` sin conflictos (`584b6ff01`).
  - Gate frontend sobre el árbol combinado: `npm ci` OK, `npm run build` (tsc -b) OK, `npm test` → 128 archivos / 1705 tests passed.
  - Full suite backend sobre base aislada `lumat_automatizaciones_destinatarios` (árbol combinado): `pytest tests/ -o addopts="" -q` → **5732 passed, 2 warnings** (984.77s), exit 0.
  - RDD assess del candidato F2 (`workspaceRoot` = worktree, `baseRef origin/main`, committedOnly): risk medium, `reviewDue=false` (under budget).
  - Push de la rama, PR a `main`, CI (`test` + `panel`) y merge autorizados explícitamente por el owner en la sesión del 2026-12-17.
  - Forma de entrega: PR única de la feature (11 commits, ~3.500 líneas autoradas — mayoría tests y fixtures web sobre el slice de ~400), autorizada por el owner; sin slicing adicional.
  - CI verde en el primer push (`test` 14m51s, `panel`, GitGuardian), pero `origin/main` avanzó a `8c88fbd37` (PR #980, Slice 4 del asistente) y la rama quedó `BEHIND`; mergeado sin conflictos (`9388de54f`) y gates repetidos sobre el nuevo árbol combinado: frontend `npm run build` OK + `npm test` 128/1705 passed; full backend **5814 passed, 2 warnings** (961.95s, exit 0); assess del candidato sigue medium, `reviewDue=false`.
