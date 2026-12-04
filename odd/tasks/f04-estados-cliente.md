# f04-estados-cliente

Feature: el estado del cliente se deriva de hechos vigentes; el caso y la visita aportan hechos, no estados escritos a mano.
Fuente de specs: tabla aprobada `odd/tasks/f04-transiciones.md` (en `main`) y aprobaciones del owner del 4 de diciembre de 2026.
Worktree: `../lumat-agent-odd-f04-estados-cliente`, rama `odd/f04-estados-cliente`.
Base: `84638981c`.

## Specs

S1. «El caso representa una necesidad concreta del cliente. La visita representa una cita. El estado del cliente resume su atención vigente.»

S2. «Los estados no tienen que recorrer obligatoriamente una única secuencia: puede haber consultas sin visita o varios casos simultáneos.»

S3. Contactado: «Recomiendo definir "contactado" como primera respuesta aceptada por el proveedor. Si querés exigir entrega real, hace falta un hecho distinto.» El hecho es `respuesta_aceptada`; el estado sale de la derivación.

S4. «Derivación: caso escalado o pendiente de atención humana; no cancelar ni finalizar al cliente.» Y el cliente se recalcula; no hay una fila que diga «no cambia».

S5. «Reserva confirmada: visita reservada; el cliente debe reflejar que tiene atención agendada, considerando sus otros casos.»

S6. «Cancelación o no presentación: actualizar esa visita, sin cancelar automáticamente el caso o al cliente.» Con caso cerrado y sin trabajo restante, la cancelación de la última cita acredita el cierre del ciclo.

S7. «Visita completada: registrar su resultado; no cerrar automáticamente el caso si queda trabajo pendiente.»

S8. «Caso cerrado: conservarlo en el historial y recalcular la situación general del cliente.» El cierre se acredita con el **caso más reciente** cerrado, sin casos abiertos y sin visitas reservadas sin resolver; un caso histórico no basta.

S9. «Cliente finalizado: únicamente cuando no queden casos activos ni compromisos pendientes de atención.» Y no se finaliza por ausencia de registros: un cliente nuevo sin caso ni visita sigue en atención inicial.

S10. «En evaluación significa que se está analizando la necesidad y definiendo diagnóstico, solución o presupuesto.» Se implementa como acción explícita **«Iniciar evaluación»** con autor y fecha; no equivale a responsable asignado, hora de la cita ni visita completada, ni se dispara por tiempo o inferencia.

S11. «Cerrar un caso no finaliza al cliente cuando existe otro activo.» Cambio manual: a estado abierto se recalcula con el próximo hecho; a estado cerrado es pegajoso, sujeto a la guarda de trabajo sin resolver.

S12. «Distinguir un nuevo ciclo de atención de la reapertura de un caso antiguo.» «Los mensajes de cortesía posteriores al cierre no deben asumirse automáticamente como una nueva necesidad.» Cortesía: sin cambio. Necesidad nueva confirmada: caso nuevo y el cliente sigue la derivación (`pendiente`). Ambiguo: sin cambio y marca «posible nuevo ciclo».

S13. «Mantener postventa manual en esta primera etapa.» «No eliminar estados existentes ni reescribir históricos.» «No alterar los resultados reales de casos o visitas para hacer coincidir un estado global.»

S14. «Una visita vencida que sigue reservada todavía requiere resolución y debe impedir finalizar al cliente.» Distinción: visita futura sostiene `agendado`; visita reservada sin resolver, de cualquier fecha, es trabajo pendiente.

S15. «La decisión "cortesía / necesidad nueva / ambiguo" debe ocurrir antes de esos efectos» y «El mapa actual de transiciones no permite algunos movimientos propuestos, como agendado → pendiente; también debe actualizarse.»

S16. «Convertir las reglas y ejemplos en pruebas, incluyendo varios casos, visitas vencidas, nuevo ciclo, eventos repetidos y cierre manual con trabajo activo.»

## Decisiones de diseño

