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
