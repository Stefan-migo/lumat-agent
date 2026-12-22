# Recuperación y reconciliación de mensajes PENDING/SENDING interrumpidos

Iniciativa independiente derivada de F1 (`odd/tasks/asistente-consistencia-f1.md`).
No implementada: requiere autorización y ampliación de alcance (leases, sweeps o
columnas nuevas). Este documento registra el hallazgo con evidencia.

## 1. Comportamiento actual

- `app/services/send.py` reclama un intento de entrega en una transacción corta
  (`delivery_status = SENDING`, `delivery_attempts += 1`, `last_attempt_at`,
  auditoría `message.retry_requested` en reintentos) y **commitea antes de la
  llamada HTTP al proveedor**. La transacción no se mantiene abierta durante el
  I/O (decisión deliberada: no sostener locks de negocio ni conexiones durante la
  espera externa).
- La finalización ocurre en una transacción posterior con fencing por
  `delivery_attempts` (`_finalize_delivery` y el bloque `else` de
  `_deliver_claimed_attempt`). Estado, auditoría `message.delivery_<status>` y
  `message.retry_outcome` se confirman juntos.
- Si el proceso muere entre el commit del claim y el commit de la finalización, la
  fila queda `SENDING` con `delivery_attempts` incrementado y sin outcome.
- No existe lease, timeout de claim, sweep ni job de recuperación: una fila
  `SENDING` no vuelve a `FAILED` por el paso del tiempo.
- Consecuencias observables:
  - `retry_eligibility` (precedencia 2) responde `message_in_progress` (HTTP 409)
    para la fila `SENDING`, tanto para un `request_id` nuevo como para el replay
    del `request_id` original sin outcome.
  - `GET /panel/api/conversations/{id}` proyecta `retry_eligible=false` con
    `retry_reason="message_in_progress"`, `retry_next_step="wait_in_progress"`.
  - `conversations.failed_messages` no lista la fila (solo `delivery_status=failed`).
  - El asistente no puede reintentar (`message_in_progress`) y el replay de la
    aprobación original responde `recorded retry outcome is missing; manual
    reconciliation required` cuando el outcome no llegó a persistirse.
- Tratamiento operativo disponible: inspección manual de la fila y del proveedor
  (Meta) y, si corresponde, reparación manual de base de datos. No hay herramienta
  de operador para resolverlo.

## 2. Escenarios de interrupción (candidato F1 con alternativa A)

| # | Etapa | Estado persistido | Proveedor | Duplicación automática | Recuperación | Respuesta observable | Replay | Riesgo residual |
|---|---|---|---|---|---|---|---|---|
| 1 | Antes de iniciar el reintento | Fila `FAILED`, sin auditoría nueva | Sin llamada | No | Reintento inmediato | — | — | Ninguno |
| 2 | Después de validar, antes del commit del claim | Nada persistido (rollback) | Sin llamada | No | Reintento con el mismo o nuevo `request_id` | Rechazo de dominio si la validación falla | — | Ninguno |
| 3 | Después del commit del claim, antes del I/O | `SENDING`, `attempts+1`, `retry_requested`, sin outcome | Desconocido (pudo no haberse llamado) | No (replay y `request_id` nuevo rechazan `message_in_progress`) | Solo manual | 409 `message_in_progress` | 409 `message_in_progress` | Fila `SENDING` permanente sin lease/sweep |
| 4 | Durante la llamada al proveedor | `SENDING`, sin outcome | Incierto si muere; si hay error: `FAILED` (connect/pool/proxy/status HTTP) o `UNKNOWN` (timeout de lectura/protocolo/otro) | No | `FAILED` confirmado: reintento legítimo con `request_id` nuevo. `UNKNOWN`: solo reconciliación | 502 `delivery_failed` o 409 `message_outcome_unknown` | Outcome grabado | Entrega incierta no reconciliada |
| 5 | Proveedor aceptó y el proceso muere antes de persistir | `SENDING`, sin outcome | Mensaje aceptado (wamid desconocido localmente) | No automática; un reintento manual forzado duplicaría | Reconciliación con Meta fuera de banda; sin herramienta local | 409 `message_in_progress` | 409 `message_in_progress` | Duplicación solo por intervención manual forzada |
| 6 | Durante la finalización transaccional | Rollback → `SENDING` (como 3/5); commit → como 7 | Según etapa 4/5 | No | Como 3/5 o 7 | Según el caso | Según el caso | Mismo que 3/5 |
| 7 | Resultado persistido y respuesta HTTP perdida | Estado final (`SENT`/`FAILED`/`UNKNOWN`) + outcome grabado | Conocido | No: el replay devuelve el outcome grabado sin enviar ni auditar | Replay del mismo `request_id` | 200 / 502 / 409 según outcome | Devuelve el outcome grabado | Ninguno |
| 8 | Reinicio del proceso | Idéntico a 3–7: no hay estado en memoria | Según 3–7 | No | Según 3–7 | Según 3–7 | Según 3–7 | Fila `SENDING` sin recuperación |

