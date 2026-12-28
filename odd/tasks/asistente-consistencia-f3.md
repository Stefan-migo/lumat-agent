# ODD: asistente-consistencia-f3

F3 — «Consistencia operativa entre el panel y el asistente Lumat»: una sola fuente de verdad en el
dominio, validación en el punto de escritura, elegibilidad y transiciones controladas, contrato de
errores programático y panel que representa capacidades, restricciones y consecuencias.

Worktree `/home/stefan/repos/lumat-agent-odd-asistente-consistencia-f3`, branch
`odd/asistente-consistencia-f3`, base `c98985cac` (`origin/main`, 2026-12-25).

Documentos de análisis (copiados al worktree, originales intactos):
`odd/analysis/f3/consolidacion-maestra.md`, `odd/analysis/f3/verificacion-productiva-f3.md`,
`odd/analysis/f3/diseno-tecnico-y-plan-f3.md`.

Engram: 7605 (consolidación), 7610/7611 (verificación productiva), 7615 y 7625 (decisiones del owner),
7621 (diseño técnico), `odd/asistente-consistencia-f3/tasks` (mirror de esta ficha).

---

## Specs

Las specs S1–S13 registran las decisiones de producto P-01…P-13 aprobadas por el owner; S14–S19 las
decisiones complementarias D-1…D-6; S20–S23 los límites de alcance, pruebas y git de esta etapa.

### S1 — P-01 Transiciones de conversación (APROBADA)

> Mantener los estados existentes. Establecer una única puerta de escritura para transiciones.
> Definir explícitamente la matriz de transiciones válidas. Limpiar closed_at al reabrir. Rechazar
> asignaciones sobre conversaciones cerradas salvo reapertura explícita. Auditar todas las
> transiciones relevantes, incluidas las originadas por nodos automáticos. Documentar las excepciones
> de emergencia. No introducir nuevos estados sin necesidad demostrada.

### S2 — P-02 Continuidad y atención humana (APROBADA)

> Una conversación abierta por cliente dentro de su ámbito vigente. Handoff con responsable y
> notificación. Advertir antes de cerrar conversaciones con casos abiertos. No impedir automáticamente
> el cierre por tener casos abiertos. Mantener independencia entre el ciclo de vida de la conversación
> y el ciclo de vida del caso. Definir comportamiento seguro cuando no exista responsable elegible,
> sin perder ni abandonar la solicitud de atención humana.

### S3 — P-03 Clientes archivados (APROBADA CON CONDICIONES)

> Eliminar desarchivados implícitos provocados por operaciones administrativas secundarias. Mantener
> el historial. Advertir sobre compromisos vigentes antes del archivo. Excluir clientes archivados de
> automatizaciones y notificaciones que no correspondan, según un catálogo explícito. Diferenciar
> operaciones administrativas del recontacto legítimo iniciado por el cliente a través de WhatsApp.
> CONDICIÓN: Antes de retirar completamente el auto-unarchive introducido en F2, analizar el flujo de
> cliente archivado que vuelve a escribir. Presentar una recomendación específica para ese escenario,
> incluyendo identidad, historial, conversaciones, automatizaciones y auditoría. No asumir todavía una
> política definitiva de reactivación por recontacto.

(La condición quedó resuelta por **D-1**, ver S14.)

### S4 — P-04 Elegibilidad de usuarios y responsables (APROBADA CON MODIFICACIONES)

> HN-01 queda resuelto a nivel de producto: Conversaciones: ADMIN y OPERADOR activos. Casos: ADMIN,
> OPERADOR y TECNICO activos. Ejecución de visitas técnicas: TECNICO activo. Configuración de
> disponibilidad técnica: correspondiente a técnicos activos y sujeta a permisos del actor. La
> elegibilidad del destinatario NO amplía automáticamente los permisos del actor que realiza la
> operación.
>
> MODIFICACIÓN RESPECTO DE LA RECOMENDACIÓN ORIGINAL: Un técnico activo sin configuración horaria NO
> debe considerarse automáticamente disponible para reservas automáticas. No ofrecer horarios
> automáticos sin configuración suficiente. Contemplar una excepción manual explícita y autorizada.
> Definir las condiciones de dicha excepción y su auditoría. No modificar retroactivamente compromisos
> existentes. Verificar el impacto sobre chatbot, agenda, panel, asistente, automatizaciones y
> servicios compartidos.

(Las condiciones de la excepción quedaron fijadas por **D-3**, ver S16.)

### S5 — P-05 Advertencias de consecuencias (APROBADA)

