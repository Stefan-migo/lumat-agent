# F04 · Tabla de transiciones (segunda corrección, para aprobar; sin código)

Estado: **propuesta corregida**. No hay código de F04 escrito ni autorizado.
Base: correcciones del owner del 4 de diciembre de 2026 (cinco puntos nuevos) sobre la versión anterior.
Código medido en `main` al `84638981c`.

## 1. Una sola regla: el estado del cliente se deriva de hechos

Todo cambio del estado del cliente sale de la misma derivación. Los eventos no escriben estados: aportan **hechos**. Así desaparece la incoherencia de decir «una derivación no cambia al cliente» en una fila y «recalculado» en otra.

Hechos (se calculan, no se guardan):

- `visita_futura` = visita `booked` con `starts_at` en el futuro. Sostiene `agendado`.
- `visita_sin_resolver` = visita `booked` de cualquier fecha, incluida una vencida. Es **trabajo pendiente** y bloquea el cierre.
- `evaluacion_iniciada` = algún caso no cerrado con la acción «Iniciar evaluación» registrada.
- `caso_abierto` = existe al menos un caso no cerrado.
- `caso_cerrado` = existe al menos un caso cerrado.
- `respuesta_aceptada` = existe al menos un mensaje saliente aceptado por el proveedor.
- `cierre_de_ciclo` = el **caso más reciente del cliente** está cerrado **y** ningún `caso_abierto` **y** ninguna `visita_sin_resolver`. Se calcula en el momento de evaluar, así que el cierre aparece cuando se resuelve el último compromiso, sin banderas guardadas.

  La evidencia que lo acredita es explícita: la fila del caso más reciente —ordenada por `created_at` y `id`— con su `closed_at`, y ausencia de casos abiertos y visitas reservadas. **Un caso cerrado cualquiera no alcanza**: si después de ese cierre se abrió otro ciclo, el caso más reciente es el nuevo y manda él. El recálculo registra en auditoría el `case.id` que justifica el cierre, para que la decisión sea rastreable y no una inferencia.

```
1. visita_futura                      → agendado
2. evaluacion_iniciada                → en_evaluacion
3. caso_abierto o visita_sin_resolver → pendiente
4. cierre_de_ciclo                    → finalizado
5. respuesta_aceptada                 → contactado
6. sin hechos (atención inicial)      → nuevo
```

Los pasos 5 y 6 son la corrección de E3 y de E6b: `nuevo` y `contactado` dejan de ser estados que alguien escribe y pasan a ser derivables. Un cliente cuya única visita se cancela y que no tiene caso no «conserva» nada por inercia: vuelve a `nuevo` o a `contactado` según tenga o no una respuesta aceptada.

La regla 5 es la corrección del primer punto: un cliente recién creado, sin caso y sin visita, **no se finaliza por tener cero registros**. Y la regla 4 exige un hecho de cierre: haber cerrado el ciclo, no simplemente encontrar la tabla vacía.

## 2. Tabla

La columna «Resultado» del cliente dice siempre **«derivación §1»**, salvo donde hay una decisión de negocio explícita (cierre manual, cierre de ciclo, ciclo nuevo confirmado).

