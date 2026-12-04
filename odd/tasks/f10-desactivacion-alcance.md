# F10 · Desactivar y quitar: alcance técnico corregido (sin código, sin worktree)

Estado: **alcance corregido**. La dirección está aprobada: **borrado lógico** de la automatización, con cancelación de lo no enviado y conservación de la procedencia.
Base: correcciones del owner del 4 de diciembre de 2026 (cinco puntos obligatorios) sobre la versión anterior.
Código medido en `main` al `84638981c`.

## 1. Correcciones respecto de la versión anterior

| Error anterior | Corrección verificada |
|---|---|
| El índice parcial apuntaba a `automation_rules.recipe_id` | Esa columna **no existe**. La unicidad real es `automation_installations.recipe_id` (`models.py:935`) y `automation_rules.installation_id` (`models.py:937`). El borrado lógico toca la restricción de **instalaciones** y la comprobación que hoy rechaza cualquier instalación previa de la misma receta. |
| Cancelaba sólo `pending` con `attempts = 0` | Una `retryable` puede estar **esperando** su próximo intento; no está en curso. Se cancelan `pending` y `retryable` **todavía no tomadas para envío**, sin mirar los intentos históricos. |
| `cancelled` era terminal «de hecho» | El procesador sólo descarta `sent` y `permanently_failed` (`notifications.py:384`), así que una llamada directa volvía a poner una cancelada en `sending`. Debe admitir explícitamente los estados procesables y rechazar las canceladas en **todas** las entradas. |
| «Releer antes de enviar» como solución a las carreras | No alcanza. Abajo queda definido el protocolo completo, incluido no sostener transacciones ni bloqueos durante llamadas externas. |

## 2. Comportamiento objetivo

**Desactivar**
1. Detener nuevas programaciones: `enabled = false` en la instalación y la regla recompilada sin evaluar.
2. Cancelar `pending` y `retryable` no tomadas, de operaciones vinculadas inequívocamente a esa instalación.
3. Persistir la cancelación **y confirmarla al operador sólo después del commit**.
4. Informar como **en curso** las operaciones ya tomadas para envío, que podrían completarse.
5. No resucitar nada: `cancelled` es terminal en todas las entradas.

**Quitar**
1. Baja funcional: la automatización deja de evaluarse y de aparecer como activa.
2. Aplica la misma cancelación, con la misma persistencia previa.
3. **Borrado lógico**, no físico: instalación y regla quedan con marca de baja (fecha y actor), las ejecuciones se conservan y la cadena operación → ejecución → regla → instalación sobrevive. Ninguna operación queda huérfana.
4. Reinstalar la misma receta debe funcionar: la unicidad por receta pasa a ser parcial, sólo sobre filas vigentes, y la comprobación de «ya instalada» mira únicamente esas filas.

## 3. Protocolo de concurrencia: una sola coordinación

Las cuatro actividades —evaluación que encola, desactivación, toma de envío y programación de reintentos— **no** comprueban el estado cada una por su lado en transacciones independientes: comparten un único punto de serialización, la fila de la instalación (`SELECT ... FOR UPDATE`), sostenida sólo durante transacciones cortas y nunca durante una llamada externa.

| Actividad | Qué hace con el bloqueo de la instalación | Qué garantiza |
|---|---|---|
| Desactivar o quitar | bloquea la instalación, marca la baja, cancela `pending`/`retryable` no tomadas, commitea | ninguna operación nueva puede entrar después; las encoladas quedan canceladas |
| Evaluación que encola | bloquea la instalación, comprueba que sigue vigente y habilitada, crea la operación, commitea | si la baja commiteó primero, no crea nada; si encola primero, la baja la cancela en la misma coordinación |
| Programar reintento | bloquea la instalación antes de escribir `next_attempt_at` | una baja ya confirmada no puede ser seguida por un reintento programado |
| Tomar para envío | bloquea la instalación y hace el `UPDATE` condicional a `sending`, commitea y **suelta el bloqueo antes** de llamar al proveedor | una baja confirmada impide empezar el envío |

El orden de adquisición es siempre el mismo —instalación y después operación— para que dos actividades no se bloqueen mutuamente. Si la baja gana, no se crea ni se reactiva trabajo ejecutable. Si la toma de envío gana, la operación se informa como en curso y la baja no la alcanza.

### Reglas de estado

