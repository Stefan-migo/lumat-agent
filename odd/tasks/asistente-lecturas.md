# Asistente — Slice 0: contratos de lectura y minimización de datos

Corrige dos fugas de entidad ORM en el contrato público de herramientas de lectura del asistente y
del MCP: `cases.list` devuelve hoy las 23 columnas de `Case` (`_plain` sobre la fila, incluido
`bundle`), y `memory.read` con `scope=customer` devuelve las 22 columnas de `Memory` (incluido
`embedding` y metadatos internos). Sin herramientas nuevas y sin cambiar argumentos.

## Specs

### S1 — `cases.list` con proyección explícita

> "cases.list exponiendo entidades Case completas."

> "Eliminar de las respuestas los campos técnicos innecesarios, incluyendo embedding y bundle cuando
> no correspondan al contrato operativo."

> "Utilizar proyecciones explícitas con campos permitidos. Documentar los campos eliminados.
> Identificar consumidores afectados. Preservar la estructura de respuesta existente en lo posible.
> No modificar argumentos existentes innecesariamente. Garantizar que futuras columnas ORM no
> aparezcan automáticamente en las respuestas."

El handler de `cases.list` deja de devolver filas `Case` a `_plain` y construye una proyección
explícita de campos permitidos, en el formato `{"fields": [...], "rows": [[...]]}` que ya usa
`conversations.list` (necesario para que 20 filas con valores máximos entren en el presupuesto de
listado de 5.400 caracteres). Campos permitidos: `id, customer_id, conversation_id, service,
summary, status, priority, emergency, responsible_id, created_at, closed_at`. `service` y `summary`
se acotan como preview (`service 30`, `summary 40`, `status 16`, `priority 12`, medidos con los
largos máximos de columna: `status` String(50), `priority` String(20), ids BigInteger; 20 filas
peores quedan dentro de los 5.400 del share de listado) y los timestamps usan
precisión de minuto. Excluidos: `origin_case_id, simulated, amount, escalated_at,
evaluation_started_at, evaluation_started_by, archived_at, notified_at, acknowledged_at, ack_by,
reminder_count, bundle` y cualquier columna futura. Los argumentos (`limit`) y el filtro de casos
abiertos no cambian. Si un consumidor legítimo dependiera de un campo eliminado, se detiene ese
cambio y se informa: la búsqueda no halló consumidores de campos concretos (sólo render genérico de
evidencia y tests de servicio).

### S2 — `memory.read` customer con proyección explícita

> "memory.read con scope customer exponiendo embeddings."

> "Excluir cuando no sean necesarios: Embeddings. Bundles internos. Metadatos técnicos. Datos de
> infraestructura. Campos sensibles. Información que el modelo no necesita."

El handler `_read_memory` deja de devolver filas `Memory` ORM para `scope="customer"` (y para la
rama de respaldo) y devuelve una proyección explícita alineada con el digest de `own`: `id, scope,
entity_id, topic_key, titulo, tipo, contenido` (acotado, mismo criterio que `own`), `pin,
review_after, created_at, updated_at`. Excluidos: `owner_id, proyecto, embedding, normalized_hash,
duplicate_count, last_seen_at, handoff, status, producer, origin_thread_id, visibility` y cualquier
columna futura. Se preserva el filtrado de filas de negocio (`owner_id IS NULL`, `proyecto`
default), el filtro `topic`, `limit`, y la forma de respuesta (lista de objetos). Los scopes `own`
y `personal` no cambian. Este slice reemplaza la frase "full projection" de `openspec/specs/
assistant-tools/spec.md` (AT-8) y `openspec/specs/memory/spec.md` (MEM-3) por la proyección
explícita; se actualizan ambas.

### S3 — Documentación, presupuestos y compatibilidad MCP

> "Realizar esta corrección como Slice 0 independiente."

> "Verificar primero las respuestas efectivas del asistente y del MCP."