> Establecer un mecanismo compartido de consulta de impacto antes de operaciones administrativas
> relevantes. Debe informar, según corresponda: Casos abiertos. Visitas futuras. Conversaciones
> activas. Otros compromisos operativos identificados y justificados. Aplicable a desactivación,
> eliminación, cambios de rol, archivo y operaciones equivalentes. Advertir antes de confirmar. No
> reasignar silenciosamente. No cancelar compromisos automáticamente. No sustituir restricciones
> obligatorias de integridad por simples advertencias. Las operaciones irreversibles podrán mantener
> bloqueos específicos.

### S6 — P-06 Eliminación y desactivación de usuarios (APROBADA CON CONDICIONES)

> Desactivación como mecanismo habitual. Eliminación definitiva como operación excepcional.
> Referencias operativas: bloquear eliminación cuando existan dependencias vigentes incompatibles.
> Referencias históricas: conservar atribución y trazabilidad. Referencias auxiliares: eliminar
> únicamente cuando corresponda. Verificar expresamente: Sesiones de panel. Accesos MCP. Tokens y
> mecanismos de autorización existentes. Ejecuciones del asistente en curso. Automatizaciones y
> operaciones pendientes. Revalidación de permisos después de una desactivación. Mantener B-09 como
> condicionante hasta contar con evidencia suficiente. No diseñar borrados indiscriminados ni
> migraciones implícitas.

(Complementada por **D-2**, ver S15.)

### S7 — P-07 Contrato de montos (APROBADA)

> NULL significa monto desconocido o pendiente. 0 significa monto explícitamente igual a cero. Rechazar
> negativos con error de validación. Mantener límites compatibles con la representación numérica del
> frontend, considerando 2^53-1 cuando corresponda. Distinguir límites técnicos de eventuales límites
> comerciales. No inventar montos ni convertir NULL en cero. Respetar el contrato monetario existente y
> documentar cualquier ambigüedad sobre unidad o precisión.

### S8 — P-08 Clasificación generada por IA (APROBADA CON CONDICIONES)

> Validación independiente por campo. Conservar campos válidos. Descartar valores inválidos. Preservar
> el último valor válido cuando corresponda. Registrar los descartes en auditoría. No inventar
> equivalencias ni clasificaciones. Mantener priority NULL como ausencia de prioridad definida. No
> convertir automáticamente NULL en media. Definir explícitamente el comportamiento de service cuando
> el valor generado por IA no corresponda al catálogo o contrato vigente. Garantizar que un campo
> inválido no destruya información válida ni invalide innecesariamente toda la clasificación.

### S9 — P-09 Temporalidad y agenda (APROBADA)

> Zona operativa única y configurable mediante el setting vigente. America/Santiago como referencia
> operativa actual de Lumat. Comparaciones temporales en UTC. Fuente de tiempo inyectable y
> comprobable. Permitir reprogramar visitas BOOKED, incluidas las vencidas. No generar modificaciones
> retrospectivas silenciosas. Aplicar restricciones comerciales de anticipación a la oferta automática
> del chatbot. Diferenciar las restricciones de automatización de las operaciones manuales autorizadas.
> Contemplar cambios de horario de verano y consistencia entre canales. No modificar automáticamente
> fechas históricas almacenadas.

(Complementada por **D-6**, ver S19.)

### S10 — P-10 Idempotencia (APROBADA EN SU PRINCIPIO, CON INVESTIGACIÓN PREVIA OBLIGATORIA)

> Proteger operaciones con efectos duplicables. Determinar idempotencia según el efecto de negocio, no
> solamente según la frecuencia observada en producción. Considerar bulk-close por ítem. Reconocer
> toggle-active como operación no idempotente. Preferir semánticas explícitas de activar/desactivar
> cuando sea compatible con los contratos existentes. Reutilizar mecanismos existentes antes de
> diseñar otros nuevos.
>
> ANTES de extender el mecanismo: Investigar HN-05: por qué after.request no registra metadata en la
> evidencia productiva analizada. […] La investigación de esta etapa debe ser local. Si requiere nueva
> evidencia productiva, documentar exactamente qué falta.

(HN-05 queda resuelto localmente: diferencia de versión — producción `ec136cb49` no contiene
`app/services/idempotency.py`; ver diseño §H.1.)

### S11 — P-11 Contrato de errores (APROBADA CON COMPATIBILIDAD OBLIGATORIA)