| # | Evento | Entidad | Condición | Resultado | Notas | Hoy |
|---|---|---|---|---|---|---|
| E1 | Primer contacto entrante | Cliente | no existe | se crea en `nuevo` | — | existe |
| E2 | Mensaje entrante de un cliente cerrado | Cliente | `finalizado`, `cancelado`, `postventa` | **cortesía: sin cambio.** Necesidad nueva confirmada: se abre **caso nuevo** con la confirmación antes o junto con la creación, y el cliente **sigue la derivación §1**: con el caso recién abierto eso da `pendiente`, no `nuevo`. Ambiguo: sin cambio y marca «posible nuevo ciclo» | la decisión ocurre **antes** de cualquier efecto (reinicio de ciclo y creación de caso); el estado resultante no se escribe a mano, se deriva | hoy reinicia a `nuevo` sin decisión y sin caso (`ingest.py:413`) |
| E3 | Primera respuesta **aceptada por el proveedor** | Cliente | no cerrado | el evento aporta el hecho `respuesta_aceptada`; el estado sale de §1 (paso 5 → `contactado`) | `delivered_at` hoy se escribe cuando Meta acepta el envío (`send.py:157`), no cuando entrega al teléfono: la entrega real es otro hecho y queda fuera de esta unidad | falta el hecho, la derivación no |
| E4 | Derivación humana | Caso | abierto | `escalado` | el cliente se recalcula por §1: puede quedar en `pendiente` porque hay trabajo pendiente, y eso es coherente, no contradictorio | caso existe (`cases.py:223`); el recálculo no |
| E5 | Reserva confirmada | Visita | — | `booked` | — | existe |
| E5b | Reserva confirmada | Cliente | no cerrado | derivación §1 → `agendado` por `visita_futura` | — | ausente |
| E6 | Cancelación | Visita | `booked` | `cancelled` | deja de ser trabajo pendiente | existe |
| E6b | Cancelación | Cliente | no cerrado | derivación §1, en orden | la visita deja de ser hecho. Con caso abierto → `pendiente` o `en_evaluacion`. Sin caso abierto y con caso cerrado → `cierre_de_ciclo` → `finalizado`, que es justamente el caso del ejemplo 3: cancelar la última cita de un ciclo ya cerrado lo termina. Sólo si **nunca hubo caso** → `contactado` si hay respuesta aceptada, si no `nuevo`. Nunca se «conserva» `agendado` sin cita vigente, y la cancelación por sí sola no finaliza nada si queda trabajo | ausente |
| E7 | No presentación | Visita | `booked` | `no_show` | deja de ser trabajo pendiente | existe |
| E7b | No presentación | Cliente | no cerrado | derivación §1 | igual que E6b | ausente |
| E8 | Visita completada | Visita | `booked` | `completed` | deja de ser trabajo pendiente; el caso no se cierra solo | existe |
| E8b | Visita completada | Cliente | no cerrado | derivación §1 | con caso abierto suele quedar `en_evaluacion` | ausente |
| E9 | Caso cerrado | Caso | abierto, `escalado` o `en_evaluacion` | `cerrado` | cierre del caso, no del cliente | existe |
| E9b | Caso cerrado | Cliente | no cerrado | derivación §1: si no queda trabajo → `cierre_de_ciclo` → `finalizado`; si queda → el hecho que corresponda | cierre de ciclo, no ausencia de filas | ausente |
| E10 | Cambio manual de estado | Cliente | ver §3 | el elegido, auditado con autor y motivo | — | existe manual |
| E11 | Cliente finalizado | Cliente | `pendiente`, `agendado`, `en_evaluacion` | `finalizado` | **se rechaza mientras exista trabajo sin resolver** (caso abierto o visita reservada de cualquier fecha) | manual existe; guarda ausente |
| E12 | Postventa | Cliente | `finalizado` | `postventa` | manual en esta etapa | existe manual |

## 3. Cierre manual y trabajo activo

- **No se puede finalizar a mano un cliente con trabajo sin resolver**: caso abierto o visita reservada sin resolver, incluida una vencida. El intento se rechaza con el motivo, no se ignora en silencio.
- Un cliente cerrado **no puede quedar con trabajo oculto**: si se acepta trabajo nuevo, el ciclo nuevo se confirma antes o junto con la creación del caso, y el cliente deja de estar cerrado. No hay una ventana donde `finalizado` conviva con un caso abierto.
- Cambio manual a estado **abierto**: vale hasta el próximo hecho, que recalcula según §1 (puede devolverlo a `pendiente`). Queda auditado con autor y motivo, y el recálculo también.
- Cambio manual a estado **cerrado**: pegajoso frente a los hechos automáticos, pero **sujeto a la guarda** de trabajo sin resolver; sólo lo revierte un ciclo nuevo confirmado o otro cambio manual.

## 4. Coordinación con el flujo existente

El orden importa más que la tabla, porque hoy los efectos ocurren antes de cualquier decisión:

1. Llega el mensaje.
2. Se decide **antes de tocar nada**: cortesía / necesidad nueva confirmada / ambiguo.
3. Sólo entonces: reinicio de ciclo (si corresponde), creación de caso (el clasificador incluido), y derivación del estado del cliente.

Consecuencia sobre el código actual: `restart_cycle_if_closed` deja de correr en la recepción incondicionalmente (`ingest.py:413`) y pasa a depender de la decisión; el clasificador que crea caso (`classify_intent`) ocurre después de esa decisión, no antes.

