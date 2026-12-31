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

**Aclaración del owner (L6, 2026-12-26)**: `"Normal"` se normaliza sintácticamente a `"normal"` y
posteriormente se **RECHAZA** porque no pertenece al vocabulario oficial. No se convierte `normal` en
`media`, no se acepta como excepción legacy y no se introducen alias semánticos. La aclaración no
amplía el alcance aprobado de P-13.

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
| U1 | Vocabulario oficial y contrato de monto | S13, S7 | inline (parent) | **completada** (L6) | `fa13c40d6` (tests), `b110727fc` (código) |
| U2 | Clasificación IA campo a campo | S8 | inline (parent) | **completada** (L7) | `876c88722` (tests), `6b3d00a67` (código) |
| U3 | Modelo de impacto compartido | S5 | writer (gentle-ai-worker) | **completada** (bloque 2) | `3eaa80c0b` |
| U4 | Elegibilidad casos y conversaciones | S4 | writer (gentle-ai-worker) | **completada** (bloque 2) | `a09b242e3` |
| U5 | Elegibilidad de técnicos, horarios y configuración | S4, S16 | writer (gentle-ai-worker) | **completada** (bloque 2) | `99d223f8c` |
| U6 | Ciclo de vida del usuario (desactivación/eliminación) | S6, S15 | writer (gentle-ai-worker) | **completada** (bloque 2) | `97c929732` |
| U7 | Puerta única de transiciones de conversación | S1 | writer (gentle-ai-worker) | **completada** | `6ce6e30a4` / merge `11b0e5fa5` (#1053) |
| U8 | Continuidad de conversación y atención humana | S2 | writer (gentle-ai-worker) | **completada** | `f4b8aaca0` / merge `a150b12a4` (#1054) |
| U9 | Política de clientes archivados | S3, S14 | writer (gentle-ai-worker) + correcciones parent | **completada** | `ec2ec6f29` / merge `18f4b81ef` (#1055) |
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

### Evidencia de verificación U1 (2026-12-26)

**U1 — Vocabulario oficial y contrato de monto en la escritura (S13, S7; L6)**

#### Investigación de rutas de escritura (explorador + evidencia directa)

El mapa completo de escrituras de `status`/`priority`/`amount`/`service` se levantó con
`gentle-ai-explore` (handoff con `path:line`) y se verificó contra el código:

| Ruta | Antes de U1 |
| --- | --- |
| `cases.update_case` (`cases.py:777`) | **sin validación alguna**; `status=None` = conservar, `amount`/`priority` con `_UNSET` = conservar y `None` explícito = borrar |
| `cases.set_case_priority` (`:754`) | sin validación; no-op si el valor coincide; un `case.updated` auditado |
| `cases.set_case_status` (`:287`) | sin validación; sincroniza `closed_at` |
| `cases.create_manual_case` (`:362`) | validaba `amount`/`priority`/`status` (exactos, sin normalizar) y **no** `service` |
| `cases.create_handoff_case` (`:598`) / `emergency.py:92` | `set_case_status("escalado")` (canónico) |
| `panel POST /cases` (`routes/cases.py:163`) | `ManualCaseBody` (service libre, sin tope); `CaseValidationError` → 400 `invalid_case` o 404 |
| `panel POST /cases/{id}/update` (`:210`) | `CaseUpdateBody` con `amount: float` (Pydantic convertía enteros y booleanos a float); **sin** catch de `CaseValidationError` → habría sido 500 |
| `classify_intent._store_classification` (`classify_intent.py:252`) | escribía `service`/`priority`/`status` crudos del LLM y sobrescribía con `None` |
| Asistente `cases.create` / `cases.update` (`registry.py:1686`, `:1762`) | ya delegaban en `validate_case_*`; `cases.create` validaba `service` con su propia regla (sin `trim`) |
| `panel/seed_dev.py` | datos de dev con valores canónicos |

Confirmado que **no** hay más escrituras de esas columnas en `app/` (grep de asignaciones y de
constructores `Case(...)`), ni en MCP, webhooks, exportaciones o scripts; `serializers.py` y
exportaciones solo leen.

#### Validadores reutilizados y cambios

- **Reutilizados** (sin duplicar): `validate_case_status`, `validate_case_priority`,
  `validate_clp_amount`, `validate_case_amount`, `CaseValidationError`, `CASE_STATUS_VALUES`,
  `CASE_PRIORITY_VALUES`, `MAX_CLP_AMOUNT` (`cases.py:36-92`), `DomainError` y el handler de U0.
- `validate_case_status` / `validate_case_priority`: normalización **sintáctica** (trim + lowercase)
  antes de la comprobación de vocabulario; devuelven el valor normalizado. Catálogos sin cambios.
- `validate_case_service` (nueva, misma familia): `str` → `strip()` → no vacío → `len <= 100`, sin
  truncar y sin catálogo. `CASE_SERVICE_MAX_LENGTH = 100` (columna `VARCHAR(100)`).
- `CaseValidationError` gana un atributo `code` (por defecto `INVALID_PAYLOAD`) para que el adaptador
  HTTP mapee el catálogo de U0; los consumidores que capturan por tipo siguen intactos.
- `set_case_status` valida todo `status` no NULL; `set_case_priority` valida todo `priority` no NULL y
  normaliza; `create_manual_case` valida `service` y **asigna** los valores normalizados de
  `priority`/`status`/`amount`; `update_case` valida `status`/`amount`/`priority` **antes** de
  cualquier lock, digest o escritura.
- Panel: `CaseUpdateBody.amount` pasa a `object` para que el valor crudo llegue al dominio (antes
  `float` convertía `1500`→`1500.0`, `true`→`1.0`). `case_update` y `case_create` capturan
  `CaseValidationError` y lo traducen a `CodedDomainError` (422 + canal `error` de U0) o, para los
  casos legacy, al 400 `invalid_case` existente.
- Asistente: `CaseCreateArgs.service` delega en `validate_case_service` (deja de tener su propia
  regla); `status`/`priority`/`amount` ya delegaban y ahora reciben la normalización.
- Clasificador: `_store_classification` delega por campo en los validadores del dominio; un valor no
  canónico **no se escribe** y el caso conserva el valor previo. La política por campo de U2
  (auditoría `case.classification_discarded`, alineación de prompts, no sobrescribir con `None`)
  **no** se implementó (sigue en U2).

#### Catálogo definitivo

- **Estados escribibles** (8): `abierto`, `pendiente`, `en_evaluacion`, `escalado`, `cerrado`,
  `closed`, `finalizado`, `cancelado`. Sin `en_atencion`, sin aliases.
- **Prioridades escribibles** (4) + ausencia: `baja`, `media`, `alta`, `urgente`; `NULL` = sin
  prioridad. `normal` (en cualquier capitalización) se rechaza; nunca se convierte en `media` (L6).
- **Montos**: `NULL` = desconocido/pendiente; `0` = cero explícito; enteros ≥ 0 ≤ `2**53-1`;
  rechaza negativos, fraccionarios, `bool`, `str`, `Decimal`, no finitos y > `2**53-1`.
  **Capacidad real**: `cases.amount` es `NUMERIC` sin precisión/escala (`db/migrations/036_case_amount.sql`),
  así que almacena `2**53-1` con exactitud; no hay incompatibilidad con el límite técnico
  (`test_amount_at_the_exact_ieee_754_bound_round_trips_in_the_database`).
- **service**: texto libre opcional, `1..100` caracteres tras `trim`, sin catálogo; `NULL` histórico
  no se convierte en `""`; omitido no sobrescribe.
- **Omitido vs NULL**: `status=None` = conservar (no hay borrado de status por esta vía);
  `responsible_id`/`amount`/`priority` con `_UNSET` = conservar y `None` explícito = borrar.

#### Integración con U0

- Códigos nuevos en `app/errors.py`: `INVALID_CASE_STATUS`, `INVALID_CASE_PRIORITY`, `INVALID_AMOUNT`,
  `INVALID_SERVICE`, los cuatro con `http_status=422`, categoría `validation`, `retry_class=after_input`
  y `default_message` estáticos ("invalid case status"…). **No** se agregó `/panel/api/cases` a
  `envelope_paths`: el 422 viaja como `DomainError` (`CodedDomainError`), que ya lleva el canal `error`
  por el handler de U0, y `detail` sigue siendo el string estático del validador (sin interpolar
  entradas del usuario). `install_error_handlers` en `app/main.py` no cambió.
- El catálogo pasó de 57 a **61** códigos; el pin de conteo de `tests/unit/test_error_contract_u0.py`
  se actualizó (crecimiento aditivo autorizado en §7).

#### Rupturas contractuales deliberadas

1. Panel `POST /panel/api/cases/{id}/update` ya no acepta `en_atencion` ni ningún estado fuera de los
   8 canónicos: **422** con `error.code = INVALID_CASE_STATUS` (reemplaza el pin D1
   `test_panel_update_still_accepts_a_legacy_status_outside_the_canonical_vocabulary`, ahora
   `test_panel_update_rejects_a_status_outside_the_canonical_vocabulary`, y el pin implícito de
   `test_case_update_changes_status_and_responsible_audited`, que ahora usa `abierto`).
2. Panel: `priority` `normal`/`Normal`/`critica`/`""` → **422** `INVALID_CASE_PRIORITY`; montos
   `-1`, `1500.5`, `1.0`, `true`, `"1500"`, `2**53` → **422** `INVALID_AMOUNT` (antes se persistían).
3. Panel: `service` vacío, solo espacios o > 100 caracteres en `POST /panel/api/cases` → **422**
   `INVALID_SERVICE` (antes 400 `invalid_case` si llegaba a fallar, o 500 por la columna).
4. Asistente: `validate_case_status("ESCALADO")` / `validate_case_priority("ALTA")` ahora
   **normalizan** y aceptan (P-13 permite trim+lowercase); los pines de rechazo se movieron a
   `en_atencion`/` EN_ATENCION `/`normal`/`Normal` y se agregaron dos tests de normalización.
5. Clasificador: un `status`/`priority`/`service` no canónico del LLM ya no se persiste.

#### Compatibilidad preservada

- Lectura histórica intacta: `GET /panel/api/cases`, `cases.get` del asistente, serializadores y
  exportaciones siguen devolviendo `en_atencion`/`critica` sin validar (pines
  `test_cases_update_preserves_legacy_status_and_rejects_noncanonical_status_or_priority`, panel
  `test_panel_update_keeps_a_historical_status_outside_the_vocabulary_when_untouched`).
- Un campo histórico no incluido en la operación no se valida ni se modifica (mismos tests).
- Sin migraciones, backfills, transformaciones masivas ni validaciones en lectura.
- Auditoría e idempotencia de F1/F2 intactas: la validación ocurre antes del lock/digest; el replay
  idempotente compara valores **normalizados** (`test_idempotent_replay_matches_the_normalized_values`).
- MCP, OAuth, permisos, confirmaciones y herramientas existentes sin cambios; sin herramientas nuevas.
- Respuestas del panel ajenas a U1 sin cambios (el helper `_case_validation_http` solo actúa sobre los
  4 códigos nuevos; el resto conserva el 400 `invalid_case`).

#### RED → GREEN (comandos y salida real)

- **RED**: nuevos `tests/unit/test_cases_vocabulary.py` (75 tests) +
  `tests/integration/test_case_vocabulary_db.py` (24) + pins reemplazados en
  `tests/functional/test_api_cases.py` y `tests/unit/test_assistant_cases_writes.py`,
  contra el código base `d0b5ee355` → fallos en las tres capas (dominio, integración y panel); la
  salida quedó en `-qq` sin línea de resumen y la cola registró las últimas 45 líneas `FAILED`
  (validadores sin `code`, sin normalización, sin `validate_case_service`; panel respondía 200/400 en
  vez de 422; `update_case`/`set_case_priority` sin validar; el clasificador persistía `en_atencion`).
- **GREEN** (`.venv` del worktree, DB aislada 6266): `.venv/bin/python -m pytest
  tests/unit/test_cases_vocabulary.py tests/unit/test_assistant_cases_writes.py
  tests/integration/test_case_vocabulary_db.py tests/functional/test_api_cases.py
  tests/unit/test_error_contract_u0.py tests/unit/test_case_update_priority.py
  tests/integration/test_assistant_cases_writes_db.py` → rc 0.

#### Tiers (una suite a la vez, contenedor aislado `lumat-test-asistente-consistencia-f3-db-test-1`

(`:6266`, migraciones hasta `090_message_recipient_phone`)

| Tier / corrida | Comando | Resultado |
| --- | --- | --- |
| T0 gate | `bash scripts/test.sh gate` | rc 0 |
| shape | `bash scripts/test.sh shape` | rc 0 — `no shape surface touched` |
| T1 quick | `bash scripts/test.sh quick` (env exportado) | rc 0 — 0 FAILED/ERROR |
| T2 dirigido | `pytest` sobre `test_api_cases.py`, `test_case_vocabulary_db.py`, `test_assistant_cases_writes_db.py`, `test_assistant_cases_concurrency.py`, `test_assistant_cases_writes.py`, `test_cases_vocabulary.py`, `test_error_contract_u0.py`, `test_case_update_priority.py`, `test_panel_contracts_f2.py`, `test_customer_consistency_f2.py`, `test_customer_domain_f2.py`, `test_chat_intent.py`, `test_emergency.py`, `test_handoff.py`, `test_cases_lineage.py`, `test_api_conversations.py` | rc 0 — 619 collected, 155 passed en el subconjunto focalizado |
| T3 full (1er intento) | `.venv/bin/python -m pytest tests/` | rc 1 — abortado por `pytest-timeout` (120 s, thread) en `tests/functional/test_seed_dev.py:42` (subproceso `seed_dev.py --yes`) al ~9 % de la suite (~9m49s) |
| `test_seed_dev` en aislamiento | `pytest tests/functional/test_seed_dev.py` | **1 passed en 68,65 s** (bajo el techo de 120 s, pero cerca); mismo atasco intermitente que documentó U0, no reproducido por U1 |
| T3 full (reintento, cachés calientes) | `.venv/bin/python -m pytest tests/` (única suite en ejecución) | **rc 0 — 7217 passed, 3 warnings, 19m37s** |
| T3 full (tras las correcciones de la verificación independiente) | `.venv/bin/python -m pytest tests/` | **rc 0 — 7219 passed, 3 warnings, 19m24s** (los 2 tests de regresión del verificador) |
| T3 full final (tras la corrección R3-001 de la revisión nativa) | `.venv/bin/python -m pytest tests/` | **rc 0 — 7220 passed, 3 warnings, 19m09s** |

- El timeout de `test_seed_dev` en el primer intento se clasifica como **atasco intermitente del
  entorno** (subproceso + DB compartida), igual que en U0: en aislamiento pasa (68,65 s) y el
  reintento completo pasa. U1 no toca `seed_dev.py` (semilla dev con valores canónicos), ni el
  runner, ni los timeouts.
- T3 no dejó ningún `FAILED`/`ERROR`: no hay diff que justificar contra la base.

**Regresiones detectadas por U1**: ninguna.

**Graphify**: `graphify update .` sobre el HEAD con U1 → rc 0; grafo reconstruido: **21 745 nodos /
60 864 aristas / 1 153 comunidades** (`graphify-out/` gitignored, copia del worktree);
`graphify path update_case CaseValidationError` → 1 salto (`calls`).

#### Verificación independiente (`gentle-ai-verify`)

**Primer pase — FAIL** (1 blocker, 1 advisory; S13 núcleo y S7 cumplidos; focos 1, 2, 3, 4, 6 y 8
PASS):

1. **BLOCKER (foco 5, idempotencia F1)**: `update_case` armaba el digest con
   `**(request_args or {})` **después** de los campos normalizados, así que el panel
   (`request_args={"priority": body.priority}` crudo) pisaba la prioridad normalizada: `POST`
   `{"priority": " MEDIA ", "request_id": "r"}` y su replay `{"priority": "media", "request_id": "r"}`
   respondía 409 `request_id_reused` en vez de 200. **Corregido**: `request_args` se expande primero en
   `base_args` (`app/services/cases.py`), de modo que el valor canónico normalizado manda en
   `success_digest` y `challenge_digest`; la sobreescritura del panel ya no puede divergir.
2. **ADVISORY (foco 7, paridad panel/asistente)**: `CaseCreateArgs.service` imponía `max_length=100`
   sobre el texto crudo antes del `trim`, así que `"  " + "a"*99` lo aceptaba el panel y lo rechazaba
   el asistente. **Corregido**: el campo conserva solo `min_length=1` y el techo de 100 tras `trim`
   queda en `validate_case_service` (dueño único de la regla).

Tests de regresión añadidos a `tests/functional/test_api_cases.py`:
`test_panel_priority_idempotent_replay_matches_normalized_value` y
`test_panel_and_assistant_trim_service_before_length_check`. Focalizados tras las correcciones:
360 passed, rc 0 (incluye `test_panel_retry_f1.py`).

**Revisión nativa (RDD, `gentle_review_run`) — APROBADA**: candidato `base-ref d0b5ee355…`,
`committed-only`, lentes `risk`, `reliability`, `readability` (escalado item 3), linaje
`review-d024ea4b614bca44`, tier high. Primer pase: `correction_required` con 1 hallazgo CRITICAL
**R3-001** (reliability): el cambio de `amount` en `CaseUpdateBody` de `float` a sin tipo cambiaba el
payload de idempotencia de un monto entero de `1500.0` a `1500`, así que un registro de idempotencia
creado antes del despliegue no haría replay sino 409 `request_id_reused`.
- **Corrección acotada** (plan 120 líneas de diff, `386326cd3`): `update_case` acepta también el
digest previo con `amount` como `float` en `_digest_variants` para el replay y para la compatibilidad
con retos de confirmación pendientes (`_find_replay_audit`, `_assert_challenge_args_compatible`); un
`amount` distinto con el mismo `request_id` sigue dando 409. Test durable:
`test_panel_update_replays_a_pre_u1_float_amount_idempotency_record`.
- Validador dirigido del proveedor: **approved**; `acknowledge-approved` ejecutado → autoridad quemada
(`gentle-ai.review-acknowledged/v1`).
- **Hallazgos no bloqueantes (advisory, informativos, no requieren corrección)**:
  - R2-001 (readability, `tests/functional/test_api_cases.py:789`): el borde HTTP usa el literal
    `9007199254740992` en vez de derivarlo de `MAX_CLP_AMOUNT` — duplica un límite de P-07.
  - R2-002 (readability, `app/panel/api/routes/cases.py:99`): `_case_validation_http` parece un helper
    de respuesta pero devuelve una excepción anotada como `Exception`; el nombre/annotación ocultan el
    contrato.
  - R2-003 (readability, `app/chat/nodes/classify_intent.py:270-293`): las tres escrituras por campo
    repiten `try/except CaseValidationError: pass`; un helper haría más segura la extensión que U2 hará.
  (Quedan como trabajo posterior; tocar el candidato tras la aprobación invalidaría el recibo.)

**Commits de U1**: `fa13c40d6` (tests), `b110727fc` (código: dominio, errores, panel,
asistente, clasificador), `386326cd3` (corrección post-revisión), `8ac702dc2` y el cierre de
documentación (ficha, diseño). Límite de slice: la rama
`odd/asistente-consistencia-f3` acumula U0 + U1 (~5 265 líneas autoradas sobre `origin/main`, fuera
del objetivo de ~400 por commit individual); U1 se entrega en 3 commits atómicos y revisables por
separado. El PR sigue siendo decisión del owner.

**Re-verificación acotada — PASS**: el blocker y el advisory quedaron corregidos y con test durable
que falla sin el fix (revertidos uno a uno en un scratch): replay `" MEDIA "`→`"media"` = 200 con una
sola auditoría y un `priority` distinto con el mismo `request_id` sigue dando 409 `request_id_reused`
(digests de `status`/`amount`/`responsible` intactos; `request_args` solo lo usa la ruta del panel);
panel y `CaseCreateArgs` aceptan `"  "+"a"*99` como 99 chars y rechazan `""`, `"   "`, `"\t\n"` y
`"a"*101`; L6 confirmado en panel, `validate_case_priority`, `set_case_priority`, `create_manual_case`
y `CaseUpdateArgs`. Suite focalizada del verificador: 282 passed, rc 0; probes propios: 13 passed, rc 0.

#### Riesgos residuales

1. **Clasificador (U2)**: un `status`/`priority`/`service` no canónico del LLM ya no se persiste, pero
   el descarte no se audita y `_store_classification` sigue escribiendo `None` cuando el campo falta
   (sobrescribe el valor previo). Es la política por campo de U2 (S8).
2. **Frontend**: las chips de estado/prioridad del panel (`web/src`) no se tocaron; hoy no envían
   `en_atencion` ni `normal` (grep vacío en `web/src`), pero U13 debería fijar el vocabulario en el
   cliente y mostrar el 422 con `error.code`.
3. **`update_case` no valida `responsible_id`** (elegibilidad de responsables = U4); el panel lo
   sigue coercionando con `int | None | object` como antes de U1.
4. **`service` en el asistente**: tras la re-verificación, `CaseCreateArgs.service` conserva solo
   `min_length=1` (el schema sigue rechazando `""` con mensaje de Pydantic) y delega el `trim` y el
   techo de 100 en `validate_case_service`, igual que el panel. Única asimetría residual: `""` lo
   rechaza Pydantic antes del dominio en el asistente y el dominio en el panel; el resultado
   (rechazo, sin persistencia) es el mismo.
5. **`closed`/`cerrado`/`finalizado`/`cancelado`** siguen siendo los 4 estados de cierre de
   `CLOSING_CASE_STATUSES`; la validación de vocabulario no cambia las reglas de transición ni el
   recálculo de cliente de F2 (cubierto por `test_customer_domain_f2.py` y `test_handoff.py`).

#### Recomendaciones técnicas para U2

- Consumir `validate_case_status/priority/service` (U1) como único validador por campo y añadir la
  auditoría `case.classification_discarded` con campo, motivo y longitud (nunca el valor crudo).
- No escribir `None` cuando el clasificador omite un campo: distinguir “ausente” de “explícitamente
  vacío” con un sentinel, como ya hace `update_case` con `_UNSET`.
- Alinear `agent/personas/classify.md` y `app/services/prompts.py` al catálogo completo (8 estados,
  4 prioridades) y quitar la promesa de 3 valores que ya no coincide con el dominio.
- Reutilizar `CaseValidationError.code` (U1) para mapear descartes a motivos estáables, sin
  duplicar el catálogo.

---

---

### Evidencia de verificación U2 (2026-12-28)

**U2 — Clasificación IA campo a campo (S8, L7)**

#### Decisión `closed` vs `cerrado` (investigada, no resuelta por U2)

Evidencia: ambos son canónicos (`CASE_STATUS_VALUES`), ambos entran en `CLOSING_CASE_STATUSES` y por
tanto en `case_is_open`, `set_case_status`, `update_case` (lock/reapertura/recálculo),
`customers.recalculate_customer_state` y las guardas del asistente; no hay alias ni normalización
entre ellos. `closed` no tiene ningún escritor en `app/` (el único productor es un test de
`emergency_handoff`); `cerrado` es el valor dominante en fixtures, panel y datos. **U2 no los unifica
ni elimina ninguno**: unificarlos es decisión de producto (fuera de L7).

#### Capacidad del clasificador

`NON_CLOSING_CASE_STATUSES = CASE_STATUS_VALUES - CLOSING_CASE_STATUSES` = `{abierto, pendiente,
en_evaluacion, escalado}` (nueva constante de dominio en `cases.py`). El clasificador solo puede
escribir estados no-cierre: un estado de cierre canónico (`cerrado`/`closed`/`finalizado`/`cancelado`,
normalizado con trim+lowercase) se descarta con motivo `not_allowed`. Cerrar un caso es una transición
de negocio (handoff, operador, asistente) y hoy el clasificador la ejecutaba sin lock ni autorización
de reapertura de `update_case`. Además esquiva la ambigüedad `closed`/`cerrado` en escritura sin
tocar el catálogo.

#### Política por campo (implementada en `classify_intent.py`)

| Categoría | Detección | Efecto | Auditoría `case.classification_discarded` |
| --- | --- | --- | --- |
| ausente | la clave no está en el payload (`_parse_classification` ya no inventa `None`) | no escribe | ninguna |
| NULL | clave presente con `null` | preserva el valor previo | `reason="null"` solo si había valor previo |
| vacío | texto que queda vacío tras `trim` | preserva | `reason="empty"` |
| inválido | fuera de vocabulario / >100 / tipo no-str / estado de cierre | preserva | `not_canonical` / `too_long` / `invalid_type` / `not_allowed` |
| válido | validador de U1 | escribe el valor **normalizado** | ninguna |

- Fallback legítimo: si el caso queda sin estado (`status is None`), se fija `abierto`; `priority` y
  `service` quedan `NULL`. No se inventan valores.
- `after={"field", "reason", "length"}`; jamás el valor crudo ni texto del LLM (test que verifica que
  el texto de un `service` de 150 chars y el valor inválido de status/priority no aparecen en la
auditoría).
- Un campo inválido no impide aplicar los demás (clasificación parcial).
- **R2-003 incorporada**: `_classify_field` + tabla `_CLASSIFICATION_RULES` reemplazan los tres
  `try/except CaseValidationError` duplicados de U1 por un único camino por campo.
- **Prompts**: `agent/personas/classify.md` y `FALLBACKS["personas/classify.md"]` (byte-idénticos,
  pin de contrato) declaran ahora `priority (baja|media|alta|urgente)` y
  `status (abierto|pendiente|en_evaluacion|escalado)`.
- **`_parse_classification`**: conserva la forma histórica cuando el payload trae todas las claves
  (pin `test_legacy_single_intent_payload_keeps_existing_fields` intacto) y omite las claves que el
  modelo no envió, para distinguir ausente de NULL.

#### Archivos y RED/GREEN

- `app/chat/nodes/classify_intent.py`, `app/services/cases.py` (constante `NON_CLOSING_CASE_STATUSES`),
  `agent/personas/classify.md`, `app/services/prompts.py`.
- Tests nuevos: `tests/unit/test_classification_validation.py` (13 funciones → 34 casos
  parametrizados) y `tests/integration/test_classification_preservation_db.py` (12 tests).
- **RED**: `ImportError: cannot import name '_classify_field'` (collect) y fallos de comportamiento
  (NULL limpiaba, sin auditoría) → implementación → **GREEN**: 248 passed en clasificación + F2 +
  prompts + vocabulario; 416 passed en T2 dirigido.

#### Tiers (contenedor aislado `:6266`, `.venv` re-sincronizado con `uv sync --frozen` tras rebase)

| Tier | Comando | Resultado |
| --- | --- | --- |
| T0 gate | `bash scripts/test.sh gate` | rc 0 |
| shape | `bash scripts/test.sh shape` | rc 3 — `agent/personas/classify.md` es shape surface → `full` obligatorio |
| T1 quick | `bash scripts/test.sh quick` | rc 0 — 0 FAILED/ERROR |
| T2 dirigido | 18 archivos (clasificación, prompts, F2, conversación, panel F2) | rc 0 — 416 passed |
| T3 full | `.venv/bin/python -m pytest tests/` | **rc 0 — 7387 passed, 3 warnings, 26m13s** |

**Regresiones detectadas por U2**: ninguna.

**Verificación independiente (`gentle-ai-verify`) — PASS** (10 cláusulas S8/L7): cinco categorías
distinguidas extremo a extremo; NULL nunca limpia; descarte por campo con un audit por descarte y sin
texto crudo ni del LLM (`secret`, `CLIENT-RAW-MARKER`, `en_atencion`, `Normal` ausentes de todas las
columnas serializadas); defaults legítimos en caso nuevo (sin inventar `amount`/`responsible`);
capacidad: los 4 estados de cierre descartados `not_allowed`, `closed_at` intacto y el cliente nunca
deriva a cerrado; `closed`/`cerrado` siguen ambos canónicos y equivalentes; prompts byte-idénticos y
sin promesa de 3 valores; parser compatible y sin indexado de claves opcionales; sin regresiones en
U0/U1/F1/F2/MCP/panel (647 + 322 tests dirigidos y paridad baseline 275/275). **Advisory**: helper
`is_classifier_writable_status` sin uso en producción → **corregido en `abfc9332d`**: el clasificador
valida primero y comprueba `NON_CLOSING_CASE_STATUSES` como allow-list; se eliminó el helper muerto y
se añadió el camino del nodo end-to-end con claves omitidas.

**Commits de U2**: `876c88722` (tests), `6b3d00a67` (código + prompts), `adaf68a66` (docs),
`abfc9332d` (corrección del advisory) y el commit de esta documentación.

### Evidencia de verificación U3 (2026-12-28)

**Alcance**: S5 (P-05) — modelo de impacto compartido, solo lectura.

- **Archivos**: `app/services/impact.py` (nuevo: `impact_for_customer`, `impact_for_user`,
  `impact_for_conversation`, `impact_for`, predicados canónicos reutilizados —
  `cases.case_is_open_expr`, `cases.not_simulated_expr`; `InvalidImpactEntity` 422,
  `ImpactEntityNotFound` 404; una sola SELECT agregada de seis conteos), `app/panel/api/routes/impact.py`
  (nuevo: `GET /panel/api/impact?entity=customer|user|conversation&id=…`), `app/panel/api/__init__.py`
  (registro del router), `tests/unit/test_impact.py` (7 tests), `tests/functional/test_api_impact.py`
  (14 tests).
- **Contrato**: respuesta plana `{open_cases, future_visits, active_conversations,
  pending_commitments, pending_notifications, pending_automations}`; caso abierto =
  `case_is_open_expr`; visita futura = `BOOKED` con `starts_at >= now`; conversación activa =
  `state != closed`; compromiso pendiente = `Commitment.status == "pendiente"`; notificación pendiente
  = `pending|retryable`; automatización pendiente = `DomainEvent.status == "pending"`. Filas
  `simulated` excluidas (conversación simulada = 404 operacional); el servicio no escribe, no audita y
  no decide bloqueos.
- **Autorización**: sesión de panel; `entity=user` solo admin; `customer|conversation` admin u
  operador; técnico 403; chequeo de rol antes de cualquier lookup (sin filtrar existencia).
- **TDD**: RED `tests/unit/test_impact.py` → `ImportError: cannot import name 'impact'`;
  RED `tests/functional/test_api_impact.py` → 13 fallos (ruta inexistente → 404). GREEN: focalizados
  20 passed; T1 `tests/unit` 3649 passed; T0 collect-only rc 0.
- **Regresión**: sin pines existentes modificados; `shape` no requerido (no toca superficies shape).

### Evidencia de verificación U4 (2026-12-28)

**Alcance**: S4 (P-04, parte 1) — elegibilidad de responsables en casos y conversaciones + locks.

- **Catálogo**: `ASSIGNABLE_ROLES_BY_DOMAIN["conversations"]` = `{ADMIN, OPERADOR}` activos;
  `cases` = `{ADMIN, OPERADOR, TECNICO}` activos sin cambios. Inactivos nunca elegibles.
- **Escritura de casos**: `update_case` valida y bloquea el `User` destino (`FOR UPDATE`,
  `current_case_responsible`) antes de escribir; `create_manual_case` toma el mismo lock tras el lock
  de `Customer`; orden global `Customer → Case → User → Appointment`.
- **Conversaciones**: `validate_assignment` conserva "operador sólo a sí mismo", admite admin como
  destino y bloquea el `User` destino (`lock_target=True`) en `assign`.
- **Contrato**: nuevo `ErrorCode.INELIGIBLE_RESPONSIBLE` (422, canal `error` aditivo; `detail`
  existente intacto). `to_assignable_user_dict` `{id, username, name, role}`; `to_user_dict` sin
  cambios. `GET /panel/api/cases` y `GET /panel/api/clients/{id}` exponen `users` = exactamente
  `list_assignable_users(domain="cases")`.
- **Histórico**: responsables existentes siguen legibles aunque hoy sean inelegibles; sin
  reasignación automática.
- **Archivos**: `app/services/{users,cases,conversations}.py`,
  `app/panel/api/routes/{cases,clients,conversations}.py`, `app/panel/api/serializers.py`,
  `app/errors.py`; tests nuevos `tests/unit/test_eligibility_domains.py`,
  `tests/functional/test_eligibility_concurrency.py`; ampliados `test_api_cases.py`,
  `test_api_clients.py`, `test_api_conversations.py`.
- **Concurrencia** (`tests/functional/test_eligibility_concurrency.py`, dos hilos + `threading.Event`):
  asignación vs desactivación y asignación vs cambio de rol en casos y conversaciones; nunca queda
  persistido un responsable inelegible y no hay deadlock bajo el orden de locks documentado.
- **Pines actualizados por decisión aprobada (S4/U4)**: `tests/unit/test_error_contract_u0.py`
  (conteo 61→62), `test_assistant_cases_writes.py`, `test_assistant_conversations_domain.py`,
  `tests/integration/test_assistant_conversation_writes_db.py`,
  `tests/integration/test_assistant_slice2_reads_db.py`, `tests/integration/test_mcp_read_projections.py`
  (admin activo pasa a ser elegible en `domain="conversations"`).
- **TDD**: RED focalizado → 10 fallos unit + 14 fallos functional/concurrencia; GREEN 401 passed en
  el set focalizado, T1 `tests/unit` 3656 passed, T0 collect-only rc 0.

### Evidencia de verificación U5 (2026-12-28)

**Alcance**: S4 (P-04, parte 2) + S16 (D-3) — elegibilidad de técnicos, regla de configuración y
excepción manual auditada.

- **Dominio**: dominio `technicians` en `ASSIGNABLE_ROLES_BY_DOMAIN` → `{TECNICO}` activo;
  `validate_technician` (existencia/rol/`active` + lock `User FOR UPDATE`). `book` y `reschedule`
  validan el técnico; `open_slots_for_assignment` filtra activos **y configurados**;
  `_validate_interval` deja de tratar "cero filas de disponibilidad" como siempre disponible;
  `availability()` valida identidad.
- **Rutas**: `GET/PUT /panel/api/technicians/{id}/schedule` y `GET /panel/api/availability/{id}`
  validan identidad (404 `TECHNICIAN_NOT_FOUND`, 422 `INELIGIBLE_TECHNICIAN`); `GET
  /panel/api/technicians` devuelve solo técnicos activos con `role`/`active` aditivos y sin el tope
  de 20 (`list_assignable_users(..., limit=None)`); `POST /panel/api/appointments` y `PATCH
  /panel/api/appointments/{id}` aceptan `allow_unconfigured_technician` + `reason` (aditivo).
- **Regla de configuración**: técnico sin configuración horaria = sin disponibilidad efectiva (no se
  ofrecen horarios automáticos ni se reserva salvo excepción); `materialize`/`ensure_horizon`
  excluyen no elegibles sin borrar filas ni configuración almacenada; visitas históricas con
  técnico inactivo siguen legibles/cerrables/cancelables.
- **Excepción manual (D-3)**: solo actor ADMIN u OPERADOR activo (`actor_user`), nunca `assistant`
  ni técnico; motivo obligatorio no vacío; auditoría obligatoria
  `appointment.manual_configuration_exception` con actor, `technician_id`, `appointment_id` y
  `reason`; resuelve exclusivamente ausencia de configuración (cualquier fila de configuración,
  incluida una indisponibilidad explícita, la desactiva); no omite solapamientos ni otras reglas de
  integridad; nunca retroactiva.
- **Chatbot**: nunca ofrece técnicos inactivos o sin configuración ni pasa la bandera de excepción;
  `booking.py` y `manage.py` degradan los rechazos de elegibilidad/configuración a nueva oferta o
  handoff (corrección del orquestador con RED observado: `IneligibleTechnician` no capturado en
  `manage.py` tras desactivar el técnico entre oferta y confirmación → `except` ampliado + test
  `test_reschedule_confirmation_after_technician_deactivation_does_not_fail`, visita intacta y sin
  auditoría de reprogramación).
- **Contrato de errores**: nuevos `INELIGIBLE_TECHNICIAN` (422), `TECHNICIAN_NOT_CONFIGURED` (422),
  `TECHNICIAN_NOT_FOUND` (404); canal `error` aditivo; `detail` legacy preservado; pin de conteo del
  catálogo 62→65.
- **Concurrencia** (`tests/integration/test_scheduling.py`): carreras con `threading.Event` entre
  reserva/reprogramación y desactivación/cambio de rol; ninguna visita queda persistida para un
  técnico desactivado antes del commit; sin deadlock bajo el orden de locks vigente.
- **Pines/fixtures actualizados por S4/U5**: 12 archivos de tests (mapa S4 con `technicians` y
  fixtures de reserva/reprogramación que usaban `OPERADOR` o `TECNICO` sin disponibilidad) pasan a
  técnico activo configurado; sin debilitar aserciones.
- **Archivos**: `app/services/scheduling.py`, `app/services/technician_schedule.py`,
  `app/services/users.py`, `app/errors.py`, `app/panel/api/routes/{appointments,users}.py`,
  `app/panel/api/serializers.py`, `app/chat/nodes/{booking,manage}.py`; tests nuevos
  `tests/unit/test_technician_eligibility.py`; ampliados/ajustados los de agenda, técnico, usuarios,
  notificaciones, automatizaciones, chat y F2.
- **TDD**: RED observado (unit+functional+integration: excepción/import ausentes, operador como
  técnico 200→422, sin configuración 200→422, `/availability/999999` 200→404, `/technicians` con
  inactivos y truncado a 20→21, `manage.py` `IneligibleTechnician` sin capturar); GREEN: 31 archivos
  focales 671 passed, T1 `tests/unit` 3663 passed, `tests/integration/test_chat_manage.py` completo
  verde tras la corrección.

### Evidencia de verificación U6 (2026-12-29)

**Alcance**: S6 (P-06) + S15 (D-2) + S4 (actor) + S5 (impacto como advertencia leída por el panel).

- **Catálogo de referencias implementado** (analizado contra `app/models.py`; sin migraciones):
  - **Operativas (bloquean borrado)**: casos abiertos (`case_is_open_expr`; los cerrados también
    bloquean por atribución), cualquier `appointments.technician_id`, conversaciones no cerradas y
    cerradas por atribución, `notification_operations.user_id`, `messages.author_id`,
    `projects.owner_id`/`project_aliases.owner_id`/`memories.owner_id`, `settings.updated_by`/
    `panel_secrets.updated_by`, `project_files.owner_id`. `DELETE /panel/api/users/{id}` responde
    409 `USER_DELETE_BLOCKED` con la lista de referencias (`error.details.references`, aditivo;
    `detail` legacy preservado) donde antes devolvía 200 y nuleaba columnas.
  - **Históricas**: nunca se nulean columnas de atribución (se eliminó el nuleado de 11 columnas);
    las filas históricas conservan responsable/técnico/autor legibles.
  - **Auxiliares (se borran sólo si no hay bloqueos)**: `panel_sessions`, `mcp_connections` y
    credenciales/códigos/eventos asociados, `notification_preferences`, `push_subscriptions`,
    notificaciones de panel propias, hilos internos propios, disponibilidad y horario semanal del
    técnico.
- **Ciclo de vida**: `set_user_active(session, user, active: bool | None)` explícito o flip
  compatible; `POST /panel/api/users/{id}/toggle-active` acepta cuerpo `{active: bool}` opcional y
  `PATCH /panel/api/users/{id}` acepta `active` explícito; auditoría `user.toggle_active`. Último
  admin activo protegido en el dominio (`LastActiveAdminProtected`) para desactivar y eliminar.
  Al desactivar se revocan las sesiones de panel del usuario (`panel_sessions.revoke_all`); MCP
  queda denegado por `resolve_access`/`_usable_connection` sin cambios de catálogo (21 tools
  read-only); `restore_panel_user` también rechaza usuarios bloqueados.
- **D-2 — revalidación en el punto de efecto/entrega** (`app/chat/assistant/approval.py`,
  `tools/registry.py`, `app/services/agent_chat.py`):
  - Inicio de ejecución: relectura fresca (`populate_existing`) de `active`+rol y comparación con el
    rol registrado en el mensaje.
  - Despacho de herramientas: revalidación fresca de actor activo/rol/allowlist; efectos de escritura
    serializados con la revocación mediante un lock asesor transaccional (`pg_advisory_xact_lock`
    sobre el id del actor, nunca un lock de fila `User` — corrección R4-001 de la revisión nativa);
    `ActorAuthorizationRevoked` (subclase de `ToolValidationError`).
  - Aprobaciones: revalidación fresca antes de consumir y de ejecutar con el mismo lock asesor;
    `resume_thread` revalida antes de reclamar.
  - Entrega/streaming: revalidación antes de emitir preview y antes de persistir/entregar el
    resultado final; tras revocación el mensaje queda fallido, se limpia el preview y no se emite
    respuesta del agente; se preservan auditoría y efectos ya confirmados.
  - `execute_tool` rechaza actor inactivo o con rol no habilitado; cambios de rol que reducen
    privilegios se tratan igual que la desactivación.
- **Concurrencia** (`tests/integration/test_user_deletion.py`, sesiones independientes +
  `threading.Event`): desactivación vs ejecución en curso (sin resultado sensible ni efecto sensible
  pendiente), desactivación vs ejecución de herramienta (serialización por `FOR UPDATE`), downgrade
  de rol vs aprobación, borrado vs asignación de caso y borrado vs desactivación (sin efecto parcial
  ni deadlock bajo el orden de locks documentado). Orden de locks: admins activos ordenados → User
  objetivo → recursos operativos.
- **B-09 sigue abierto como condicionante**: las pruebas locales demuestran serialización
  transaccional y carreras de servicio en un único Postgres; no prueban ejecuciones reales en curso
  en producción, latencia de proveedor, multi-proceso ni correlación por logs. No se añadió
  infraestructura durable de "en curso" (D-2 no la exige). Se registra como pendiente de evidencia
  productiva.
- **Archivos**: `app/services/users.py`, `app/services/agent_chat.py`,
  `app/chat/assistant/{approval.py,tools/registry.py}`, `app/panel/api/routes/users.py`,
  `app/panel/deps.py`, `app/errors.py`; tests nuevo `tests/unit/test_user_lifecycle.py`, ampliados
  `test_error_contract_u0.py`, `test_api_users.py`, `test_user_deletion.py`.
- **Pines actualizados por S6/S15**: catálogo de códigos 65→66 (`USER_DELETE_BLOCKED`); `PATCH
  /users/{id}` con `active` deja de ser 422; `DELETE` con referencias pasa a 409; el nuleado de
  atribución reemplazado por bloqueo + atribución intacta + borrado sólo de auxiliares.
- **TDD**: RED observado (DELETE 200→409, PATCH `active` 422→200, toggle explícito sin revocar
  sesiones, último admin 200→409, `execute_tool` con actor inactivo ejecutando, conteo de catálogo
  65→66); GREEN: foco 91 passed, T1 `tests/unit` 3666 passed, T0 collect-only rc 0, bundle
  funcional/integracional 433 + 47 passed.

### Cierre del bloque 2 (U3–U6)

**Entrega**: U3–U6 implementadas, verificadas y mergeadas en `main` vía PRs encadenadas
(stacked-to-main): #1031 (U3, `3eaa80c0b`), #1032 (U4, `a09b242e3`), #1033 (U5, `99d223f8c`),
#1034 (U6, `97c929732`). Cada PR integró `origin/main` antes del merge (`strict:true`); el conflicto
esperado en `tests/integration/test_chat_booking.py` (fix date-precision de #1027 vs el nuestro) se
resolvió tomando la versión upstream (`import re` + `re.search`) conservando nuestros tests.
CI por PR: `test`, `panel` y GitGuardian verdes; sin `--admin`, sin force push, sin desactivar
protecciones.

**Verificación independiente** (`gentle-ai-verify`): **PASS WITH ADVISORIES** — sin contradicciones
bloqueantes con S4/S5/S6/S11/S15/S16/S18/S22; todo el comportamiento en runtime queda respaldado por
la suite completa local y la de CI.

**Revisión nativa** (`gentle-ai.review-integration/v2`, todas aprobadas y con autoridad quemada):

| Unidad | Revisión aprobada | Corrección aplicada | Lineaje previo detenido |
| --- | --- | --- | --- |
| U3 | `review-98313e9b091fc334` | R3-001: filas simuladas enlazadas vía eventos/notificaciones excluidas (subconsultas de ids con filtro canónico) | — |
| U4 | `review-a9a9ea038beeb892` | — (sin hallazgos) | — |
| U5 | `review-b3ec645d4d020c3c` | R4-001: huella de idempotencia incluye `allow_unconfigured_technician`, motivo normalizado y `actor_user` | `review-6bfd8b3ad340c78b` (escalado: primer intento de corrección rechazado por el validador) |
| U6 | `review-ae304bcf75aa1047` | R3-001/R4-001: serialización de D-2 con lock asesor transaccional compartido con `set_user_active`/`delete_user`, sin invertir el orden de locks `Customer → Case → User → Appointment` | `review-ea852af190f2fbb4` (escalado: primer enfoque sin locks regresó la serialización) |

**Pruebas**: T0 gate rc 0 (7551 tests recogidos); T3 `pytest tests/` local sobre el árbol final del
bloque rc 0 (21m16s, `TMPDIR=/tmp` para la caché de fastembed; sin el ajuste de `TMPDIR` la descarga
del modelo queda colgada en este entorno sin red). Pines actualizados por decisión aprobada en cada
commit de unidad (catálogo de códigos 61→62→65→66; proyecciones asignables; atribución de usuario
eliminado; catálogo de conversaciones en proyecciones de asistente/MCP; fixtures de reserva con
técnico activo configurado).

**Advisories abiertas (no bloqueantes; trabajo posterior fuera de este bloque)**

- A1 (U3) — eventos `DomainEvent` cuyo `payload` referencia al cliente/conversación por id pero cuya
  entidad es un caso/visita/conversación simulada aún pueden colarse por la rama de `payload`.
- A2 (U4) — `GET /panel/api/cases` y `GET /panel/api/clients/{id}` usan `list_assignable_users` con
  su tope por defecto de 20; con >20 usuarios elegibles la proyección trunca (sí se corrigió
  `limit=None` en `/panel/api/technicians`).
- A3 (U6) — en la ruta de aprobación, la revalidación posterior a la ejecución no se repite antes de
  persistir la respuesta del agente cuando el handler hizo I/O externo o commit intermedio.
- A4 (U6) — `execute_tool` omite la revalidación si `session.get(User, owner_id)` devuelve `None`
  (usuario borrado sin objeto en caché); el llamador directo podría ejecutar con `actor=None`.
- A5 (U5) — `availability()` y `get_schedule()` usan `validate_technician` con `for_update=True`
  (lock de fila `User` en endpoints de lectura; conviene `for_update=False`).
- A6 (docs) — el conteo de tests y las menciones de locks en la evidencia de U3/U6 se corrigieron en
  este cierre.
- Además, de las revisiones nativas: `active: null` admitido en `PATCH`/`toggle-active` (A7);
  duplicado de `test_execute_tool_write_keeps_case_then_user_lock_order_without_deadlock` por
  definición repetida (A8); `delete_user` bloquea `User` antes de borrar hilos internos, posible
  inversión con una ejecución de asistente que sostiene el hilo y luego necesita el `User` (A9);
  ventana de preview en streaming tras revocación (A10). Todas quedan registradas para el bloque 3 o
  una corrección posterior.

**B-09**: sigue abierto como condicionante de evidencia productiva; este bloque solo aporta pruebas
locales de serialización transaccional en un único Postgres, sin observación productiva.

### Cierre del bloque 3 (S1, S2, U7–U9)

**Entrega**: las cinco slices del bloque 3 más la documentación quedaron mergeadas en `main` por PRs
encadenadas (stacked-to-main), cada una integrada sobre el `origin/main` vigente antes del merge. El
frente F1-E1 movió `main` durante la publicación (PRs #1047 y #1048); no hubo solapamiento de
archivos con las slices y la CI se re-corrió sobre el árbol combinado en cada caso.

| Slice | PR | Merge en `main` | Contenido |
| --- | --- | --- | --- |
| S1 | #1046 | `1a06be13c` | Advisories A3/A4/A9/A10 (D-2: revalidación post-handler, actor ausente fail-closed, orden de locks, ventana de streaming) |
| S2 | #1052 | `2fe55c5d9` | Advisories A1/A2/A5/A7 (eventos payload-only, `limit=None` en proyecciones, locks de lectura, `active:null` → 422) |
| U7 | #1053 | `11b0e5fa5` | Puerta única de transiciones de conversación (S1) |
| U8 | #1054 | `a150b12a4` | Continuidad de una conversación abierta, handoff humano y aviso de cierre (S2, S5) |
| U9 | #1055 | `18f4b81ef` | Política de clientes archivados, D-1, filtros y correcciones de la revisión detenida (S3, S14, S5) |
| docs | #1056 (este PR) | — | L11 + L12 + este cierre |

CI por PR: `test`, `panel` y GitGuardian verdes; sin `--admin`, sin force push, sin desactivar
protecciones ni mergear con checks pendientes o fallidos. `main` local intacto: todo el trabajo
corrió en el worktree `lumat-agent-odd-asistente-consistencia-f3-b3` y el de revisión
`lumat-agent-odd-f3-b3-review`.

**Fronteras de slice (work-unit-commits)**: la cadena del bloque 3 suma ~5.5k líneas autoradas en 6
commits, por encima del slice de ~400 líneas; la entrega se partió en las 6 PRs de la tabla (una por
unidad de revisión), cada una con su commit convencional y sus pruebas dentro de la misma unidad.

**Verificación independiente** (`gentle-ai-verify`, sobre `fe86fdf13`): S1 PASS · S2 PASS WITH
ADVISORIES · S3 PASS · S5 PASS WITH ADVISORIES · S14 PASS · S22 PASS WITH ADVISORIES · S23 PASS WITH
ADVISORIES. Sin bloqueantes; veredicto «block 3 is ready to merge». Advisories registradas abajo.

**Revisión nativa** (`gentle-ai.review-integration/v2`):

| Unidad | Lineaje | Resultado | Corrección aplicada |
| --- | --- | --- | --- |
| S1 | `review-cb2d4d5c0fc94c8b` | aprobada + quemada | — (3 advisories) |
| S2 | `review-6987b7ac77df963f` | aprobada + quemada | — (sin hallazgos) |
| U7 | `review-6d5ef33ea0edf31a` | aprobada + quemada | R3-001/R4-001: instancia ORM obsoleta; handoff sobre CLOSED |
| U8 | `review-83dd1c8396c2a29c` | aprobada + quemada | R3-001: confirmación de cierre ligada a `conversationId` |
| U9 (candidato original) | `review-5f4df624bbca1520` | **stop terminal** (`native_stop_required`, `unknown_causality`) — preservado intacto | — |
| U9 (candidato corregido) | `review-674c288e97235d4b` | **aprobada + quemada** | — (2 advisories no bloqueantes) |

Sobre el stop de U9: la escalada `unknown_causality` recayó sobre `R3-001` (la rama de recontacto
archivado devolvía antes de `_prepare_media` mientras marcaba los mensajes como procesados). La
causalidad se resolvió con evidencia reproducible: en la base `3271788c0` `process_turn` preparaba
medios incondicionalmente al inicio; el commit de U9 introdujo el `return` temprano antes de
`_prepare_media`, así que la regresión era introducida por el candidato.
`R4-normalize-recipient-exception` (CRITICAL, lente resilience) se corroboró por lectura del refuter,
pero su premisa —que `normalize_phone_e164` levante `ValueError`— no se reproduce: la función es
total para `str` (devuelve `""` sin dígitos). Se cerró con una guarda explícita (se ignoran
destinatarios no telefónicos como emails en `resolve_customer_phone`) y una prueba que demuestra que
un email o un teléfono malformado no lanzan ni resuelven a un cliente ajeno. Ningún recibo ni lineaje
anterior fue alterado, y no se usó repair de mantenimiento.

Hallazgos corregidos en U9 antes de la revisión nueva (`R1-001`/`R3-002`/`R3-001`/`R3-003`/`R4`):
resolución canónica de referencias a través de `merged_into_customer_id` (helper `canonical_customer`
compartido con `get_or_create_customer`; cadenas rotas o ids inexistentes → `None` sin excepción),
preparación de medios antes del handoff archivado, guarda de identidad/cancelación del diálogo de
archivo en `ClientFicha.tsx` (patrón de U8) y resolución en bloque de `allowed_transitions` en el
listado de clientes (sin N+1; medido: 7 sentencias para 1 fila y 13 para 4 antes del arreglo, iguales
después).

**Pruebas**: `bash scripts/test.sh quick` rc 0 (T0 gate + T1 unit); `bash scripts/test.sh shape
origin/main` exit 3 (`app/panel/api/serializers.py` es shape surface → `full` obligatorio);
`pytest tests/ -q` completo rc 0 sobre el árbol final (`fe86fdf13`; el `-q` duplicado suprime la línea
de resumen, la evidencia es el rc); suites focalizadas del bloque 101 + 167 verdes; gate web
`npm ci` → `npm run build` (`tsc -b`) → `npm test` → 135 archivos / 1903 tests passed.

**Disposiciones de advisories del bloque 2 (A1–A10)**

- **A1** — corregido en S2: los eventos payload-only excluyen los `entity_types` hijos.
- **A2** — corregido en S2: `limit=None` en `/panel/api/cases` y `/panel/api/clients/{id}`.
- **A3** — corregido en S1: revalidación posterior al handler en la ruta de aprobación.
- **A4** — corregido en S1: `execute_tool` fail-closed sin fila de actor; fixtures de
  `test_assistant_harness_guardrails` con usuario real.
- **A5** — corregido en S2: `availability()` y `get_schedule()` con `for_update=False`.
- **A6** — ya correcto: conteos y menciones de locks corregidos en el cierre del bloque 2.
- **A7** — corregido en S2: `active:null` explícito → 422.
- **A8** — no reproducible: no hay definición duplicada del test en el árbol.
- **A9** — corregido en S1: orden de locks asesor/hilo (`User`) en approve/resume y su contraparte
  en `delete_user`.
- **A10** — corregido en S1: revalidación de entrega/streaming tras revocación.

**Advisories abiertas del bloque 3 (no bloqueantes; trabajo posterior)**

- B3-1 (S2, verificación independiente) — `notify_admins` incluye administradores inactivos: con un
  equipo cuyo único admin esté inactivo, el aviso queda en una audiencia que nadie activo lee (la
  conversación igual queda en `HUMAN` con auditoría).
- B3-2 (S5, verificación independiente) — el canal asistente de `customers.archive` no consulta ni
  muestra el impacto antes de aprobar; panel y HTTP sí cumplen S5.
- B3-3 (U9, `R3-001`) — la deduplicación de `customer.recontact_on_archived` es SELECT + INSERT no
  atómico: dos turnos concurrentes de la misma conversación pueden insertar dos auditorías.
- B3-4 (U9, `R4-001`) — el fallback del diálogo de archivo muestra ceros literales para los campos de
  impacto que el panel no conoce localmente cuando la consulta está pendiente o falla.
- Slice S1 (`review-cb2d4d5c0fc94c8b`): R3-001 revalidación de `publish_live` con `for_update=False`
  (ventana READ COMMITTED antes de escribir el hilo); R3-002 el test de sincronización approve/delete
  lee `message.status` tras commit (posible `ObjectDeletedError` no determinista); R4-001 doble
  lectura de `User` en `_authorize_thread_owner`.
- Slice U8 (`review-83dd1c8396c2a29c`): R4-001 cierre fail-closed si falla la consulta de impacto;
  R4-002 snapshot/version obsoleto al confirmar el cierre.

**B-09**: sigue abierto como condicionante de evidencia productiva; el bloque 3 aporta pruebas
locales sobre un único Postgres aislado, sin observación productiva.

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

**L7** — owner (2026-12-28): acepta U0 y U1 (revisión independiente + 178 tests) y **autoriza completar el
BLOQUE 1 (U0–U2)**: implementación de U2, verificación, correcciones, publicación, integración en
main y limpieza. Modalidad: ejecución autónoma por bloques funcionales, sin confirmaciones por
decisiones técnicas ordinarias; detenerse solo ante decisión de producto nueva, riesgo sin
resolución segura, contradicción sustancial, operación fuera de alcance, consentimiento obligatorio
del proveedor o bloqueo sin alternativa segura. Aclaraciones definitivas de U2 (P-08) verbatim:

> Campo ausente no significa borrar información. Un NULL generado por la IA no autoriza eliminar un
> valor válido previamente almacenado. Un valor inválido no debe destruir el último valor válido. Un
> campo inválido no debe impedir aprovechar otros campos válidos. Validación y fallback
> independientes por campo. Reutilizar los validadores de dominio establecidos en U1. Evitar
> catálogos y reglas de validación duplicados. Mantener los defaults legítimos de casos nuevos. No
> inventar información cuando no existe un valor válido. Respetar las transiciones y restricciones
> de negocio existentes.

> Distinguir explícitamente: 1. Campo ausente. 2. Campo NULL. 3. Campo vacío. 4. Campo inválido.
> 5. Campo válido.

> Auditar los descartes relevantes mediante el mecanismo existente, incluyendo campo, motivo y
> metadata segura. No registrar contenido crudo del cliente ni respuestas completas del LLM en la
> auditoría de descartes.

> Antes de hacerlo, investigar la coexistencia de `closed` y `cerrado` en el catálogo actual. No
> asumir equivalencia ni eliminar estados sin evidencia y autorización de producto.

> No conceder al clasificador capacidad de ejecutar transiciones que el negocio no le permite,
> aunque el valor sea sintácticamente válido.

> Incorporar la mejora R2-003 de U1 si corresponde naturalmente al diseño de U2.

Autoridades remotas (L7): fetch, integración de `origin/main`, ramas de entrega, push de las ramas
del bloque 1, PRs encadenadas hacia `main` (stacked-to-main), lectura de Actions/logs, resolución de
conflictos y fallos de CI dentro del alcance, merges de las PRs del bloque 1 con todos los requisitos
cumplidos, eliminación de ramas remotas propias ya integradas. Prohibido: `--admin`, force push no
autorizado, desactivar checks/protecciones, merge con checks pendientes o fallidos. Sin U3–U13, sin
producción, sin releases/tags, sin SSH, sin migraciones no aprobadas, sin ampliar MCP.

**L6** — owner (2026-12-26): U0 aceptada por el owner; **autoriza explícitamente únicamente U1**
(vocabulario oficial y contrato de monto en la escritura; P-13 y P-07). No autoriza U2 ni posteriores.
Corrección explícita del diseño técnico (§J U1, RED/GREEN), verbatim:

> "Normal" se normaliza sintácticamente a "normal" y posteriormente se RECHAZA porque no pertenece al
> vocabulario oficial. No convertir normal en media. No aceptar normal como excepción legacy. No
> introducir alias semánticos.

Límites de L6: worktree y rama existentes; sin U2, sin frontend, sin migraciones, sin dependencias
nuevas, sin operaciones remotas. Verificación autorizada: focalizadas, T0/T1 (`quick`), `shape`, T2 y
T3 (`full`). Entorno aislado en 6266. Commits locales atómicos de U1 en la rama existente.

**L8** — owner (2026-12-28, mensaje de esta sesión): aceptado el cierre del bloque 1 (U0–U2,
integrado en `main` = `6eaad4f0b` vía PR #1020/#1024/#1022/#1023). **Autoriza la ejecución completa
del BLOQUE 2 (U3–U6)**: implementación, pruebas, verificaciones, correcciones, commits, publicación,
PRs encadenadas (stacked-to-main), merge y limpieza. Modalidad autónoma hasta completar el bloque;
detenerse solo ante decisión de producto nueva, contradicción sustancial, riesgo técnico sin
resolución segura, consentimiento obligatorio del proveedor, operación fuera de alcance o bloqueo sin
alternativa segura. Autorizado: fetch de origin, worktree ODD nuevo desde `origin/main` actualizado
(feature `asistente-consistencia-f3-b2`, branch `odd/asistente-consistencia-f3-b2`), provisión del
entorno aislado de desarrollo y pruebas, y operaciones remotas sobre `Stefan-migo/lumat-agent`
(consultar, fetch, integrar `origin/main`, ramas de entrega, push, PRs, Actions/logs, corregir
conflictos y fallos de CI del alcance, merges con requisitos cumplidos, eliminar ramas propias
integradas). Reutilizar esta ficha y su mirror; sin segunda especificación. Main local intacto
(trabajo ajeno sin versionar); sin `--admin`, sin force push, sin desactivar checks ni protecciones,
sin merge con checks pendientes o fallidos, sin tocar pruebas ajenas para disimular regresiones. Sin
U7+; sin producción, SSH, releases/tags, deploy, migraciones no aprobadas, dependencias nuevas no
justificadas, ampliación del MCP, cambios fuera del bloque 2. Limpieza: borrar ramas/worktrees propios
del bloque 2 integrados y archivos temporales propios; **no** borrar volúmenes persistentes ni
ejecutar `docker compose down -v` (los contenedores aislados propios pueden detenerse conservando
sus volúmenes). Reglas definitivas del bloque (verbatim resumido de la autorización):

> U3 (P-05): mecanismo compartido de consulta de impacto antes de acciones administrativas
> relevantes; consultas agregadas y eficientes; fuente de verdad en el dominio; reutilizable por
> adaptadores; respeta permisos/aislamiento/visibilidad; no revela recursos no autorizados; sin
> efectos secundarios; no cancela ni reasigna compromisos; distingue advertencias informativas de
> bloqueos obligatorios de integridad; no reemplaza la validación efectiva al ejecutar.

> U4 (P-04/HN-01): Conversaciones: ADMIN y OPERADOR activos. Casos: ADMIN, OPERADOR y TECNICO
> activos. Usuarios inactivos no elegibles para nuevas asignaciones. La elegibilidad del destinatario
> NO amplía los permisos del actor. Centralizar elegibilidad y reutilizarla en listados, selectores,
> asignaciones/reasignaciones, escrituras de dominio, herramientas del asistente y adaptadores del
> panel. No confiar solo en filtros de UI. Verificar concurrencia entre asignación, desactivación y
> cambio de rol. Preservar atribución histórica y compromisos existentes; sin reasignaciones
> silenciosas; no adelantar U7–U8.

> U5 (P-04/D-3): sólo TECNICO activos reciben nuevas visitas técnicas; la configuración de horarios
> respeta elegibilidad y permisos del actor; técnico sin configuración horaria suficiente no está
> automáticamente disponible para reservas automáticas; no ofrecer horarios automáticos sin
> disponibilidad válida; preservar compromisos e histórico. Excepción manual: exclusivamente ADMIN u
> OPERADOR con permisos suficientes, solicitud explícita, motivo obligatorio no vacío, auditoría
> obligatoria, nunca desde chatbot ni reservas automáticas, nunca para técnicos desactivados o no
> elegibles, nunca ignorar solapamientos/conflictos, nunca eludir otras restricciones de integridad;
> resuelve exclusivamente la ausencia de configuración horaria suficiente y no se usa para ignorar
> indisponibilidades explícitamente configuradas. Coherencia entre disponibilidad publicada,
> selección de horarios, reservas y reprogramaciones. No adelantar U10.

> U6 (P-06/D-2): desactivación habitual, eliminación definitiva excepcional; catálogo de referencias:
> operativas bloquean eliminación ante dependencias incompatibles, históricas conservan atribución y
> trazabilidad, auxiliares se eliminan solo cuando corresponda y resulte seguro. Desactivación:
> impedir nuevas ejecuciones, revocar sesiones y accesos, verificar accesos MCP y autorización
> existentes, no entregar resultados sensibles tras revocación, revalidar autorización antes de
> efectos sensibles pendientes, preservar operaciones ya confirmadas y su auditoría, no asumir
> autorización inicial permanente, analizar cambios de rol que reduzcan privilegios. Resolver
> proporcionalmente carreras entre autorización, desactivación y ejecución de efectos sin
> infraestructura distribuida innecesaria; no debilitar autenticación/autorización/confirmaciones/
> aislamiento. Atención a B-09; distinguir evidencia de pruebas locales de comportamiento productivo
> observado; no marcar B-09 resuelto por inferencia. Sin migraciones ni cambios de esquema.

> Transversal: preservar contrato U0, validaciones U1, clasificación/preservación U2, idempotencia y
> confirmaciones F1, continuidad y protección F2, contratos HTTP existentes; aislamiento por proyecto
> y actor; auditoría consistente; integridad transaccional; compatibilidad de lectura histórica. MCP
> sigue exclusivamente de lectura. `closed` y `cerrado` coexisten sin unificar. TDD RED → GREEN →
> REFACTOR; focalizadas, quick, shape y tiers de integración; `full` por shape, integración con main,
> cierre de bloque y preparación de PRs; gate de frontend si se modifica `web/`; una suite por
> worktree; timeouts originales. Verificaciones independientes y revisión nativa según reglas del
> proyecto.

**L9** — entorno bloque 2 (2026-12-28): worktree `../lumat-agent-odd-asistente-consistencia-f3-b2`
creado con `git worktree add -b odd/asistente-consistencia-f3-b2 <path> origin/main` (base
`6eaad4f0b`; U0/U1/U2 presentes). `uv sync --frozen`. La política de seguridad del entorno bloquea
leer/copiar/escribir `infra/.env`, por lo que el `db-test` aislado se levantó con variables de
entorno en línea (`docker compose ... --profile test up -d db-test`, puerto derivado 5899, datos en
tmpfs, sin volúmenes persistentes) y los tests reciben `DATABASE_URL`/`TEST_ADMIN_DB_URL` por
variable de entorno. Graphify: snapshot copiado `graphify-out/{graph.json,GRAPH_REPORT.md}`
(2026-12-15, previo a F1/F2); consultas: `update_case()` (app/services/cases.py:314),
`record_audit()` (app/services/audit.py:18), `availability()` (app/services/scheduling.py:535),
`logout()` (app/panel/api/routes/auth.py:148).

**L10** — cierre del bloque 2 (2026-12-29): U3–U6 completadas, verificadas y mergeadas en `main`
(#1031/#1032/#1033/#1034); suite completa local rc 0; verificación independiente PASS WITH
ADVISORIES; revisión nativa aprobada por unidad con correcciones acotadas. Advisories y B-09
registrados en §Cierre del bloque 2. Sin U7+; sin producción, migraciones, dependencias nuevas ni
cambios de MCP/frontend.

**L11** — owner (2026-12-29, mensaje de esta sesión): confirmada la integración del bloque 2 en
`main` (`5aa5e7eeb`); **autoriza la ejecución completa del BLOQUE 3**: estabilización de advisories
A1–A10 del bloque 2 + U7 (transiciones de conversaciones, S1), U8 (continuidad y atención humana,
S2), U9 (clientes archivados y recontacto, S3/S14/D-1), implementación, pruebas, verificaciones,
correcciones, commits, publicación, PRs encadenadas (stacked-to-main), merge y limpieza. Modalidad
autónoma por bloques; detenerse solo ante decisión de producto nueva, contradicción sustancial,
riesgo sin resolución segura, operación fuera de alcance, consentimiento obligatorio del proveedor
o bloqueo real sin alternativa segura. Autorizado: fetch, worktree ODD nuevo desde `origin/main`
(feature `asistente-consistencia-f3-b3`, branch `odd/asistente-consistencia-f3-b3`, base mínima
`5aa5e7eeb`), entorno aislado de pruebas, generar/actualizar el grafo del worktree si el snapshot
está desactualizado, y operaciones remotas sobre `Stefan-migo/lumat-agent` (consultar, fetch,
integrar `origin/main`, ramas de entrega, push, PRs, Actions/logs, corregir conflictos y fallos de
CI del alcance, merges con requisitos cumplidos, eliminar ramas propias integradas). Sin tocar el
worktree principal. Advisories de alta prioridad por impacto en D-2/autorización/concurrencia: A3
(revalidación posterior en ruta de aprobación), A4 (usuario inexistente en `execute_tool`), A9
(orden de locks en `delete_user` vs hilos/ejecuciones), A10 (streaming tras revocación); el resto
(A1, A2, A5, A6, A7, A8) también se revisan y cada uno recibe disposición: corregido y verificado,
ya resuelto, no reproducible con evidencia, riesgo residual documentado o bloqueado por dependencia
real. Las correcciones sensibles de autorización/concurrencia van en unidades de revisión y commits
independientes, sin mezclarse con U7–U9. B-09 sigue abierto como condicionante de evidencia
productiva. Restricciones: sin U10–U13, sin producción/SSH/deploy/releases/tags, sin migraciones,
sin dependencias nuevas no autorizadas, MCP read-only sin ampliar, frontend solo lo estrictamente
necesario, `closed` y `cerrado` siguen coexistiendo, no duplicar reglas de negocio en adaptadores,
no reabrir decisiones de producto aprobadas. Reglas funcionales (verbatim resumido): U7 única
autoridad de dominio para transiciones de conversación, matriz explícita de transiciones legales,
reconciliar todas las escrituras de estado (chatbot, panel, asistente, automatizaciones), conservar
estados existentes, `BOT→CLOSED` conforme al diseño, limpiar `closed_at` al reabrir, coherencia
estado/timestamps, rechazar asignaciones en conversaciones cerradas salvo reapertura explícita,
auditar transiciones automáticas y manuales sin duplicar auditorías, preservar emergencias,
distinguir estado de conversación/caso/cliente, sin máquina de estados genérica innecesaria. U8:
una conversación abierta por cliente en el ámbito vigente con protección real de concurrencia
(reutilizando serialización existente, sin migraciones), handoff humano con responsable elegible
(U4), notificación efectiva al equipo correspondiente, trazabilidad, sin duplicar notificaciones
ante reintentos, sin reasignar silenciosamente responsables válidos, sin perder solicitudes si no
hay candidato elegible (comportamiento seguro existente, solicitud visible y recuperable), sin
inventar distribución de carga/turnos; cierre de conversación: advertir casos abiertos reutilizando
impacto de U3, no impedir el cierre ni cerrar casos, preservar compromisos. U9: decisión definitiva
D-1 (recontacto de archivado: reconocer identidad, preservar historial, no duplicar cliente,
mantenerlo archivado, no desarchivar automáticamente, conservar y procesar el mensaje, transferir a
humano, notificar al equipo, no crear casos ni visitas automáticamente, reactivación solo explícita
y autorizada; CONDICIÓN CRÍTICA: los filtros de exclusión de archivados no deben impedir la
notificación, visibilidad ni atención del propio recontacto — verificar el flujo completo); retirar
el auto-unarchive incompatible de F2 preservando compatibilidad F2; aplicar catálogo aprobado de
operaciones permitidas/restringidas/bloqueadas; advertir compromisos antes de archivar reutilizando
impacto de U3; filtrar automatizaciones/notificaciones/eventos temporales/seguimientos que no
correspondan preservando comunicaciones autorizadas; no cancelar ni reasignar compromisos
automáticamente; no eliminar histórico; distinguir recontacto legítimo, reactivación explícita,
operación administrativa, automatización, atención humana y compromiso preexistente; sin duplicados
por reintentos. Pruebas y verificación: TDD RED→GREEN→REFACTOR con efectos observables reales;
tiers de AGENTS.md; una suite por worktree; timeouts originales; gate de frontend si se toca web/;
verificación independiente y revisión nativa según riesgo real. Limpieza: preservar ficha y docs,
eliminar ramas/worktrees propios integrados y archivos temporales propios, no borrar volúmenes
persistentes ni `docker compose down -v`, contenedores aislados propios pueden detenerse, no
modificar worktree principal ni trabajo ajeno.
**L12** — owner (2026-12-30, mensaje de esta sesión, verbatim resumido): ratifica la autorización
completa del bloque 3 y confirma la decisión de **corregir U9 y abrir una revisión nativa nueva** del
candidato corregido; el objetivo es terminar el bloque, publicarlo, integrarlo y limpiarlo. Recupera
Engram 7687/7688/7627/7682, la ficha y el diseño técnico; verifica el estado real de Git, worktrees y
revisiones antes de continuar; no crea implementación nueva ni descarta commits. El linaje terminal
`review-5f4df624bbca1520` (`native_stop_required` / `unknown_causality`) se preserva **intacto**: no se
autoriza desactivar RDD, repair de mantenimiento, alterar recibos, forzar aprobaciones, reutilizar
autoridad previa ni eludir al proveedor. Investigar `unknown_causality` y
`R4-normalize-recipient-exception` con evidencia reproducible. Correcciones autorizadas de U9:
(A) `resolve_customer_reference` debe seguir `merged_into_customer_id` (tombstones fusionados no
suprimen automatizaciones/notificaciones del superviviente activo), sin desarchivar, sin tocar
registros históricos, sin migraciones, sin debilitar D-1; (B) guard de identidad/cancelación del
diálogo de archivo en `ClientFicha.tsx` reutilizando el patrón de U8; (C) N+1 de
`allowed_transitions` en el listado de clientes, medido y corregido sin cachés globales; (D) resolver
todo hallazgo corroborado del expediente de U9 dentro del alcance. Autoriza fetch e integración de
`origin/main` (observado `75d8141ba`), revisando conflictos textuales y semánticos con urgencias y
otros frentes. Verificación: RED→GREEN→REFACTOR, focalizadas, regresiones S1/S2/U7/U8/U9, `quick`,
`shape`, integración dirigida, `full`, gate web (`npm ci`/`build`/`test`), verificación independiente
y revisión nativa del candidato nuevo. Publicación: `Stefan-migo/lumat-agent`, stacked-to-main,
work-unit-commits/branch-pr/chained-pr, CI `test`+`panel`+GitGuardian verdes, sin `--admin` ni force
push, retargeteo de hijas antes de borrar ramas base. Limpieza: ramas/worktrees propios integrados,
temporales propios, contenedores aislados propios detenidos; sin borrar volúmenes ni `down -v`, sin
tocar trabajo ajeno. Límites: no U10–U13, sin producción/SSH/releases/tags, sin migraciones, sin
dependencias nuevas, MCP sin ampliar ni escribir, sin cambios funcionales ajenos al bloque 3. Entrega:
informe consolidado con veredicto `F3 — BLOCK 3 MERGED AND CLEAN` / `PARTIAL` / `BLOCKED`.