> "Incorporar pruebas de regresión y compatibilidad."

Se documentan los campos permitidos y eliminados en `agent/skills/assistant/tools.md` y
`agent/skills/assistant/memoria-tukulpan.md`. Pruebas nuevas: forma exacta y campos permitidos de
ambas respuestas; ausencia de los campos excluidos; test de no-fuga (objeto con columna/atributo
extra no aparece en la salida); presupuesto de listado de `cases.list` a 20 filas con valores de
longitud máxima por debajo de 5.400 caracteres renderizados; `memory.read` customer acotado y sin
`embedding`; compatibilidad MCP (el catálogo sigue en 17, la respuesta MCP de ambas tools conserva
la forma y no se recorta a filas vacías). Los tests existentes que sólo verificaban ids/longitudes
siguen verdes.

## Tasks

T1 | S1, S3 | cases.list proyección + tests | 7f00392c4, 39d7c1131
T2 | S2, S3 | memory.read customer proyección + tests | 7f00392c4
T3 | S3 | docs (skills, openspec) + cierre | 9a1be4bb0, 57890fe6e

## Log

L1: "Apruebo la arquitectura general de las specs consolidadas para la ampliación de herramientas del asistente Lumat, Conversaciones y Casos, con las siguientes decisiones de producto y correcciones arquitectónicas.

Conservá los hallazgos verificados y las especificaciones anteriores que no entren en conflicto con estas decisiones.

# 1. Decisiones de producto definitivas

## D1 — Validaciones canónicas y servicios compartidos

Aplicar inicialmente las restricciones de vocabulario de estados, prioridades y responsables a las herramientas del asistente.

- Centralizar las reglas reutilizables en el dominio.
- No duplicar lógica de negocio en los handlers.
- Preservar el contrato HTTP y comportamiento actual del panel.
- No modificar silenciosamente los valores admitidos por el panel.
- Mantener compatibilidad de lectura con registros históricos.
- Registrar la homologación de validaciones del panel como una mejora independiente.

La centralización de reglas no implica activar restricciones nuevas sobre todos los consumidores existentes.

## D3 — Montos

Para las escrituras del asistente, amount representa pesos chilenos (CLP).

Reglas:

- Entero mayor o igual a cero.
- Sin decimales.
- Sin negativos.
- Rechazar valores no finitos.
- Rechazar booleanos y conversiones ambiguas.
- No introducir un techo comercial arbitrario de 1.000.000.000 CLP.
- Respetar los límites técnicos reales de almacenamiento y representación.
- No redondear ni truncar silenciosamente valores inválidos.

Preservar la semántica:

- Campo omitido: mantener monto existente.
- amount=null: eliminar monto.
- amount=0: establecer monto cero.

No modificar los montos históricos ni introducir restricciones nuevas en el panel dentro de esta iniciativa.

## D5 — Retry del panel

La regla de producto deseada es que los reintentos respeten el estado HUMAN y la ventana de atención de 24 horas.

En esta iniciativa:

- Exigir ambas condiciones para el asistente.
- Reutilizar la lógica compartida de validación.
- Mantener el comportamiento existente del panel mediante una política explícita, sin modificar silenciosamente su contrato.
- Registrar la homologación del retry del panel como una corrección independiente.
- No retirar la capacidad multimedia existente del panel.

El asistente solamente podrá reintentar mensajes de texto elegibles.

## D7 — Estados frente a operaciones de negocio

Mantener la distinción entre modificar un estado y ejecutar una operación de dominio.

- cases.update(status="en_evaluacion") modifica únicamente el estado según el comportamiento actual del servicio.
- cases.start_evaluation inicia formalmente la evaluación, registra actor y fecha, audita y recalcula el estado del cliente.
- cases.update(status="escalado") no ejecuta un handoff real.
- Cambiar priority a urgente no activa una emergencia.

No introducir restricciones globales nuevas sobre combinaciones que actualmente admite el panel.