1. **La toma de envío es condicional.** El procesador cambia la operación a `sending` con un `UPDATE ... WHERE status IN ('pending','retryable')`. Si la operación fue cancelada, no afecta filas y el envío **no comienza**.
2. **La cancelación también es condicional**, sobre esos mismos estados y sólo para las operaciones no tomadas: `UPDATE ... WHERE status IN ('pending','retryable')`. Nunca toca una `sending`.
3. **Si la cancelación gana**, la operación no se envía y el conteo lo refleja.
4. **Si el envío ya fue tomado**, la cancelación no lo alcanza y se informa como en curso. El mensaje al operador dice cuántas quedaron en curso.
5. **Evaluación concurrente**: la desactivación bloquea la fila de la instalación (`SELECT ... FOR UPDATE`) dentro de su transacción; la evaluación que crea una operación comprueba en la misma transacción que la instalación sigue vigente y habilitada. Así, o la evaluación commitea antes y su operación es cancelada por la desactivación, o ve la baja y no crea nada. Nunca queda trabajo ejecutable nuevo después de desactivar.
6. **Reintentos posteriores**: el camino de reintento vuelve a comprobar la vigencia de la instalación antes de escribir `next_attempt_at`. Si ya no está vigente, cierra la operación como cancelada con motivo, en lugar de programar otro intento que ignora la baja.
7. **Nada de transacciones abiertas durante llamadas externas**: se marca `sending` y se commitea, después se llama al proveedor, después se commitea el resultado. Ningún `FOR UPDATE` ni transacción sobrevive al HTTP.
8. **Resultado de entrega desconocido: no se reenvía automáticamente.** Una operación cuyo transporte terminó en estado desconocido (`DeliveryStatus.UNKNOWN`) no programa otro intento: queda cerrada con su motivo para revisión humana. Reenviar a ciegas puede duplicar un mensaje que sí llegó.

### Lo que se prueba de esto

- Las **dos órdenes** de cada carrera: baja antes de la toma de envío y toma antes de la baja; evaluación antes de la baja y baja antes de la evaluación; reintento programado antes y después de la baja.
- `cancelled` rechazado en todas las entradas del procesador, incluida una llamada directa.
- Reinstalación de la misma receta después del borrado lógico, y que la comprobación de «ya instalada» ignore las filas dadas de baja.
- Historial y atribución intactos después de quitar: operación → ejecución → regla → instalación.
- Un fallo posterior a la baja no programa reintento; un resultado desconocido no se reenvía.

## 4. Cambios necesarios

| Pieza | Cambio |
|---|---|
| Estados de operación | `cancelled` terminal, admitido en el procesador como no procesable |
| Procesador | Admite sólo `pending` y `retryable`; toma con `UPDATE` condicional; rechaza `cancelled`, `sent`, `permanently_failed`, `sending` |
| Servicio de automatizaciones | `cancel_pending(installation)` condicional sobre `pending` y `retryable`; devuelve canceladas y en curso |
| Camino de reintento | Revalida la instalación antes de programar otro intento |
| Evaluación | Revalida la instalación viva dentro de la transacción que crea la operación |
| Migración | Marcas de baja en instalación y regla; unicidad por receta **parcial** sobre filas vigentes; se mantiene la unicidad de `automation_rules.installation_id` |
| API | Desactivar y quitar devuelven `{cancelled, in_flight}`; lectura previa del impacto para el diálogo |
| Panel | El diálogo y el aviso muestran «N se cancelarán; M ya en curso podrían completarse»; «Quitar» sigue siendo una acción separada y confirmada |

## 5. Riesgos

1. **Item 1 — datos.** Cambiar el estado de mensajes ya persistidos. Mitigación: estados permitidos explícitos, vínculo verificado por la cadena de ejecuciones, conteo previo mostrado, auditoría por operación.
2. **Item 3 — contrato de «Quitar».** Deja de borrar filas: la comprobación de «receta ya instalada», la lista administrativa y la auditoría cambian de semántica. Es visible para el operador y debe quedar documentado en `DESIGN_SYSTEM.md` y en la ayuda de la página.
3. **Item 4 — concurrencia.** El protocolo de §3 fija el orden; sin él, la ventana entre tomar y enviar permitía reenviar una cancelada.
4. **Histórico previo.** Operaciones encoladas por instalaciones quitadas **antes** de este cambio ya perdieron su procedencia: no se limpian ni se tocan, quedan como deuda declarada.

## 6. Estado de autorización

- **Consentimiento de worktree de F10: otorgado** el 4 de diciembre de 2026, junto con la aprobación del alcance funcional y del borrado lógico.
- Mecanismo elegido: marcas de baja (`removed_at`, `removed_by`) en instalación y regla, unicidad por receta parcial sobre filas vigentes, ejecuciones conservadas.
