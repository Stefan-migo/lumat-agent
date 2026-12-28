# F3 — Consolidación global de hallazgos y subdecisiones

**Estado**: análisis y documentación. **No constituye autorización para implementar F3.**
**Fecha**: 2026-12-25
**Base auditada**: `origin/main = a97feb6745da92a077734b9f46c05ffe1ad8fb18` (merge F1 #999; incluye F2 #998 y F8 #997). Snapshot read-only `/tmp/f3-main`.
**Fuentes**: observaciones de Engram 7570, 7573, 7574, 7575, 7578–7581, 7585–7588, 7589–7592, 7593–7596, 7597–7600, 7602. No se re-ejecutaron las auditorías.
**Restricciones respetadas**: sin implementación, sin cambios de código/datos/esquema/configuración, sin ramas/commits/PRs/migraciones/despliegues, sin producción, MCP 21 herramientas read-only intacto.

---

## 0. Resumen cuantitativo

### Hallazgos

| Métrica | Cantidad |
| --- | --- |
| Hallazgos crudos de las 5 auditorías | 90 (BF-01…BF-90) |
| **Hallazgos maestros consolidados** | **39 (H-01…H-39)** |
| Severidad alta | 16 |
| Severidad media | 22 |
| Severidad baja | 1 |
| Clase A — defecto real | 29 |
| Clase B — diferencia legítima / compatibilidad | 3 |
| Clase C — requiere decisión de producto | 3 |
| Clase E — hipótesis de seguridad (no reproducida) | 3 |
| Clase D — deuda técnica / cobertura | 1 |
| Verificados en código | 36 |
| Verificados solo por inferencia | 3 |
| Con evidencia de dato local agregado (no producción) | 16 (contexto, nunca prueba de producción) |
| Pines de compatibilidad en pruebas existentes | 6 (registrados en H-06) |

### Subdecisiones

| Métrica | Cantidad |
| --- | --- |
| Subdecisiones crudas de las auditorías (BS) | 15 (BS-01…BS-15) |
| **P — Producto (aprobación explícita)** | **13 (P-01…P-13)** |
| **T — Técnicas (resolubles en diseño técnico)** | **13 (T-01…T-13)** |
| **B — Bloqueadas (requieren evidencia de producción)** | **15 (B-01…B-15)** |
| Decisiones de producto que dependen de evidencia bloqueada | 13 de 13 |
| Consultas de solo lectura propuestas para producción | 15 (Q-01…Q-15) |
| Bloqueos que **bloquean** la decisión | 11 |
| Bloqueos que solo **condicionan** implementación/despliegue | 4 |

### Veredicto

**`F3 — CONSOLIDATION COMPLETE WITH BLOCKERS`**

La consolidación está completa; las auditorías no se reabren. Persisten dos clases de bloqueo, ambos ajenos al análisis:

1. **Acceso a producción no disponible** (`~/.ssh` e `infra/.env` bloqueados por política; no se intentó eludir). 15 subdecisiones quedan en categoría **B** hasta obtener agregados de producción (sección 9).
2. **13 decisiones de producto P** requieren aprobación explícita del owner. Ninguna recomendación de este documento está aprobada.

---

## 1. Resumen ejecutivo

Las cinco auditorías técnicas read-only de F3 (bloques 1 a 5) están entregadas y las **14 decisiones iniciales de producto (D1–D14) están aprobadas**, con un alcance deliberadamente conservador: validar en el dominio en el punto de escritura, reutilizar validadores existentes, sin migraciones, sin normalización masiva de datos, conservando históricos y sin automatismos nuevos.

La consolidación reduce **90 hallazgos crudos a 39 hallazgos maestros** agrupados por causa raíz, y **15 subdecisiones crudas a 41 subdecisiones maestras** repartidas en producto (13), técnicas (13) y bloqueadas (15).

**Hallazgo estructural dominante**: los validadores del dominio, la elegibilidad de usuarios y la matriz de transiciones **ya existen** — fueron construidos y aprobados en F1/F2 y en el flujo del asistente. El defecto de F3 no es ausencia de reglas sino **ausencia de un punto único de aplicación**: el panel y algunos nodos del bot escriben por fuera de ellos. 29 de 39 hallazgos maestros son de esa familia.

**Segundo hallazgo**: el bloque de mayor gravedad operativa no es un validador faltante sino **una contradicción directa con una política ya aprobada** (H-30): `get_or_create_customer` auto-desarchiva un cliente archivado al recibir un mensaje entrante, y tres tests de F2 congelan ese comportamiento. D11 aprobó «no reactivar por mensaje», por lo que su implementación exige coordinación explícita con F2 (T-05) y actualización de esos tests.

**Tercer hallazgo**: **toda decisión de producto pendiente depende de evidencia de producción para fijar sus catálogos concretos** (qué estados legacy existen, qué prioridades, qué referencias bloquean un borrado, cuántos clientes archivados hay). Los datos locales no representan producción: 0 clientes archivados, 0 visitas futuras, 23 casos de un rango de 4 semanas, esquema local 086 y logs de API local con drift de esquema (855 respuestas 500 que son ruido de entorno, no un hallazgo).

**Recomendación de secuencia** (detalle en secciones 7 y 8): recolectar en un solo lote read-only los 15 agregados Q-01…Q-15; resolver primero las decisiones **independientes y de bajo acoplamiento** (vocabulario de casos y monto: P-13, P-07, P-08); seguir con elegibilidad y compromisos (P-04, P-05, P-06); después temporalidad e idempotencia (P-09, P-10); luego conversaciones y archivados (P-01, P-02, P-03); y cerrar con el contrato de errores y la alineación de UI (P-11, P-12), que materializan todos los rechazos anteriores.

---

## 2. Registro de las 14 decisiones aprobadas

Registro normativo. **No se modifica ninguna política.** Cada fila indica la opción aprobada, la regla que fija y los hallazgos/subdecisiones derivados.

### Bloque 1 — Casos y clasificación (D1, D2, D3, D9)

| D | Tema | Opción aprobada | Regla que fija | Derivados |
| --- | --- | --- | --- | --- |
| **D1** | Vocabulario de `status` de caso | **B (modificada)** | Catálogo único de estados como fuente de verdad; validación en el dominio; históricos conservados; **sin migración**; excepciones legacy admitidas solo con necesidad operativa demostrada y aprobación explícita | H-01, H-02, H-06; P-13, B-01 |
| **D2** | Vocabulario y normalización de `priority` | **B** | Catálogo canónico de prioridades; normalización solo de equivalencias explícitamente autorizadas; históricos conservados | H-03; P-13, T-06, B-02 |
| **D3** | Monto del caso (CLP) | **A** | Entero en pesos chilenos ≥ 0; el cero es válido; sin redondeo; históricos conservados | H-04; P-07, B-03 |
| **D9** | Validación de la clasificación IA | **C** | Validar la clasificación antes de persistir; reutilizar los validadores de D1/D2; conservar el último valor válido; valor de fallback para casos nuevos; auditoría del descarte; **sin reducir prioridad** | H-05; P-08, B-04, T-11 |

### Bloque 2 — Usuarios y agenda (D4, D5, D6, D12)

| D | Tema | Opción aprobada | Regla que fija | Derivados |
| --- | --- | --- | --- | --- |
| **D4** | Responsable de caso | **B** | Solo usuarios existentes, activos y con rol elegible; validación centralizada; históricos conservados; advertencia al desactivar; **sin reasignación automática** | H-07, H-08; P-04, P-05, B-05, T-13 |
| **D5** | Técnico de visitas | **A** | Solo usuarios existentes, activos y con rol técnico; validación centralizada; históricos conservados; visitas futuras afectadas advertidas; **sin cancelar ni reasignar** | H-09, H-10, H-15; P-04, P-05, B-06 |
| **D6** | Horarios y disponibilidad de técnicos | **C** | Reusar el validador de D5; configuraciones solo de técnicos elegibles; excluir configuraciones de no elegibles de la disponibilidad efectiva; conservar configuraciones; reevaluar al reactivar; revalidar al confirmar | H-11; P-04, T-03, T-04, B-07 |
| **D12** | Desactivación y eliminación de usuarios | **B** | Desactivación como vía habitual; eliminación permitida solo sin referencias relevantes; conservar atribución histórica; bloquear usuarios desactivados; advertencias; **sin cascadas operativas** | H-12, H-13, H-14; P-05, P-06, B-08, B-09 |

### Bloque 3 — Temporalidad e idempotencia (D7, D8)

| D | Tema | Opción aprobada | Regla que fija | Derivados |
| --- | --- | --- | --- | --- |
| **D7** | Temporalidad de la agenda | **B** | Validación temporal centralizada; rechazar agendamientos y reprogramaciones nuevos hacia el pasado; vista autoritativa en zona horaria consistente; históricos conservados; permitir reprogramar visitas vencidas pendientes hacia el futuro; sin modificaciones automáticas; sin nuevas restricciones de anticipación | H-15, H-16, H-17; P-09, B-10 |
| **D8** | Idempotencia contextual | **C** | Idempotencia contextual centralizada; reconocer reintentos; evitar duplicados y efectos repetidos; recuperar el resultado exitoso; evitar operaciones simultáneas; permitir operaciones legítimas similares; conflictos de identidad; verificar resultados inciertos; reutilizar mecanismos existentes; **sin sistema universal** | H-18, H-19, H-20, H-21; P-10, T-02, T-10, B-11 |

### Bloque 4 — Conversaciones y clientes (D10, D11)

| D | Tema | Opción aprobada | Regla que fija | Derivados |
| --- | --- | --- | --- | --- |
| **D10** | Transiciones de conversación | **C** | Transiciones centralizadas con matriz explícita; mismas reglas para todos los consumidores; reaperturas bajo condiciones; los mensajes con atención humana no quedan desatendidos; proteger la atención humana; conservar el historial; reutilizar D8; rechazar transiciones inválidas sin cambiar estado; **sin modificar casos ni visitas automáticamente**; sin nuevos estados ni permisos | H-22…H-29; P-01, P-02, B-12 |
| **D11** | Restricción contextual de clientes archivados | **C** | Restricción centralizada de archivados; restringir nuevas operaciones comerciales y técnicas hasta la reactivación; permitir consultas, historial y modificaciones administrativas legítimas; conservar compromisos previos; advertir al archivar; reactivación autorizada y trazable; **no reactivar por mensaje**; no desatender mensajes; no duplicar clientes; no cancelar, cerrar ni eliminar automáticamente; reutilizar el dominio de F2 | H-30…H-32; P-03, P-05, B-13, T-05 |

### Bloque 5 — Contratos y frontend (D13, D14)

| D | Tema | Opción aprobada | Regla que fija | Derivados |
| --- | --- | --- | --- | --- |
| **D13** | Frontend alineado al dominio | **C** | El backend es la autoridad definitiva; opciones válidas; ocultar o deshabilitar acciones inválidas; explicar restricciones; anticipar formato y valores inválidos; advertencias; prevenir envíos repetidos; representar operaciones en curso; conservar y visualizar históricos; edición parcial legítima; actualizar la información tras un rechazo; evitar duplicación innecesaria; mantener permisos y MCP; **sin rediseño del panel** | H-33, H-34, H-35, H-39; P-12, T-09, T-10, B-15 |
| **D14** | Contrato de errores | **C** | Contrato de errores homologado y centralizado; códigos estructurados estables; HTTP coherente; 500 solo para errores internos inesperados; mensajes contextuales; no depender del texto; distinguir recuperables de no recuperables e inciertos; evitar reintentos injustificados; respetar D8; trazabilidad; no exponer información sensible; compatibilidad; reutilizar mecanismos; mantener MCP | H-36, H-37, H-38; P-11, T-07, T-08, B-14 |

---

## 3. Inventario maestro de hallazgos

Cada hallazgo lleva: **Descripción** · **D relacionadas** · **Evidencia** · **Impacto operativo** · **Severidad / clase** · **Dependencias** · **Estado de verificación** · **Propuesta de resolución**.

Estado de verificación — leyenda: `código` (verificado en el código auditado, con `path:line`), `prueba` (sostenido por un test existente), `dato local` (agregado de la base local, **no producción**), `inferencia` (hipótesis no reproducida), `prod?` (requiere confirmación en producción).

### Grupo 1 — Casos y clasificación (D1, D2, D3, D9, D13)

#### H-01 — Los escritores de `status` de caso no validan contra el catálogo canónico
- **Descripción**: existe un catálogo único `CASE_STATUS_VALUES` (8 valores) pero `update_case`, el setter de dominio, la ruta del panel y el clasificador escriben sin validar; `POST /panel/api/cases` puede crear con `status` NULL (tratado como abierto aguas abajo). Los consumidores del valor están dispersos en serializadores, exportación y registry.
- **D**: D1 · **Severidad/clase**: alta / A
- **Evidencia**: `app/services/cases.py:38-41`, `:35`, `:278-296`, `:777-1026`, `:955`; `app/panel/api/routes/cases.py:48-50`, `:57-65`, `:236-256`; `app/chat/nodes/classify_intent.py:261`; `db/migrations/001_init.sql:113-114` (`VARCHAR(50)` sin CHECK); `app/models.py:488`; `app/panel/api/serializers.py:222`; `app/panel/api/routes/export.py:119-120`; `agent/registry.py:934,1453,1596,1930`.
- **Impacto operativo**: el panel persiste estados fuera de contrato; reportes y exportaciones leen valores no previstos; el asistente y el panel divergen en la misma entidad.
- **Dependencias**: P-13 (lista de excepciones legacy), T-01 (validación en dominio), B-01.
- **Verificación**: código · `prod?` (distribución real de valores legacy).
- **Propuesta**: validar en el dominio (`update_case`, `create_manual_case`) contra el catálogo único con la lista explícita de excepciones legacy aprobada; lecturas tolerantes; sin migración.

#### H-02 — El frontend duplica el catálogo de estados con 4 de 8 valores
- **Descripción**: `CaseActions.tsx` define 4 estados; `pendiente`, `closed`, `finalizado` y `cancelado` no son seleccionables; `open`/`closed` se usan como alias de presentación. `toneMaps.ts` mapea tonos por alias.
- **D**: D1, D13 · **Severidad/clase**: media / A
- **Evidencia**: `web/src/components/shared/CaseActions.tsx:15`; `web/src/components/tones/toneMaps.ts:4,31,52,56`; `web/src/components/pages/ClientFicha.tsx:202-205`, `:1331`; contra `app/services/cases.py:38-41`.
- **Impacto operativo**: la UI no puede expresar estados válidos ni mostrar correctamente los existentes.
- **Dependencias**: P-13, T-13 (proyección de opciones válidas desde backend), P-12.
- **Verificación**: código.
- **Propuesta**: consumir el catálogo y las opciones válidas desde el backend; eliminar la duplicación de catálogo.

#### H-03 — `priority` sin normalización ni validación, con tres vocabularios divergentes
- **Descripción**: no hay normalización en backend; la validación estricta solo corre en algunos caminos; el frontend acepta y muestra alias en inglés (`normal`, `high`, `medium`, `low`) y el prompt del clasificador ofrece solo 3 prioridades frente a las 4 canónicas. No existe lógica de negocio que consuma prioridad (orden, estadísticas, KPI, automatizaciones, MCP), por lo que la superficie de cambio está acotada a serialización/exportación.
- **D**: D2, D13 · **Severidad/clase**: alta / A
- **Evidencia**: `app/services/cases.py:42`, `:61-64`, `:754-763`, `:1025`; `app/panel/api/routes/cases.py:255`; `agent/registry.py:330-333`; `web/src/components/pages/ClientFicha.tsx:208-211`; `ConversationThread.tsx:273-275`; `ConversationsList.tsx:39-44`; `agent/personas/classify.md:1`; `app/services/prompts.py:101-102`; consumidores: `serializers.py:192,222,353`, `export.py:119`, `registry.py:935,1452,1597,1931`, `routes/conversations.py:141-158`.
- **Impacto operativo**: valores crudos persisten y luego no son representables en la UI; el clasificador produce valores fuera de catálogo.
- **Dependencias**: P-13 (equivalencias), T-06 (trim/lowercase), B-02.
- **Verificación**: código · `prod?`.
- **Propuesta**: validar y normalizar en dominio con las equivalencias aprobadas; alinear prompt y UI al catálogo canónico.

#### H-04 — Monto del caso: validación ausente en la escritura y parser decimal en la UI
- **Descripción**: existe un validador estricto (entero 0..2^53-1) que `update_case` y el cuerpo `float|object` de la ruta del panel puentean; la UI parsea con `Number()` y admite decimales y exponente. La distinción `null` vs `0` ya está modelada aguas abajo. No se encontraron operaciones legítimas con monto negativo (`devolucion` aparece solo como palabra clave de escalamiento).
- **D**: D3, D13 · **Severidad/clase**: alta / A
- **Evidencia**: `app/models.py:486`; `db/migrations/036_case_amount.sql:4`; `app/services/cases.py:45,69-77,79-82,389,958`; `app/panel/api/routes/cases.py:47,241`; `agent/registry.py:298,307-310,319,344-347,1809-1811,1996-1997`; `web/src/components/pages/ClientFicha.tsx:51-57,1049,1068,1189,1333,1515`; `web/src/api.ts:368`; `serializers.py:220-221`; `cases.py:751,952-957,965-968`; `app/chat/handoff_gate.py:57-69`.
- **Impacto operativo**: montos decimales y negativos se persisten; la ficha puede reenviar un monto que el dominio rechaza.
- **Dependencias**: P-07 (contrato null/0, negativos, límite), B-03, T-01.
- **Verificación**: código · `dato local` (0 negativos, 0 decimales, 10 nulos en 23 casos) · `prod?`.
- **Propuesta**: aplicar el validador en toda escritura; corregir el parser de la UI; sin migrar datos existentes.

#### H-05 — El clasificador IA persiste valores crudos, sobrescribe y no audita el descarte
- **Descripción**: `_store_classification` escribe `status`/`priority`/`service` tal como los devuelve el modelo, sin validar; sobrescribe el caso en cada ejecución incluso con `None` (puede borrar un valor válido previo). El prompt anuncia 3 estados y 3 prioridades frente a los 8 y 4 canónicos. El fallback cubre JSON inválido o excepción (marca `unknown`/`classify_failed` sin escribir el caso) pero un JSON válido con campos inválidos o ausentes igual escribe `None`. No hay auditoría de valores descartados aunque existen hooks de logging/auditoría. `service` es texto libre `String(100)` sin lista blanca; el desborde no se reprodujo.
- **D**: D9, D3 · **Severidad/clase**: alta / A
- **Evidencia**: `app/chat/nodes/classify_intent.py:78-93,105-125,169-181,190-224,230-273,315-355,402-407,441-448`; `app/services/cases.py:329-359`; `agent/personas/classify.md:1`; `app/services/prompts.py:98-116`; `app/models.py:485`.
- **Impacto operativo**: datos inválidos del LLM entran al dominio y pueden borrar información válida del caso; sin trazabilidad del descarte.
- **Dependencias**: P-08 (fallback defendido, política de `service`), T-11 (auditoría), B-04, H-01, H-03.
- **Verificación**: código · `inferencia` (desborde de `service`) · `prod?`.
- **Propuesta**: validar en dominio antes de persistir, conservar el último valor válido, fallback por campo para casos nuevos, auditar el descarte, alinear el prompt.

#### H-06 — Tests que congelan el comportamiento previo y se rompen con las reglas aprobadas
- **Descripción**: registro único de pines de compatibilidad detectados en las cinco auditorías. Bajo las políticas D1–D14 aprobadas estos tests **deben** cambiar; cambiarlos es parte de la decisión, no un efecto colateral.
- **D**: D1, D4, D5, D11, D13 · **Severidad/clase**: media / B
- **Evidencia**:
  - `tests/functional/test_api_cases.py:715-738` — fija que el panel acepte `en_atencion` con 200 (rompe con D1-B si ese legacy no se aprueba).
  - `tests/functional/test_api_scheduling.py:31-63` — fija agendar un operador como técnico con 200 (rompe con D5).
  - `tests/integration/test_scheduling.py:169-181` — fija el camino `IntegrityError` por técnico inexistente (rompe con D5/D14 al mapear el error).
  - `tests/integration/test_user_deletion.py:24-109` — fija el nuleo y borrado actual de atribución (rompe con D12 si se bloquea el borrado referenciado).
  - `tests/integration/test_automatic_flows_f2.py:714-750`, `tests/integration/test_customers.py:446`, `tests/functional/test_customer_consistency_f2.py:661` — fijan el auto-unarchive en inbound (rompen con D11).
  - `web/src/components/pages/ConversationThread.test.tsx:348` — fija el botón «Tomar conversación» en conversaciones `closed` (rompe con D13/D10).
- **Impacto operativo**: sin acuerdo explícito sobre cada pin, la implementación parece romper contrato; con acuerdo, es la evidencia de que la regla se aplicó.
- **Dependencias**: T-12; cada pin depende de su decisión de producto.
- **Verificación**: prueba.
- **Propuesta**: registrar cada pin en la unidad que lo afecta y actualizarlo en el mismo commit que introduce la regla.

### Grupo 2 — Usuarios y agenda (D4, D5, D6, D7, D12)

#### H-07 — Responsable de caso sin validación de elegibilidad ni lock
- **Descripción**: el panel acepta `responsible_id` entero o null sin verificar existencia, rol ni estado; un id inexistente llega a la FK y devuelve 500. `create_manual_case` no toma lock del `User`; el asistente valida dos veces con lock y snapshot. Los helpers de elegibilidad ya existen (`ASSIGNABLE_ROLES_BY_DOMAIN`, `list_assignable_users`, `eligible_responsible_user`, `active_admin_count`).
- **D**: D4 · **Severidad/clase**: alta / A
- **Evidencia**: `app/panel/api/routes/cases.py:43-50,210-269`; `app/services/cases.py:777-1026,362-370,451-454,95-107,193-226`; `agent/registry.py:1998-2006,1794-1816,296-312,1686-1714`; `app/services/users.py:127-130,133-173,176-202,205-212`.
- **Impacto operativo**: un caso puede quedar asignado a un usuario inactivo o de rol no elegible; un id inválido produce un 500 percibido como caída.
- **Dependencias**: P-04 (catálogo de roles), T-01, T-13, B-05.
- **Verificación**: código · `dato local` (8 casos asignados: 7 a un técnico inactivo) · `prod?`.
- **Propuesta**: reutilizar `eligible_responsible_user(domain='cases')` en el dominio y en el panel, con lock `User` y orden de locks `Customer→Case→User→Appointment`.

#### H-08 — Los selectores exponen usuarios no elegibles
- **Descripción**: `GET /panel/api/cases` y `GET /panel/api/clients/{id}` devuelven **todos** los usuarios como `{id, username}`, sin `active` ni `role`; la ficha mapea todos en el selector de responsable.
- **D**: D4, D13 · **Severidad/clase**: media / A
- **Evidencia**: `app/panel/api/routes/cases.py:151-158`; `app/panel/api/routes/clients.py:393-397`; `app/panel/api/serializers.py:237-239`; `web/src/components/pages/ClientFicha.tsx:1147-1152,1332`.
- **Impacto operativo**: la UI ofrece opciones que el dominio debe rechazar.
- **Dependencias**: P-04, T-13 (proyección de asignables), P-12.
- **Verificación**: código.
- **Propuesta**: exponer una proyección de asignables (reutilizando `list_assignable_users`) y conservar el valor histórico aunque sea inactivo o eliminado.

#### H-09 — Técnico de visitas sin validación en book/reschedule y listados que incluyen inactivos
- **Descripción**: ningún layer valida que el técnico exista, esté activo y tenga rol técnico al agendar o reprogramar (panel, dominio y chatbot). Un técnico inexistente devuelve `IntegrityError` 500. `open_slots_for_assignment` filtra rol `TECNICO` pero **no** `active`; `GET /technicians` tampoco filtra `active`; `AppointmentDetail.tsx` usa `fetchUsers()` (endpoint admin-only) para reprogramar, con 403 para un operador.
- **D**: D5, D13 · **Severidad/clase**: alta / A
- **Evidencia**: `app/panel/api/routes/appointments.py:226,316`; `app/services/scheduling.py:416-566,646-665,106-122,360-362`; `app/chat/nodes/booking.py:594-603`; `app/chat/nodes/manage.py:393-399`; `app/panel/api/routes/users.py:182-190`; `web/src/components/pages/AppointmentDetail.tsx:250`.
- **Impacto operativo**: visitas asignadas a usuarios desactivados o sin rol técnico; un operador no puede reprogramar desde la ficha de la visita.
- **Dependencias**: P-04, T-01, B-06.
- **Verificación**: código · `dato local` (12 de 23 visitas de un técnico inactivo) · `prod?`.
- **Propuesta**: validar existencia + `active` + rol técnico con lock `User` en book/reschedule; filtrar activos en listados y slots; usar `fetchTechnicians` en la UI.

#### H-10 — La desactivación o el cambio de rol no advierte ni revalida visitas en vuelo
- **Descripción**: `toggle-active` no advierte sobre casos abiertos ni visitas futuras y no reasigna nada; la confirmación de una reserva revalida disponibilidad y solape (EXCLUDE) pero no elegibilidad ni `active`; al reactivar un usuario sus configuraciones conservadas vuelven a ofrecerse; `delete_user` elimina horarios y disponibilidad.
- **D**: D5, D6, D12 · **Severidad/clase**: media / A
- **Evidencia**: `app/panel/api/routes/users.py:220-244`; `app/services/scheduling.py:525-536,649,360-362`; `app/services/users.py:267-268,294-298`.
- **Impacto operativo**: un técnico desactivado puede quedar confirmado en una visita en curso; el operador no ve el compromiso que está rompiendo.
- **Dependencias**: P-04, P-05, T-03, H-10, B-06.
- **Verificación**: código.
- **Propuesta**: advertencia con el listado de compromisos afectados; revalidar elegibilidad al confirmar; decidir el mecanismo de reevaluación al reactivar (D6).

#### H-11 — Horarios y disponibilidad sin validación de identidad y con fallos evitables
- **Descripción**: `GET/PUT /technicians/{id}/schedule` y `GET /availability/{id}` no validan existencia, rol ni estado: un `PUT` sobre un inexistente llega a la FK (500), un `GET` devuelve 200 vacío y `availability` devuelve `true`. `ensure_horizon` materializa horarios para técnicos inactivos; hay mezcla naive/aware que produce `TypeError` 500; la validez del horario solo vive en el servicio (`technician_schedule.py:34-47`) y la UI la duplica; la disponibilidad no tiene unicidad ni exclusión; un bloque `available=False` puede perder frente a una fila `true`; un técnico sin ninguna fila de disponibilidad es agendable como «cualquier horario».
- **D**: D6 · **Severidad/clase**: alta / A
- **Evidencia**: `app/services/technician_schedule.py:26,34-47,48,83,118`; `app/panel/api/routes/appointments.py:193-199,202-222`; `app/services/scheduling.py:106-122,698-701`; `db/migrations/048_technician_weekly_schedule.sql`; `db/migrations/011_h3_scheduling.sql:7-13`; `app/models.py:981-989,991-998`.
- **Impacto operativo**: configuraciones inválidas o de usuarios desactivados siguen definiendo la oferta; errores de validación de datos se ven como 500.
- **Dependencias**: P-04, T-01, T-04, B-07, H-36.
- **Verificación**: código · `dato local` (1 técnico inactivo conserva 6 filas semanales y 25 de disponibilidad) · `prod?`.
- **Propuesta**: validar identidad/rol/estado en las tres rutas; normalizar la comparación de zonas; excluir configuraciones de no elegibles de la disponibilidad efectiva sin borrarlas; definir la regla del técnico sin configuración.

#### H-12 — La eliminación de usuario nulea atribución histórica
- **Descripción**: `delete_user` bloquea solo visitas `BOOKED` y luego hace hard-delete nuleando 11 columnas de atribución (`cases.responsible_id`, `appointments.technician_id`, `conversations.responsible_id`, entre otras), borrando horarios, notificaciones y threads; 4 FK tienen `CASCADE`. Un total de 20 columnas referencian `users` (4 CASCADE, resto NO ACTION) y muchas atribuciones son texto (`audit_log.actor`, `cases.evaluation_started_by`, `ack_by`, `appointment_history.actor`, `customer_notes.author`, `automation_rules.created_by`, `internal_chat_messages.author`, …). El uso de `INNER JOIN User` en agenda y vencidas **oculta** visitas con técnico nulo. No hay catálogo definido para referencias auxiliares.
- **D**: D12 · **Severidad/clase**: media / C (política de borrado)
- **Evidencia**: `app/panel/api/routes/users.py:245-276`; `app/services/users.py:220-265,232-260`; listado de columnas FK según auditoría de Bloque 2 (recontar en código/migraciones al implementar: la auditoría indicó «revisar conteo exacto»).
- **Impacto operativo**: pérdida irreversible de atribución histórica y visitas que desaparecen de la agenda.
- **Dependencias**: P-06 (catálogo de referencias), P-05, B-08, T-12, H-06.
- **Verificación**: código · `dato local` (0 huérfanos; referencias distribuidas en 12 tablas) · `prod?`.
- **Propuesta**: bloquear el hard-delete si existen referencias relevantes (409 con el listado) o exigir desactivación; conservar la atribución; advertir antes; distinguir en la UI «Sin asignar» de «Usuario eliminado».

#### H-13 — Desactivar o eliminar no muestra consecuencias
- **Descripción**: las confirmaciones de eliminar y desactivar en `UserManagement` y `UserFicha` no listan casos abiertos, visitas futuras ni conversaciones en curso; la UI tampoco advierte al archivar un cliente más allá de contadores.
- **D**: D12, D11 · **Severidad/clase**: media / C
- **Evidencia**: `web/src/components/pages/UserManagement.tsx:135,158-165`; `web/src/components/pages/UserFicha.tsx:62-70,117`; `web/src/components/pages/ClientFicha.tsx:1297-1303`.
- **Impacto operativo**: el operador decide a ciegas sobre compromisos vigentes.
- **Dependencias**: P-05 (mecanismo único de advertencia), P-06.
- **Verificación**: código.
- **Propuesta**: una advertencia transversal con payload de compromisos afectados, reutilizable en usuario, archivo de cliente y visitas futuras.

#### H-14 — Hipótesis de concurrencia y autorización en el borde de usuario/asistente
- **Descripción**: (a) `delete_user` no toma `FOR UPDATE` ni bloquea en orden, y el conteo de últimos administradores no está lockeado → carrera que puede terminar en fallo de FK o en una referencia nueva después del chequeo; (b) `execute_tool` del asistente no verifica `actor.active` en la ejecución (solo la reproducción de reintentos), mientras el panel, el login, MCP y el envío sí bloquean al desactivado en la siguiente petición; (c) las sesiones de panel no se revocan de forma proactiva (las filas viven hasta expirar o hasta la próxima petición). **No reproducidas.**
- **D**: D12 · **Severidad/clase**: alta / E (hipótesis)
- **Evidencia**: `app/services/users.py:220-265`; `app/panel/api/routes/users.py:245-276`; `app/panel/deps.py:79-84,119-124`; `app/panel/api/routes/auth.py:75-84`; `app/services/mcp_connections.py:93-107,316-333`; `app/services/send.py:637`; `agent/registry.py:4876,4972-5050`.
- **Impacto operativo**: una desactivación podría no detener una ejecución en curso; borrado concurrente con asignación.
- **Dependencias**: P-06 (comportamiento esperado de sesiones y ejecuciones activas), B-09, T-03; remediación de seguridad a confirmar como alcance.
- **Verificación**: inferencia.
- **Propuesta**: confirmar en producción la existencia de ejecuciones que sobrevivan a la desactivación (Q-15/Q-09); tratar la remediación como candidato de seguimiento de seguridad salvo que el owner la incluya en F3.

### Grupo 3 — Temporalidad e idempotencia (D7, D8)

#### H-15 — Fechas pasadas aceptadas: validación temporal ausente y divergente entre consumidores
- **Descripción**: `book`/`reschedule` no reciben `now` ni validan pasado/futuro en el dominio ni en el panel; el chatbot `manage` sí bloquea reprogramar o cancelar `starts_at <= now`, mientras el panel permite reprogramar una vencida hacia el futuro; la oferta de agenda del bot calcula lead de 120 min y TTL de 30 min pero no rechequea al confirmar que el slot siga en el futuro; la UI de agenda no tiene mínimo de fecha; una reprogramación con 409 conserva el formulario pero no refetchea slots.
- **D**: D7, D13 · **Severidad/clase**: alta / A
- **Evidencia**: `app/panel/api/routes/appointments.py:226,316`; `app/services/scheduling.py:416-566,646-695,106-122,127-150`; `app/chat/nodes/manage.py:381-390,425-431`; `app/chat/nodes/booking.py:46,150,225,521,594-605`; `web/src/components/pages/AgendaPage.tsx`, `AppointmentDetail.tsx`.
- **Impacto operativo**: se crean y reprograman visitas en el pasado desde el panel; los consumidores rechazan cosas distintas.
- **Dependencias**: P-09 (zona, estados reprogramables, vencidas), T-01, B-10, T-12.
- **Verificación**: código · `dato local` (4 visitas `booked` vencidas, 0 futuras; 1 caso `starts_at < created_at`) · `prod?`.
- **Propuesta**: validación temporal centralizada en el dominio con `now` inyectable, coherente con el chatbot; mínimo en la UI; refrescar slots tras un 409.

#### H-16 — Zona horaria divergente y restricciones de anticipación solo en el chatbot
- **Descripción**: `book`/`reschedule` confían en el `timezone` que envía el consumidor aunque exista el ajuste operativo `hours.timezone=America/Santiago` (con sesión de BD en `Etc/UTC`); la UI usa la zona del navegador como prop. Las restricciones existentes (lead de 120 min, ventana de atención, `OFFER_TTL` de 30 min, duración de servicio 60 min, grilla de 30 min) aplican solo a las ofertas del chatbot, no al panel ni al dominio. Las restricciones de BD (`duration>0`, `ends>starts`, `ends-starts=duration`, EXCLUDE de solape) no ligan `local_start`, `starts_at` y zona.
- **D**: D7 · **Severidad/clase**: media / A
- **Evidencia**: `app/services/settings.py:651,1144-1147,1764-1770`; `app/services/scheduling.py:76-89,127-150`; `app/models.py:1002-1033`; `db/migrations/011_h3_scheduling.sql:15-50`; `AgendaPage.tsx`, `AppointmentDetail.tsx`, `shared/agendaTime.ts`.
- **Impacto operativo**: la misma visita se interpreta distinto según el consumidor; reglas de negocio que el chatbot respeta, el panel no.
- **Dependencias**: P-09, B-10.
- **Verificación**: código · `dato local` (22 `America/Santiago` + 1 `America/Buenos_Aires`, 0 desajustes `local_start`/`starts_at`) · `prod?`.
- **Propuesta**: vista autoritativa en zona operativa consistente; decidir si las restricciones de anticipación pasan al dominio.

#### H-17 — Sin ruta de registro retrospectivo y sin tratamiento automático de vencidas
- **Descripción**: no existe una ruta para registrar una visita ya ocurrida; lo más cercano son `close`, `bulk-close`, el cierre por técnico y las inserciones directas de `seed_dev`. Ningún proceso cancela, completa o elimina visitas vencidas; solo `BOOKED` es mutable y los estados terminales son inmutables.
- **D**: D7 · **Severidad/clase**: media / C
- **Evidencia**: `seed_dev.py:188-192`; `app/panel/api/routes/appointments.py:158,290,303`; `app/services/scheduling.py:567,602,648,718-737`; `app/panel/api/routes/technician.py:111-143`; `app/models.py:162-166`; `db/migrations/011_h3_scheduling.sql:4`.
- **Impacto operativo**: las visitas vencidas se resuelven a mano; la necesidad real de registro retrospectivo no está verificada.
- **Dependencias**: P-09, B-10.
- **Verificación**: código · `prod?`.
- **Propuesta**: mantener el tratamiento manual (coherente con «sin modificaciones automáticas» de D7); decidir si existe necesidad de registro retrospectivo.

#### H-18 — Cobertura acotada del gate de idempotencia
- **Descripción**: el gate central (lock asesor `panel-op:<actor>:<operation>:<request_id>` antes de los locks de fila, `audit_log` con metadata de éxito y digest canónico de argumentos; misma clave con argumentos distintos → 409 `request_id_reused`; alcance `(actor_id, operation, request_id)`) cubre solo `cases.create`, `cases.update`, `appointments.book` y `customers.merge`. El replay devuelve la entidad actual reconstruida y corre antes de las validaciones de dominio. `audit_log` es el único almacén durable: no hay claim de «en curso» ni de fallo, ni restricción de BD por `request_id`. El resto de las operaciones no recibe `request_id` (reschedule, cancel, close, bulk-close, cierre/`en_route`/`arrived` del técnico, `schedule PUT`, `add_availability`, archivo/ack/evaluación de caso, toggle/delete/PATCH de usuario, perfil/consentimiento/estado/archivo de cliente, reintento de notificación, preferencias, settings). El frontend inyecta `requestId()` solo en state/send/template/retry/createAppointment/merge/createCase, con retención por payload y rotación tras 409. `toggle-active` es un flip no idempotente por naturaleza.
- **D**: D8, D13 · **Severidad/clase**: media / A
- **Evidencia**: `app/services/idempotency.py:49-66,89-115,169`; `app/services/cases.py:393-430,810-875`; `app/services/scheduling.py:430-548`; `app/services/customers.py:841-941`; `web/src/api.ts:242`; `ClientFicha.tsx`, `AgendaPage.tsx`.
- **Impacto operativo**: duplicados posibles en la mayoría de las acciones del panel y del asistente.
- **Dependencias**: P-10, T-02, T-10, B-11.
- **Verificación**: código · `dato local` (0 duplicados; 0 filas con metadata `after.request`) · `prod?`.
- **Propuesta**: extender el gate reutilizando el mecanismo existente; definir la semántica de `toggle-active`.

#### H-19 — El chatbot no tiene identidad de operación ni locks
- **Descripción**: el flujo de reserva del chatbot no tiene `request_id` ni lock de BD; las ofertas viven en `captured_data` con TTL de 30 min y la rama de oferta expirada puede reabrir una oferta; el `wamid` es único con `ON CONFLICT`, pero los mensajes con contenido duplicado no se deduplican y un inbound fallido no se reintenta solo.
- **D**: D8 · **Severidad/clase**: media / A
- **Evidencia**: `app/chat/nodes/booking.py:46,81-92,150,521-526,594-605`; `app/chat/nodes/manage.py:60-71,388-447`; `app/webhook/ingest.py:688-715`.
- **Impacto operativo**: reservas duplicadas o carreras originadas en WhatsApp.
- **Dependencias**: P-10, H-27, H-15.
- **Verificación**: código · `dato local` (0 `wamid` duplicados) · `prod?`.
- **Propuesta**: identidad de operación en el flujo de reserva y revalidación de la oferta al confirmar.

#### H-20 — Huecos de atomicidad en flujos asíncronos
- **Descripción**: claim de notificación `sending` sin barrido de recuperación; `publish_event` con check-then-insert que puede chocar con la restricción única (sin `ON CONFLICT`); worker sin savepoint (posible escritura parcial del lote); media copiada antes del commit que puede quedar huérfana tras un rollback; `bulk-close` con commit por ítem.
- **D**: D8 · **Severidad/clase**: media / A
- **Evidencia**: `app/services/realtime.py:82-112`; `app/ops/worker.py:31-89`; `app/services/notifications.py:591-766`; `app/services/events.py:11-35`.
- **Impacto operativo**: efectos parciales e inconsistentes; ítems cerrados y otros no sin resultado único.
- **Dependencias**: P-10, H-36.
- **Verificación**: código · `dato local` (6 operaciones `permanently_failed`, 18 intentos) · `prod?`.
- **Propuesta**: incorporar los arreglos de atomicidad al alcance de P-10, sin infraestructura nueva.

#### H-21 — Mecanismos existentes reutilizables (evidencia positiva)
- **Descripción**: ya existen claves propias de idempotencia (mensajes con `request_id` único saliente, claves de notificación, `domain_events.dedupe_key`, `automation_execution.execution_key`, unicidad de `panel_notifications`/calendar/`wamid`, aprobaciones de un solo uso, replay de reintentos F1). El rol es un enum singleton `{admin, operador, tecnico}` con `User.active` booleano, sin multirol ni tablas de permisos, y se fija solo al crear (PATCH con `extra=forbid`). Los helpers de elegibilidad existen (`ASSIGNABLE_ROLES_BY_DOMAIN`, `list_assignable_users`, `eligible_responsible_user`, `active_admin_count`). El contacto de datos local no muestra duplicados.
- **D**: D4, D8 · **Severidad/clase**: baja / B
- **Evidencia**: `db/migrations/010_*:31-33`; `app/services/conversations.py:1278-1418`; `notifications.py:341-347,591-766`; `events.py:11-35`; `automation.py:190-370`; `ingest.py:688-715`; `approval.py`; `agent_chat.py:1150-1260`; `agent/registry.py:4860-5155`; `app/models.py:76-79,303-317`; `app/services/users.py:127-212,279-290`; `app/panel/api/routes/users.py:193-206,27-32,79-108`.
- **Impacto operativo**: ninguno por sí mismo; delimita cuánto se reutiliza en lugar de crear.
- **Dependencias**: T-02, P-04.
- **Verificación**: código · `dato local`.
- **Propuesta**: mapear cada mecanismo existente a la operación que lo reutiliza (T-02) antes de escribir código nuevo.

### Grupo 4 — Conversaciones y clientes (D10, D11, D13)

#### H-22 — Doble camino de transición de conversación: los nodos del bot escriben por fuera de la matriz
- **Descripción**: el dominio (`change_state`/`assign`) aplica `LEGAL_TRANSITIONS`, `FOR UPDATE`, versión y auditoría con escaneo de `request_id`; en cambio `closure_gate`, `handoff` y `emergency` llaman directamente a `set_conversation_state`, sin validación, lock, versión ni auditoría. `expected_version` del panel queda ciego a los cambios de los nodos y el `turn_lock` es solo in-process. Resultado: la matriz es esquivable y hay carreras con el panel.
- **D**: D10 · **Severidad/clase**: alta / A
- **Evidencia**: `app/services/conversations.py:45-49,70-72,217-240,266-278,290-322,324-355`; `app/chat/state.py:229-286`; `app/chat/nodes/closure_gate.py:192-201`; `app/chat/nodes/handoff.py:150-155`; `app/chat/nodes/emergency.py:133-138`.
- **Impacto operativo**: transiciones ilegales pasan y no dejan rastro; actualizaciones perdidas entre panel y bot.
- **Dependencias**: P-01, T-01, H-24.
- **Verificación**: código · `dato local` (1 `human→closed` sin auditoría) · `prod?`.
- **Propuesta**: una sola puerta de escritura para todos los consumidores (D10), con lock, versión y auditoría.

#### H-23 — La matriz de transiciones tiene huecos y la elegibilidad de responsables diverge
- **Descripción**: legales hoy: `BOT→HUMAN`, `HUMAN→BOT`, `HUMAN→CLOSED`, `CLOSED→BOT`; rechazan con 409 `BOT→BOT`, `BOT→CLOSED`, `HUMAN→HUMAN`, `CLOSED→HUMAN`, `CLOSED→CLOSED`; estado desconocido da 422. `BOT→HUMAN` auto-asigna responsable al actor y permite a un admin, mientras el dominio de conversaciones solo considera elegible al operador; `HUMAN→BOT` limpia el responsable solo si el actor es el dueño.
- **D**: D10 · **Severidad/clase**: media / A
- **Evidencia**: `app/services/conversations.py:45-49,75-108`; `app/panel/api/routes/conversations.py:319-327`; `agent/registry.py:4361-4380,4756-4757`.
- **Impacto operativo**: asignaciones que el dominio considera inválidas; la UI ofrece acciones que el backend rechaza.
- **Dependencias**: P-01, P-02 (elegibilidad de responsables de conversación), P-04.
- **Verificación**: código.
- **Propuesta**: matriz explícita y condiciones por consumidor; una sola definición de elegibilidad.

#### H-24 — Reabrir `CLOSED→BOT` deja `closed_at` obsoleto
- **Descripción**: `set_conversation_state` fija `closed_at` al cerrar pero no lo limpia al reabrir; un re-cierre sobreescribe `closed_at` y agrega otro memo.
- **D**: D10 · **Severidad/clase**: media / A
- **Evidencia**: `app/chat/state.py:229-286`; `app/services/tukulpan.py:833-886`.
- **Impacto operativo**: `closed_at` no es confiable para métricas ni para historial.
- **Dependencias**: P-01.
- **Verificación**: código.
- **Propuesta**: limpiar `closed_at` en la reapertura explícita y auditar la transición.

#### H-25 — El cierre de conversación no verifica compromisos abiertos
- **Descripción**: cerrar no revisa casos abiertos, visitas futuras ni compromisos; no cierra ni reabre casos ni visitas; retiene el responsable; no notifica ni dispara automatizaciones.
- **D**: D10 · **Severidad/clase**: media / A
- **Evidencia**: `app/chat/state.py:229-286`; `app/chat/nodes/closure_gate.py:192-201`.
- **Impacto operativo**: se cierran conversaciones con trabajo pendiente (dato local: 4 de 5 cerradas tienen caso abierto).
- **Dependencias**: P-01, P-02.
- **Verificación**: código · `dato local` · `prod?`.
- **Propuesta**: decidir la política (advertir, bloquear o permitir) — D10 aprobó no modificar casos ni visitas automáticamente.

#### H-26 — Handoff a humano sin responsable ni notificación
- **Descripción**: `handoff` pasa a `HUMAN`, escala el caso, registra actividad y auditoría y responde, pero no asigna responsable ni notifica; una conversación `HUMAN` sin responsable queda visible para cualquier operador. Dato local: 14 conversaciones `human`, 11 sin responsable.
- **D**: D10 · **Severidad/clase**: alta / A
- **Evidencia**: `app/chat/nodes/handoff.py:150-155`.
- **Impacto operativo**: cola humana sin dueño; mensajes en espera.
- **Dependencias**: P-01, P-02, P-04, B-12.
- **Verificación**: código · `dato local` · `prod?`.
- **Propuesta**: asignar responsable y notificar en el handoff (D10: «los mensajes con atención humana no quedan desatendidos»).

#### H-27 — Un mensaje entrante tras el cierre crea siempre una conversación nueva
- **Descripción**: el inbound posterior a un cierre crea una conversación `BOT` nueva enlazada con `previous_conversation_id` y `previous_context` (resumen + últimos 10 mensajes), sin distinguir intención; no hay unicidad de conversación abierta por cliente; entregas duplicadas del webhook anteriores al upsert de `wamid` pueden crear conversaciones extra.
- **D**: D10 · **Severidad/clase**: media / A
- **Evidencia**: `app/chat/state.py:115-146,153-186`; `app/webhook/ingest.py:688-715`.
- **Impacto operativo**: fragmentación de conversaciones y posible pérdida de contexto.
- **Dependencias**: P-02, H-19.
- **Verificación**: código · `dato local` (0 `previous_conversation_id`) · `prod?`.
- **Propuesta**: definir criterios de reutilización vs conversación nueva y garantizar la unicidad de la conversación abierta.

#### H-28 — El golpe fuerte de emergencia atraviesa el estado y el gate de propiedad
- **Descripción**: un `strong_hit` de emergencia saltea `ownership_gate` y la máquina de estados y puede forzar `HUMAN` desde `CLOSED`.
- **D**: D10 · **Severidad/clase**: alta / E (hipótesis)
- **Evidencia**: `app/chat/ownership_gate.py:22-35`; `app/chat/nodes/emergency.py:133-138`; `app/webhook/ingest.py:929-960`.
- **Impacto operativo**: excepción no documentada a la matriz; comportamiento ante emergencias reales sin definir.
- **Dependencias**: P-01.
- **Verificación**: inferencia (código leído; no se reprodujo un caso).
- **Propuesta**: decidir si la emergencia es una excepción legítima de la matriz (documentada y auditada) o debe encuadrarse en las transiciones legales.

#### H-29 — La política de nuevo ciclo es implícita
- **Descripción**: con el cliente cerrado, una intención comprendida crea o renueva el caso con `force_new` y autorización automática; una intención desconocida marca `possible_new_cycle`.
- **D**: D10 · **Severidad/clase**: media / B
- **Evidencia**: `app/chat/nodes/classify_intent.py` (según auditoría de Bloque 4); flujo de casos/clientes.
- **Impacto operativo**: política operativa no escrita.
- **Dependencias**: P-02.
- **Verificación**: código.
- **Propuesta**: documentar la política vigente; solo cambiarla si P-02 lo resuelve.

#### H-30 — El alta de cliente auto-desarchiva un archivado en el inbound (contradice D11)
- **Descripción**: `get_or_create_customer` busca por teléfono incluyendo archivados, y al encontrarlo archiva→desarchiva automáticamente (auditoría `customer.auto_unarchived`) y lo reutiliza. Lo usa el webhook de entrada. **Tres tests de F2 fijan este comportamiento.**
- **D**: D11 · **Severidad/clase**: alta / A
- **Evidencia**: `app/services/customers.py:381-402`; `app/webhook/ingest.py:676-698`; `tests/integration/test_automatic_flows_f2.py:714-750`; `tests/integration/test_customers.py:446`; `tests/functional/test_customer_consistency_f2.py:661`.
- **Impacto operativo**: la llegada de un mensaje reactiva comercialmente a un cliente archivado, sin autorización humana.
- **Dependencias**: P-03 (procedimiento de atención de mensajes), T-05 (coordinación F2), H-06.
- **Verificación**: código · prueba · `dato local` (0 `auto_unarchived`; 0 archivados).
- **Propuesta**: retirar la desarchivación automática, mantener la identidad del cliente sin reactivarlo y actualizar los tres tests en el mismo commit (T-05).

#### H-31 — Clientes archivados: restricción parcial e incoherente entre operaciones
- **Descripción**: hoy **bloqueadas** en archivados: crear caso manual, reabrir caso o cambiar estado fuera de cerrar, agendar visita, merge hacia un superviviente archivado, responder o reintentar desde el operador. Hoy **permitidas** en archivados: `set_customer_state`, perfil, consentimiento, notas, equipos, memorias, prioridad y evaluación de caso, reprogramar/cancelar/cerrar/bulk-close de visitas, caso de handoff del chatbot, `set_state`/`assign` de conversación, y automatizaciones, `time_triggers`, `followups` y notificaciones sin filtro de archivado.
- **D**: D11 · **Severidad/clase**: alta / A
- **Evidencia**: bloqueos: `app/services/cases.py:455-478,922-926`; `app/services/scheduling.py:495-516`; `agent/registry.py:1399-1400,2552-2553`; `app/services/send.py:180-181`; `app/services/conversations.py:1189`; permitidos: `app/panel/api/routes/clients.py:401-417`; `app/services/time_triggers.py:78-160`; `automation.py`; `notifications.py`; `followup.py:65-180`.
- **Impacto operativo**: un cliente archivado sigue siendo comercial y técnicamente accionable por automatizaciones y por el panel.
- **Dependencias**: P-03, P-05, B-13, T-05.
- **Verificación**: código · `prod?`.
- **Propuesta**: catálogo único de operaciones permitidas/restringidas en archivados, aplicado en el dominio, y filtro de archivados en automatizaciones y notificaciones.

#### H-32 — Archivar sin advertencia de API, archivo con trabajo abierto y borde del merge
- **Descripción**: `archive`/`unarchive` son idempotentes, con lock y auditoría, pero la API no bloquea ni advierte; la UI muestra contadores de casos abiertos y visitas futuras solo en el diálogo; el encadenado de merge resuelve el superviviente sin volver a chequear `archived`; `phone_e164` es único pero `email` no, la búsqueda excluye archivados por defecto mientras `get_or_create_customer` los incluye; el modelo no tiene versión optimista, índice ni restricción de `archived` (el eje archivado es independiente de `CustomerState`; el merge deja lápidas vía `merged_into`).
- **D**: D11 · **Severidad/clase**: media / A (con deuda D)
- **Evidencia**: `app/panel/api/routes/clients.py:500-510`; `app/services/customers.py:1542,1562,1497,359,381-389`; `app/panel/api/serializers.py`; `web/src/components/pages/ClientFicha.tsx:1297-1303`; `app/models.py:65-73,254,256,290,291`; `db/migrations/033_*`, `038_*`.
- **Impacto operativo**: se archiva con compromisos abiertos sin fricción; casos borde de merge y duplicados por email.
- **Dependencias**: P-03, P-06, B-13; las restricciones de BD quedan fuera de alcance sin migración aprobada.
- **Verificación**: código · `inferencia` (merge con superviviente archivado) · `prod?`.
- **Propuesta**: condiciones de bloqueo de archivo en el dominio (si P-03 lo aprueba); advertir por API; re-chequear `archived` en el merge; sin migración.

### Grupo 5 — Frontend y contrato de errores (D13, D14)

#### H-33 — La UI ofrece acciones que el backend rechaza o rutas que fallan por permisos
- **Descripción**: `ConversationThread` muestra «Tomar conversación» en cualquier estado distinto de `human`, incluido `closed`, donde el backend solo permite `CLOSED→BOT`; la composición ignora el estado archivado (el envío falla en el servidor y el reintento proyecta `customer_archived`), la ficha mantiene «Agendar visita» habilitado y las filas de archivados ofrecen «Cambiar estado»; el menú de visitas terminales ofrece reprogramar/cancelar/cerrar (409); `ClientesList` se traga el detalle del error de estado; `AppointmentDetail` usa `fetchUsers()` admin-only para reprogramar (403 al operador); los selectores de responsable muestran «Sin asignar» o «Técnico #id» para históricos sin distinguir eliminado.
- **D**: D13, D10, D11 · **Severidad/clase**: media / A
- **Evidencia**: `web/src/components/pages/ConversationThread.test.tsx:348`; `app/panel/api/routes/conversations.py:319-327`; `web/src/components/pages/ClientFicha.tsx`; `ClientesList.tsx`; `app/panel/api/routes/clients.py:401-417`; `app/services/send.py:180-181`; `web/src/components/pages/AppointmentDetail.tsx:250`.
- **Impacto operativo**: el operador pulsa acciones que siempre fallan y no entiende por qué.
- **Dependencias**: P-12, P-01, P-03, T-13.
- **Verificación**: código · prueba (H-06).
- **Propuesta**: gobernar las acciones disponibles con proyecciones del backend (transiciones legales, estado archivado, elegibilidad); ocultar o deshabilitar con explicación.

#### H-34 — La edición de caso reenvía `status` y `responsible` aunque no cambien
- **Descripción**: `saveCaseEdit` envía siempre `status` y `responsible_id`; las tarjetas en línea envían un solo campo; editar una fila con valor legacy reenvía ese legacy (y el `<select>` nativo puede caer en la primera opción si el valor no está en la lista).
- **D**: D13, D1, D2, D3 · **Severidad/clase**: media / A
- **Evidencia**: `web/src/components/pages/ClientFicha.tsx` (`saveCaseEdit`, según auditoría de Bloque 5); `app/services/cases.py:952-957,965-968`.
- **Impacto operativo**: puede pisarse un estado heredado o perder el histórico que D1/D2/D3 mandan conservar.
- **Dependencias**: P-13, T-01, P-12.
- **Verificación**: código.
- **Propuesta**: enviar solo los campos modificados; incluir el valor histórico actual como opción etiquetada.

#### H-35 — Superficie de errores, frescura y doble envío en el frontend
- **Descripción**: `api.ts` no parsea la lista Pydantic del 422 (las páginas renderizan el JSON crudo); no hay timeout, `AbortController`, reintento automático de HTTP ni manejo de 429; un 401 a mitad de sesión se maneja página por página; `useAsyncData` solo recarga en montaje, `refreshKey` y reintento (sin foco ni visibilidad); el realtime solo cubre conversaciones, sin invalidación cruzada; falta guardia de envío en curso en `UserManagement` (crear), `ClientesList` (restaurar), `Settings` (guardar), `AutomationRecipes` y la composición de `ConversationThread`.
- **D**: D13 · **Severidad/clase**: media / A (con deuda D)
- **Evidencia**: `web/src/api.ts`; `web/src/hooks/useAsyncData.ts`; `web/src/realtime.ts`; páginas que usan `error.detail`; inventario de acciones sin guardia según auditoría de Bloque 5.
- **Impacto operativo**: errores ilegibles, pantallas desactualizadas después de mutar, envíos duplicados.
- **Dependencias**: P-11, P-12, T-09, H-36.
- **Verificación**: código.
- **Propuesta**: parsear 422 y 429 en `api.ts`; guardia de envío en curso; invalidación tras mutación según la estrategia técnica T-09; timeout y reintento definidos por la política P-11.

#### H-36 — No hay contrato homogéneo de errores y conviven 500 operativos
- **Descripción**: no existe handler global ni envelope (solo `SessionMiddleware` y routers); los mapeos por ruta son heterogéneos: `CaseValidationError` se captura al crear (400/404) pero no en update/evaluación/archivo; `_reject` de conversaciones devuelve `HTTPException` con string (409/403) sin código; `RetryRejectedError` mapea códigos a 409/422/502; `InvalidStateTransition` da 400 string; `UserDeleteBlocked`/`IntegrityError` dan 409 string; `bulk-close` responde 200 con strings de error por fila. **500 disparables por el usuario**: update de caso con `responsible` inválido o sobredimensionado, replay sobre un caso inexistente, book/reschedule con técnico inexistente, `PUT` de horario con técnico inexistente, `GET` de disponibilidad con mezcla naive/aware. Un fallo de commit en `get_db` responde 500 con «request commit outcome is uncertain». El login responde HTML (redirect) o JSON 401/403 según camino. Superficie de compatibilidad actual amplia: ~30 códigos `{code,message}` + strings planos + 422 lista + strings de `bulk-close`; sin `X-Request-ID` ni correlación.
- **D**: D14 · **Severidad/clase**: alta / A
- **Evidencia**: `app/main.py:101-136`; `app/services/cases.py:49,810-875`; `app/services/conversations.py:54,320,324,951`; `app/panel/api/routes/users.py:266-275`; `app/panel/api/routes/appointments.py` (bulk-close); `app/panel/api/routes/auth.py:75-84`; inventario de códigos estructurados de la auditoría de Bloque 5.
- **Impacto operativo**: los clientes no pueden ramificar por código; errores de validación se ven como caídas; `bulk-close` informa éxito parcial con 200.
- **Dependencias**: P-11, T-07, B-14, H-01, H-09, H-11.
- **Verificación**: código · `dato local` (logs locales no representativos: drift de esquema) · `prod?`.
- **Propuesta**: handler central de errores de dominio → HTTP estructurado, aditivo sobre los contratos actuales; mapear FK inexistente a 404/422 en lugar de 500; definir el contrato de `bulk-close`.

#### H-37 — Consumidores no recuperables: el asistente colapsa los códigos de error
- **Descripción**: `execute_tool` devuelve `{tool, status:'error', read_only, error, evidence}` y un `str(exc)` genérico; los nodos del asistente colapsan todo a «Tool execution failed…» perdiendo código y estructura; el código de reintento de mensajes se pierde en el resultado de error; el chatbot de reserva maneja `Unavailable`/`Conflict` pero no `UnlinkedAppointment` ni la zona local; la cancelación en `manage` no está guardada.
- **D**: D14, D10 · **Severidad/clase**: media / A
- **Evidencia**: `agent/registry.py` (`execute_tool`, `4860-5155`); nodos de chat; `app/chat/nodes/booking.py`; `manage.py`.
- **Impacto operativo**: el consumidor automático no puede distinguir reversible de irreversible; reintentos injustificados o silencios.
- **Dependencias**: P-11, T-07, H-36.
- **Verificación**: código.
- **Propuesta**: propagar código y clasificación de recuperabilidad en el borde del asistente, reutilizando el contrato P-11.

#### H-38 — Exposición de información y falta de trazabilidad
- **Descripción**: el 422 por defecto de FastAPI incluye `input` (posible eco de contraseña); varias rutas devuelven `str(exc)` de `ValueError` o de errores de dominio; los strings de error del proveedor se persisten y se serializan a los administradores; no hay middleware de request-id ni correlación; un fallo de commit en `get_db` se registra sin stack; el 500 no filtra stack ni SQL; MCP sanea la excepción genérica; el login evita el oráculo de existencia (pero el mensaje de bloqueo distingue).
- **D**: D14 · **Severidad/clase**: media / E (con evidencia de código)
- **Evidencia**: `app/main.py:101-136`; construcción de errores por ruta según auditoría de Bloque 5.
- **Impacto operativo**: posible fuga de datos sensibles en respuestas de error y logs sin correlación.
- **Dependencias**: P-11, T-08.
- **Verificación**: código.
- **Propuesta**: sanitizar `input` y `str(exc)`; añadir correlación por request sin introducir nuevos servicios de observabilidad; registrar stack en el fallo de commit.

#### H-39 — Sin cobertura de pruebas para las reglas de frontend
- **Descripción**: hay Vitest por página/shared/primitives/hooks, 5 specs de Playwright (layout, navegación, ficha, conversaciones cerradas, móvil) y stories de Storybook, pero **ninguno** cubre validaciones de mutación, doble envío, 422 lista ni 429.
- **D**: D13, D14 · **Severidad/clase**: media / D
- **Evidencia**: inventario de pruebas de frontend de la auditoría de Bloque 5.
- **Impacto operativo**: las regresiones de UI que F3 introduce no quedan atrapadas.
- **Dependencias**: T-12, P-12.
- **Verificación**: código.
- **Propuesta**: agregar cobertura en las unidades que toquen UI, dentro del gate `npm ci → npm run build → npm test`.

### 3.1 Mapa de consolidación (hallazgos crudos → maestros)

| Maestro | Hallazgos crudos y solapamientos | Causa raíz común |
| --- | --- | --- |
| H-01 | BF-01, BF-03, BF-04, BF-06 | válido en el dominio, no aplicado en escritura |
| H-02 | BF-02, BF-72 | catálogo duplicado UI ↔ dominio |
| H-03 | BF-07, BF-08, BF-09, BF-73 | vocabulario de prioridad no es fuente única |
| H-04 | BF-10, BF-11, BF-12, BF-74 | validador de monto puenteado |
| H-05 | BF-13, BF-14, BF-15, BF-16, BF-17 | puerta de entrada de IA sin validación |
| H-06 | BF-05 + pines en BF-24, BF-32, BF-65, BF-78 | tests congelan el comportamiento previo |
| H-07 | BF-21 | elegibilidad de destino ausente en la escritura |
| H-08 | BF-22 | proyección de usuarios sin elegibilidad |
| H-09 | BF-24, BF-25 | técnico sin validar en book/reschedule |
| H-10 | BF-26, BF-29, BF-30 | desactivación sin efecto sobre lo existente |
| H-11 | BF-27, BF-28, BF-31 | identidad no validada en horarios/disponibilidad |
| H-12 | BF-32, BF-33, BF-38 | borrado destructivo de atribución |
| H-13 | BF-23, BF-37 | consecuencias invisibles al operador |
| H-14 | BF-34, BF-35, BF-36 | concurrencia y autorización en el borde |
| H-15 | BF-39, BF-40, BF-41, BF-77 | validación temporal no centralizada |
| H-16 | BF-43, BF-44, BF-45 | zona y reglas de anticipación dispersas |
| H-17 | BF-42, BF-46 | sin política de retrospectivo ni de vencidas |
| H-18 | BF-47, BF-48, BF-50, BF-51, BF-54, BF-82 | cobertura de idempotencia acotada |
| H-19 | BF-52 | chatbot sin identidad de operación |
| H-20 | BF-53 | atomicidad incompleta en flujos asíncronos |
| H-21 | BF-49, BF-55, BF-18, BF-19, BF-20 | mecanismos existentes reutilizables (evidencia positiva) |
| H-22 | BF-56, BF-63 | nodos escriben fuera del dominio |
| H-23 | BF-57 | matriz y elegibilidad divergentes |
| H-24 | BF-58 | `closed_at` no se limpia al reabrir |
| H-25 | BF-59 | cierre sin verificación de compromisos |
| H-26 | BF-60 | cola humana sin dueño |
| H-27 | BF-61 | continuidad de conversación no definida |
| H-28 | BF-62 | excepción de emergencia no documentada |
| H-29 | BF-64 | política de nuevo ciclo implícita |
| H-30 | BF-65 | contradicción directa con D11 (auto-unarchive) |
| H-31 | BF-66, BF-67 | catálogo de archivados incoherente |
| H-32 | BF-68, BF-69, BF-70, BF-71 | archivo sin fricción y borde de merge |
| H-33 | BF-76, BF-78, BF-79 | UI ofrece acciones ilegales |
| H-34 | BF-75 | edición parcial no cumplida |
| H-35 | BF-80, BF-81, BF-83 | superficie de error/frescura/doble envío |
| H-36 | BF-84, BF-85, BF-86, BF-89 | sin contrato de errores homogéneo |
| H-37 | BF-87 | consumidores no recuperables |
| H-38 | BF-88 | exposición y trazabilidad |
| H-39 | BF-90 | cobertura frontend ausente |

Fusiones registradas por la consolidación (evitan duplicación): BF-03+BF-07+BF-10 (un solo camino de escritura), BF-22→BF-76 (selectores), BF-25+BF-76 (inactivos en listados), BF-24+BF-28+BF-86 (500 por FK inexistente), BF-39+BF-40+BF-77 (temporalidad), BF-78→BF-57 (la UI de una transición ilegal), BF-75+BF-01 (reenvío de legacy), BF-65..68+BF-79 (clúster archivados), BS-06+BS-08+BF-23+BF-37+BF-68 (mecanismo único de advertencia), BF-54→BS-10 (toggle-active), BF-82→BF-51 (`request_id`), BF-35+BF-87 (borde del asistente), y un único bloqueo de acceso a producción repetido en los cinco bloques.

### 3.2 Evidencia local utilizada (agregados · **NO es producción**)

Base docker local `infra-db-1`, esquema **086** (migración 090 ausente), snapshot variable; logs `infra-api-1` con drift de esquema. **Nada de esto representa producción.**

| Ámbito | Agregado | Fuente de decisión |
| --- | --- | --- |
| `cases` | 23 filas (2026-09-12…2026-11-06); status: escalado 14, abierto 8, cerrado 1, **0 NULL, 0 legacy**; priority: media 11, alta 5, baja 3, **normal 2**, NULL 1, urgente 1; amount: null 10, cero 0, negativos 0, decimales 0, min 10 000, max 80 000; service: null 1, largo máximo 25 | B-01, B-02, B-03, B-04 |
| `users` | 8: admin 2 activos, operador 1 activo, técnico 4 activos + 1 inactivo | B-05, B-06 |
| `cases.responsible_id` | 15 sin responsable; 8 asignados → 1 abierto a admin activo, **7 abiertos a un técnico inactivo**; 0 huérfanos | B-05 |
| `appointments` | 23, todas pasadas (0 futuras); 12 de técnico inactivo (1 booked vencida, 11 completed), 11 activo; 0 no-técnicos, 0 huérfanos; zona: 22 `America/Santiago` + 1 `America/Buenos_Aires`; 0 desajustes `local_start`/`starts_at`; 1 `starts_at < created_at`; 1 `rescheduled` (0 repetidas); 0 futuras | B-06, B-10 |
| Horarios / disponibilidad | 12 filas semanales (6 técnico activo, 6 inactivo) y 54 de disponibilidad (29 activas, 25 inactivas), todas pasadas; 1 técnico inactivo conserva 6 + 25 | B-07 |
| Referencias a usuarios | cases 8, appointments 23, conversations 4, panel_notifications 4, panel_sessions 17, internal_chat_threads 107, projects 3, project_files 3, memories 2, settings.updated_by 8, schedule 12, availability 54, messages 0; `audit_log` 819 con 42 actores que no son usuarios actuales | B-08 |
| Duplicados / reintentos | 0 casos duplicados; 0 visitas duplicadas; `domain_events` 66 (todas `pending`, 66 claves únicas); `notification_operations` 10 (claves únicas, 4 enviadas, 6 `permanently_failed`); `messages` 181 (156 procesados, 25 fallidos, `wamid` 70 únicos, 0 duplicados, **`request_id` todos NULL**, sin metadata F1); `audit_log` 819 (0 con metadata `after.request`) | B-11 |
| Conversaciones | 26: bot 7 (0 responsable), human 14 (11 sin responsable, 1 admin activo, 2 técnico inactivo), closed 5 (4 sin responsable); `closed_at` 5/5; 0 mensajes posteriores a `closed_at`; **4 de 5 cerradas con caso abierto**; 0 visitas futuras; 0 `previous_conversation_id`; transiciones auditadas bot→human 8, human→closed 4, human→bot 4; `state_rejected` 9; **1 `closed` sin auditoría `human→closed`** | B-12 |
| Clientes | 26; `archived_at` **0**; estados: nuevo 12, contactado 2, pendiente 2, agendado 4, en_evaluacion 1, finalizado 2, cancelado 1, postventa 2; teléfono único 26/26; 1 grupo de email duplicado (2 filas); `merged_into` 0; 22 con casos abiertos; auditoría: archived 3, unarchived 2, merged 2, auto_created 11, **`auto_unarchived` 0**; discrepancia auditoría vs flags = réplica demo/seed (limitación, no inconsistencia de producción) | B-13 |
| Logs API local | 274 706 líneas; 200:8495, 201:25, 401:487, 404:11, **500:855**, dominados por drift de esquema (`ProgrammingError` 1364: `cases.evaluation_started_at`, `panel_notifications.event`, `cases.origin_case_id`, `cases.simulated`, `panel_sessions`) → **ruido de entorno, no hallazgo** | B-14 (se descarta local) |

---

## 4. Inventario de subdecisiones de producto (P)

> **Ninguna recomendación de esta sección está aprobada.** Son propuestas fundamentadas para decisión del owner. Las 13 decisiones P son las únicas que requieren intervención humana; todas dependen de evidencia bloqueada (sección 6), que se obtiene con las consultas de la sección 9.

### P-01 — Matriz definitiva de transiciones de conversación y política de reapertura
- **Relacionadas**: D10 · BS-11 · H-22, H-23, H-24, H-28
- **Problema que resuelve**: la matriz existe en el dominio pero los nodos del bot la esquivan, la reapertura deja `closed_at` obsoleto, la excepción de emergencia no está documentada y `assign` no valida estado.
- **Comportamiento actual**: legales `BOT→HUMAN`, `HUMAN→BOT`, `HUMAN→CLOSED`, `CLOSED→BOT`; 409 en el resto; `closure_gate`/`handoff`/`emergency` escriben directo sin lock, versión ni auditoría; `CLOSED→BOT` no limpia `closed_at`; `emergency strong-hit` fuerza `HUMAN` desde `CLOSED`; `assign` permite asignar en `CLOSED`.
- **Alternativas**: **A)** mantener la matriz, cerrar la puerta única de escritura (todos los consumidores por el dominio), limpiar `closed_at` en la reapertura, rechazar `assign` en `CLOSED` salvo reapertura explícita y documentar o encuadrar la emergencia. **B)** ampliar la matriz (p. ej. `BOT→CLOSED`) y documentar excepciones. **C)** dejar la matriz y solo bloquear los nodos.
- **Ventajas / desventajas**: A — superficie mínima, sin nuevos estados ni permisos (D10), conserva los contratos; solo cambia el test que fija la UI ilegal. B — más expresividad pero abre transiciones no aprobadas y toca más consumidores. C — no resuelve `closed_at` ni la auditoría.
- **Recomendación**: **A**.
- **Consecuencias operativas**: el operador solo ve acciones legales; toda transición queda auditada con lock y versión; panel y bot convergen; una emergencia queda trazada.
- **Dependencias**: P-02, T-01, T-11, T-12, B-12 (Q-12).
- **Evidencia necesaria**: Q-12 (historial real de transiciones, transiciones de nodos sin auditoría, cierres con caso abierto) y Q-15.