Las descripciones de herramientas, instrucciones del asistente y propuestas de aprobación deben explicar claramente estas diferencias.

Ejemplos:

- "Iniciá la evaluación del caso" → cases.start_evaluation.
- "Cambiá el estado del caso a en evaluación" → cases.update.
- "Derivá el caso a un operador" → no simular una derivación mediante un simple cambio de estado.

Si una intención requiere una operación de negocio que todavía no existe, informar la limitación en lugar de simular su ejecución.

No incorporar una herramienta de handoff en esta iniciativa.

## D4 — Contrato MCP y proyecciones ORM

Apruebo el estrechamiento de las respuestas de cases.list y memory.read como corrección explícita del contrato.

Eliminar de las respuestas los campos técnicos innecesarios, incluyendo embedding y bundle cuando no correspondan al contrato operativo.

Condiciones:

- Verificar primero las respuestas efectivas del asistente y del MCP.
- Utilizar proyecciones explícitas con campos permitidos.
- Documentar los campos eliminados.
- Identificar consumidores afectados.
- Preservar la estructura de respuesta existente en lo posible.
- No modificar argumentos existentes innecesariamente.
- Incorporar pruebas de regresión y compatibilidad.
- Garantizar que futuras columnas ORM no aparezcan automáticamente en las respuestas.
- Si se identifica un consumidor legítimo que depende de un campo eliminado, detener únicamente ese cambio y presentar la incompatibilidad.

Realizar esta corrección como Slice 0 independiente.

## Alcance MCP de usuarios asignables

Apruebo su elegibilidad para MCP en Slice 6, condicionada a que supere la revisión de privacidad, permisos, aislamiento y minimización de datos.

No incorporar automáticamente la herramienta al catálogo MCP antes de esa revisión.

El MCP continúa siendo exclusivamente de lectura.

# 2. Correcciones arquitectónicas adicionales

## 2.1 Garantizar el destinatario exacto aprobado

Se identificó que deliver_message vuelve a consultar Conversation.wa_phone después del commit previo al envío.

Por lo tanto, validar el teléfono únicamente antes de ese commit no garantiza que el destinatario utilizado por el proveedor sea el mismo que aprobó el usuario.

La implementación debe garantizar que:

- El destinatario se capture durante la preparación de la propuesta.
- El teléfono aprobado forme parte del contexto confiable e inmutable.
- El destinatario realmente utilizado para enviar sea exactamente el aprobado.
- Un cambio de teléfono no redirija silenciosamente el mensaje.
- El proveedor nunca reciba un destinatario diferente del aprobado.
- La misma garantía aplique tanto a reply como a retry_message.
- El contenido enviado coincida exactamente con el aprobado.
- El modelo nunca controle directamente el destinatario técnico.

Resolver esta garantía considerando los límites transaccionales existentes y sin mantener bloqueos de base de datos durante llamadas de red innecesariamente.

Incluir pruebas con proveedor simulado donde el teléfono cambia:

1. Después de preparar la propuesta.
2. Después de aprobar.
3. Entre la persistencia del mensaje y la llamada al proveedor.

Ningún escenario puede enviar contenido a un destinatario distinto del aprobado.

Si garantizar esta propiedad requiere modificar el esquema o introducir un nuevo mecanismo de persistencia, presentar primero la justificación y el impacto. No asumir anticipadamente que no será necesario.

## 2.2 Reemplazar operators.list por users.assignable

La herramienta propuesta devuelve potencialmente administradores, operadores y técnicos, por lo que operators.list no representa correctamente su responsabilidad.

Utilizar:

users.assignable(
    domain: "cases" | "conversations",
    query?: string,
    limit?: int
)

Comportamiento:

domain="conversations":
- Únicamente operadores activos elegibles para conversaciones.
- Respetar también las restricciones del actor autenticado.
- Un operador no debe recibir candidatos que no pueda asignar.

