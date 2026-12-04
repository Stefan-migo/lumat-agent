# f05-equipos-identidad

Feature: separar el equipo físico de las menciones que llegan por conversación, y vincular una mención con un equipo ya identificado por el técnico.
Fuente de specs: aprobación del owner del 4 de diciembre de 2026 (F05 del traspaso `panel-fixes-inmediatos-source.md`).
Worktree: `../lumat-agent-odd-f05-equipos-identidad`, rama `odd/f05-equipos-identidad`.
Base: `110058fd2`.

## Specs

S1. «Separar equipos físicos de menciones sobre equipos en conversaciones.»

S2. «Permitir vincular una conversación con un equipo existente identificado.»

S3. «Una mención genérica no debe crear automáticamente otro equipo físico confirmado.»

S4. «Cuando exista ambigüedad, conservar la información como pendiente de identificación, sin perderla.»

S5. «Permitir registrar explícitamente un equipo nuevo.»

S6. «No fusionar por tipo, marca o modelo.»

S7. «No sobrescribir datos confirmados por el técnico con inferencias del chatbot.»

S8. «No limpiar ni eliminar duplicados históricos dentro de esta unidad.»

S9. «Acotar visualmente la lista y conservar acceso a todos los equipos.»

S10. «El número de serie queda como posible mejora posterior, no como requisito de esta entrega.»

## Decisiones de diseño del implementador (dentro de lo aprobado)

D1. `customer_equipment` gana dos columnas, en una migración: `identification_status` y `merged_into_id` (FK anulable a `customer_equipment.id`, la mención quedó vinculada a ese equipo).
D1b. Valores de `identification_status`: `confirmed` (un humano lo verificó en el panel), `pending` (mención del chatbot esperando identificación) y `unverified` (registro heredado, condición desconocida). Las filas existentes se migran como **`unverified`**, nunca como `confirmed`: que un registro exista no demuestra que alguien lo haya identificado, y atribuirle una confirmación inexistente sería inventar historial. `unverified` se muestra con su propia etiqueta y se puede confirmar, vincular o editar como cualquier otro, sin borrar sus datos.
D2. La promoción del chatbot (`app/services/customers.py: promote_captured_equipment`) crea filas en `pending` y **nunca** escribe sobre una fila `confirmed`.
D2b. No pisar lo confirmado no puede significar perder lo nuevo: cuando la conversación ya tiene un equipo `confirmed`, la mención entrante se guarda igual como fila `pending` —con `source_conversation_id` y su procedencia— para que el operador decida si la vincula o la descarta. Nunca se descarta información en silencio.
D3. Vincular no escribe nada en el equipo destino: la mención queda con `merged_into_id` y sale de la lista activa. Los datos confirmados del técnico no se completan ni se pisan con lo que dijo el chatbot.
D3b. Validación del vínculo, obligatoria en el servicio: mismo cliente para origen y destino (un vínculo entre clientes distintos se rechaza), destino distinto del origen, destino con `identification_status = 'confirmed'`, destino sin `merged_into_id`, y origen en `pending` o `unverified`. Recorrer la cadena de `merged_into_id` con un tope de profundidad para que un ciclo —presente o futuro— se rechace en lugar de colgar la consulta.
D3c. Trazabilidad: la mención vinculada conserva su fila, su conversación de origen, su fecha y su autor de vínculo; la ficha ofrece ver las menciones vinculadas de un equipo (historial) sin volver a listarlas como equipos activos.
D4. La creación manual del panel sigue produciendo filas `confirmed`; editar una fila `confirmed` sigue siendo exclusivo del operador.
D5. El índice único parcial sobre `source_conversation_id` no se toca: sigue deduplicando dentro de la conversación, nunca entre conversaciones (S6: no fusionar por tipo, marca ni modelo).
D6. Sin limpieza de históricos: no se fusionan ni se borran filas previas (S8).

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Migración: `identification_status` (`confirmed`/`pending`/`unverified`) + `merged_into_id`, filas existentes en `unverified` | S1, S4 | worker | `feat(equipment): …` |
| T2 | Promoción del chatbot en `pending` sin pisar lo confirmado | S3, S7 | worker | (mismo commit que T1) |
| T3 | Endpoints de confirmar y vincular, con validación (mismo cliente, sin autorreferencia, sin ciclos) y auditoría | S2, S4, S5, S6 | worker | (mismo commit que T1) |
| T4 | Pruebas backend de las seis reglas | S1-S8 | worker | (mismo commit que T1) |
| T4b | Pruebas de migración y de validación del vínculo: filas heredadas en `unverified`, cruce de clientes, autorreferencia y ciclo rechazados, mención preservada como `pending` cuando el equipo ya está confirmado | S1, S2, S4, S7 | worker | (mismo commit que T1) |
| T7 | Ficha: historial de menciones vinculadas de un equipo, con su procedencia | S2, S4 | worker | (mismo commit que T5) |
| T5 | Ficha: lista acotada con «Ver todos (n)», filas sin confirmar con sus dos acciones | S3, S4, S9 | worker | `feat(panel): …` |
| T6 | Pruebas frontend de la lista acotada con 20 o más registros y de las dos acciones | S5, S9 | worker | (mismo commit que T5) |

## Log

L1. (2026-12-04) Aprobación del owner, verbatim: «F05 — Aprobado: vinculación explícita y prevención de duplicados. Separar equipos físicos de menciones sobre equipos en conversaciones. Permitir vincular una conversación con un equipo existente identificado. Una mención genérica no debe crear automáticamente otro equipo físico confirmado. Cuando exista ambigüedad, conservar la información como pendiente de identificación, sin perderla. Permitir registrar explícitamente un equipo nuevo. No fusionar por tipo, marca o modelo. No sobrescribir datos confirmados por el técnico con inferencias del chatbot. No limpiar ni eliminar duplicados históricos dentro de esta unidad. Acotar visualmente la lista y conservar acceso a todos los equipos. El número de serie queda como posible mejora posterior, no como requisito de esta entrega.»