### P-02 — Continuidad de conversación y atención humana
- **Relacionadas**: D10 · BS-11 · H-25, H-26, H-27, H-29
- **Problema que resuelve**: tras un cierre, todo mensaje entrante crea una conversación nueva; el handoff a `HUMAN` no asigna responsable ni notifica y la cola humana queda sin dueño; el cierre no considera compromisos abiertos; el nuevo ciclo se decide implícitamente.
- **Comportamiento actual**: nueva conversación `BOT` con `previous_conversation_id` y `previous_context` (resumen + últimos 10 mensajes), sin distinción de intención ni unicidad de conversación abierta por cliente; `handoff` a `HUMAN` sin responsable ni notificación (local: 11 de 14 `human` sin responsable); cerrar no revisa casos ni visitas; `force_new` automático con intención comprendida.
- **Alternativas**: **A)** garantizar una sola conversación abierta por cliente, asignar responsable y notificar en el handoff, advertir (no bloquear) al cerrar con compromisos abiertos y documentar la política de nuevo ciclo tal cual. **B)** reutilizar la última conversación cerrada si es reciente (ventana por definir). **C)** dejar la creación siempre nueva y solo notificar el handoff.
- **Ventajas / desventajas**: A — elimina la cola sin dueño y la fragmentación sin migración; B — exige ventana y heurística de intención, con riesgo de mezclar ciclos; C — no cumple D10 («los mensajes con atención humana no quedan desatendidos»).
- **Recomendación**: **A**, sin cambiar la política de nuevo ciclo.
- **Consecuencias operativas**: todo handoff tiene dueño; el trabajo abierto no se abre en hilos paralelos; cerrar con casos abiertos sigue permitido pero explícito.
- **Dependencias**: P-01, P-04, T-11, B-12 (Q-12).
- **Evidencia necesaria**: Q-12 (conversaciones cerradas con caso abierto o visitas futuras, handoffs sin responsable, duplicados por entrega repetida).