domain="cases":
- Usuarios activos elegibles como responsables de casos.
- Admin, operador y técnico según las reglas confirmadas del dominio.

Respuesta mínima:

{
  "users": [
    {
      "id": 12,
      "username": "carlos",
      "name": "Carlos",
      "role": "tecnico"
    }
  ]
}

Incluir name únicamente si existe realmente en el modelo.

Excluir emails, información privada, permisos internos, último acceso, credenciales y cualquier dato innecesario.

- No aceptar role como argumento para determinar la identidad del actor.
- El servidor determina los roles elegibles según el dominio.
- No ampliar permisos mediante la herramienta.
- Revalidar elegibilidad al ejecutar la escritura.
- Resolver ambigüedades de nombres antes de proponer una asignación.

Clasificación:

- read-only.
- tier="default".
- Admin y operador como ejecutores.
- Candidata a MCP en Slice 6.

No crear simultáneamente operators.list y users.assignable.

## 2.3 Corregir evaluation_started_by

El modelo actual almacena evaluation_started_by como String(100), no como clave foránea.

Por tanto, cases.get y las respuestas relacionadas deben representar:

evaluation_started_by: string | null

No devolver un objeto ficticio {id, username}.

- No inventar identificadores.
- No inferir relaciones inexistentes.
- No añadir consultas de resolución ambiguas por username.
- Preservar los valores históricos.
- No introducir migraciones para solucionar esta representación.

Mantener la misma disciplina para otros campos históricos como ack_by, que pueden contener identificadores de origen distintos de un usuario.

## 2.4 Consultas temporales de mensajes fallidos

El escenario "Mostrame los mensajes que fallaron ayer" no queda correctamente resuelto mediante since_hours=24.

Ampliar el diseño de conversations.failed_messages para admitir intervalos temporales explícitos.

Evaluar un contrato equivalente a:

conversations.failed_messages(
    conversation_id?: int,
    customer_id?: int,
    date_from?: date,
    date_to?: date,
    since_hours?: int,
    limit?: int
)

Reglas:

- Utilizar la zona horaria configurada para el negocio.
- Distinguir días calendario de ventanas móviles.
- Definir límites inclusivos/exclusivos sin ambigüedad.
- Respetar cambios de horario de verano.
- Evitar combinaciones contradictorias de filtros temporales.
- Mantener consultas acotadas.
- Preservar el límite máximo de consulta justificado por el proyecto.

Para "mensajes que fallaron ayer", utilizar la fecha del intento fallido cuando el modelo de datos permita identificarla correctamente, no necesariamente la fecha de creación del mensaje.

Verificar si last_attempt_at y delivery_status permiten responder esa consulta con precisión.

Si solamente se puede identificar mensajes actualmente fallidos cuyo último intento ocurrió ayer, documentar esa semántica explícitamente.

No prometer un historial completo de intentos si no existe evidencia persistida para reconstruirlo.

Distinguir mensajes fallidos de mensajes efectivamente reintentables.

## 2.5 Presupuesto de evidencia de cases.list

La proyección propuesta para cases.list contiene demasiados campos para una herramienta de búsqueda y podría superar el presupuesto de evidencia actual.

Separar responsabilidades:

cases.list:
- Identificación.
- Clasificación resumida.
- Estado.
- Prioridad.
- Responsable.
- Indicadores operativos necesarios.
- Información mínima para seleccionar un caso.

cases.get:
- Detalle operativo completo.
- Resumen ampliado.
- Monto.
- Fechas relevantes.
- Evaluación.
- Reconocimiento de emergencia.
- Archivo.
- Responsable.
- Demás campos justificados.

Definir las proyecciones finales a partir de los flujos reales y del presupuesto medido, no solamente de estimaciones.

Garantizar:

- Listados dentro del presupuesto de 5.400 caracteres.
- Detalles dentro del presupuesto de 10.200 caracteres.
- Respeto del límite global de evidencia.
- Pruebas con cantidad máxima de filas y valores de longitud máxima.
- Ningún truncamiento silencioso que produzca información engañosa.
- Paginación o indicación explícita de resultados adicionales cuando corresponda.