> Catálogo compartido de códigos de error. Mensajes sanitizados y comprensibles. Diferenciación entre
> errores de validación, permisos, conflictos, límites, estados inválidos y fallos internos. Resultados
> estructurados para operaciones masivas. Permitir interpretación programática desde agentes y
> adaptadores.
>
> IMPORTANTE: Cambiar detail de string a objeto NO debe considerarse automáticamente un cambio aditivo
> o compatible. Inventariar consumidores actuales y proponer una estrategia de evolución que preserve
> compatibilidad o identifique explícitamente cualquier ruptura contractual. No aprobar rupturas de
> contrato implícitas. Mantener B-14 como condicionante de observabilidad.

(Complementada por **D-5**, ver S18.)

### S12 — P-12 Alineación del panel (APROBADA CON CONDICIONES)

> Extender proyecciones existentes cuando sea suficiente. Ocultar acciones no autorizadas cuando
> corresponda. Deshabilitar acciones incompatibles con el estado actual. Advertir sobre consecuencias
> antes de confirmar. No replicar reglas de negocio del backend en el frontend. Mantener validación
> efectiva en el servidor. Respetar web/DESIGN_SYSTEM.md y las skills del proyecto. Priorizar por
> gravedad e impacto, no por volumen de uso insuficiente. Mantener B-15 como limitación de evidencia,
> sin convertir la ausencia de analítica en impedimento artificial para resolver inconsistencias
> demostradas.

### S13 — P-13 Vocabulario de estados y prioridades (APROBADA)

> Lista de excepciones legacy vacía. Admitir únicamente valores oficiales en nuevas escrituras.
> Conservar compatibilidad de lectura histórica. Permitir solamente normalizaciones sintácticas
> justificadas, como trim y lowercase. No aceptar en_atencion como estado válido de escritura. NO
> aprobar normal → media. No introducir alias semánticos sin evidencia y autorización. Identificar
> todos los consumidores y tests que mantienen comportamientos incompatibles con esta decisión.
> Documentar explícitamente el cambio contractual y su impacto.

### S14 — D-1 Recontacto de cliente archivado (APROBADA CON CONDICIONES)

> Mantener al cliente archivado ante un nuevo mensaje. Preservar identidad e historial. Transferir la
> atención a un humano. Notificar al equipo correspondiente. No crear casos ni visitas automáticamente.
> Reactivación exclusivamente explícita.
>
> CONDICIÓN OBLIGATORIA: Las reglas de exclusión de clientes archivados no deben impedir la
> notificación ni la atención del propio recontacto. No duplicar clientes ni perder mensajes.

### S15 — D-2 Ejecuciones en curso al desactivar usuarios (APROBADA CON MODIFICACIONES)

> Impedir nuevas ejecuciones. Revocar sesiones y accesos correspondientes. No entregar resultados
> sensibles después de una revocación. Revalidar autorización antes de ejecutar efectos sensibles
> todavía pendientes. Preservar resultados y auditoría de operaciones ya confirmadas. No interpretar
> una autorización inicial como autorización permanente durante toda la ejecución.
>
> No se exige construir infraestructura de cancelación distribuida. Diseñar una solución proporcional
> utilizando los mecanismos existentes, con atención explícita a concurrencia, límites transaccionales
> y posibles carreras entre autorización y ejecución. Una simple comprobación inicial de actor.active
> no es suficiente. B-09 permanece como condicionante de evidencia y verificación.

### S16 — D-3 Excepción manual de disponibilidad (APROBADA CON RESTRICCIONES)

> Solo ADMIN u OPERADOR autorizado. Motivo obligatorio. Auditoría obligatoria. Nunca mediante reservas
> automáticas del chatbot. Nunca para técnicos desactivados. Nunca ignorar solapamientos ni conflictos
> existentes. No omitir otras restricciones de integridad.
>
> La excepción permite resolver exclusivamente la ausencia de configuración horaria suficiente.
> Corregir cualquier referencia del diseño que interprete el silencio del owner como aprobación.

### S17 — D-4 Estrategia de despliegue (APROBADA: RELEASE INTERMEDIA INDEPENDIENTE)

> Antes de desplegar F3 deberá existir una estrategia separada para validar la base que incluye F1, F2
> y los demás cambios incorporados en la referencia elegida. La release intermedia requerirá:
> Inventario exacto de cambios. Migraciones pendientes. Dependencias. Compatibilidad. Estrategia de
> reversión. Verificación productiva posterior.
>
> El desarrollo local de F3 puede avanzar independientemente. Esta decisión NO autoriza preparar ni
> ejecutar un despliegue, acceder a producción o realizar operaciones remotas.

### S18 — D-5 Compatibilidad de detail (APROBADA A)