### P-03 — Política de clientes archivados
- **Relacionadas**: D11 · BS-12, BS-13 · H-30, H-31, H-32, H-13
- **Problema que resuelve**: el catálogo de operaciones permitidas y restringidas es parcial e incoherente; el inbound auto-desarchiva (contradice D11); archivar no bloquea ni advierte por API; automatizaciones y notificaciones ignoran el archivado; no hay procedimiento de atención para un archivado que escribe; la reactivación no tiene condiciones.
- **Comportamiento actual**: **bloqueados**: crear caso manual, reabrir caso o cambiar estado fuera de cerrar, agendar, merge hacia archivado superviviente, responder o reintentar desde el operador. **Permitidos**: `set_customer_state`, perfil/consentimiento/notas/equipos/memorias, prioridad y evaluación de caso, reprogramar/cancelar/cerrar/bulk-close de visitas, caso de handoff del chatbot, `set_state`/`assign` de conversación, automatizaciones, `time_triggers`, `followups` y notificaciones. **Extra**: `get_or_create_customer` desarchiva en inbound; archivar con trabajo abierto se permite; la API no advierte.
- **Alternativas**: **A)** catálogo explícito en dos listas (restringidas / permitidas administrativas) aplicado en dominio, advertencia de archivo por API, archivo permitido con trabajo abierto, filtro de automatizaciones y notificaciones por archivado, y atención del entrante por derivación a humano **sin reactivar**. **B)** bloquear también el archivo con trabajo abierto (409) previa advertencia. **C)** mantener todo permitido y solo retirar el auto-unarchive.
- **Ventajas / desventajas**: A — coherente con D11 (consultas, historial y administración legítimos permitidos; compromisos previos conservados), sin migración; B — protege el archivo pero exige definir «trabajo abierto» y puede impedir archivar clientes con historia; C — no cumple D11.
- **Recomendación**: **A**, con retiro del auto-unarchive coordinado con F2 (T-05).
- **Consecuencias operativas**: un archivado deja de ser accionable comercial y técnicamente; el mensaje entrante se atiende sin reactivar; archivar sigue reversible y trazable; cambian tres tests de F2.
- **Dependencias**: T-05, P-05, P-01, T-12, B-13 (Q-13).
- **Evidencia necesaria**: Q-13 (cuántos archivados hay, con casos abiertos o visitas futuras, frecuencia de `auto_unarchived`, volumen de entrantes a archivados, emails duplicados).