Verificar también los presupuestos de conversaciones, historial operativo y mensajes fallidos.

# 3. Alcance funcional definitivo

## Lecturas nuevas

- conversations.get
- conversations.failed_messages
- cases.get
- users.assignable

## Lecturas existentes a ampliar

- customers.operational_history
- cases.list
- conversations.list

## Escrituras de Casos

- cases.create
- cases.update
- cases.archive
- cases.unarchive
- cases.ack
- cases.start_evaluation

## Escrituras de Conversaciones

- conversations.set_state
- conversations.assign

## Mensajería externa

- conversations.reply
- conversations.retry_message

Total previsto:

- 4 herramientas nuevas de lectura.
- 3 ampliaciones de herramientas existentes.
- 10 herramientas nuevas de escritura.
- Correcciones independientes de contratos de lectura.
- Infraestructura compartida de ejecución segura.

Todas las escrituras requieren APPROVED_WRITE.

Las dos herramientas de mensajería son opt_in y external_io=True.

Ninguna escritura se incorpora al MCP.

# 4. Control de alcance

Mantener los siete slices definidos anteriormente.

Evitar refactorizaciones laterales que no sean necesarias para garantizar las invariantes de esta iniciativa.

En particular:

- No migrar automáticamente todas las herramientas customers.* a un nuevo contrato de auditoría dentro del Slice 1.
- No modificar permisos globales.
- No introducir cambios de esquema sin necesidad verificada.
- No modificar silenciosamente contratos existentes del panel.
- No implementar las mejoras independientes del panel dentro de estos slices.
- No incorporar nuevas herramientas fuera del alcance aprobado.
- No realizar operaciones reales contra Meta ni producción.

Registrar las mejoras independientes identificadas para retomarlas posteriormente, sin bloquear el desarrollo autorizado.

# 5. Estrategia de implementación

Mantener el siguiente orden:

Slice 0 — Contratos de lectura y minimización de datos.

Slice 1 — Fundamentos de identidad, aprobación, precondiciones, idempotencia y límites transaccionales.

Slice 2 — Lecturas operativas nuevas y ampliaciones.

Slice 3 — Escrituras de Casos.

Slice 4 — Control de Conversaciones.

Slice 5 — Mensajería externa.

Slice 6 — Incorporación selectiva de lecturas al MCP.

Cada slice debe ser funcionalmente verificable e independientemente revisable.

Respetar las reglas del proyecto:

- ODD.
- Graph Check.
- TDD con RED → GREEN → REFACTOR cuando corresponda.
- Worktrees por feature con consentimiento explícito.
- Commits convencionales y unidades de trabajo coherentes.
- Verificación independiente cuando corresponda por riesgo.
- Gates backend y frontend aplicables.
- Suite full en los límites establecidos por el proyecto.
- RDD según la configuración y consentimiento correspondiente.
- Documentación y evidencia de verificación.
- Preservar la política de autorización para push, PR y merge.

No agrupar las 3.000-4.000 líneas estimadas en una única entrega.

# 6. Próximo paso autorizado

Quedan aprobadas las decisiones anteriores y el alcance funcional descrito.

Actualizá las specs consolidadas incorporando estas decisiones y prepará el inicio de la implementación del Slice 0.

Antes de comenzar, verificá el estado actual de la rama base y reconciliá cualquier cambio ocurrido desde 04fce3c1c utilizando referencias locales disponibles.

No necesito otra ronda general de investigación ni una nueva propuesta completa de arquitectura.

Solicitame únicamente el consentimiento requerido para crear el worktree del Slice 0 o una decisión nueva que realmente bloquee la implementación.

Una vez autorizado el worktree, avanzá con el desarrollo y verificación del Slice 0 siguiendo las reglas del proyecto.