**El mapa de transiciones también se actualiza**: hoy no admite `agendado → pendiente` ni otras vueltas que la derivación necesita. Sin ese cambio, la tabla sería inaplicable aunque las reglas estuvieran bien.

## 5. «Contactado», precisado

`contactado` = primera respuesta **aceptada por el proveedor**. Es lo que el sistema puede afirmar hoy: `delivered_at` se escribe cuando Meta acepta el envío (`app/services/send.py:157`), no cuando el teléfono confirma recepción. Exigir entrega real requiere un hecho distinto —el acuse de Meta— y queda fuera de esta unidad.

## 6. Lo que exige decisión antes de implementar

| Punto | Decisión |
|---|---|
| §1 reglas 4 y 5 | ¿Se aprueba «finalizar exige cierre de ciclo» y «atención inicial no se finaliza»? |
| §1 `visita_sin_resolver` | ¿Se aprueba contar la visita reservada vencida como trabajo pendiente, con la futura sosteniendo `agendado`? |
| §3 guarda | ¿Se aprueba rechazar el cierre manual con trabajo sin resolver y confirmar el ciclo nuevo antes de crear el caso? |
| §4 orden | ¿Se aprueba mover la decisión antes del reinicio de ciclo y de la creación de caso, y actualizar el mapa de transiciones? |
| §5 | ¿Se aprueba `contactado` como aceptación del proveedor? |
| §4 E4 | ¿Se aprueba la regla única: todo estado del cliente sale de la derivación y los eventos sólo aportan hechos? |
| §1 pasos 5 y 6 | ¿Se aprueba `contactado` y `nuevo` como derivados (`respuesta_aceptada`, sin hechos) en lugar de escritos por el evento? |
| E2 | ¿Se aprueba que, tras crear el caso nuevo, el estado salga de la derivación (`pendiente`) y no un `nuevo` escrito a mano? |
| §4 | ¿Se mantiene «Iniciar evaluación» como acción explícita con autor y fecha, único disparador de `en_evaluacion`? |

## 7. Ejemplos

1. **Cliente nuevo sin nada.** Primer mensaje, sin caso ni visita. Se queda en `nuevo`; con la primera respuesta aceptada pasa a `contactado`. **No se finaliza** por no tener registros.
2. **Visita vencida sin resolver.** Una visita reservada de la semana pasada sin cerrar. El cliente **no puede finalizarse**, ni automática ni manualmente, hasta que esa visita se resuelva.
3. **La visita es el último compromiso.** Caso abierto con visita futura: `agendado`. Se cierra el caso → sigue `agendado` por la visita, y `cierre_de_ciclo` todavía no se cumple. Se completa o se cancela esa visita → ahora sí hay caso cerrado, ningún caso abierto y ninguna visita sin resolver → `finalizado`. El cierre aparece por el hecho, no por una bandera guardada.
4. **Varios casos, ninguna cita futura.** C1 en evaluación, C2 abierto sin evaluación. Cliente `en_evaluacion`. Se cierra C1 → queda C2 → `pendiente`. Se cierra C2 y no hay visitas → `cierre_de_ciclo` → `finalizado`.
5. **Cancelación con otra cita vigente.** Dos visitas reservadas; se cancela una → sigue `agendado`. Se cancela la segunda y hay caso abierto → `pendiente`.
6. **Cierre manual con trabajo activo.** El operador intenta finalizar con un caso abierto: se rechaza con el motivo. Si el cliente está cerrado y llega trabajo nuevo, la confirmación del ciclo nuevo ocurre antes o junto con la creación del caso: nunca queda cerrado con trabajo oculto.
7. **Nuevo contacto después del cierre.** Cortesía («gracias») → nada cambia. Necesidad nueva confirmada → caso nuevo y el cliente **sigue la derivación**: con el caso recién abierto queda `pendiente`, no `nuevo`; el caso anterior permanece cerrado en el historial. Ambiguo → sin cambio, marca «posible nuevo ciclo» hasta que un humano decida.

## 8. Fuera de alcance

Postventa automática, entrega real confirmada por el teléfono, cierre automático de casos desde la agenda, reapertura de casos cerrados, reescritura de históricos y eliminación de estados.