### P-04 — Catálogo de elegibilidad de destino (responsable de caso, técnico habilitado, configuración de horarios)
- **Relacionadas**: D4, D5, D6 · BS-05, BS-06, BS-07 · H-07, H-08, H-09, H-10, H-11
- **Problema que resuelve**: las políticas aprobadas nombran «rol elegible», «rol técnico» y «técnico elegible» sin fijar el catálogo por dominio ni la definición exacta de técnico habilitado, quién puede configurar horarios y si un técnico sin configuración es agendable.
- **Comportamiento actual**: `ASSIGNABLE_ROLES_BY_DOMAIN` — cases `{admin, operador, tecnico}`, conversations `{operador}`; el rol se fija solo al crear (no hay endpoint de cambio de rol); `User.active` booleano, sin multirol ni permisos; horarios y disponibilidad no validan identidad; un técnico sin filas de disponibilidad es agendable.
- **Alternativas**: **A)** cases `{admin, operador, tecnico}`; técnico habilitado = rol `TECNICO` + activo; edición de horarios solo técnico existente y activo (lectura histórica permitida); técnico sin configuración documentado como agendable (statu quo). **B)** cases `{admin, operador}` (técnico fuera). **C)** flags o multirol nuevos.
- **Ventajas / desventajas**: A — reutiliza los helpers y la regla del asistente, sin modelo nuevo; B — cambia la regla vigente y deja casos técnicos sin responsable natural; C — ampliación de modelo no autorizada (exigiría migración).
- **Recomendación**: **A**; y decidir explícitamente si el técnico sin configuración sigue siendo agendable (alternativa a evaluar con Q-07).
- **Consecuencias operativas**: el panel ofrece solo destinos elegibles; los históricos quedan legibles y cancelables o cerrables; la desactivación no reasigna.
- **Dependencias**: T-01, T-13, P-05, B-05, B-06, B-07 (Q-05, Q-06, Q-07).
- **Evidencia necesaria**: Q-05, Q-06, Q-07.

