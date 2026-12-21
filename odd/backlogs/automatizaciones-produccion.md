# Backlog de producción — Automatizaciones (separado de F8)

- **Fecha**: 2026-12-20
- **Origen**: F8 `odd/tasks/automatizaciones-f8.md` S20 y `docs/ops.md` §2.8.10.
- **Estado**: **no ejecutado**. Este documento es sólo el backlog separado de producción; ninguna de estas acciones se corrió durante F0–F8 local. Requiere autorización explícita del owner antes de ejecutar cualquier ítem.
- **Runbook base**: `docs/ops.md` §2.8.10 (checklist del pase a producción F0–F6, actualmente sin ejecutar).
- **Últimos arreglos locales ya mergeados en `main`**: #992 (`238eea58f`) reenvía `META_WABA_ID`/`META_TEMPLATES_ACCESS_TOKEN` al servicio `api` y usa `sin nombre` como fallback de nombre de cliente en plantillas; #993 L8 (`d05bf2782`) y #994 (`9ce529de9`) no son de Automatizaciones.

## Checklist exclusivo de producción

- [ ] **Deploy por tag**: definir y crear el tag de release, construir imágenes por el proyecto compose de producción, desplegar y verificar `/health`/versión/commit. Sin ejecutar desde F8.
- [ ] **Migraciones 084/085/086**: aplicar en producción las migraciones de templates Meta (`084`), estado de proveedor (`085`) y vínculo de conversación previa (`086`) con el procedimiento y rollback documentados en §2.8.10; verificar `schema_migrations`, grants y columnas por efecto.
- [ ] **Configuración y verificación de crons**: instalar/verificar los crons de `sweep`, `worker`, `transcribe` y `followup` según el runbook y comprobar ejecución/heartbeats sin tocar el crontab durante F8.
- [ ] **Aprobación y registro de `case_new_request` y `emergency_alert`**: crear/aprobar en Meta las plantillas pendientes y registrarlas localmente; hasta entonces esos flujos fallan cerrados. Decidir también recategorización opcional de `appointment_reminder_24h`/`appointment_cancellation` y confirmar el borrado de `hello_world`.
- [ ] **Configuración de `notify.*` y SMTP**: revisar destinatarios/configuración de notificaciones, credenciales SMTP y verificación de envío real según el runbook, sin usar secretos en el chat ni commitearlos. Con el default `notify.owner_whatsapp=""`, las alertas de emergencia caen a email a `notify.owner_email` (`emergencias@lumat.cl`): la entrega de emergencias depende de que este tramo SMTP/Resend quede configurado y verificado en producción.
- [ ] **Decisión de Resend SMTP vs API HTTP**: el owner debe elegir el transporte de email definitivo y registrar la decisión; F8 no cambió el proveedor de email. Esta decisión es dependencia directa de la entrega email-only de emergencias descrita arriba.
- [ ] **Verificación de buzón y dominio**: comprobar dominio remitente, buzón y logs de entrega del proveedor elegido.
- [ ] **Smoke tests reales**: ejecutar el smoke post-deploy del runbook (panel Automatizaciones: Recetas/Instaladas/Plantillas/Envíos, envío de prueba con allowlist configurada, heartbeats/worker, callbacks Meta y flujos F6) con autorización y ventana de producción.
- [ ] **Rollback**: dejar preparado y probado el rollback del tag/migraciones/plantillas según §2.8.10 antes de habilitar tráfico real.

## Decisiones funcionales/de producto pendientes del owner (no bloquean F8 local)

- **F2.1 (resuelto localmente en F8, sin acción de producción)**: la validación de email de `app/services/recipes.py` ahora rechaza direcciones malformadas (`a@b..c`, puntos al borde/consecutivos, labels con guión al borde, TLD de 1 letra) con 422 al configurar, reutilizando el mismo validador en instalaciones de receta y en `notify.test_authorized_recipients`; no reescribe configuraciones ya almacenadas.
- **F2.3 (semántica aceptada y documentada con tests)**: un destinatario agregado a mitad de período recibe el resumen en el tick siguiente; los existentes no se duplican y los períodos cerrados no se backfillean (`docs/ops.md` §2.8.2, `tests/integration/test_automation_f2_fanout.py`).
- **F2.5/F4.1 (dependencia operativa de producción)**: con `notify.owner_whatsapp=""`, las emergencias van solo por email; SMTP/Resend debe estar configurado y verificado.
- Fuente definitiva de `notify.*`, SMTP y proveedor de email (Resend SMTP vs API HTTP).
- Alta y aprobación en Meta de `case_new_request` y `emergency_alert` (más decisiones opcionales de recategorización/`hello_world`).
- Aceptación explícita de la deuda técnica residual no bloqueante listada en `odd/acceptance/automatizaciones-f0-f6.md` («Resoluciones F8 — Deuda técnica residual no bloqueante»), si el owner decide no convertirla en trabajo local posterior.

## Límites de este backlog

- No acceder al VPS, Meta, Resend ni realizar envíos reales.
- No modificar producción ni utilizar credenciales sin autorización explícita.
- No hacer push, PR, merge, deploy, migraciones, crons, aprobaciones Meta ni limpieza sin autorización explícita del owner.