## 3. Comparación con el baseline (`806a06074`)

- Baseline `_retry_operator_message`: validaba con la fila en `FAILED`, auditaba
  `message.retry_requested` y commiteaba **solo la auditoría**; después llamaba a
  `deliver_message`, que reclamaba `SENDING` en su propia transacción y pasaba
  inmediatamente al I/O.
- Interrupción antes del claim de `deliver_message`: fila `FAILED` (recuperable
  con un `request_id` nuevo) pero con una auditoría `retry_requested` huérfana.
- Interrupción después del claim de `deliver_message`: fila `SENDING` sin outcome,
  exactamente la misma limitación residual que el candidato.
- F1 original introdujo un commit intermedio que dejaba `SENDING` **antes** de que
  `deliver_message` tomara el control, más una segunda adquisición de locks; la
  alternativa A lo eliminó: el claim y el I/O pertenecen al mismo llamado y el
  ámbito previo al claim no deja rastro (auditoría y claim se confirman juntos).
- Conclusión: la limitación de recuperación de `SENDING` es **preexistente** y no
  fue empeorada por F1; la ventana adicional de F1 quedó cerrada.

## 4. Propuesta mínima de recuperación segura (no implementar sin aprobación)

Objetivo: dar al operador una salida explícita y auditable para filas `SENDING`
antiguas sin convertir automáticamente un resultado incierto en `FAILED`.

1. **Reconciliación explícita por operador** (sin infraestructura nueva):
   una acción de panel/asistente que, sobre una fila `SENDING` con antigüedad
   mayor a un umbral configurable, permita registrar el resultado verificado con
   Meta (`SENT` con wamid, o `FAILED` confirmado por Meta) o marcar
   `UNKNOWN`/`reconcile_delivery` para revisión. Nunca cambia el estado por el
   solo paso del tiempo.
2. **Lease con vencimiento** (si se autoriza infraestructura): columna
   `delivery_claim_expires_at` o equivalente, escrita en el claim y verificada en
   la finalización; un sweep periódico marca `UNKNOWN` (no `FAILED`) las filas
   cuyo lease venció sin outcome, para que el operador las reconcilie.
3. **Sweep de reconciliación** contra la API de Meta para filas `UNKNOWN`/`SENDING`
   con `wamid` conocido o ventana de mensajes consultable.

Garantías que puede ofrecer:
- Ningún reenvío automático de un mensaje con entrega incierta.
- Trazabilidad de cada decisión manual (auditoría append-only).
- Transición de `SENDING` a un estado terminal solo con evidencia.

Garantías que no puede ofrecer:
- Exactly-once frente a Meta: entre el envío HTTP y la persistencia del wamid hay
  una ventana inevitable; la API de Meta no expone una consulta idempotente por
  `request_id` local.
- Distinguir con certeza, sin consultar a Meta, si un `SENDING` interrumpido llegó
  a entregarse.

Riesgos: duplicación si un operador fuerza un reintento de una fila que Meta sí
recibió; por eso la propuesta exige reconciliación previa y nunca `FAILED`
automático por tiempo.

## 5. Estado

- F1 no implementa leases, sweeps, columnas ni procesos nuevos.
- La matriz y esta propuesta quedan como insumo para autorizar la iniciativa por
  separado.