### P-05 — Mecanismo de advertencia de consecuencias (transversal)
- **Relacionadas**: D4, D5, D6, D11, D12 · BS-06, BS-08 · H-10, H-13, H-32
- **Problema que resuelve**: desactivar, eliminar, archivar o cambiar el rol de un usuario o archivar un cliente puede romper compromisos vigentes y el operador no lo ve; hoy la advertencia está repartida (contadores en la ficha de cliente, nada en usuarios).
- **Comportamiento actual**: `toggle-active` sin advertencia; `delete` bloquea solo visitas `BOOKED`; la UI de usuario no muestra consecuencias; el archivo muestra contadores solo en el diálogo.
- **Alternativas**: **A)** advertencia única por API (proyección de compromisos afectados: usuario → casos abiertos, visitas futuras, conversaciones activas; cliente → casos abiertos, visitas futuras, conversaciones `HUMAN`) que la UI muestra antes de confirmar. **B)** bloquear la acción cuando hay compromisos. **C)** confirmación con texto estático.
- **Ventajas / desventajas**: A — informa sin impedir, coherente con D4/D5/D11/D12 (advertir, nunca reasignar ni cancelar); B — bloquea operaciones legítimas y exige excepciones; C — no cuantifica.
- **Recomendación**: **A**, reutilizando consultas existentes, sin permisos nuevos.
- **Consecuencias operativas**: una sola superficie de advertencia para los cuatro flujos; la decisión sigue siendo humana.
- **Dependencias**: P-04, P-06, P-03, B-05, B-08 (Q-05, Q-06, Q-08, Q-13).
- **Evidencia necesaria**: exposición real de compromisos (Q-05, Q-06, Q-08, Q-13).

### P-06 — Catálogo de referencias que bloquean la eliminación de un usuario
- **Relacionadas**: D12 · BS-08 · H-12, H-14
- **Problema que resuelve**: `delete_user` hace hard-delete y nulea 11 columnas de atribución (con 4 cascadas) y solo bloquea visitas `BOOKED`; D12 aprueba conservar atribución y eliminar solo sin referencias relevantes, pero no está definido qué referencia es relevante ni qué pasa con las auxiliares.
- **Comportamiento actual**: 20 columnas referencian `users` (4 `CASCADE`); atribuciones en texto (`audit_log.actor`, `cases.evaluation_started_by`/`ack_by`, `appointment_history.actor`, `customer_notes.author`, `automation_rules.created_by`, `internal_chat_messages.author`, …); sin locks ordenados en el borrado; sesiones de panel no revocadas; `execute_tool` sin chequeo `actor.active`.
- **Alternativas**: **A)** catálogo en tres niveles — (1) operativo bloquea (casos, visitas, conversaciones, notificaciones internas), (2) histórico se conserva por atribución en texto y no impide, (3) auxiliar se borra con el usuario (sesiones, preferencias, códigos MCP) — exigiendo desactivación cuando hay referencias bloqueantes. **B)** prohibir siempre el hard-delete (solo desactivación). **C)** mantener el nuleo y advertir.
- **Ventajas / desventajas**: A — respeta D12 y conserva la opción de borrar usuarios sin historia; exige decidir los tres niveles; B — impide borrar un usuario creado por error; C — contradice D12.
- **Recomendación**: **A**, con desactivación como vía habitual y 409 con el listado de referencias cuando bloquee; el comportamiento frente a sesiones y ejecuciones activas se decide con B-09.
- **Consecuencias operativas**: no se pierde atribución histórica; si se permite el nuleo, la agenda debe dejar de usar `INNER JOIN` sobre el técnico para no ocultar visitas.
- **Dependencias**: P-05, T-11, B-08, B-09 (Q-08, Q-09).
- **Evidencia necesaria**: Q-08 (conteo real por columna y usuario candidato), Q-09.

