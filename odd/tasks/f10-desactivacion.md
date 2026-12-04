# f10-desactivacion

Feature: desactivar y quitar automatizaciones cancelando lo que todavía no se envió, conservando historial, auditoría y atribución.
Fuente de specs: aprobaciones del owner del 4 de diciembre de 2026 y alcance corregido en `odd/tasks/f10-desactivacion-alcance.md` (en `main`).
Worktree: `../lumat-agent-odd-f10-desactivacion`, rama `odd/f10-desactivacion`.
Base: `84638981c`.

## Specs

S1. «Al desactivar: detener nuevas programaciones.» y «Cancelar las operaciones pendientes que no hayan comenzado a enviarse.»

S2. «La cancelación debe cubrir pendientes y reintentables todavía no tomadas para envío, independientemente de sus intentos históricos.»

S3. «La cancelación debe quedar persistida antes de confirmarla al operador; no depender del próximo barrido de entregas.» y «Distinguir las operaciones ya en curso, que podrían completar su envío.»

S4. «Hacer que cancelled sea realmente terminal … Debe admitir explícitamente los estados procesables y rechazar las canceladas en todas las entradas.»

S5. «Evaluación, desactivación, toma de envío y programación de reintentos comparten una coordinación que impide crear o reactivar trabajo ejecutable después de desactivar. No alcanza con comprobar el estado en transacciones independientes.» y «No mantener transacciones ni bloqueos de base abiertos durante llamadas externas.»

S6. «No … reenviar automáticamente operaciones cuyo resultado de entrega sea desconocido.»

S7. «Al quitar: desinstalar funcionalmente la automatización. Aplicar la cancelación de pendientes no iniciadas. Conservar el historial y la información necesaria para atribuir sus operaciones. No dejar operaciones huérfanas.» y «Mantendría el borrado lógico».

S8. «La reinstalación necesita adaptar la restricción de las instalaciones y la comprobación que actualmente rechaza cualquier instalación previa.»

S9. «Al desactivar … Mostrar previamente la consecuencia y la cantidad de pendientes afectadas, cuando pueda determinarse.» y «Informar que los envíos ya iniciados podrían completarse.»

S10. «Mantener «Quitar» como una acción distinta» y «el switch nunca debe invocar la eliminación».

S11. «Conservar registros, historial y auditoría; no borrar operaciones.» y «Conservar ejecuciones no basta si se elimina la regla o instalación y con ello se pierde su procedencia. Resolver expresamente esa conservación.»

S12. «Probar ambas órdenes de las carreras, estados cancelados, reinstalación e historial.»

## Decisiones de diseño (del alcance aprobado)

D1. Estado terminal `cancelled` en `notification_operations` (la columna es texto: sin migración para el estado).
D2. El procesador admite sólo `pending` y `retryable`; rechaza `sent`, `permanently_failed`, `sending` y `cancelled` en todas sus entradas.
D3. La toma de envío es un UPDATE condicional a `sending` con la fila de la instalación bloqueada; el bloqueo se suelta antes de llamar al proveedor.
D4. Baja lógica: `removed_at` y `removed_by` en instalación y regla; unicidad por receta **parcial** sobre filas vigentes; ejecuciones conservadas.
D5. La cancelación es un UPDATE condicional sobre `pending` y `retryable`, dentro de la transacción de la baja.
D6. Resultado de entrega desconocido: se cierra con su motivo, sin programar otro intento.

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Migración: marcas de baja y unicidad parcial por receta vigente | S7, S8 | worker | `feat(automations): …` |
| T2 | Cancelación de pendientes y reintentables no tomadas, con conteos | S1, S2, S9 | worker | (mismo commit) |
| T3 | Coordinación única de evaluación, baja, toma y reintento | S5 | worker | (mismo commit) |
| T4 | Procesador: estados procesables explícitos y `cancelled` terminal | S4, S5 | worker | (mismo commit) |
| T5 | Resultado desconocido sin reintento automático | S6 | worker | (mismo commit) |
| T6 | Quitar con baja lógica, cancelación previa y atribución intacta | S7, S11 | worker | (mismo commit) |
| T7 | API y panel: impacto previo, conteos reales, «Quitar» separado | S9, S10 | worker | (mismo commit) |
| T8 | Pruebas de las dos órdenes de cada carrera, terminales, reinstalación e historial | S12 | worker | (mismo commit) |

## Log

L1. (2026-12-04) Aprobación del owner, verbatim: «Apruebo el alcance funcional y el borrado lógico. Autorizo el worktree de F10. Antes de implementar, precisar en §3 que evaluación, desactivación, toma de envío y programación de reintentos comparten una coordinación que impide crear o reactivar trabajo ejecutable después de desactivar. No alcanza con comprobar el estado en transacciones independientes. Probar ambas órdenes de las carreras, estados cancelados, reinstalación e historial. No mantener transacciones durante llamadas externas ni reenviar automáticamente operaciones cuyo resultado de entrega sea desconocido.»

L2. (2026-12-04) Correcciones obligatorias ya incorporadas al alcance: la unicidad vive en `automation_installations.recipe_id` y `automation_rules.installation_id` (no existe `automation_rules.recipe_id`); la cancelación cubre `retryable` no tomadas sin mirar intentos históricos; el procesador hoy sólo descarta `sent` y `permanently_failed`; y las carreras se resuelven con coordinación, no releyendo estado.

L3. (2026-12-04) Consentimiento de worktree de F10 otorgado en el mismo mensaje. Worktree `../lumat-agent-odd-f10-desactivacion`, rama `odd/f10-desactivacion`, base `84638981c`.

L4. (2026-12-04) Evidencia de cierre.
- La suite completa encontró un defecto de diseño propio: el worker había puesto un `session.commit()` dentro de `process_operation`, tomando la transacción del llamador. Eso rompía el contrato del servicio y filtraba estado entre pruebas. Corregido con `yield_transaction: bool = False`: sólo el barrido de entrega —camino de producción— cede su transacción y commitea antes del HTTP; el resto conserva su `rollback`.
- Fuga del arnés: `notification_template_versions` nunca estuvo en `TRUNCATE_TABLES` de `tests/conftest.py`, aunque el comentario dice «full set». Agregada.
- Backend enfocado: 139 pruebas verdes en los nueve archivos de automatizaciones y notificaciones. `bash scripts/test.sh full` → exit 0, obligatorio porque `app/models.py` y `tests/conftest.py` son superficies de forma.
- Panel: 8 pruebas verdes y `npm run build` verde.
- Validación visual en el panel real, base aislada, a 320/390/1280: documento, marco, tarjetas y los dos diálogos sin desbordamiento; el preview del interruptor mostró «Se cancelarán 3 … 1 envíos en curso», idéntico al `GET /impact`; el `POST /disable` devolvió `{cancelled: 3, in_flight: 1}` y el toast repitió esos números; «Quitar» mantuvo su diálogo propio y su `DELETE`; el interruptor nunca emitió `DELETE`; en base, 10 operaciones quedaron `cancelled`, la `sending` **no** se canceló, las 11 ejecuciones se conservaron y la instalación quitada quedó con `removed_at`/`removed_by` sin dejar operaciones huérfanas.
- Corrección cosmética detectada en esa validación: el texto decía «1 operaciones» y «1 envíos». Se pluralizó con `countLabel`/`cancelSentence`/`cancelledToast` y se actualizaron las expectativas de la prueba.
- No verificado: navegadores distintos de Chrome en esos anchos, y semántica de teclado/lector de pantalla de los diálogos.