No interpretes esta autorización como permiso para publicar, mergear, desplegar, acceder a producción o crear automáticamente los worktrees de los siguientes slices.

El objetivo es construir capacidades operativas de negocio seguras, reutilizables y coherentes entre Lumat, su asistente y su futuro catálogo ampliado de MCP."

L2: Consentimiento de worktree Slice 0: "Sí, crear worktree y ejecutar Slice 0 — Ficha ODD del Slice 0 + trabajo: medir respuestas efectivas (asistente y MCP), reemplazar el volcado ORM por proyecciones explícitas en cases.list y memory.read (sin embedding/bundle/campos técnicos), documentar campos eliminados y consumidores, tests de presupuesto/privacidad/compatibilidad MCP y de no-fuga de columnas futuras. Sin herramientas nuevas." Worktree ../lumat-agent-odd-asistente-lecturas, rama odd/asistente-lecturas, base origin/main 04fce3c1c.

L7: Native review RDD (16-12-2026, lineage review-af539e6e827e30cb, lentes risk/readability/reliability, high risk por escalación item 3): aprobada y acknowledgeada; autoridad quemada. Advisory no bloqueantes: R2-001 (CASE_LIST_FIELDS define el orden público y _case_list_row repite la lista posicional: pueden desalinearse en silencio), R2-002 (CUSTOMER_MEMORY_READ_FIELDS se declara y no se usa; _customer_memory_projection arma el contrato con un dict literal aparte). No bloquean ni reabren el review; quedan como trabajo posterior.

L6: Cierre (16-12-2026). Verify independiente segunda pasada (mxp3020a-d-ysgo): PASS S1-S3 (presupuesto con máximos de columna 5.141 ≤ 5.400; own/personal/schemas/argumentos idénticos al baseline). Suite completa (`pytest tests/` con env del repo principal): 5309 passed in 816.89s, exit 0.

L5: Verify independiente (16-12-2026, primera pasada FAIL): encontró que con largos máximos de columna (status 50, priority 20, ids de 19 dígitos) 20 filas renderizaban 6.581 > 5.400, un escenario openspec contradictorio ("Full entity-scoped memory projection") y tests/docs faltantes. Corregido en el commit de caps (`service 30 / summary 40 / status 16 / priority 12`), escenario reemplazado por "Explicit customer memory digest", campos eliminados documentados en tools.md y memoria-tukulpan.md, y tests nuevos (máximos de columna, atributo ORM desconocido, integración MCP de memory.read customer + catálogo 17 read-only).

L4: Verificación (16-12-2026): tests nuevos 5/5 RED→GREEN (tests/unit/test_assistant_read_projections.py). `bash scripts/test.sh quick` exit 0. Suite focalizada con DB (asistente, memoria, MCP, aislamiento): 585 passed. Un test existente (test_memory_read_is_bounded_and_uses_memory_service) fabricaba filas con sólo id/topic_key; se actualizó el fixture a la forma del digest sin cambiar su aserción.

L3: Brief de exploración (worktree sobre 04fce3c1c): `_open_cases` (registry.py:699-700) devuelve filas `Case` que `_plain` (:590-603) serializa a 23 columnas (incluido `bundle`; `_plain` corta listas/dicts a 20). `_read_memory` (:1072-1142) en customer y rama fallback devuelve filas `Memory` -> 22 columnas, con `embedding` recortado a 20 floats. `own` devuelve digest de 12 claves con `contenido[:500]` y `personal` 6 claves. MCP: adaptador devuelve el dict tal cual y `server._tools_call` aplica `cap_payload` (32 KiB, recorte por filas si excede). Ningún test pinea campos de `cases.list` ni de `memory.read` customer (sólo ids/longitudes); `openspec/specs/assistant-tools/spec.md:31` (AT-8) y `openspec/specs/memory/spec.md:52` (MEM-3) prometían "full projection" y este slice los reemplaza por proyección explícita.