### P-07 — Contrato de monto del caso
- **Relacionadas**: D3 · BS-03 · H-04
- **Problema que resuelve**: D3 fijó entero CLP ≥ 0, cero válido, sin redondeo y históricos conservados; falta fijar la semántica `null` vs `0`, confirmar que no hay operaciones legítimas con negativos y fijar el límite máximo.
- **Comportamiento actual**: `null` y `0` ya se distinguen aguas abajo; el validador existe solo al crear; la UI admite decimales; local: 10 nulos, 0 ceros, 0 negativos, 0 decimales.
- **Alternativas**: **A)** `null` = sin monto definido y `0` = cero explícito, ambos válidos; negativos rechazados con 422; máximo 2^53-1. **B)** normalizar nulos a 0. **C)** admitir negativos como notas de crédito o devoluciones.
- **Ventajas / desventajas**: A — conserva el significado y no migra datos; B — elimina ambigüedad destruyendo información; C — agrega semántica contable no aprobada.
- **Recomendación**: **A**.
- **Consecuencias operativas**: la ficha rechaza negativos y decimales antes de enviar; el panel nunca redondea; históricos intactos.
- **Dependencias**: T-01, T-12, B-03 (Q-03).
- **Evidencia necesaria**: Q-03.

### P-08 — Fallback de la clasificación IA y política de `service`
- **Relacionadas**: D9, D3 · BS-04 · H-05
- **Problema que resuelve**: D9 aprobó validar la salida del LLM, conservar el último valor válido, aplicar fallback en casos nuevos y auditar el descarte sin reducir prioridad; falta el valor de fallback por campo, la política de `service` (texto libre `String(100)`, sin lista blanca) y si el prompt se alinea al catálogo completo.
- **Comportamiento actual**: `_store_classification` escribe crudo y sobrescribe con `None`; el prompt anuncia 3 estados y 3 prioridades frente a 8 y 4 canónicos; el fallback solo cubre JSON inválido o excepción.
- **Alternativas**: **A)** fallback por campo — `status` → `abierto`, prioridad → vacío, `service` → nulo si excede 100 o no es válido — conservando el último valor válido cuando el caso ya existe, auditando cada descarte y alineando el prompt al catálogo. **B)** fallback a «unknown» con bandeja de revisión humana. **C)** descartar la clasificación completa si un campo es inválido.
- **Ventajas / desventajas**: A — no rompe el flujo de WhatsApp, no reduce prioridad y deja rastro; B — agrega una bandeja de revisión no aprobada; C — pierde clasificaciones parcialmente válidas.
- **Recomendación**: **A**, sin lista blanca para `service` (no aprobada) pero con límite de longitud y fallback.
- **Consecuencias operativas**: ningún valor inválido del LLM llega al dominio; el descarte es auditable.
- **Dependencias**: T-11, H-01, H-03, B-04 (Q-04).
- **Evidencia necesaria**: Q-04 (longitudes y valores reales de `service`, frecuencia de valores IA inválidos).

### P-09 — Temporalidad: zona operativa, estados reprogramables y reglas de anticipación
- **Relacionadas**: D7 · BS-09 · H-15, H-16, H-17
- **Problema que resuelve**: D7 aprobó validación temporal centralizada, rechazo de fechas pasadas, vista autoritativa en zona consistente, reprogramación de vencidas hacia el futuro, sin automatismos y sin nuevas restricciones de anticipación; falta fijar zona operativa, fuente de tiempo, estados reprogramables, si el chatbot puede reprogramar o cancelar vencidas, la necesidad de registro retrospectivo y si las restricciones actuales del chatbot rigen también en el panel.
- **Comportamiento actual**: ajuste `hours.timezone=America/Santiago` con sesión de BD en `Etc/UTC`, pero cada consumidor manda su zona; el chatbot bloquea reprogramar o cancelar `starts_at <= now` y el panel lo permite; la oferta del bot no rechequea futuro al confirmar; local: 4 vencidas `booked`, 0 futuras, 1 retrospectiva, 22/23 en `America/Santiago`.
- **Alternativas**: **A)** zona operativa única `America/Santiago` con comparación en UTC y `now` inyectable; reprogramables = `BOOKED` (incluidas vencidas hacia el futuro); chatbot alineado al dominio; sin registro retrospectivo; restricciones de anticipación solo en la oferta del chatbot (documentado). **B)** llevar las restricciones de anticipación al dominio. **C)** mantener la zona del consumidor y solo rechazar el pasado.
- **Ventajas / desventajas**: A — implementa D7 literalmente y no agrega restricciones; B — contradice «sin nuevas restricciones de anticipación»; C — mantiene la divergencia.
- **Recomendación**: **A**, con la zona como dato configurable de un solo origen.
- **Consecuencias operativas**: los mismos rechazos en panel y chatbot; la agenda deja de depender de la zona del navegador; históricos intactos.
- **Dependencias**: T-01, H-33, T-12, B-10 (Q-10).
- **Evidencia necesaria**: Q-10.

### P-10 — Alcance de la idempotencia y semántica de operaciones no idempotentes
- **Relacionadas**: D8 · BS-10 · H-18, H-19, H-20, H-21
- **Problema que resuelve**: D8 aprobó idempotencia contextual centralizada reutilizando mecanismos, sin sistema universal; falta el catálogo de operaciones a proteger, la identidad de la operación, qué devuelve un reintento y la semántica de las operaciones que no pueden ser idempotentes (`toggle-active`).
- **Comportamiento actual**: gate solo en `cases.create`, `cases.update`, `appointments.book`, `customers.merge` (lock asesor `panel-op:<actor>:<operation>:<request_id>`, auditoría con metadata `after.request` y digest de argumentos, `request_id_reused` 409); sin claim durable de «en curso» ni de fallo; sin restricción de BD por `request_id`; el resto no recibe `request_id`; el frontend lo inyecta en 7 acciones; el chatbot no tiene `request_id` ni locks; mecanismos propios ya existen (mensajes `request_id`, claves de notificación, `domain_events.dedupe_key`, `automation_execution.execution_key`, aprobaciones de un solo uso, replay de reintentos F1); local: 0 duplicados, 0 metadata `after.request`.
- **Alternativas**: **A)** extender el gate existente a las operaciones con efectos laterales duplicables (reschedule, cancel, close, bulk-close, cierre de técnico, `schedule PUT`, `add_availability`, archivo/ack/evaluación de caso, toggle/delete/PATCH de usuario, perfil/estado/archivo de cliente, reintento de notificación) reutilizando gate y `request_id` del frontend; `toggle-active` como no idempotente con precondición de estado esperado; `bulk-close` con resultado por ítem. **B)** idempotencia universal. **C)** mantener las cuatro actuales y documentar.
- **Ventajas / desventajas**: A — cierra huecos sin infraestructura nueva; B — contradice D8 y amplía superficie; C — deja duplicados posibles.
- **Recomendación**: **A**, con el catálogo cerrado que el owner apruebe según exposición real (Q-11).
- **Consecuencias operativas**: reintentos del navegador no duplican; los conflictos de identidad son estables; el frontend retiene `request_id` por operación.
- **Dependencias**: T-02, T-10, H-35, B-11 (Q-11).
- **Evidencia necesaria**: Q-11.

### P-11 — Contrato de errores: catálogo de códigos, compatibilidad y sanitización
- **Relacionadas**: D14 · BS-14 · H-36, H-37, H-38
- **Problema que resuelve**: D14 aprobó contrato homologado, códigos estables, HTTP coherente, 500 solo inesperado, mensajes contextuales, distinguir recuperables de no recuperables e inciertos y trazabilidad; falta el catálogo definitivo de códigos y su estructura, el mapeo dominio→HTTP, la política de compatibilidad y qué se sanitiza.
- **Comportamiento actual**: sin handler global; `detail` convive en string, `{code,message}` y lista Pydantic con `input`; 500 operativos por FK inexistente, replay y naive/aware; `bulk-close` responde 200 con strings; sin `X-Request-ID`; ~30 códigos estructurados ya en uso.
- **Alternativas**: **A)** `detail: {code, message, contexto}` aditivo conservando strings y códigos existentes; mapa único (validación de valor 422, estado/transición/regla 409, entidad inexistente 404, FK conocida 422/404, 500 solo inesperado); catálogo de códigos nuevos cerrado en T-07; sanitizar `input` y `str(exc)`; `bulk-close` estructurado por ítem; correlación sin nuevos servicios. **B)** migrar todo a un envelope nuevo rompiendo strings y códigos. **C)** solo añadir códigos nuevos sin normalizar status.
- **Ventajas / desventajas**: A — aditivo, conserva a los consumidores actuales y cumple D14; B — rompe consumidores (riesgo de contrato alto); C — deja el mapeo incoherente.
- **Recomendación**: **A**.
- **Consecuencias operativas**: la UI y el asistente ramifican por código; desaparecen los 500 operativos; no se filtran datos sensibles.
- **Dependencias**: T-07, T-08, P-12, H-01, H-09, H-11, B-14 (Q-14).
- **Evidencia necesaria**: Q-14.

### P-12 — Alcance de la alineación de UI
- **Relacionadas**: D13 · BS-15 · H-33, H-34, H-35, H-02, H-08
- **Problema que resuelve**: D13 aprobó el backend como autoridad, ocultar o deshabilitar acciones inválidas, explicar, advertir, edición parcial y no rediseñar el panel; falta el catálogo de pantallas afectadas y su prioridad, los criterios de ocultar/deshabilitar/advertir y si la información se comparte ampliando proyecciones existentes.
- **Comportamiento actual**: catálogos duplicados (4 de 8 estados, prioridad con alias), selectores sin elegibilidad, «Tomar conversación» en `CLOSED`, acciones sobre archivados que fallan, menú de visitas terminales con acciones que dan 409, `fetchUsers` admin-only en `AppointmentDetail`, `saveCaseEdit` reenvía campos no modificados, `api.ts` no parsea la lista del 422, sin 429, sin guardia de envío en curso, sin invalidación cruzada.
- **Alternativas**: **A)** ampliar proyecciones existentes (`/cases`, `/clients`, `/conversations` con opciones válidas, transiciones legales y elegibilidad) y corregir Clientes, Agenda, Conversaciones, Usuarios, Settings y Agentes. **B)** endpoints nuevos por catálogo. **C)** solo corregir errores puntuales.
- **Ventajas / desventajas**: A — sin endpoints nuevos ni rediseño; B — ampliación de API no aprobada; C — perpetúa la duplicación.
- **Recomendación**: **A**; criterio: ocultar lo que nunca es legal en ese estado, deshabilitar con explicación lo legal pero restringido por datos, advertir antes de cambiar estado o archivar.
- **Consecuencias operativas**: el operador ve solo lo que puede hacer; los errores se leen y se recuperan; se mantiene el gate de frontend (`npm run build` con `tsc -b` + `npm test`).
- **Dependencias**: P-11, P-01, P-03, P-04, P-07, P-13, T-09, T-10, T-13, B-15 (Q-15).
- **Evidencia necesaria**: Q-15.

### P-13 — Excepciones legacy de vocabulario (`status` / `priority`)
- **Relacionadas**: D1, D2 · BS-01, BS-02 · H-01, H-03, H-06
- **Problema que resuelve**: D1-B admite excepciones legacy «con necesidad operativa demostrada y aprobación explícita» y D2-B normaliza solo «equivalencias explícitamente autorizadas»; falta decidir si hay excepciones y cuáles, si `normal` se mapea a `media` o se rechaza, si trim/lowercase cuenta como normalización autorizada y qué pasa con `status` NULL en casos nuevos.
- **Comportamiento actual**: 8 estados canónicos y el panel acepta cualquier string (un test fija `en_atencion` 200); 4 prioridades canónicas con datos locales `normal` ×2 y 1 NULL; UI y prompt usan alias en inglés; local: 0 estados legacy, 0 NULL.
- **Alternativas**: **A)** lista de excepciones vacía o mínima (solo lo que la producción demuestre y el owner apruebe), `normal`→`media` si Q-02 lo justifica, trim+lowercase como normalización de forma y no de sinónimos. **B)** aceptar todo alias histórico. **C)** lista amplia predefinida sin demostración.
- **Ventajas / desventajas**: A — cumple la política aprobada y depende de evidencia real; B y C — contradicen D1/D2.
- **Recomendación**: **A**; si Q-01 y Q-02 no muestran legados, la lista queda vacía y `tests/functional/test_api_cases.py:715-738` pasa a esperar 422.
- **Consecuencias operativas**: el panel rechaza estados fuera de catálogo; los históricos se siguen leyendo.
- **Dependencias**: T-06, T-12, H-06, B-01, B-02 (Q-01, Q-02).
- **Evidencia necesaria**: Q-01, Q-02.

---

## 5. Inventario de decisiones técnicas (T)

Resolubles en diseño técnico dentro de las políticas aprobadas, sin ampliar alcance ni tocar infraestructura. No requieren aprobación de producto, salvo la que se indica.

| ID | Decisión técnica | Resuelve | Restricción que la acota |
| --- | --- | --- | --- |
| T-01 | Validación en el dominio como punto único: reutilizar los validadores existentes en `update_case`, `set_case_priority`, `create_manual_case` (service), `scheduling.book/reschedule`, `conversations`, `customers`; validar solo campos provistos; lecturas tolerantes; orden de locks `Customer→Case→User→Appointment`; separar autorización del actor, elegibilidad del destino y regla de negocio | H-01, H-03, H-04, H-07, H-09, H-11, H-22 | Sin migración; sin cambiar reglas aprobadas |
| T-02 | Mecanismo de idempotencia: alcance de la clave `(actor, operación, request_id)`, digest de argumentos, claim durable de «en curso»/fallo, retención, recuperación de resultado incierto | H-18 | D8: reutilizar mecanismos, sin sistema universal ni infraestructura nueva |
| T-03 | Reevaluación al reactivar, revalidación de elegibilidad al confirmar dentro de la transacción y control de concurrencia | H-10, H-11 | Reutilizar locks y versión existentes |
| T-04 | Exclusión de configuraciones no elegibles de la disponibilidad efectiva sin borrarlas (filtro en `open_slots_for_assignment` y `ensure_horizon`) | H-11 | D6: conservar configuraciones |
| T-05 | Coordinación con F2: retiro del `auto_unarchived` en `get_or_create_customer` y actualización de los tres tests que lo fijan, sin tocar el resto del dominio F2 | H-30 | Dependencia explícita con F2 permitida; sin reabrir F2 |
| T-06 | Normalización técnica trim/lowercase de `priority` y forma del rechazo (422 `invalid_case_priority`) | H-03 | D2: solo equivalencias autorizadas |
| T-07 | Estructura del cuerpo de error (`detail: {code, message, …}`), catálogo concreto de códigos y mapa dominio→HTTP; `bulk-close` estructurado | H-36 | D14: aditivo, códigos estables |
| T-08 | Sanitización de `input` en 422 y de `str(exc)` en respuestas; correlación por request sin nuevos servicios de observabilidad | H-38 | D14: trazabilidad sin exponer datos sensibles |
| T-09 | Estrategia de refresco e invalidación de UI (refetch tras mutación, foco/visibilidad, realtime acotado) y guardias de envío en curso | H-35 | D13: intervención mínima |
| T-10 | Inyección y retención de `request_id` en frontend por tipo de operación, rotación tras 409 | H-18, H-35 | D8, D13 |
| T-11 | Auditoría y logging de descartes del clasificador y de rechazos de dominio, sobre los hooks existentes | H-05, H-22, H-36 | Reutilizar auditoría y logging existentes |
| T-12 | Registro y actualización de los pines de compatibilidad (H-06) en el mismo commit que introduce la regla | H-06 | Sin cambiar tests fuera de las decisiones aprobadas |
| T-13 | Proyección de asignables, opciones válidas y transiciones legales: extender payloads existentes en lugar de crear endpoints (**cambio aditivo de contrato — requiere la aprobación de P-12**) | H-02, H-08, H-33 | Sin nuevos endpoints ni versionado de API sin aprobación |

---

## 6. Inventario de decisiones bloqueadas (B)

Dependen de evidencia adicional, en la práctica de **producción** (inaccesible de forma segura: llaves SSH y archivos de entorno de infraestructura bloqueados por política; no se intentó eludir). Cada una se desbloquea con la consulta de solo lectura de la sección 9.