> Mantener el contrato existente de detail sin fecha de deprecación. El nuevo canal error debe ser
> aditivo. No cambiar silenciosamente el tipo, contenido, estructura ni semántica de detail. No
> introducir rupturas contractuales.

### S19 — D-6 Cancelación de visitas vencidas (APROBADA A)

> Mantener el bloqueo de cancelación de visitas vencidas desde el chatbot. Permitir su reprogramación
> según P-09. Mantener la gestión de cancelaciones retrospectivas bajo intervención humana autorizada.
> No modificar retrospectivamente estados históricos.

### S20 — U0: base del contrato programático de errores

Alcance autorizado de esta etapa (diseño §J, U0):

- Catálogo de códigos programáticos de error (`app/errors.py`: `ErrorCode`, `ErrorSpec`,
  `DomainError`, `error_from_exception`, instalador de handlers).
- Representación de errores de dominio: `DomainError` base con código, categoría, clase de
  reintento, status HTTP y mensaje sanitizado.
- Traducción controlada entre errores y respuestas: handler para `DomainError`, para
  `HTTPException`/`StarletteHTTPException` y para `RequestValidationError`.
- Incorporación **aditiva** del campo `error` (nunca sustitución silenciosa).
- Sanitización de información interna en el canal `error`.

Compatibilidad obligatoria para errores existentes (verbatim del owner):

> Para los errores existentes, preservar: Status HTTP. Campo detail y su tipo original. Estructura
> histórica de validaciones. Encabezados HTTP. WWW-Authenticate cuando corresponda. Retry-After cuando
> corresponda. Cookies y comportamiento de sesión. Comportamiento de autenticación y autorización.
> Contratos de protocolos específicos. Formato existente de MCP y JSON-RPC. Comportamiento de streaming
> cuando corresponda. El canal error será adicional, nunca una sustitución silenciosa.

> No exponer: Stack traces. SQL. Credenciales. Tokens. Excepciones internas sin sanitización.
> Información sensible de clientes o usuarios. No capturar indiscriminadamente Exception ni ocultar
> fallos internos. No alterar globalmente respuestas pertenecientes a protocolos que requieren una
> estructura específica. Si un handler global introduce cambios fuera del alcance de U0, preferir una
> integración más acotada.

Límites de U0 (verbatim): no implementar todavía migraciones completas al nuevo catálogo,
modificaciones de reglas de negocio de U1–U13, nuevas herramientas, nuevas operaciones MCP, cambios de
permisos, cambios de frontend, nuevos contratos de `bulk-close`, cambios de idempotencia, cambios en
clasificación IA, modificaciones de agenda, cambios de infraestructura ni migraciones de base de datos.

Verificación mínima exigida (verbatim del owner, §7): error de dominio reconocido; conservación de
detail como string; conservación de detail estructurado; conservación del status HTTP; conservación de
encabezados relevantes; compatibilidad de 401 y 403; compatibilidad de validaciones 422; sanitización
del nuevo canal `error`; ausencia de modificaciones accidentales en respuestas exitosas; ausencia de
regresiones en contratos MCP; comportamiento seguro ante errores no reconocidos.

### S21 — U1 a U13: planificadas, NO autorizadas

Las unidades U1–U13 (diseño §J: U1 vocabulario/monto; U2 clasificación IA; U3 impacto; U4 elegibilidad
casos/conversación; U5 técnicos/horarios/configuración; U6 ciclo de vida del usuario; U7 puerta única
de transiciones; U8 continuidad y atención humana; U9 clientes archivados; U10 temporalidad; U11
idempotencia extendida; U12 endurecimiento de errores; U13 panel) quedan **especificadas y no
autorizadas**: la existencia de esta ficha no autoriza ejecutarlas.

### S22 — Pruebas y verificación (obligatorio)

TDD con evidencia observada RED → GREEN → REFACTOR. Tiers de AGENTS.md: focalizadas, `bash
scripts/test.sh quick`, `bash scripts/test.sh shape`, integración pertinente y `full` cuando sea
obligatorio. Una suite a la vez por worktree. No reducir timeouts ni debilitar verificaciones.

### S23 — Git y alcance de esta etapa

Commits locales atómicos en `odd/asistente-consistencia-f3` exclusivamente para documentación
aprobada, esta ficha y U0; Conventional Commits; **sin atribución de IA**. Prohibido: push, PR, merge,
deploy, SSH, acceso a producción, cambios en main, actualización de dependencias, inicio de U1.

---

## Tasks