D1. La derivación vive en un solo lugar y devuelve el estado junto con los hechos que lo justifican; el recálculo audita el hecho y, cuando finaliza, el `case.id` que acredita el cierre.
D2. `customer.state` sigue siendo una columna; lo que cambia es que ninguna ruta automática la escribe a mano: todas pasan por la derivación.
D3. «Iniciar evaluación» agrega fecha y autor en el caso, endpoint auditado y acción en la ficha. El estado del cliente se recalcula después.
D4. El reinicio de ciclo en la recepción deja de ser incondicional y pasa a depender de la decisión cortesía / necesidad / ambiguo.
D5. El mapa de transiciones se amplía para admitir los movimientos que la derivación necesita, incluido `agendado → pendiente`.
D6. Sin migración de datos históricos: los estados actuales no se recalculan retroactivamente; el recálculo ocurre desde el primer hecho posterior.

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Hechos y derivación, con auditoría del hecho y del caso que acredita el cierre | S8, S9, S14 | worker | `feat(customers): …` |
| T2 | Mapa de transiciones ampliado y setter que rechaza lo no permitido | S11, S15 | worker | (mismo commit) |
| T3 | Decisión antes de los efectos: cortesía / necesidad / ambiguo en la recepción | S12, S15 | worker | (mismo commit) |
| T4 | «Iniciar evaluación» con autor y fecha, endpoint y auditoría | S10 | worker | (mismo commit) |
| T5 | Guarda del cierre manual y del ciclo nuevo confirmado | S11, S12, S9 | worker | (mismo commit) |
| T6 | Recalculo en reserva, cancelación, no presentación, visita completada y cierre de caso | S5, S6, S7, S8 | worker | (mismo commit) |
| T7 | Pruebas de todas las reglas y ejemplos: varios casos, visita vencida, nuevo ciclo, eventos repetidos, cierre manual con trabajo | S16 | worker | (mismo commit) |
| T8 | Panel: acción «Iniciar evaluación», guarda visible del cierre y aviso de ciclo nuevo | S10, S11 | worker | `feat(panel): …` |

## Log

L1. (2026-12-04) Aprobación del owner, verbatim: «Apruebo la tabla actual de F04 y autorizo su worktree para implementar y verificar ese alcance. Convertir las reglas y ejemplos en pruebas, incluyendo varios casos, visitas vencidas, nuevo ciclo, eventos repetidos y cierre manual con trabajo activo. No ampliar el alcance ni modificar históricos. Presentar resultados antes de solicitar publicación o merge.»

L2. (2026-12-04) La tabla aprobada vive en `odd/tasks/f04-transiciones.md` del worktree principal: derivación de seis pasos, `cierre_de_ciclo` acreditado por el caso más reciente, E6b armonizado con el ejemplo de la visita como último compromiso y E2/E3 alineados con la derivación.

L3. (2026-12-04) Consentimiento de worktree otorgado en el mismo mensaje. Worktree `../lumat-agent-odd-f04-estados-cliente`, rama `odd/f04-estados-cliente`, base `84638981c`.

L4. (2026-12-04) La suite completa encontró cinco regresiones que los archivos enfocados no veían, y una de ellas era estructural: el recálculo y la decisión de ciclo se habían puesto **dentro del nodo** con un segundo bloqueo de base de datos, lo que rompía el test unitario que stubea `_store_classification` y duplicaba la frontera transaccional. Se movieron adentro de `_store_classification`, donde ya vive el caso: una transacción, un lugar.

L5. (2026-12-04) Las otras cuatro se resolvieron así: dos expectativas de `contactado` en lugar de `nuevo` para el saludo del bot —es la primera respuesta aceptada por el proveedor, tal como define S3—, el recálculo pasó a leer el cliente persistido en vez del objeto stubeado por el teléfono, y la aserción de la transición rechazada se acotó al estado de visita: la segunda fila de auditoría era un `customer.state_derived` legítimo cuyo `entity_id` coincidía numéricamente con el de la visita, no una auditoría de la transición rechazada.

L6. (2026-12-04) Evidencia de cierre.
- Suite completa: `bash scripts/test.sh full` → exit 0 (12 minutos). Una corrida anterior del worker se colgó en `test_dev_seed_populates_dashboard_and_composer` por competencia de recursos; sola y sin carga terminó en verde.
- Frontend: `npm run build` (`tsc -b`) verde y `npm test` → 1527 pruebas en 125 archivos.
- RED observado durante la implementación: falta de `derive_customer_state`, evidencia de cierre devuelta con estado `agendado`, «gracias» marcada como ciclo posible, necesidad nueva reutilizando el caso cerrado, y envío aceptado sin recalcular.
- Corte de slice: 1118 líneas autoradas en 2 commits — `ea8c8b9fc` backend (1071) y `673d787d2` panel (47). La forma de entrega se decide con el owner: un PR de 1118 líneas excede el foco de revisión, así que la propuesta es dividir el backend en dos PRs encadenados (derivación y mapa primero; cableado de ingest, clasificador, agenda y envío después) más el del panel.