| ID | Evidencia faltante | Desbloquea | Criticidad | ¿Bloquea o condiciona? |
| --- | --- | --- | --- | --- |
| B-01 | Distribución real de `cases.status` incl. legacy y NULL | P-13 (D1) | alta | **bloquea** |
| B-02 | Distribución real de `cases.priority` incl. `normal`, alias en inglés y NULL | P-13 (D2) | alta | **bloquea** |
| B-03 | Distribución de `cases.amount`: nulos, ceros, negativos, decimales, máximo | P-07 (D3) | alta | **bloquea** |
| B-04 | Longitudes y valores reales de `cases.service` y frecuencia de valores IA inválidos | P-08 (D9) | media | **bloquea** (parcial: `service`) |
| B-05 | Usuarios por rol y estado; responsables asignados a inactivos o a roles no elegibles, en casos abiertos | P-04 (D4) | alta | **bloquea** |
| B-06 | Visitas futuras por rol y estado del técnico; visitas próximas de técnicos desactivados | P-04, P-05 (D5) | alta | **bloquea** |
| B-07 | Configuraciones de horario y disponibilidad de usuarios inactivos o no técnicos | T-03, T-04, P-04 (D6) | media | condiciona implementación |
| B-08 | Conteo real de referencias por tabla y por usuario candidato a borrado | P-06 (D12) | alta | **bloquea** |
| B-09 | Evidencia de ejecuciones del asistente que sobrevivan a una desactivación | P-06, H-14 (D12) | media | condiciona (remediación de seguridad) |
| B-10 | Agregados temporales: futuras/vencidas, `starts_at < created_at`, zonas distintas de `America/Santiago`, reprogramaciones repetidas | P-09 (D7) | alta | **bloquea** |
| B-11 | Duplicados y reintentos reales: casos, visitas, claves de idempotencia, `wamid`, metadata `after.request` | P-10 (D8) | media | **bloquea** (catálogo) |
| B-12 | Historia real de transiciones, cierres con trabajo abierto, handoffs sin responsable | P-01, P-02 (D10) | alta | **bloquea** |
| B-13 | Agregados de clientes archivados (locales todos en 0) | P-03 (D11) | alta | **bloquea** |
| B-14 | Telemetría HTTP real y logs de API de producción | P-11 (D14) | media | condiciona |
| B-15 | Uso real de las pantallas del panel | P-12 (D13) | baja | condiciona |

**Resumen**: 11 bloquean la decisión, 4 condicionan la implementación o el despliegue. Los logs locales de API **no** sirven para B-14: sus 855 respuestas 500 son drift de esquema del entorno local.

---

## 7. Mapa de dependencias

### 7.1 Cadenas de evidencia → decisión

| Evidencia (sección 9) | Bloqueo | Decisión que desbloquea | Tipo |
| --- | --- | --- | --- |
| Q-01 | B-01 | P-13 (excepciones `status`) | bloquea |
| Q-02 | B-02 | P-13 (equivalencias `priority`) | bloquea |
| Q-03 | B-03 | P-07 (contrato de monto) | bloquea |
| Q-04 | B-04 | P-08 (`service` y fallback) | bloquea parcial |
| Q-05 | B-05 | P-04 (roles elegibles) | bloquea |
| Q-06 | B-06 | P-04, P-05 (técnico habilitado, advertencia) | bloquea |
| Q-07 | B-07 | P-04, T-03, T-04 (configuraciones de no elegibles) | condiciona |
| Q-08 | B-08 | P-06 (referencias bloqueantes) | bloquea |
| Q-09 | B-09 | P-06, H-14 (ejecuciones tras desactivación) | condiciona |
| Q-10 | B-10 | P-09 (temporalidad) | bloquea |
| Q-11 | B-11 | P-10 (catálogo de idempotencia) | bloquea |
| Q-12 | B-12 | P-01, P-02 (conversaciones) | bloquea |
| Q-13 | B-13 | P-03 (archivados) | bloquea |
| Q-14 | B-14 | P-11 (catálogo de errores) | condiciona |
| Q-15 | B-15 | P-12 (pantallas y prioridades) | condiciona |

### 7.2 Dependencias entre decisiones de producto

```
P-13 ─┐                                        (independiente)
P-07 ─┤                                        (independiente)
P-08 ─┤                                        (independiente)
P-09 ─┤                                        (independiente)
P-10 ─┤                                        (independiente)
P-04 ─┼──► P-05 ────► advertencias transversales
P-06 ─┘
P-01 ─┬──► P-02 (continuidad y atención humana)
      └──► P-03 (ops de conversación en archivados)
P-03 ────► P-05 (advertencia de archivo)
P-11 ────► P-12 (la UI comunica los rechazos del contrato)
P-13, P-07, P-01, P-03, P-04, P-11 ────► P-12 (catálogos que la UI debe mostrar)
```

Reglas del grafo:
- **P-13, P-07, P-08, P-09, P-10, P-04, P-06 y P-01 no tienen predecesores de producto**: cada una se puede aprobar en cuanto llegue su evidencia Q.
- **P-05 depende de P-04, P-06 y P-03**: la advertencia necesita saber qué compromisos son relevantes y qué operaciones se restringen.
- **P-02 y P-03 dependen de P-01**: sin matriz y política de reapertura no hay reglas de continuidad ni de conversación en archivados.
- **P-12 depende de seis decisiones**: la alineación de UI materializa catálogos y rechazos que nacen en P-01, P-03, P-04, P-07, P-11 y P-13. Por eso va al final.
- **P-01 reutiliza D8 (P-10)** para transiciones concurrentes: no bloquea el orden, pero la implementación de P-01 conviene después de T-02.

### 7.3 Correspondencia con las unidades de implementación propuestas (obs 7575)

| Unidad | Contenido | Decisiones | Bloqueada por |
| --- | --- | --- | --- |
| **U1** | Vocabulario de casos + `service`/`priority`/`status`/`amount` | P-13, P-07 | B-01, B-02, B-03 |
| **U2** | Elegibilidad y locks de responsables y técnicos; asignables | P-04, P-05 (usuario) | B-05, B-06; T-13 requiere P-12 |
| **U3** | Transiciones y políticas de estado (conversaciones, archivados, D8) | P-01, P-02, P-03, P-10 | B-12, B-13, B-11 |
| **U4** | Contratos HTTP y frontend | P-11, P-12 | B-14, B-15 (condicionan) |
| **U5** | Clasificación / entrada LLM | P-08 | B-04 |
| **U6** | Verificación transversal (paridad panel/asistente, regresión F1/F2) | todas | — |

---

## 8. Orden recomendado de evaluación

El objetivo es reducir la intervención humana agrupando decisiones en oleadas temáticas y reservando la última para lo que materializa todo lo anterior. **Cinco bloques de revisión** en lugar de trece sesiones.

### Ola 0 — Evidencia (sin intervención humana)
Ejecutar en un **único lote read-only** las consultas Q-01…Q-15 (sección 9), con role de solo lectura o réplica, devolviendo solo agregados. Con ese lote, las 15 decisiones B pasan a estar resueltas o explícitamente descartadas.

### Ola 1 — Vocabulario y datos del caso (2 decisiones)
**P-13** (excepciones legacy de `status`/`priority`) y **P-07** (contrato de monto).
- Motivo: independientes entre sí, de bajo acoplamiento, con evidencia puntual (Q-01…Q-03) y habilita la mayor cantidad de hallazgos (H-01…H-04, H-06).
- Resuelve con ellas: T-01, T-06, T-12 (pines U1).

### Ola 2 — Comportamiento automático (3 decisiones)
**P-08** (fallback de IA), **P-09** (temporalidad), **P-10** (alcance de idempotencia).
- Motivo: independientes entre sí y de la ola 1; comparten evidencia (Q-04, Q-10, Q-11) y son las que más riesgo de sorpresa operativa tienen, conviene decidirlas antes de tocar estado.
- Resuelve con ellas: T-02, T-10, T-11.

### Ola 3 — Personas y compromisos (3 decisiones)
**P-04** (elegibilidad), **P-06** (referencias bloqueantes), y **P-05** (advertencias) inmediatamente después.
- Motivo: P-05 depende de P-04 y P-06; el mismo lote de evidencia (Q-05, Q-06, Q-07, Q-08, Q-09) alimenta las tres.
- Resuelve con ellas: T-03, T-04, T-13.

### Ola 4 — Ciclo de vida y estado (3 decisiones)
**P-01** (matriz y reapertura) → **P-02** (continuidad) → **P-03** (archivados con T-05).
- Motivo: P-02 y P-03 dependen de P-01; P-03 coordina con F2; son las de mayor impacto operativo (H-22…H-32, H-30).
- Con esta ola se cierra la implementación del dominio (D1–D12).

### Ola 5 — Contrato y superficie (2 decisiones)
**P-11** (contrato de errores) → **P-12** (alcance de UI).
- Motivo: el orden ya acordado dominio → D14 → D13 (obs 7602); P-11 depende de todo lo que produce rechazos nuevos y P-12 los comunica.
- Con esta ola se cierra la implementación (D13, D14) y queda listo el gate de regresión U6.

### Por qué este orden reduce intervención humana
- Ocho de las trece decisiones P no tienen predecesores: se pueden aprobar en bloque con la evidencia ya en mano.
- Solo tres sesiones de revisión productiva adicionales (olas 3, 4 y 5) son secuenciales, y en cada una se repite el mismo patrón: evidencia → decisión → unidad técnica.
- Ninguna ola requiere reabrir una política aprobada: cada recomendación cae dentro de D1–D14.

---

## 9. Plan complementario de verificación en producción

**No se ejecutó nada de esto.** Producción no es accesible de forma segura desde este entorno; no se intenta acceder ni eludir. El plan es **solo lectura**, en un **único lote**, devolviendo únicamente **agregados** (sin teléfonos, emails, nombres ni contenido de mensajes).

Antes de ejecutar: confirmar los nombres de tabla y columna contra el esquema de producción (los de este documento provienen de la evidencia de auditoría del esquema local 086) y usar un role de solo lectura o una réplica.

### Q-01 — Distribución de `cases.status`
- **Necesita**: frecuencias por estado, cuántos NULL, cuántos valores fuera de los 8 canónicos.
- **Decide**: P-13 / B-01 (excepciones legacy de `status`).
- **Por qué lo local no basta**: 23 casos, 0 legacy, 0 NULL; producción puede tener años de valores heredados.
- **Consulta**: `SELECT status, COUNT(*) AS n FROM cases GROUP BY status ORDER BY n DESC;` y `SELECT COUNT(*) FILTER (WHERE status IS NULL) AS nulos, COUNT(*) AS total FROM cases;`
- **Criticidad**: alta · **Bloquea** P-13.

### Q-02 — Distribución de `cases.priority`
- **Necesita**: frecuencias por prioridad, cuántos `normal`/alias en inglés, cuántos NULL.
- **Decide**: P-13 / B-02 (equivalencias y normalización de `priority`).
- **Por qué lo local no basta**: 2 `normal` y 1 NULL; no se puede generalizar.
- **Consulta**: `SELECT priority, COUNT(*) AS n FROM cases GROUP BY priority ORDER BY n DESC;`
- **Criticidad**: alta · **Bloquea** P-13.

### Q-03 — Distribución de `cases.amount`
- **Necesita**: nulos, ceros, negativos, decimales, mínimo, máximo, valores sobre 2^53-1.
- **Decide**: P-07 / B-03 (contrato de monto).
- **Por qué lo local no basta**: 10 nulos, 0 ceros, 0 negativos, 0 decimales, máximo 80 000.
- **Consulta**:
  `SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE amount IS NULL) AS nulos, COUNT(*) FILTER (WHERE amount = 0) AS ceros, COUNT(*) FILTER (WHERE amount < 0) AS negativos, COUNT(*) FILTER (WHERE amount <> ROUND(amount)) AS decimales, COUNT(*) FILTER (WHERE amount > 9007199254740991) AS sobre_limite, MIN(amount) AS minimo, MAX(amount) AS maximo FROM cases;`
- **Criticidad**: alta · **Bloquea** P-07.

### Q-04 — `cases.service` y valores de IA
- **Necesita**: largo máximo, vacíos, valores más frecuentes (agregado), y frecuencia de valores de `status`/`priority` que el clasificador haya escrito fuera de catálogo (requiere join con auditoría o fecha de creación si no hay marca).
- **Decide**: P-08 / B-04 (`service` y fallback).
- **Por qué lo local no basta**: largo máximo 25, sin lista histórica de descartes.
- **Consulta**:
  `SELECT COUNT(*) FILTER (WHERE service IS NULL) AS nulos, COUNT(*) FILTER (WHERE char_length(service) = 0) AS vacios, MAX(char_length(service)) AS max_largo, COUNT(*) FILTER (WHERE char_length(service) > 100) AS sobre_100 FROM cases;`
  y `SELECT service, COUNT(*) AS n FROM cases GROUP BY service ORDER BY n DESC LIMIT 30;` (opcional, solo si el owner autoriza ver los valores; si no, omitir).
- **Criticidad**: media · **Bloquea parcialmente** P-08.

### Q-05 — Usuarios y responsables de caso
- **Necesita**: usuarios por rol y estado; casos abiertos asignados a usuarios inactivos o de rol no elegible.
- **Decide**: P-04 / B-05 (roles elegibles; advertencia).
- **Por qué lo local no basta**: 8 usuarios; 7 casos abiertos a un técnico inactivo, sin representatividad.
- **Consulta**:
  `SELECT role, active, COUNT(*) AS n FROM users GROUP BY role, active ORDER BY role, active;`
  `SELECT u.role, u.active, c.status, COUNT(*) AS n FROM cases c JOIN users u ON u.id = c.responsible_id GROUP BY 1,2,3 ORDER BY 4 DESC;`
- **Criticidad**: alta · **Bloquea** P-04.

### Q-06 — Técnicos de visitas futuras
- **Necesita**: visitas futuras agrupadas por rol y estado del técnico; cuántas visitas próximas tiene un usuario desactivado.
- **Decide**: P-04, P-05 / B-06 (técnico habilitado, advertencias).
- **Por qué lo local no basta**: 0 visitas futuras en local; el agregado es inutilizable.
- **Consulta**:
  `SELECT u.role, u.active, a.status, COUNT(*) AS n, MIN(a.starts_at) AS primera, MAX(a.starts_at) AS ultima FROM appointments a JOIN users u ON u.id = a.technician_id WHERE a.starts_at >= now() GROUP BY 1,2,3 ORDER BY n DESC;`
- **Criticidad**: alta · **Bloquea** P-04.

### Q-07 — Configuraciones de horario y disponibilidad de no elegibles
- **Necesita**: filas de horario semanal y de disponibilidad por rol y estado del usuario; disponibilidad futura de técnicos inactivos.
- **Decide**: P-04, T-03, T-04 / B-07.
- **Por qué lo local no basta**: 1 técnico inactivo con 6 + 25 filas, todas pasadas.
- **Consulta** (confirmar nombres de tabla):
  `SELECT u.role, u.active, COUNT(DISTINCT s.id) AS filas_semana, COUNT(DISTINCT av.id) AS filas_disp FROM users u LEFT JOIN technician_weekly_schedule s ON s.technician_id = u.id LEFT JOIN technician_availability av ON av.technician_id = u.id GROUP BY 1,2;`
- **Criticidad**: media · **Condiciona**.

### Q-08 — Referencias a usuarios para el catálogo de borrado
- **Necesita**: cuántas filas por tabla referencian a cada usuario; para un usuario candidato, sus compromisos futuros.
- **Decide**: P-06 / B-08 (catálogo de referencias bloqueantes).
- **Por qué lo local no basta**: 8 usuarios y 0 huérfanos; la exposición real de borrado es desconocida.
- **Consulta**:
  `SELECT 'cases.responsible_id' AS ref, COUNT(*) AS filas, COUNT(DISTINCT responsible_id) AS usuarios FROM cases WHERE responsible_id IS NOT NULL UNION ALL SELECT 'appointments.technician_id', COUNT(*), COUNT(DISTINCT technician_id) FROM appointments WHERE technician_id IS NOT NULL UNION ALL SELECT 'conversations.responsible_id', COUNT(*), COUNT(DISTINCT responsible_id) FROM conversations WHERE responsible_id IS NOT NULL;` (extender a las demás columnas del catálogo)
  y por candidato: `SELECT (SELECT COUNT(*) FROM cases WHERE responsible_id = :uid) AS casos, (SELECT COUNT(*) FROM appointments WHERE technician_id = :uid) AS visitas, (SELECT COUNT(*) FROM appointments WHERE technician_id = :uid AND starts_at >= now()) AS visitas_futuras, (SELECT COUNT(*) FROM conversations WHERE responsible_id = :uid) AS conversaciones;`
- **Criticidad**: alta · **Bloquea** P-06.