| ID | Unidad | Specs | Route | Estado | Commit |
| --- | --- | --- | --- | --- | --- |
| U0 | Base del contrato programático de errores | S11, S18, S20, S22, S23 | inline (parent) | **completada** | `12a8b0ca5` |
| U1 | Vocabulario oficial y contrato de monto | S13, S7 | por asignar al autorizarse | planificada, no autorizada | — |
| U2 | Clasificación IA campo a campo | S8 | por asignar | planificada, no autorizada | — |
| U3 | Modelo de impacto compartido | S5 | por asignar | planificada, no autorizada | — |
| U4 | Elegibilidad casos y conversaciones | S4 | por asignar | planificada, no autorizada | — |
| U5 | Elegibilidad de técnicos, horarios y configuración | S4, S16 | por asignar | planificada, no autorizada | — |
| U6 | Ciclo de vida del usuario (desactivación/eliminación) | S6, S15 | por asignar | planificada, no autorizada | — |
| U7 | Puerta única de transiciones de conversación | S1 | por asignar | planificada, no autorizada | — |
| U8 | Continuidad de conversación y atención humana | S2 | por asignar | planificada, no autorizada | — |
| U9 | Política de clientes archivados | S3, S14 | por asignar | planificada, no autorizada | — |
| U10 | Temporalidad de la agenda | S9, S19 | por asignar | planificada, no autorizada | — |
| U11 | Idempotencia extendida | S10 | por asignar | planificada, no autorizada | — |
| U12 | Endurecimiento del contrato de errores | S11, S18 | por asignar | planificada, no autorizada | — |
| U13 | Alineación del panel | S12 | por asignar | planificada, no autorizada | — |

Dependencias (diseño §J): `U0 → U1 → U2`; `U3 → U4 → U5 → U6`; `U7 → U8 → U9`; `U10 ∥ U11`; `U12 → U13`.
Detalle completo de objetivo, aceptación, riesgos y pruebas por unidad: `odd/analysis/f3/diseno-tecnico-y-plan-f3.md` §J y §K.

### Evidencia de verificación

**U0** — commit `12a8b0ca5` (código + tests) y este documento.

- **Archivos**: `app/errors.py` (nuevo: catálogo `ErrorCode` de 37 códigos — 12 genéricos de status,
  25 códigos legacy ya emitidos por las rutas; `ErrorSpec`/`ERROR_SPECS`; `DomainError`;
  `error_payload`, `error_from_exception`, `sanitize_message`, `install_error_handlers`),
  `app/main.py` (+5 líneas: `from app.errors import install_error_handlers` y
  `install_error_handlers(app)` en `create_app`), `tests/unit/test_error_contract_u0.py` (29 tests).
- **Integración acotada (decisión técnica de U0)**: el canal `error` en respuestas legacy
  (`HTTPException`/`RequestValidationError`) es **opt-in por ruta** (`install_error_handlers(app,
  envelope_paths=())`, vacío en `create_app`), porque **103 tests** del suite fijan la igualdad exacta
  del cuerpo de error (`response.json() == {"detail": ...}`): añadirlo globalmente rompería ese
  contrato. `DomainError` (tipo nuevo, ninguna ruta lo lanza todavía) sí lleva siempre el canal.
  Las rutas lo adoptan al migrar (U1–U11); U12 reconcilia los cuerpos fijados.
- **RED**: `ModuleNotFoundError: No module named 'app.errors'` (collect) → implementación → **GREEN**:
  `29 passed` en `tests/unit/test_error_contract_u0.py`.
- **Comparación antes/después** (script local, /tmp, no versionado) sobre app real en 6 respuestas
  representativas (`/health` 200, `/panel/api/me` 401, ruta inexistente 404, método no permitido 405,
  `POST /panel/api/login` sin body 422, login con body parcial 422): **status, headers y detail
  idénticos; DIFFS: none** (ninguna respuesta existente cambió).
- **Tiers**: `bash scripts/test.sh gate` → rc 0. `bash scripts/test.sh shape` → rc 0 (sin shape
  surface). `bash scripts/test.sh unit` → 37 FAILED/ERROR **idénticos al baseline** de `origin/main`
  (`diff` vacío): todos por base de datos de test ausente (`connection refused`), no introducidos por
  U0. **T2 `db` y T3 `full` no ejecutables en este worktree** (ver L4).