L2. (2026-12-04) Consentimiento explícito de worktree y de la migración: «respecto a F05 y F14, el consentimiento para el worktree y la migracion esta dado». F14 se implementa después de F05 porque ambas agregan migraciones sobre la misma base y dos ramas con revisiones paralelas abren dos cabezas en la cadena.

L3. (2026-12-04) Estado medido: `customer_equipment` (`app/models.py:517-546`) tiene tipo, marca, modelo, antigüedad, detalle y `source_conversation_id` con índice único parcial; no hay número de serie en el esquema. La promoción (`app/services/customers.py:580-635`) deduplica **sólo** por conversación y nunca escribe marca, modelo ni antigüedad; la allowlist de captura (`app/services/captured_fields.py:8-16`) no tiene claves de marca, modelo ni serie.

L4. (2026-12-04) Correcciones del owner a la migración, registradas **antes** de aplicarla: «No marcar automáticamente todos los equipos existentes como confirmados por un técnico. Que un registro exista no demuestra que haya sido identificado o verificado. Conservar su condición histórica sin borrar datos ni atribuir una confirmación inexistente. Proponer una representación explícita para registros heredados o no verificados.» y «No sobrescribir un equipo confirmado tampoco debe significar perder información nueva: conservar esa información como evidencia o mención pendiente, con procedencia.» y «Verificar que vincular no pueda cruzar clientes, vincular un registro consigo mismo ni generar ciclos. Conservar trazabilidad de las menciones vinculadas y acceso al historial.» Se incorporan como D1b, D2b, D3b y D3c, y T1 y T3 quedaron ajustadas.

L5. (2026-12-04) Entorno verificado por el owner: el contenedor de prueba de este worktree está arriba; el padre confirmó conectividad corriendo `bash scripts/test.sh db tests/functional/test_api_clients.py` antes de tocar código.

L6. (2026-12-04) Conflicto real que el worker detectó y el padre resolvió: el índice único parcial sobre `source_conversation_id` impedía guardar una mención nueva cuando la conversación ya tenía un equipo confirmado, justo lo que exige D2b. Además, F05 pide que una conversación pueda referir más de un aparato. Se reemplaza la unicidad: migración `073_equipment_mention_uniqueness` cambia el índice por `(source_conversation_id, COALESCE(equipment_type, ''))` limitado a `identification_status = 'pending' AND merged_into_id IS NULL`. Un equipo confirmado deja de bloquear una mención nueva, la idempotencia por conversación y tipo se conserva a nivel de base, y el servicio sólo selecciona menciones pendientes sin vincular, así que nunca escribe sobre lo confirmado. La migración 072 no se editó después de aplicada: el cambio va en 073 y la lista de versiones fijada en `test_schema_migrations_records_version` se actualizó.

L7. (2026-12-04) Evidencia de cierre.
- RED: el worker observó `UndefinedColumn: identification_status` en la prueba de migración y 3 pruebas de ficha en rojo (lista sin acotar, sin estado ni acciones, sin historial). El padre agregó la prueba de colisión (`test_chatbot_promotion_stores_a_mention_beside_a_confirmed_row_in_the_same_conversation`) y la vio fallar con `UniqueViolation` sobre el índice viejo antes de corregirlo.
- GREEN backend: `bash scripts/test.sh db tests/functional/test_api_clients.py tests/integration/test_migrations.py` → 90 pruebas verdes, incluidas las de migración (filas heredadas en `unverified`, columna sin default), validación del vínculo (mismo cliente, autorreferencia, ciclo) e historial de menciones.
- GREEN frontend: `npx vitest run src/components/pages/ClientFicha.test.tsx` → 69 verdes; `npm run build` verde; `npm test` → 1523 pruebas en 125 archivos, verde.
- La suite backend completa (`bash scripts/test.sh full`) se corre a continuación por el cambio en `app/models.py`, que es superficie de forma.

L8. (2026-12-04) Corte de slice: 663 líneas autoradas en 2 commits sobre `origin/main` — `5fc455994` backend, migraciones y pruebas (489 líneas) y `dde718499` ficha (174). Cada unidad quedó en su commit. La forma de entrega (un PR de 663 líneas o dos encadenados: backend primero) se decide con el owner al publicar. Nada se pusheó.

L9. (2026-12-04) La suite completa encontró seis regresiones que los archivos enfocados no veían, y ninguna era aceptable:
- `NotNullViolation` en `customer_equipment` al insertar sin `identification_status` (semilla de desarrollo y tres pruebas de caso/ficha y de fusión). Corregido con un default **de ORM** a `pending`: un registro creado sin decisión explícita es una mención, nunca una verificación, y la columna sigue sin default en la base, que es lo que la prueba de migración exige.
- `test_equipment_repromotion_preserves_operator_type_when_capture_omits_it`: mi filtro por tipo rompía la re-promoción cuando la captura omite el tipo. Ahora una captura sin tipo refresca la mención pendiente de la conversación conservando el tipo que puso el operador, y una captura con tipo también alcanza una mención previa sin tipo.
Tras el arreglo pasan los seis archivos afectados (`test_chat_capture`, `test_customers`, `test_seed_dev`, `test_case_ficha`, `test_api_clients`, `test_migrations`) y se repite la suite completa, obligatoria porque `app/models.py` es superficie de forma.