### Q-09 — Ejecuciones del asistente que sobreviven a una desactivación
- **Necesita**: indicios de ejecuciones de herramientas en curso al momento de desactivar un usuario.
- **Decide**: P-06, H-14 / B-09 (comportamiento de sesiones y ejecuciones activas).
- **Por qué lo local no basta**: sin logs productivos de ejecuciones del asistente.
- **Procedimiento** (sin SQL si no hay tabla): revisar en los logs de API de producción, en ventana acotada, eventos de desactivación de usuario y ejecuciones de herramientas simultáneas o posteriores del mismo actor; devolver solo conteos.
- **Criticidad**: media · **Condiciona**.

### Q-10 — Agregados temporales de visitas
- **Necesita**: futuras vs vencidas por estado; `starts_at < created_at`; zonas distintas de `America/Santiago`; reprogramaciones repetidas; desajustes `local_start`/`starts_at`.
- **Decide**: P-09 / B-10 (temporalidad).
- **Por qué lo local no basta**: 0 futuras, 4 vencidas, 1 retrospectiva, 22/23 en una zona.
- **Consulta**:
  `SELECT status, COUNT(*) AS n, COUNT(*) FILTER (WHERE starts_at >= now()) AS futuras, COUNT(*) FILTER (WHERE starts_at < now()) AS pasadas FROM appointments GROUP BY status;`
  `SELECT COUNT(*) AS retrospectivas FROM appointments WHERE starts_at < created_at;`
  `SELECT timezone, COUNT(*) AS n FROM appointments GROUP BY timezone ORDER BY n DESC;`
  `SELECT action, COUNT(*) AS n FROM appointment_history WHERE action = 'rescheduled' GROUP BY action;`
- **Criticidad**: alta · **Bloquea** P-09.

### Q-11 — Duplicados y reintentos reales
- **Necesita**: casos y visitas duplicados; colisiones de claves de idempotencia (`domain_events.dedupe_key`, `notification_operations`); `wamid` duplicados; filas de auditoría con metadata de `request`.
- **Decide**: P-10 / B-11 (catálogo de idempotencia).
- **Por qué lo local no basta**: 0 duplicados y 0 metadata `after.request`; la exposición real es desconocida.
- **Consulta**:
  `SELECT COUNT(*) AS grupos FROM (SELECT customer_id, service, starts_at FROM appointments GROUP BY 1,2,3 HAVING COUNT(*) > 1) t;`
  `SELECT COUNT(*) AS dups_dedupe FROM (SELECT dedupe_key FROM domain_events GROUP BY 1 HAVING COUNT(*) > 1) t;`
  `SELECT COUNT(*) AS dups_wamid FROM (SELECT wamid FROM messages WHERE wamid IS NOT NULL GROUP BY 1 HAVING COUNT(*) > 1) t;`
  `SELECT COUNT(*) AS con_metadata FROM audit_log WHERE after ? 'request';`
- **Criticidad**: media · **Bloquea** el catálogo de P-10.

### Q-12 — Historia de conversaciones
- **Necesita**: transiciones por estado; cierres con caso abierto o visita futura; handoffs sin responsable; transiciones sin auditoría; conversaciones abiertas duplicadas por cliente.
- **Decide**: P-01, P-02 / B-12.
- **Por qué lo local no basta**: 26 conversaciones de demo, 4/5 cerradas con caso abierto, 0 `previous_conversation_id`.
- **Consulta**:
  `SELECT state, COUNT(*) AS n FROM conversations GROUP BY state;`
  `SELECT COUNT(*) AS human_sin_responsable FROM conversations WHERE state = 'human' AND responsible_id IS NULL;`
  `SELECT action, COUNT(*) AS n FROM audit_log WHERE action LIKE 'conversation.%' GROUP BY action ORDER BY n DESC;`
  `SELECT COUNT(*) AS clientes_con_mas_de_una_abierta FROM (SELECT customer_id FROM conversations WHERE state <> 'closed' GROUP BY 1 HAVING COUNT(*) > 1) t;`
- **Criticidad**: alta · **Bloquea** P-01 y P-02.

### Q-13 — Clientes archivados
- **Necesita**: total y archivados; archivados con casos abiertos, visitas futuras o conversaciones `HUMAN`; frecuencia de `auto_unarchived`, `archived`, `unarchived`; mensajes entrantes a archivados; emails duplicados.
- **Decide**: P-03 / B-13.
- **Por qué lo local no basta**: **todos** los indicadores de archivado están en 0 en local; la réplica demo no permite estimar nada.
- **Consulta**:
  `SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE archived_at IS NOT NULL) AS archivados FROM customers;`
  `SELECT COUNT(*) AS archivados_con_caso_abierto FROM customers cu WHERE cu.archived_at IS NOT NULL AND EXISTS (SELECT 1 FROM cases k WHERE k.customer_id = cu.id AND k.status NOT IN ('cerrado','closed','finalizado','cancelado'));`
  `SELECT action, COUNT(*) AS n FROM audit_log WHERE action IN ('customer.archived','customer.unarchived','customer.auto_unarchived','customer.auto_created') GROUP BY action;`
  `SELECT COUNT(*) AS grupos_email_duplicado FROM (SELECT lower(email) FROM customers WHERE email IS NOT NULL GROUP BY 1 HAVING COUNT(*) > 1) t;`
- **Criticidad**: alta · **Bloquea** P-03.

### Q-14 — Telemetría HTTP y errores reales
- **Necesita**: distribución de status por endpoint (500, 422, 404, 409, 429, 401); uso de códigos de error por consumidor.
- **Decide**: P-11 / B-14 (catálogo definitivo de códigos y política de compatibilidad).
- **Por qué lo local no basta**: los logs locales de API tienen drift de esquema (855 respuestas 500 de `UndefinedTable`/`ModuleNotFoundError`); no representan producción.
- **Procedimiento** (solo lectura): agregación por endpoint y status en el proxy inverso o en el logger de la API de producción, ventana de 30 a 90 días, devolviendo solo conteos y percentiles. Sin contenido de payloads.
- **Criticidad**: media · **Condiciona**.

### Q-15 — Uso real de las pantallas del panel
- **Necesita**: qué pantallas se usan y con qué volumen (Clientes, Agenda, Conversaciones, Usuarios, Settings, Agentes).
- **Decide**: P-12 / B-15 (catálogo y prioridad de pantallas afectadas).
- **Por qué lo local no basta**: sin analítica de uso.
- **Procedimiento**: agregación de rutas del panel desde el proxy inverso en ventana reciente (solo conteos por ruta) o, si no existe, declaración del owner.
- **Criticidad**: baja · **Condiciona**.

### 9.1 Resumen del plan

| Criticidad | Consultas | Deciden |
| --- | --- | --- |
| Alta | Q-01, Q-02, Q-03, Q-05, Q-06, Q-08, Q-10, Q-12, Q-13 (9) | 9 decisiones de producto |
| Media | Q-04, Q-07, Q-09, Q-11, Q-14 (5) | 1 bloqueo parcial + 4 condicionamientos |
| Baja | Q-15 (1) | 1 condicionamiento |

---

## 10. Riesgos y límites de alcance

### 10.1 Cambios compatibles con la arquitectura actual (candidatos dentro de F3)
- Validación en el dominio reutilizando validadores existentes (T-01), sin migraciones.
- Limpieza de `closed_at` en reapertura, puerta única de transición, locks y versión ya disponibles.
- Proyecciones aditivas sobre payloads existentes (opciones válidas, transiciones legales, asignables).
- Extensión del gate de idempotencia existente a más rutas.
- Handler central de errores y mapa dominio→HTTP aditivo.
- Correcciones de UI acotadas (selectores, edición parcial, parseo de 422/429, guardias de envío).

### 10.2 Posibles cambios de esquema o migraciones — **fuera de alcance**
D1-B, D3 y D12 fijan expresamente **sin migración**. Quedan fuera, salvo autorización explícita y nueva evaluación:
- `CHECK` en `cases.status`/`priority`/`amount` (H-01, H-03, H-04).
- `Appointment.technician_id` NOT NULL en el modelo vs nullable en la base (drift 062) (H-09).
- Restricciones de `technician_availability` (unicidad/exclusión), `active_version` de cliente, índice y `CHECK` de `archived` (H-11, H-32).
- `appointment_history.action` sin CHECK (H-36).
- Límites de perfil de clientes (`PATCH /clients` sin `max_length`) (H-36).

### 10.3 Cambios de contrato API — requieren aprobación (riesgo alto, ítem 3)
- `detail` de error `{code, message}` aditivo y nuevos códigos (P-11).
- `bulk-close` con resultado estructurado por ítem en vez de strings en 200 (H-36).
- Ampliación de `/cases`, `/clients`, `/conversations` con opciones válidas, transiciones legales y asignables (T-13, P-12).
- Mapeo de FK inexistente de 500 a 404/422 (H-36).
- Nuevos rechazos (422/409) en el panel que hoy aceptan valores laxos (P-13 y olas 1–3).

### 10.4 Dependencias con F1 y F2
- **F1 (retry y continuidad)**: los tests `test_panel_retry_f1.py`, `test_retry_flow_f1.py`, `test_retry_interruption_f1.py` y el contrato de reintento **no** deben cambiar; H-37 (colapso de códigos del asistente) se resuelve en el borde del asistente sin tocar F1; H-35 (retry de UI) reutiliza el mecanismo F1.
- **F2 (dominio, locks, merge)**: H-30 obliga a **una** dependencia explícita y acotada con F2 — retiro del auto-unarchive en `get_or_create_customer` y actualización de sus tres tests (T-05). El resto del dominio F2 (locks `Customer→Case→User→Appointment`, `new_cycle`, merge, `customer_domain`) se reutiliza y no se reabre.
- **F8 (automatizaciones)**: H-31 requiere filtrar por archivado en `automation`, `time_triggers` y `followups`; es un efecto de D11 sobre automatizaciones, no una reapertura de F8.

### 10.5 Riesgos de regresión
- **Superficie de compatibilidad**: ~30 códigos estructurados en uso + strings planos + lista Pydantic + strings de `bulk-close`. Cualquier normalización no aditiva rompe consumidores (H-36, H-89).
- **Pines de tests**: los seis pines de H-06 se rompen a propósito; requieren actualización en el mismo commit y revisión por decisión.
- **Consumidores de `cases.status`**: serializadores, exportación, registry y la UI; un catálogo más estricto cambia el render de valores históricos (H-01, H-02).
- **`INNER JOIN User`** en agenda y vencidas: si se permite conservar el nuleo de técnico, las visitas con técnico nulo desaparecen silenciosamente (H-12).
- **Cascadas y atribuciones**: 20 columnas FK a `users`; el borrado de usuario afecta más tablas de las que bloquea hoy (H-12).
- **Efectos asíncronos**: claims de `sending` sin barrido, race de `publish_event`, worker sin savepoint, media pre-commit, `bulk-close` por ítem (H-20).
- **Automatizaciones y notificaciones**: el filtro por archivado (H-31) puede silenciar flujos legítimos si el catálogo de P-03 no los incluye.
- **Gate frontend**: `npm run build` (con `tsc -b`) y `npm test` son obligatorios; Vitest verde no prueba el type-check (H-39).

### 10.6 Propuestas fuera del alcance aprobado de F3 (no autorizar)
- Locks y recálculo de `scheduling.reschedule` (iniciativa previa «D»).
- Recuperación de estados `PENDING`/`SENDING` (obs 7567).
- Hardening de aprobaciones (`execution_context`/token).
- Postventa y garantías.
- MCP OAuth resource audience; cualquier ampliación o escritura en MCP (las 21 herramientas siguen read-only).
- `appointment.technician_state` visible tras cierre o cancelación; `PATCH /clients` con límites; `technician_availability` con restricciones de BD (todas requieren decisión y, algunas, migración).
- Remediación de las hipótesis de seguridad: cookie de sesión que no chequea `is_locked` (panel/deps), `execute_tool` sin `actor.active`, carrera cierre de técnico vs reprogramación. Identificadas; solo entraría la parte asociada a P-06/T-03 con evidencia de B-09.
- Rediseño del panel, nuevos estados de conversación, nuevos permisos, nuevos endpoints, versionado de API, frameworks o servicios de observabilidad.
- Acceder a producción con credenciales no autorizadas o eludir la política de rutas sensibles.

### 10.7 Límites de la evidencia
- Los datos locales no representan producción: esquema 086, 23 casos en un rango de cuatro semanas, 0 archivados, 0 visitas futuras, 26 conversaciones de demo/seed, `request_id` de mensajes todos NULL, sin metadata F1 y 855 respuestas 500 por drift de esquema.
- La discrepancia entre auditoría de archivado (3 archived / 2 unarchived / 2 merged) y los flags actuales (0) es una limitación de la réplica demo, no una inconsistencia productiva.
- Las tres hipótesis de seguridad (H-14, H-28, H-38) se sostienen en lectura de código; **no se reprodujeron**.
- Graphify local está desactualizado (2026-12-15, previo a F1/F2): la evidencia de este documento es de las auditorías, no del grafo.

---

## 11. Evaluación preliminar de preparación para la implementación

| Dimensión | Estado | Detalle |
| --- | --- | --- |
| Diagnóstico completo | **Listo** | 5 auditorías entregadas; 90 hallazgos crudos → 39 maestros |
| Políticas de producto base | **Listo** | 14/14 aprobadas (D1–D14), sin modificarlas |
| Propuesta técnica | **Listo** | U1–U6 con archivos y pruebas asociadas (obs 7575) |
| Dependencias | **Listo** | mapa completo (sección 7) |
| Evidencia de producción | **Bloqueado** | 15 consultas Q-01…Q-15 pendientes; 11 bloquean decisión |
| Decisiones de producto | **Pendiente** | 13 P requieren aprobación explícita del owner |
| Decisiones técnicas | **Resoluble en diseño** | 13 T; T-13 requiere la aprobación de P-12 |
| Mergeos/duplicados | **Listo** | consolidados, sin duplicaciones abiertas |
| Alcance acotado | **Listo** | fuera de alcance delimitado por escrito (10.6) |

### Qué se puede adelantar sin decisiones ni producción
- **Diseño técnico** de T-01, T-06, T-07, T-08, T-11 y T-12 (validación en dominio, normalización técnica, contrato de errores, sanitización, auditoría y registro de pines), sin escribir código.
- **Especificación** de las proyecciones aditivas de P-12 (sin aprobar) y de la estructura de errores.
- **Preparación de la consulta productiva** de Q-01…Q-15 (revisión de nombres de tabla/columna en el esquema de producción y role de solo lectura).

### Qué no se puede adelantar
- **Nada de código de producción** mientras las decisiones P y la evidencia B estén abiertas: toda unidad de implementación (U1–U6) está condicionada por al menos una decisión P y una evidencia B.
- Las conclusiones que dependan de catálogos concretos (qué estados legacy existen, qué referencias bloquean un borrado, cuántos archivados hay) no pueden cerrarse sin Q-01…Q-15.

### Medida de preparación
**3 de 4 dimensiones listas** (diagnóstico, políticas, diseño técnico-propuesta). Las dos dimensiones operativas —evidencia de producción y decisiones de producto— están abiertas. **No hay preparación suficiente para implementar F3**, sí para ejecutar la consulta de producción y llevar las 13 decisiones P al owner en el orden de la sección 8.

---

## 12. Referencias y veredicto

**Documento**: `odd/analysis/f3/consolidacion-maestra.md` · **Estado**: análisis y documentación, no autoriza implementar F3.

**Observaciones de Engram usadas como fuente**: 7570, 7573, 7574, 7575, 7578–7581, 7585–7588, 7589–7592, 7593–7596, 7597–7600, 7602. Conversaciones. Bloque 1: 7579/7580/7581; Bloque 2: 7586/7587/7588; Bloque 3: 7590/7591/7592; Bloque 4: 7594/7595/7596; Bloque 5: 7598/7599/7600.
**Base auditada**: `origin/main = a97feb6745da92a077734b9f46c05ffe1ad8fb18`.
**Herramientas**: 21 MCP en solo lectura, sin cambios. Sin producción, sin código, sin ramas, sin commits, sin migraciones.
**Registro en Engram**: `odd/asistente-consistencia-f3/consolidacion-maestra`.

### Veredicto

**F3 — CONSOLIDATION COMPLETE WITH BLOCKERS**

- Consolidación completa: 90 hallazgos crudos → **39 hallazgos maestros**; 15 subdecisiones crudas → **41 subdecisiones maestras** (13 P, 13 T, 15 B); mapa de dependencias, orden de evaluación, plan de verificación en producción y evaluación de alcance entregados.
- Bloqueos: **15 decisiones B** requieren evidencia de producción (11 bloquean, 4 condicionan) y **13 decisiones P** requieren aprobación explícita del owner. Ninguno de los dos bloqueos es técnico ni afecta al análisis.
- **La consolidación no constituye autorización para implementar F3.**