- **Verificación independiente (`gentle-ai-verify`)**: 5 hallazgos — (1) alto: el sanitizador dejaba
  pasar texto de excepciones internas (`KeyError:`, `psycopg2.OperationalError:`, `IntegrityError:`),
  SQL sin espacios (`SELECT*FROM`), credenciales `Authorization: Basic …`, rutas `/app/… line N` e
  IP:puerto; (2) `DomainError` no excluía rutas de protocolo; (3) catálogo incompleto (faltaban 20
  códigos que las rutas ya emiten: `invalid_recipient/_category/_name/_channel/_value` y los 15 de
  `conversations.RETRY_REASON_DETAILS`); (4) `http_status` de 9 códigos no coincidía con el status que
  envía la ruta; (5) test vacío `assert mcp_routes or True` y docstring con 104 en vez de 103.
  **Corregidos en `9afd2719d`**: patrón de fuga ampliado, exclusión de protocolo en `DomainError`,
  catálogo a **57 códigos** con `http_status` alineado a las rutas, 3 tests de regresión nuevos y
  reemplazo del test vacío. `tests/unit/test_error_contract_u0.py` → **32 passed**; comparación
  antes/después → **DIFFS: none**; `gate` rc 0; `shape` rc 0; `unit` 37 fallos idénticos al baseline.
- **Segunda re-verificación (acotada al sanitizador)**: **FAIL** — con la regla de palabras, paráfrasis
  naturales seguían filtrando credenciales (passcode is hunter2, PIN is 1234, Authorization: hunter2,
  credentials: user=admin hunter2). **Rediseño fail-closed por construcción (commit b83c8fcc2):**
  error.message es **siempre** el mensaje por defecto del catálogo (ErrorSpec.default_message), texto
  estático y auditado; se eliminaron _LEAK_PATTERN y sanitize_message; ningún texto de ruta, excepción
  ni paráfrasis entra al canal. detail conserva el texto original (D-5). Tests: 34 passed; nuevos
  test_no_dynamic_text_reaches_the_error_channel_over_http (29 cadenas) y
  test_error_message_is_always_the_catalog_default. gate rc 0, shape rc 0, comparación DIFFS: none,
  unit 37 fallos idénticos al baseline.
- **Tercera verificación independiente (rediseño fail-closed)**: **PASS** en los 6 puntos
  (garantías estructurales, 14 paráfrasis propias × 7 status + DomainError, catálogo de 57 mensajes
  estáticos y seguros, tests/tiers, comparación byte a byte, alcance). Agregados los 3 tests de
  regresión que propuso: paráfrasis propias (contraseña/PIN/email+DNI), catálogo estático seguro y
  rechazo de mensaje dinámico. `tests/unit/test_error_contract_u0.py` → **42 passed**; `gate` rc 0;
  `shape` rc 0; comparación `DIFFS: none`. Único límite: tiers con DB (T2/T3) no ejecutables en este
  entorno (sin archivo de entorno de infraestructura).

### Cierre de verificación U0 (2026-12-26)

**Graphify (worktree F3)** — `graphify update .` → rc 0, 1m30s. Grafo reconstruido: **21 651 nodos /
60 561 aristas / 1 150 comunidades**, `Built from commit: cc91e9d7` (HEAD), `graphify-out/` es
gitignored. Reconocidos: `app/errors.py`, `ErrorCode`, `DomainError`, `error_payload`,
`error_from_exception`, `install_error_handlers`, `ErrorSpec`, `ErrorCategory`, `ErrorRetryClass` y los
handlers privados; `error_message` de la integración verificado con `graphify path`:
`create_app() --calls--> install_error_handlers()` (1 salto) y
`create_app() → install_error_handlers() → _domain_error_handler() → DomainError` (3 saltos);
`graphify affected errors.py` lista `main.py [imports_from] app/main.py:L23` y
`create_app() [calls] app/main.py:L117`. Warnings del update: 88 `.sql` sin nodos (`tree_sitter_sql`
no instalado), 1 arista con confianza `EXTRAACTED_PLACEHOLDER`, etiquetas de comunidad del snapshot
anterior (1010 → 1150) sin re-label con LLM; 8 JSON sin nodos. No se tocó el grafo del main ni de otros
worktrees (la copia del worktree es la que se actualizó).

**Diagnóstico de los 37 fallos de `scripts/test.sh unit`** — no es una sola causa; son 4 archivos con
dependencias propias y dos huecos de provisión del worktree:

| Grupo | Tests | Dependencia real |
| --- | --- | --- |
| `tests/unit/test_panel_memory_routes.py` | 18 | Abre `SessionLocal()`/sesiones reales y usa fixtures `panel_users`/`client` con DB: suite con DB dentro de `tests/unit` |
| `tests/unit/test_routing_table.py` | 17 | Llaman `orchestrate()` → `app/chat/nodes/orchestrate.py:306-320` `_has_upcoming_visit()` abre `session_scope()` para consultar la próxima visita |
| `tests/unit/test_conv_eval.py` | 1 | Importa `scripts/conv_eval.py` → `seed_harness_technicians()` (`scripts/conv_eval.py:1479` vía `:2220`) |
| `tests/unit/test_conversations_import_cycle.py` | 1 | El subproceso ejecuta `execute_tool(..., "dashboard.summary", ...)` con `SessionLocal()` real |

- `tests/unit/conftest.py` documenta el diseño **DB-free** y sobreescribe `migrated_db`/`clean_db`
  como no-ops; por eso el resto de `tests/unit` (≈3 300) corre sin DB. Los 4 archivos anteriores
  violan esa frontera: es una **misma clasificación de tier (`tests/unit`) con dependencias
  heterogéneas**, no un fallo del runner ni una regresión.
- **Provisión del worktree** (causa de los 37 en este entorno): (a) `scripts/test.sh db|full` llama
  `infra/test-db.sh env`, que exige `infra/.env` en el worktree; (b) `tests/functional/conftest.py:66`
  y `tests/integration/conftest.py:65` fijan `PYTHON=<worktree>/.venv/bin/python` para `db/migrate.sh`.
  El worktree no tenía `.venv`. Mecanismo oficial por worktree: `infra/test-db.sh {up,env,port}` →
  proyecto `lumat-test-<slug>`, puerto derivado (6266 para este worktree), contenedor `db-test` en
  tmpfs con la contraseña de superusuario por defecto de compose (`${TEST_POSTGRES_PASSWORD:-lumat}`),
  rol `app/app` creado por `db/migrate.sh`.

**Entorno aislado preparado (local, sin secretos copiados)**:
- Contenedor `lumat-test-asistente-consistencia-f3-db-test-1` en `0.0.0.0:6266` (proyecto
  `lumat-test-asistente-consistencia-f3`), creado con el compose del repo `--profile test` y la
  contraseña de test por defecto documentada en el compose; sin tocar la base de pruebas del otro
  worktree (puerto 5503) ni `infra-db-1`.
- `.venv` propio del worktree con `uv sync --frozen` (gitignored, sin cambios de dependencias).
- `db/migrate.sh` aplicado hasta `090_message_recipient_phone`; conexión del rol `app` verificada.
- **No** se pudo crear el archivo de entorno local del worktree (la política del entorno bloquea esa
  ruta). Se ejecutó el mismo `pytest` que el wrapper invoca, con las variables que `infra/test-db.sh
  env` produce (`DATABASE_URL=postgresql+psycopg://app:app@localhost:6266/lumat`,
  `TEST_ADMIN_DB_URL=postgresql://lumat:lumat@localhost:6266/lumat`).

**Comandos y resultados (todos con el `.venv` del worktree y la DB aislada)**:

| Tier / corrida | Comando | Resultado |
| --- | --- | --- |
| U0 focal | `.venv/bin/python -m pytest tests/unit/test_error_contract_u0.py -q` | rc 0 — 42 passed |
| T0 | `bash scripts/test.sh gate` | rc 0 |
| T1 (con DB) | `bash scripts/test.sh quick` | rc 0 — 0 fallos (los 37 pasan) |
| shape | `bash scripts/test.sh shape` y `shape c98985cac` | rc 0 / rc 0 (sin shape surface) |
| T2 dirigido | `pytest` sobre 4 archivos antes fallidos + MCP (unit/integration) + `test_panel_contracts_f2` + `test_api_*` (auth, cases, clients, users, conversations, scheduling, technician) | rc 0 — 576 passed |
| T3 full (1er intento) | `pytest tests/ -q` | rc 1 — abortado por `pytest-timeout` (120 s, thread) en `tests/functional/test_seed_dev.py:42` (subproceso `seed_dev.py --yes`); 720 tests (10 %) en 9m51s |
| T3 full (reintento) | `pytest tests/ -q` (única suite en ejecución) | **rc 0, 0 FAILED/ERROR**, 21m26s; colección 7 093 tests (`gate`); el log `-qq` no imprime resumen y sus 7 056 marcas de progreso subestiman por líneas de warning intercaladas |

- El timeout de `test_seed_dev` **no se reproduce en aislamiento**: el test solo pasa (rc 0) y el par
  `test_scheduling_notifications.py + test_seed_dev.py` pasa en 18 s; el reintento de la suite
  completa pasa. Se clasifica como **atasco intermitente del entorno** (subproceso + DB compartida),
  no como regresión de U0 (U0 solo añade `import` + instalación de handlers en `create_app`).
- El suite completo creció: ~7 056 tests hoy contra los ~2 822 que documenta `AGENTS.md` (medición de
  2026-10-23); el tiempo real es ~21 min en este host frente a los ~7 min documentados. Deriva de
  documentación, no fallo.
- **Sin fallos en T3 ⇒ sin diff contra la base que justificar**; la comparación contra `origin/main`
  se usó donde hubo fallos (los 37 de `unit` tenían exactamente el mismo set en la base) y en la
  comparación byte a byte de respuestas HTTP de la verificación de U0.

**Regresiones detectadas por U0**: ninguna.

**Verificación independiente del cierre (gentle-ai-verify)**: **PASS** — `6a011f591..HEAD` solo toca la ficha; `app/errors.py` y `app/main.py` byte-idénticos a `6a011f591` (blobs 88a8f05f… y c82c00e2…); árbol limpio; grafo con `app/errors.py` (32 nodos), `ErrorCode`, `DomainError`, `error_payload`, `error_from_exception`, `install_error_handlers` y `graphify path create_app → install_error_handlers` (1 salto); contenedor aislado en 6266 con las otras bases intactas; U0 focal 42, `gate`, `shape`, `quick` (3 391 unit) en rc 0; los 4 archivos con dependencia de DB confirmados por su código. Dos notas: (a) la cifra de T3 del registro era un conteo de puntos del log y no el total real (corregida arriba); (b) el probe *before* contra la base no lo pudo ejecutar el hijo (su guard bloqueó un `rm -rf` en el scratch): ejecutado por el padre — `GET /panel/api/me` = **401 `{detail: unauthorized}`** en `c98985cac` y en el candidato, idéntico.

**Acción manual del owner** (si se quiere el wrapper `scripts/test.sh db|full` sin exportar variables):
colocar el archivo de entorno local del worktree (`infra/.env`) con los valores de test — la política
del entorno bloquea crearlo o copiarlo desde este proceso.

---

## Log

**L1** — owner (mensaje de esta sesión, bloques normativos verbatim; el mensaje íntegro está en la
sesión y sus decisiones en Engram 7615/7625):

> He revisado el diseño técnico entregado junto con el orquestador, contrastándolo con el repositorio
> local. Como owner, apruebo el diseño técnico general de F3 con las modificaciones que detallo a
> continuación. Quedan resueltas las seis decisiones complementarias D-1 a D-6.
>
> AUTORIZO EXPLÍCITAMENTE: Actualizar el documento de diseño técnico. Crear el worktree ODD
> correspondiente a F3. Crear la ficha ODD con las 14 unidades de implementación. Implementar
> exclusivamente U0. Realizar las verificaciones y commits locales correspondientes a U0.
> NO autorizo iniciar U1 ni ninguna unidad posterior.
>
> (D-1 … D-6 verbatim en S14–S19.)

**L2** — evidencia de entorno (2026-12-26): base `origin/main = c98985cac` verificada; sin ramas ni
worktrees homónimos; la base contiene F1 (`app/services/idempotency.py`) y F2
(`tests/functional/test_customer_consistency_f2.py`). `rapso worktree create` ejecuta `git fetch origin
main` (operación remota prohibida por S23 y con riesgo de mover la base), por lo que el worktree se
creó con `git worktree add -b odd/asistente-consistencia-f3 <path> c98985cac` y se provisionó con
`rapso worktree provision <path>` (sin fetch). Main local intacto (no se usó como base).

**L3** — graph check: `graphify-out` del worktree es el snapshot copiado por provisión (grafo local
del 2026-12-15, previo a F1/F2/F8). No se actualizó el grafo en esta etapa (no hay código de
aplicación tocado todavía más allá de U0); la limitación queda registrada.

**L4** — límite de entorno: los tiers con base de datos (T2 `db`, T3 `full`) requieren el archivo de
entorno local de infraestructura en el worktree; la política de seguridad del entorno bloquea
copiarlo/leerlo. Se ejecutan los tiers sin base de datos (gate, unit, focalizadas sin DB) y se
documenta la brecha. (Se amplía al reportar U0.)

**L5** — U0 completada: commit `12a8b0ca5`. Evidencia en §Evidencia de verificación. Decisión
técnica registrada: canal `error` opt-in por ruta en respuestas legacy (103 pines de igualdad exacta
del cuerpo); `DomainError` siempre con canal. Sin U1.
