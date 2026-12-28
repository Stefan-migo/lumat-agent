# F3 — Verificación complementaria en producción (Q-01 a Q-15)

**Documento complementario** de `odd/analysis/f3/consolidacion-maestra.md` (no lo sobrescribe ni lo modifica).
**Sesión**: auditoría de solo lectura en producción, 2026-12-25.
**Estado**: evidencia productiva obtenida. **No autoriza ni inicia implementación de F3.**

---

## 0. Metadatos de la auditoría

| Campo | Valor |
| --- | --- |
| Fecha y hora de referencia | 2026-12-25 19:49–20:05 UTC (16:49–17:05 America/Santiago) |
| Zona horaria de la sesión de BD | `Etc/UTC` |
| Zona horaria efectiva del negocio | `America/Santiago` (setting `hours.timezone` = `"America/Santiago"`) |
| Instancia consultada | contenedor `lumat-db-1`, base `lumat` (pgvector/pgvector:pg16), host `srv1964123` (VPS `agente.lumat.cl`) |
| Versión de esquema | 85 migraciones aplicadas; última `086_conversation_previous` (aplicada 2026-12-20 16:01 UTC) |
| Versión desplegada de la API | imagen `lumat-api:prod` con `GIT_SHA=ec136cb49`, construida 2026-12-20 15:59 UTC |
| Mecanismo de acceso | `ssh deploy@agente.lumat.cl` (usuario `deploy`, autenticación por clave existente) → `docker exec -i lumat-db-1 psql -U lumat -d lumat -X -v ON_ERROR_STOP=1 -f -` |
| Modo de ejecución | cada lote en `BEGIN TRANSACTION READ ONLY;` … `COMMIT;`; solo `SELECT` agregados; sin `INSERT/UPDATE/DELETE/DDL`; sin credenciales leídas ni expuestas |
| Ventana de datos de BD | historia completa disponible: 2026-09-23 → 2026-12-25 |
| Ventana de logs | 2026-12-20 16:01 UTC → 2026-12-25 19:52 UTC (**5,2 días**) — límite = vida de los contenedores (`docker logs` y `access.log` sin rotación) |
| Confirmación de no escritura | todas las transacciones declararon `READ ONLY`; el servidor habría rechazado cualquier escritura; no se ejecutó DDL, ni reinicios, ni cambios de configuración, ni pruebas de eliminación |

**Volumen real de producción** (importante para leer todo el informe): 55 casos, 10 clientes, 31 visitas, 69 conversaciones, 5 usuarios, 1 068 mensajes. Es una instalación pequeña y joven (≈3 meses de datos).

---

## A. Resumen ejecutivo

### Estado de acceso

El acceso autorizado funcionó sin bloqueos: llave existente del usuario `deploy`, contenedor `lumat-db-1`, transacciones `READ ONLY`. Se verificó que la instancia es producción (host del VPS, base `lumat`, 85 migraciones, 55 casos reales, `simulated=false` en casos y conversaciones). No se consultó ninguna base local ni de demostración. **No se realizó ninguna modificación.**

### Estado de las verificaciones

| Estado | Cantidad | Verificaciones |
| --- | --- | --- |
| **COMPLETE** | **13** | Q-01, Q-02, Q-03, Q-04\*, Q-05, Q-06, Q-07, Q-08, Q-10, Q-11, Q-12, Q-13, Q-14\* |
| **PARTIAL** | **2** | Q-09, Q-15 |
| **BLOCKED** | **0** | — |
| **NOT APPLICABLE** | **0** | — |

\* Q-04 y Q-14 son COMPLETE con limitación documentada (atribución de origen y ventana de logs, respectivamente).

### Subdecisiones listas para evaluación

| Clasificación | Cantidad | Subdecisiones |
| --- | --- | --- |
| **READY FOR PRODUCT DECISION** | **7** | P-01, P-02, P-04, P-06, P-07, P-09, P-13 |
| **READY WITH CONDITIONS** | **6** | P-03, P-05, P-08, P-10, P-11, P-12 |
| **BLOCKED BY MISSING EVIDENCE** | **0** | — |

### Principales descubrimientos

1. **No existen valores legacy en producción.** 55/55 casos con `status` dentro del catálogo canónico (abierto 21, escalado 5, cerrado 29; 0 NULL, 0 `en_atencion`, 0 `open`/`closed`). Ninguna prioridad `normal` ni alias en inglés (media 34, NULL 9, baja 8, alta 4). **La lista de excepciones legacy de P-13 puede quedar vacía** sin costo operativo: el test que fija `en_atencion` con 200 es la única atadura.
2. **El campo `amount` no se usa en producción: 55/55 casos con monto NULL**, 0 ceros, 0 negativos, 0 decimales, 0 sobre el límite. El contrato de CLP (P-07) se puede cerrar sin ningún riesgo de datos existentes.
3. **`service` está dentro de límites**: 21 NULL (38 %), 0 vacíos, 0 solo-espacios, largo máximo 32, 0 superiores a 100. El riesgo de desborde de H-05/BF-17 no se materializó.
4. **H-22 confirmado en producción**: de 69 conversaciones, 160 eventos `state_change` pero solo 117 filas de auditoría `conversation.state_changed` que cubren **53 conversaciones** → **16 de 69 conversaciones (23 %) tienen transiciones de estado sin registro de auditoría**, y las causas son mayoritariamente nodos del bot (`bot->closed: farewell` 16, handoffs `bot->human` 26, `emergency_strong_hit` 2) frente a 1 `human->bot` y ≥3 `human->closed` disparadas desde el panel con `request_id`. Es la evidencia productiva de que la matriz se esquiva.
5. **24 de 67 conversaciones cerradas (36 %) tienen un caso abierto asociado** (`cases.conversation_id`) → H-25 (el cierre no mira compromisos) es un fenómeno real y frecuente, no teórico.
6. **Handoff sin dueño**: 2 conversaciones en `human`, 1 sin responsable; 32 conversaciones tienen `responsible_id` de un **admin** (no existe ningún usuario `operador` en producción).
7. **Producto hallazgo nuevo relevante**: `ASSIGNABLE_ROLES_BY_DOMAIN['conversations'] = {operador}` y **en producción hay 0 usuarios operador** (3 admin, 2 técnico). La elegibilidad de responsables de conversación no tiene candidatos elegibles; el panel asigna admin (32 conversaciones). Ver HN-01.
8. **El auto-unarchive de F2 nunca se disparó**: 0 eventos `customer.auto_unarchived`, 0 `customer.unarchived`, 1 evento `customer.archived` en toda la historia. El único cliente actualmente archivado no tiene casos abiertos, visitas futuras ni conversaciones activas, y su mensaje entrante ocurrió **antes** de archivar. Retirar el auto-unarchive (T-05) tiene **cero impacto observado** en producción.
9. **Idempotencia**: 0 duplicados confirmados de `wamid` (1 068/1 068 únicos), 0 colisiones de `dedupe_key` (213) ni de `idempotency_key` de notificaciones (126); 0 filas de auditoría con `after.request` → **el gate de idempotencia del panel (4 operaciones) no tiene uso registrado en producción**; en cambio hay 231 filas de auditoría con `request_id` en el flujo de mensajes/conversación (117 `state_changed`, 41 `delivery_sent`, 37 `send_requested`, 17 `state_rejected`, 15 `delivery_failed`, 4 `retry_requested`) y 7 pares `(request_id, action)` repetidos (origen indeterminado).
10. **Temporalidad**: **0 visitas futuras** (31/31 pasadas), 1 `booked` vencida, 2 visitas con `starts_at < created_at`, 3 reprogramaciones sobre 3 visitas distintas (0 repetidas), 0 desajustes `local_start`↔`starts_at` y 0 desajustes `ends_at`↔`duration_minutes`. **8 de 31 visitas (26 %) tienen zona distinta de `America/Santiago`** (`America/Buenos_Aires` 6, `America/Cordoba` 1, `America/Sao_Paulo` 1): la divergencia de zona de H-16 es real.
11. **Sin errores operativos visibles**: **0 respuestas 5xx** en 56 915 solicitudes del proxy y **0 422 / 0 409 / 0 429 / 0 5xx** en 52 704 líneas de acceso de la API en 5,2 días. Las 17 739 líneas `ERROR` de la API son íntegramente `ASGI callable returned without completing handshake` producidas por 17 739 handshakes WebSocket sin sesión en `/panel/ws` (ruido, no hallazgo de F3).
12. **Uso real del panel muy bajo en los últimos 5,2 días**: `/panel/api/cases` 16 solicitudes (2 con 200), `clients` 58 (44×200), `appointments` 47 (5×200), `users` 27 (13×200), `technicians` 19 (5×200), `conversations` 153 (119×200), y el 98 % del volumen del panel es polling de `/panel/api/chat/active-runs` (18 155 de 18 652 solicitudes de `/panel/api/chat`). **Los 55 casos provienen de conversaciones: la creación manual de caso del panel nunca se usó.**

### Riesgos operativos identificados

| Riesgo | Evidencia | Alcance |
| --- | --- | --- |
| Transiciones de conversación sin auditoría y fuera de la matriz | 16/69 conversaciones sin fila de auditoría; causas de nodo dominan | F3 (H-22, P-01) |
| Conversaciones cerradas con caso abierto | 24/67 (36 %) | F3 (H-25, P-02) |
| Sesiones de panel de vida larga (vence 2027-02-19 → 2027-03-25; 92 vigentes) | `panel_sessions` | F3 (H-14, P-06) — la desactivación se controla por request, no por revocación |
| Visitas con `technician_id` NULL invisibles en agenda (`INNER JOIN User`) | 5/31 (4 completed, 1 cancelled) | F3 (H-12) |
| 26 % de visitas en zona distinta de la del negocio | 8/31 | F3 (H-16, P-09) |
| Ausencia total de usuarios `operador` vs elegibilidad de conversaciones = operador | 5 usuarios (3 admin, 2 técnico) | F3 (HN-01, P-02/P-04) |
| Ruido de logs: 17 739 handshakes WS sin sesión → 17 739 `ERROR` | proxy + API | fuera de F3 (HN-03, seguimiento) |

### Diferencias relevantes producción vs entorno local

| Indicador | Local (esquema 086, demo/seed) | Producción |
| --- | --- | --- |
| Casos | 23 | 55 |
| Estado de casos | escalado 14, abierto 8, cerrado 1 | abierto 21, cerrado 29, escalado 5 |
| Prioridad | media 11, alta 5, baja 3, **`normal` 2**, NULL 1, urgente 1 | media 34, NULL 9, baja 8, alta 4 (**0 `normal`**, 0 urgente) |
| Monto | 10 nulos (resto con valor 10 000–80 000) | **55/55 NULL** |
| Usuarios | 8, incl. 1 técnico inactivo y 1 operador | 5: 3 admin activos, 2 técnico activos, **0 inactivos, 0 operador** |
| Responsables en casos abiertos | 7 abiertos a un técnico **inactivo** | 1 abierto a un admin activo; 25 sin responsable; **0 a inactivos** |
| Visitas | 23, 4 `booked` vencidas, 0 futuras | 31, 1 `booked` vencida, 0 futuras; **5 con `technician_id` NULL** |
| Configuraciones de horario de inactivos | 1 técnico inactivo con 6 + 25 filas | **0** (todos los técnicos activos tienen horario y disponibilidad) |
| Clientes archivados | 0 | 1 (10 %); 0 con compromisos; **0 `auto_unarchived`** |
| `request_id` en mensajes | todos NULL, sin metadata F1 | 37/1 068 con `request_id`; 231 filas de auditoría con `request_id` |
| Conversaciones | 26 (bot 7, human 14, closed 5) | 69 (closed 67, human 2, bot 0) |
| Errores 500 | 855 en logs locales por **drift de esquema** | **0 en 5,2 días** |
| Zonas horarias en visitas | 22 Santiago + 1 Buenos Aires | 23 Santiago + 8 fuera de Santiago (26 %) |

**Conclusión de la comparación**: el entorno local no solo era pequeño, sino **cualitativamente distinto** (tenía `normal`, montos, inactivos, 4 vencidas y 855 errores de esquema que en producción no existen). Ninguna de las conclusiones del análisis local debe usarse como sustituto de esta evidencia.

### Confirmación de no modificación

No se ejecutó ninguna escritura: todas las sesiones SQL corrieron en `BEGIN TRANSACTION READ ONLY`. No se modificaron datos, esquema, configuración, permisos, MCP, código, ramas ni despliegues. El único archivo creado es este documento (`odd/analysis/f3/verificacion-productiva-f3.md`, nuevo, sin versionar). Los archivos temporales de trabajo quedaron en `/tmp/f3prod/`.

---

## B. Matriz consolidada Q-01 a Q-15

| Verificación | Estado | Resultado principal | Fuente | Nivel de certeza | Subdecisiones afectadas | Evidencia pendiente |
| --- | --- | --- | --- | --- | --- | --- |
| **Q-01** | COMPLETE | 55 casos; abierto 21, cerrado 29, escalado 5; **0 NULL, 0 legacy, 0 fuera de catálogo** | `cases` (BD prod) | alta | P-13, B-01 | ninguna |
| **Q-02** | COMPLETE | media 34, NULL 9, baja 8, alta 4; **0 `normal`, 0 alias inglés, 0 variantes** | `cases` | alta | P-13, B-02 | ninguna |
| **Q-03** | COMPLETE | **55/55 montos NULL**; 0 ceros, 0 negativos, 0 decimales, 0 sobre límite | `cases` | alta | P-07, B-03 | ninguna |
| **Q-04** | COMPLETE\* | service: 21 NULL, 0 vacíos, máx 32, 0 > 100; 0 valores inválidos; 9 NULL de prioridad de **origen indeterminado** | `cases`, `conversation_events` | media\* | P-08, B-04 | atribución de escrituras (no existe trazabilidad) |
| **Q-05** | COMPLETE | 5 usuarios (3 admin, 2 técnico, 0 inactivos, 0 operador); casos: 6 a admin, 1 a técnico, 48 sin responsable; 0 huérfanos | `users`, `cases` | alta | P-04, P-05, B-05 | ninguna |
| **Q-06** | COMPLETE | **0 visitas futuras**; 31 pasadas (completed 21, no_show 6, cancelled 3, booked 1); 5 sin técnico | `appointments` | alta | P-04, P-05, B-06 | ninguna |
| **Q-07** | COMPLETE | 2 técnicos activos, ambos con horario (12) y disponibilidad (130, 14 futuras); 0 configs de no elegibles | `technician_*`, `users` | alta | P-04, T-03, T-04, B-07 | ninguna |
| **Q-08** | COMPLETE | 20 FK a `users` (4 CASCADE, 16 NO ACTION) + 15 columnas de actor en texto; conteos por columna; 0 huérfanos | `information_schema`, todas las tablas | alta | P-06, B-08 | ninguna |
| **Q-09** | **PARTIAL** | 3 ciclos de desactivación, 2 reactivaciones; **0 sesiones, 0 acciones y 0 ejecuciones del asistente durante la inactividad**; sin ids de correlación por request; n=3 | `audit_log`, `panel_sessions` | baja-media | P-06, H-14, B-09 | correlación request↔sesión y evidencia de ejecuciones en curso |
| **Q-10** | COMPLETE | 31 visitas: 0 futuras, 1 `booked` vencida, 2 retrospectivas, 3 reprogramaciones (0 repetidas), 0 desajustes de campos, **8/31 en zona ≠ Santiago** | `appointments`, `appointment_history`, `settings` | alta | P-09, B-10 | ninguna |
| **Q-11** | COMPLETE | 0 duplicados confirmados; 0 colisiones de claves; **0 filas con `after.request`** (gate del panel sin uso); 231 filas con `request_id`; 7 pares `(request_id, action)` repetidos; 1 grupo de visitas y 6 grupos de casos clasificados como repetición legítima | `domain_events`, `notification_operations`, `messages`, `audit_log`, `appointments`, `cases` | alta | P-10, B-11 | ninguna |
| **Q-12** | COMPLETE | 69 conv.: closed 67, human 2, bot 0; **24/67 cerradas con caso abierto**; 1 `human` sin responsable; 32 a admin; 16/69 con `state_change` sin auditoría; 2 con `previous_conversation_id`; 0 mensajes tras cierre | `conversations`, `conversation_events`, `audit_log`, `messages` | alta | P-01, P-02, B-12 | ninguna |
| **Q-13** | COMPLETE | 10 clientes, **1 archivado**; 0 con compromisos; `customer.archived` 1, `cycle_restarted` 1, **`auto_unarchived` 0**, `unarchived` 0; 0 duplicados de email/teléfono | `customers`, `audit_log` | media (n=1) | P-03, B-13 | más volumen si se quiere medir exposición |
| **Q-14** | COMPLETE\* | 56 915 solicitudes del proxy (200 50,6 %, 401 44,2 %, 403 2,6 %, 404 672, 405 422), **0 5xx**; API: 200 43 241, 401 7 435, 403 1 487, 405 421, 404 28, **0 422/409/429/5xx**; 17 739 `ERROR` = handshake WS | `access.log` del proxy, `docker logs lumat-api-1` (5,2 días) | media\* | P-11, B-14 | ventana de 30–90 días y telemetría de `code` por consumidor |
| **Q-15** | **PARTIAL** | Aproximación por endpoints en 5,2 días: cases 16, clients 58, appointments 47, conversations 153, users 27, technicians 19, settings 345 (mayoría sondas), chat 18 652 (98 % polling); sin analítica de SPA | `access.log` del proxy | baja-media | P-12, B-15 | analítica de pantallas / declaración del owner |

---

## C. Resultados detallados

### Q-01 — Distribución de estados de casos
**Dependencias**: P-13 / B-01 / D1 · **Estado**: COMPLETE

1. **Objetivo**: determinar qué estados existen realmente y si hay valores legacy que requieran excepción.
2. **Ejecutado** (ver anexo H-01): `count(*)`, `group by status`, `filter status is null`, conteo fuera de `CASE_STATUS_VALUES`, conteo por `simulated`, rango de fechas.
3. **Resultado agregado**:
   - Total 55 casos (2026-09-23 → 2026-12-24), `simulated=false` en los 55.
   - `status`: **cerrado 29 · abierto 21 · escalado 5**.
   - `status` NULL: **0**. Fuera de `CASE_STATUS_VALUES`: **0**. `en_atencion`, `open`, `closed`, `pendiente`, `en_evaluacion`, `finalizado`, `cancelado`: **0**.
   - Operativamente abiertos (NULL o fuera de `CLOSING_CASE_STATUSES`): **26**; cerrados: **29**.
   - **55/55 con `conversation_id`** → ningún caso manual del panel; `case.created` no existe como acción de auditoría; `case.updated` 36.
4. **Interpretación técnica**: el contrato del panel (`status` libre) no escribió nunca un valor fuera del catálogo en 3 meses. Los valores observados caen dentro de los 8 canónicos y dentro del predicado real de abierto/cerrado (`status is null or not in ('closed','cerrado','finalizado','cancelado')`).
5. **Contraste con la auditoría local y el código**: el código acepta cualquier string en la escritura (H-01); el hallazgo es real por diseño pero **sin manifestación productiva**. El frontend ofrece 4 de 8 estados (H-02); el único estado del catálogo usado y no ofrecido es `pendiente` (0 ocurrencias).
6. **Implicaciones de producto (P-13)**: **la lista de excepciones legacy puede quedar vacía**; el único costo de aplicarla es actualizar `tests/functional/test_api_cases.py:715-738`. No hay base para tratar `en_atencion` como estado de negocio.
7. **Limitaciones**: ninguna relevante; la ausencia de `pendiente`/`en_evaluacion` puede indicar que la UI nunca los ofreció (H-02), no que el negocio los descarte.
8. **Evidencia adicional**: no necesaria.

### Q-02 — Distribución de prioridades
**Dependencias**: P-13 / B-02 / D2 · **Estado**: COMPLETE

1. **Objetivo**: frecuencias por prioridad, alias legacy, variantes de forma.
2. **Ejecutado**: `group by priority`, conteo fuera de `CASE_PRIORITY_VALUES`, conteo de valores con espacios/mayúsculas, cruce con `status`.
3. **Resultado agregado**: media 34 (61,8 %) · **NULL 9 (16,4 %)** · baja 8 · alta 4 · urgente 0. `normal` 0; alias en inglés 0; fuera de catálogo 9 (todos ellos NULL); variantes de mayúsculas/espacios 0. NULL por estado: cerrado 8/29, escalado 1/5, abierto 0/21.
4. **Interpretación técnica**: el vocabulario real es canónico y sin variantes. El único hueco es el **NULL** (16 %), que el catálogo canónico no contempla (`CASE_PRIORITY_VALUES` no incluye vacío).
5. **Contraste local**: el entorno local tenía 2 `normal` y 1 NULL; **`normal` no existe en producción** → la equivalencia propuesta `normal → media` no tiene respaldo en el uso histórico. Los 9 NULL coinciden con la hipótesis de H-05 (clasificador que no asigna prioridad o la sobreescribe con NULL), pero sin trazabilidad de escritura.
6. **Implicaciones de producto (P-13/P-08)**: catálogo de equivalencias **vacío**; `normal → media` **no debe aprobarse por parecido**. Hay que decidir qué significa `priority NULL` (¿válido como "sin clasificar"?), porque el 16 % de los casos está en ese estado y parte de ellos son escalados.
7. **Limitaciones**: no hay historial de cuándo se escribió cada prioridad (no existe auditoría de escrituras de campo).
8. **Evidencia adicional**: no.

### Q-03 — Contrato de montos
**Dependencias**: P-07 / B-03 / D3 · **Estado**: COMPLETE

1. **Objetivo**: cerrar la semántica NULL / 0 / negativos / decimales / límite.
2. **Ejecutado**: agregados sobre `amount` (total, NULL, =0, <0, decimales, > 2^53-1, mín, máx) y cruce por estado.
3. **Resultado agregado**: total 55; **nulos 55; ceros 0; negativos 0; decimales 0; sobre 2^53-1 0**; mínimo y máximo no determinables (todo NULL). Por estado: todos los estados con 0 anomalías.
4. **Interpretación técnica**: el campo no se usa en producción. No hay anomalías que investigar (ni negativos ni decimales), no hay necesidad de excepción.
5. **Contraste local**: local tenía 10 nulos y 33 con valor (10 000–80 000); producción usa NULL al 100 %. El contrato `MAX_CLP_AMOUNT = 2^53-1`, `validate_clp_amount` y `validate_case_amount` no se ejercitaron nunca.
6. **Implicaciones de producto (P-07)**: se puede adoptar **A** (NULL ≠ 0, ambos válidos; negativos rechazados; máximo 2^53-1) con **riesgo cero sobre datos existentes**; conviene asegurar que la UI no convierta el NULL en 0 al editar (H-04/H-34).
7. **Limitaciones**: un único origen de datos; no se puede saber si los NULL se deben a que la UI nunca ofreció el campo o a que el negocio no lo usa.
8. **Evidencia adicional**: no.

### Q-04 — Clasificación IA y campo `service`
**Dependencias**: P-08 / B-04 / D9 · **Estado**: COMPLETE (limitación de atribución)

1. **Objetivo**: validez de `service`, longitudes, y frecuencia de valores inválidos/sobrescrituras atribuibles al clasificador.
2. **Ejecutado**: agregados de `service` (NULL, vacío, solo espacios, largo máximo, distribución por intervalos, > 100); `conversation_events` por evento; búsqueda de acciones de auditoría de clasificación; `cases.conversation_id` para origen.
3. **Resultado agregado**:
   - `service`: **21 NULL (38,2 %)**, 0 vacíos, 0 solo-espacios, **largo máximo 32**, **0 con > 100**; distribución: 28 casos en 1–20 caracteres, 6 en 21–40.
   - Valores de `status`/`priority` inválidos atribuibles al clasificador: **0** (no hay ninguno en la tabla).
   - Errores de clasificación registrados: **no existe acción de auditoría** de clasificación; el único indicador disponible es `conversation_events`: `classified` 296, `unknown_intent` 20, `kb_miss` 4, `escalation` 27, `emergency` 2.
   - Sobrescrituras con NULL: **9 casos con `priority` NULL** (8 cerrados, 1 escalado). Los 55 casos provienen de conversación, es decir, todos pasaron por el flujo donde el clasificador escribe; **pero no hay trazabilidad que pruebe que el NULL lo escribió el clasificador** → **origen indeterminado**.
4. **Interpretación técnica**: ningún valor inválido del LLM llegó a la base en 3 meses; `service` está holgadamente dentro de `String(100)`. El riesgo de H-05/BF-17 no se materializó. Lo que sí existe es un 16 % de prioridades vacías, compatible tanto con "el clasificador no la asignó" como con "nunca se escribió".
5. **Contraste local**: local tenía `service` nulo 1 y largo máx 25, y `priority` NULL 1. Producción: `service` nulo 21 y largo máx 32; `priority` NULL 9. Local no tenía trazabilidad de clasificación (`request_id`/metadata F1 ausentes); producción sí tiene `request_id` en 231 filas de auditoría, pero **ninguna** sobre clasificación de casos.
6. **Implicaciones de producto (P-08)**: la política de fallback es una decisión de diseño sin casos observados; sí hay que decidir el significado de `priority NULL` (16 %); conviene considerar la auditoría del descarte (T-11) como requisito previo a activar validación estricta, porque hoy no se podría distinguir un valor inválido descartado de un NULL legítimo.
7. **Limitaciones**: sin trazabilidad de escrituras de campo; no se puede atribuir el NULL a la IA (confirmado como origen indeterminado). No se devolvieron valores literales de `service`.
8. **Evidencia adicional**: la que aportaría T-11 (auditoría de escritura de campos) una vez implementada; no bloquea la decisión.

### Q-05 — Usuarios y responsables de casos
**Dependencias**: P-04 / B-05 / D4 · **Estado**: COMPLETE

1. **Objetivo**: distribución de usuarios y de responsables, y exposición a responsables inelegibles.
2. **Ejecutado**: `group by role, active`; casos por `CASE` sobre `responsible_id` (rol, activo, abierto/cerrado); huérfanos; usuarios inactivos con casos abiertos.
3. **Resultado agregado**:
   - Usuarios: **5** → admin 3 activos · tecnico 2 activos · **0 inactivos** · **0 operador**.
   - Casos por responsable: **admin activo 6** (1 abierto, 5 cerrados) · **tecnico activo 1** (cerrado) · **sin responsable 48** (25 abiertos, 23 cerrados).
   - Huérfanos (`responsible_id` inexistente): **0**. Casos abiertos con responsable inactivo: **0**.
   - Usuarios distintos con casos abiertos asignados: **1** (un admin, 1 caso abierto).
4. **Interpretación técnica**: no hay exposición a responsables inactivos porque no hay usuarios inactivos. La mayoría de casos abiertos (25 de 26) están sin responsable: el problema real de asignación en producción es el opuesto al que se temía — no es "asignado a quien no corresponde" sino "sin asignar".
5. **Contraste local**: local tenía 8 usuarios con 1 técnico inactivo y 7 casos abiertos asignados a ese inactivo; producción no tiene equivalentes. Y producción no tiene `operador`; local tampoco lo tenía en el resumen, pero el catálogo de elegibilidad de conversaciones exige precisamente `operador`.
6. **Implicaciones de producto (P-04)**: el catálogo `{admin, operador, tecnico}` para casos no tiene efecto diferenciador hoy (sólo hay admin y técnico); la decisión de P-04 puede tomarse sin tensión operativa. **Aparición nueva**: la elegibilidad de conversaciones (`{operador}`) no tiene ningún candidato elegible en producción (HN-01). Las advertencias por desactivación hoy tendrían 0 casos que mostrar.
7. **Limitaciones**: n=5 usuarios; no hay historial de desactivaciones con asignaciones (Q-09 lo cubre).
8. **Evidencia adicional**: no.

### Q-06 — Técnicos de visitas futuras
**Dependencias**: P-04, P-05 / B-06 / D5 · **Estado**: COMPLETE

1. **Objetivo**: exposición de compromisos futuros asignados a técnicos no elegibles.
2. **Ejecutado**: totales futuras/pasadas, por estado, por rol/estado del técnico, futuras a inactivos, futuras a no-técnicos, sin técnico, ventanas de 7/30/>30 días.
3. **Resultado agregado**:
   - **31 visitas, 0 futuras, 31 pasadas** (rango 2026-09-25 → 2026-12-21).
   - Estado: completed 21 · no_show 6 · cancelled 3 · **booked 1 (vencida, `starts_at < now()`)**.
   - Futuras a técnico inactivo: **0**. Futuras a rol no técnico: **0**. Futuras sin técnico: **0**. Ventanas 7/30/>30 días: **0/0/0** (no hay compromisos futuros).
   - **`technician_id` NULL: 5 visitas** (4 completed, 1 cancelled) — existe el drift nullable en producción (columnas `appointments.technician_id` nullable, sin FK violada).
4. **Interpretación técnica**: **no hay compromisos futuros que puedan verse afectados** por desactivación o cambio de rol. La verificación se pudo medir (no es "sin dato": hay 0 futuras sobre 31). El dato relevante es el hallazgo ya conocido H-12: 5 visitas históricas sin técnico quedarían fuera de las listas que usan `INNER JOIN User` (la agenda y las vencidas).
5. **Contraste local**: local tenía 0 futuras y 4 `booked` vencidas, 12 visitas de un técnico inactivo, 0 técnicos nulos. Producción: 1 vencida, 0 inactivos, 5 nulos.
6. **Implicaciones de producto (P-04/P-05)**: la definición de "técnico habilitado" (rol `TECNICO` + `active`) y las advertencias por desactivación no tienen exposición actual, pero sí hay que decidir la regla. `appointments.technician_id` NULL confirma que la regla "visitas históricas siguen legibles" debe sostenerse cuando el técnico ya no existe.
7. **Limitaciones**: base pequeña; 0 visitas futuras puede ser estacional (fin de año) y no un patrón estable.
8. **Evidencia adicional**: no bloquea; para medir exposición real habría que repetir Q-06 en un mes con agenda cargada.

### Q-07 — Horarios y disponibilidad
**Dependencias**: P-04, T-03, T-04 / B-07 / D6 · **Estado**: COMPLETE

1. **Objetivo**: si existen configuraciones de no elegibles y si hay técnicos sin configuración.
2. **Ejecutado**: `group by role, active` con `LEFT JOIN technician_weekly_schedule` y `technician_availability` (conteos distintos por usuario para no multiplicar), conteo de técnicos activos sin horario ni disponibilidad, visitas a técnicos sin horario, huérfanos.
3. **Resultado agregado**:
   - Técnicos activos: **2**. Ambos con horario semanal (**12 filas**) y con disponibilidad (**130 filas**, 14 futuras, rango 2026-10-13 → 2027-01-02).
   - Configs de usuarios inactivos: **0**. Configs de no técnicos: **0**. Huérfanos: **0**. Filas duplicadas no verificadas (no hay restricción de unicidad, H-11).
   - Técnicos activos sin horario: **0**; sin disponibilidad: **0**; visitas a técnicos sin horario: **0**.
4. **Interpretación técnica**: el caso "técnico sin configuración" que el motor de disponibilidad permite agendar (BF-31: sin filas ⇒ cualquier horario) **no existe en producción**: los dos técnicos tienen configuración completa. La exclusión de no elegibles (T-04) no tiene hoy filas que excluir.
5. **Contraste local**: local tenía 1 técnico inactivo con 6 filas semanales y 25 de disponibilidad; producción no tiene ninguna.
6. **Implicaciones de producto (P-04)**: la decisión sobre si un técnico sin configuración puede recibir visitas se puede tomar como preferencia de diseño sin datos que la tensionen. La reevaluación al reactivar (T-03) no tiene casos.
7. **Limitaciones**: 2 técnicos; sin análisis de solapamiento de filas (no consultado).
8. **Evidencia adicional**: no.

### Q-08 — Referencias a usuarios y eliminación
**Dependencias**: P-06 / B-08 / D12 · **Estado**: COMPLETE

1. **Objetivo**: catálogo completo de referencias a `users` con conteos y reglas de borrado.
2. **Ejecutado**: `information_schema` para FK a `users` y reglas `ON DELETE`; columnas de actor en texto; conteo de filas y usuarios distintos por columna; huérfanos en las cuatro tablas principales.
3. **Resultado agregado**:

**Claves foráneas a `users` (20 columnas; 4 `CASCADE`, 16 `NO ACTION`)**

| Tabla.columna | Regla | Filas | Usuarios distintos |
| --- | --- | --- | --- |
| `appointments.technician_id` | NO ACTION | 26 | 2 |
| `cases.responsible_id` | NO ACTION | 7 | 3 |
| `conversations.responsible_id` | NO ACTION | 32 | 2 |
| `internal_chat_threads.user_id` | NO ACTION | 32 | 1 |
| `memories.owner_id` | NO ACTION | 77 | 1 |
| `messages.author_id` | NO ACTION | 33 | 2 |
| `panel_notifications.user_id` | NO ACTION | 107 | 5 |
| `panel_secrets.updated_by` | NO ACTION | 1 | 1 |
| `panel_sessions.user_id` | **CASCADE** | 92 | 3 |
| `project_aliases.owner_id` | NO ACTION | 10 | 1 |
| `project_files.owner_id` | NO ACTION | 13 | 1 |
| `projects.owner_id` | NO ACTION | 8 | 2 |
| `push_subscriptions.user_id` | NO ACTION | 1 | 1 |
| `settings.updated_by` | NO ACTION | 23 | 1 |
| `technician_availability.technician_id` | NO ACTION | 130 | 2 |
| `technician_weekly_schedule.technician_id` | NO ACTION | 12 | 2 |
| `mcp_authorization_codes.user_id` | **CASCADE** | 1 | 1 |
| `mcp_connections.user_id` | **CASCADE** | 2 | 1 |
| `notification_preferences.user_id` | **CASCADE** | 0 | 0 |
| `notification_operations.user_id` | NO ACTION | 0 | 0 |

**Columnas de atribución en texto (15; coincidencias con usernames actuales)**

| Tabla.columna | Filas | Distintos | Coinciden con usuario actual |
| --- | --- | --- | --- |
| `audit_log.actor` | 3 291 | 23 | 2 564 |
| `conversation_events.actor` | 553 | 6 | 117 |
| `internal_chat_messages.author` | 238 | 2 | 123 |
| `appointment_history.actor` | 64 | 4 | 37 |
| `project_audit.actor` | 16 | 1 | 0 |
| `automation_rules.created_by` / `removed_by` | 15 / 13 | 2 / 1 | 13 / 13 |
| `automation_installations.created_by` / `removed_by` | 15 / 13 | 2 / 1 | 13 / 13 |
| `cases.evaluation_started_by` | 2 | 1 | 2 |
| `cases.ack_by` | 1 | 1 | 1 |
| `customer_notes.author` | 1 | 1 | 1 |
| `commitments.actor`, `customer_equipment.merged_by`, `notification_template_versions.created_by` | 0 | 0 | 0 |

- Huérfanos (apointments, cases, conversations, messages): **0 · 0 · 0 · 0**.
- Eventos `user.delete` en auditoría: **2** (2026-12-03 y 2026-12-14) → ya se borraron usuarios, y su rastro quedó como texto en `audit_log.actor` (23 actores distintos frente a 5 usuarios actuales).
- Compromisos futuros por usuario: 0 visitas futuras; 1 caso abierto asignado (a 1 usuario); 25 casos abiertos sin responsable.

4. **Interpretación técnica**: los cuatro `CASCADE` son configuraciones auxiliares y sesiones (coherente con D12: la sesión no es atribución histórica). **Todo usuario existente tiene al menos una referencia operativa o histórica**: `panel_notifications` cubre a los 5, `audit_log` guarda rastro de todos. Bajo la opción A de P-06 (catálogo de tres niveles) **hoy ningún usuario sería eliminable sin desactivación previa**, salvo que el catálogo excluya las referencias auxiliares. Las columnas en texto conservan atribución aun si se borra el usuario: borrar dejaría 3 291 filas de auditoría huérfanas de nombre pero legibles.
5. **Contraste local**: local tenía 8 usuarios con 0 huérfanos y 12 tablas referenciando; producción tiene las mismas 20 FK y 15 columnas de texto, con referencias reales en 15 de las 20 FK y 10 de las 15 columnas de texto.
6. **Implicaciones de producto (P-06)**: la evidencia es suficiente para fijar el catálogo de bloqueo: prácticas operativas = `cases`, `appointments`, `conversations`; históricas = `audit_log`, `appointment_history`, `conversation_events`, `customer_notes`, `internal_chat_messages`, `project_audit`, `cases.*_by`; auxiliares = `panel_sessions`, `mcp_*`, `notification_preferences`, `push_subscriptions`, `panel_notifications`? (esta última es notificación al usuario — a decidir), `memories`, `projects`/`project_files`/`project_aliases`, `settings`, `technician_*`.
7. **Limitaciones**: no se probó ni simuló ningún borrado (prohibido); no se listaron los valores individuales por usuario (distribución agregada).
8. **Evidencia adicional**: no bloquea; si el owner quisiera un catálogo por nivel, los conteos alcanzan.

### Q-09 — Ejecuciones posteriores a la desactivación
**Dependencias**: P-06, H-14 / B-09 · **Estado**: **PARTIAL**

1. **Objetivo**: exposición real de sesiones/ejecuciones que sobrevivan a una desactivación.
2. **Ejecutado**: identificación de eventos `user.toggle_active` y `user.delete`; construcción de intervalos de inactividad por usuario a partir de `after->>'active'`; conteo de `panel_sessions` creadas, líneas de `audit_log` con el username del usuario y `internal_chat.execution_started` dentro de cada intervalo.
3. **Resultado agregado**:
   - Eventos `user.toggle_active`: **5** (2026-10-10 ×2, 2026-10-12 ×2, 2026-10-18 ×1).
   - Ciclos de desactivación reconstruidos: **3**; con reactivación posterior: **2**.
   - Sesiones creadas durante la inactividad: **0**. Acciones del usuario en auditoría durante la inactividad: **0**. Ejecuciones del asistente iniciadas durante la inactividad: **0**.
   - `user.delete`: 2 (2026-12-03 y 2026-12-14).
   - `panel_sessions`: **92 filas, 0 vencidas**; vencen entre 2027-02-19 y 2027-03-25 (vida ≈ 60 días). Los 5 usuarios actuales tienen sesiones vivas (3 usuarios distintos referenciados).
4. **Interpretación técnica**: no se observó ninguna actividad durante períodos de inactividad — pero la exposición real **no es concluyente**: (a) el n es 3 ciclos; (b) no existe identificador de correlación por request en los logs de acceso (sólo IP/puerto), así que "solicitud autenticada posterior a la desactivación" no es medible a nivel de request; (c) `internal_chat.execution_started` no tiene columna de finalización, así que no se puede ver "iniciada antes y finalizada después" (sólo "iniciada durante"). Las sesiones sobreviven en la base hasta ~60 días: la única barrera es el chequeo por request que la auditoría describió (panel/deps + `execute_tool` sin chequeo).
5. **Contraste local**: local no tenía usuarios inactivos ni sesiones propias (`panel_sessions` 17, 0 propias). Producción sí tiene sesiones vivas y 3 ciclos de desactivación.
6. **Implicaciones de producto (P-06)**: la decisión sobre el comportamiento de sesiones y ejecuciones activas puede tomarse con la evidencia disponible (0 exposición observada) si se acepta el riesgo residual; o puede marcarse como condicionante de implementación: **implementar el chequeo `actor.active` en `execute_tool` y la revocación de sesiones al desactivar** cierra el hueco sin más evidencia.
7. **Limitaciones**: sin correlación request↔sesión; sin timestamps de fin de ejecución; ventana de 3 ciclos; `panel_sessions` CASCADE al borrar usuario no permite reconstruir sesiones de eliminados.
8. **Evidencia adicional necesaria**: (i) log de acceso con identidad de sesión o `X-Request-ID`, si se agregara; (ii) tabla de ejecuciones con inicio y fin. Ninguna es requisito para decidir P-06; es requisito sólo para medir el riesgo.

### Q-10 — Temporalidad de visitas
**Dependencias**: P-09 / B-10 / D7 · **Estado**: COMPLETE

1. **Objetivo**: validar la política temporal con datos reales.
2. **Ejecutado**: agregados de estado/futuras/pasadas, `booked` vencidas, `starts_at < created_at`, distribución de `timezone`, `appointment_history` (rescheduled), desajustes `local_start` vs `starts_at` y `ends_at` vs `duration_minutes`, setting `hours.timezone`.
3. **Resultado agregado**:
   - 31 visitas; **0 futuras, 31 pasadas**; rango `starts_at` 2026-09-25 → 2026-12-21.
   - Estado: completed 21 · no_show 6 · cancelled 3 · booked 1.
   - `booked` vencidas: **1**. Retrospectivas (`starts_at < created_at`): **2**.
   - Zonas: `America/Santiago` 23 · `America/Buenos_Aires` 6 · `America/Cordoba` 1 · `America/Sao_Paulo` 1 → **8 de 31 (25,8 %) fuera de la zona del negocio**.
   - Reprogramaciones: 3 eventos sobre **3 visitas distintas** (0 reprogramadas más de una vez); `appointment_history`: booked 31, completed 21, no_show 6, rescheduled 3, cancelled 3.
   - Desajustes `local_start AT TIME ZONE timezone <> starts_at`: **0**. Desajustes `ends_at <> starts_at + duration`: **0**.
   - Setting `hours.timezone` = `"America/Santiago"`; `hours.closure_enabled` = `false`; zona de sesión `Etc/UTC`.
4. **Interpretación técnica**: la conversión local↔UTC es coherente en los 31 registros; el problema no es de conversión sino de **origen**: 8 visitas se agendaron declarando una zona distinta de la del negocio (26 %). Las 2 retrospectivas son plausibles como carga administrativa/seed, no hay evidencia para llamarlas error. La única `booked` vencida es el caso que D7 quiere poder reprogramar hacia el futuro. 0 reprogramaciones repetidas.
5. **Contraste local**: local: 22 Santiago + 1 Buenos Aires, 4 `booked` vencidas, 1 retrospectiva, 1 reprogramación. Producción tiene más diversidad de zonas y menos vencidas.
6. **Implicaciones de producto (P-09)**: (a) adoptar la zona operativa `America/Santiago` desde el setting (no la del consumidor) tiene efecto real sobre 26 % de las visitas históricas; (b) los estados reprogramables = `BOOKED` (incluida la vencida) cubren exactamente el caso observado; (c) las restricciones de anticipación del chatbot no tienen equivalente en el panel ni datos que exijan ampliarlas; (d) no hay evidencia de necesidad de registro retrospectivo.
7. **Limitaciones**: n=31, pocas futuras (0); no se consultó el `timezone` del cliente que originó cada visita ni su sesión de conversación.
8. **Evidencia adicional**: no bloquea.

### Q-11 — Duplicados, concurrencia y reintentos
**Dependencias**: P-10 / B-11 / D8 · **Estado**: COMPLETE

1. **Objetivo**: exposición real a duplicados y uso de mecanismos de idempotencia.
2. **Ejecutado**: grupos duplicados por firma en `cases` y `appointments`, colisiones de `dedupe_key` (`domain_events`), `idempotency_key` (`notification_operations`), `wamid` (`messages`), metadata de `request`/`request_id` en `audit_log`, `notification_attempts`, `messages.request_id`/`delivery_*`, y clasificación de los grupos.
3. **Resultado agregado**:
   - **0 duplicados confirmados.** `messages.wamid`: 1 068/1 068 únicos (0 grupos). `domain_events`: 213 filas, 213 `dedupe_key` únicos, 0 colisiones; todos `completed`. `notification_operations`: 126 filas, 126 claves únicas, 0 colisiones; sent 120, cancelled 2, permanently_failed 4. `notification_attempts`: 88 filas, 7 con `attempt_number > 1`.
   - Conversaciones con más de un caso: **0**. Grupos de visitas con igual (cliente, técnico, `starts_at`): **1** (ambas `cancelled`, creadas con ~27 h de diferencia) → **repetición legítima / origen indeterminado**, no un reintento. Grupos de casos con igual (cliente, servicio, fecha de creación): **6 grupos de 2** (12 casos: 4 abiertos, 8 cerrados); los 6 grupos tienen `conversation_id` distinta → **repetición legítima**.
   - `messages`: 1 068 (outbound 556, inbound 512); `request_id` no nulo **37** (3,5 %); `delivery_status` no nulo 47; `delivery_attempts > 0` 37; `status` failed 2 / processed 1 066.
   - `audit_log`: **0 filas con clave `after.request`**; **231 filas con `request_id`**: `conversation.state_changed` 117, `message.delivery_sent` 41, `message.send_requested` 37, `conversation.state_rejected` 17, `message.delivery_failed` 15, `message.retry_requested` 4. Pares `(request_id, action)` repetidos: **7** (posible reintento; origen indeterminado).
4. **Interpretación técnica**: el sistema no muestra duplicación en 3 meses. El gate de idempotencia del panel (`cases.create/update`, `appointments.book`, `customers.merge`) **no dejó ni una fila con `after.request`** → o nunca se invocó con `request_id`, o el mecanismo escribe bajo otra clave; en cualquier caso, en producción el panel no está usando la protección. En cambio el flujo de mensajes sí transporta `request_id` en auditoría (231 filas), por lo que la reutilización de ese patrón (T-02) tiene base real.
5. **Contraste local**: local no tenía ni `request_id` en mensajes ni metadata `after.request`; producción sí tiene 231 filas con `request_id`, y 0 con `after.request`. Es una diferencia cualitativa: el patrón existe en el flujo de mensajes y no en el panel.
6. **Implicaciones de producto (P-10)**: el catálogo de operaciones a proteger puede definirse sin exposición observada; conviene incluir (a) `toggle-active` como no idempotente, (b) las operaciones con `request_id` en auditoría ya existentes, (c) investigar por qué `after.request` está en 0 antes de extender el gate.
7. **Limitaciones**: la ausencia de duplicados no demuestra ausencia de carreras (probabilidad baja con 55 casos y 31 visitas); no hubo reintentos de producción provocados.
8. **Evidencia adicional**: no bloquea.

### Q-12 — Historial y transiciones de conversaciones
**Dependencias**: P-01, P-02 / B-12 / D10 · **Estado**: COMPLETE

1. **Objetivo**: estado de las conversaciones, transiciones, cierres con trabajo abierto y auditoría de transiciones.
2. **Ejecutado**: distribución por `state`; responsable por rol; cierres con casos abiertos / visitas futuras; `previous_conversation_id`; conversaciones abiertas múltiples por cliente; `closed_at` consistente; mensajes posteriores al cierre; `conversation_events` por evento y causa; `audit_log` de conversación.
3. **Resultado agregado**:
   - 69 conversaciones, `simulated=false` en todas: **closed 67 (97 %) · human 2 (3 %) · bot 0**.
   - Responsables: **sin responsable 37** · **admin 32** · ningún `operador` ni `técnico` · 0 responsables inactivos. **Conversaciones `human` sin responsable: 1 de 2**.
   - **Cerradas con caso abierto asociado (`cases.conversation_id`): 24 de 67 (35,8 %)**. Cerradas con visita futura: **0**.
   - `previous_conversation_id` no nulo: **2 de 69**. Clientes con más de una conversación abierta: **0**.
   - `closed_at`: 0 cerradas sin fecha, 0 abiertas con fecha. Mensajes posteriores a `closed_at`: **0**.
   - **Transiciones**: `conversation_events` `state_change` **160** sobre 69 conversaciones; `audit_log` `conversation.state_changed` **117** que cubren **53 conversaciones** → **16 conversaciones (23 %) con eventos de transición sin fila de auditoría**. Causas (muestra de las más frecuentes): `bot->closed: farewell` 16 · `bot->human: handoff:unknown_intent_twice` 7 · `handoff:persona` 5 · `handoff:kb_miss` 4 · `handoff:cobertura` 3 · `handoff:booking_unavailable` 3 · `handoff:manage_unclear` 2 · `bot->human: emergency_strong_hit` 2 · `human->bot: panel:<uuid>` 1 · `human->closed: panel:<uuid>` ≥3.
   - Auditoría de conversación: state_changed 117, **handoff 25**, state_rejected 17, emergency_detected 2. Eventos: classified 296, state_change 160, kb_retrieved 44, escalation 27, unknown_intent 20, kb_miss 4, emergency 2.
   - Mensajes: closed 1 046 · human 22 · bot 0.
4. **Interpretación técnica**: las transiciones se ejecutan mayoritariamente desde nodos del bot (sin auditoría ni matriz) y solo una fracción (panel, con `request_id`) dejó rastro: exactamente el patrón de H-22. La inconsistencia no es teórica: 16 conversaciones cambiaron de estado sin registro. Además, el 36 % de los cierres conviven con casos abiertos: cerrar no verifica compromisos (H-25) y eso ocurre en producción de forma regular. No hay reaperturas masivas (2 `previous_conversation_id`), no hay mensajes después del cierre y no hay conversaciones abiertas duplicadas por cliente.
5. **Contraste local**: local 26 conv. (bot 7, human 14, closed 5), 4/5 cerradas con caso abierto, 1 `human→closed` sin auditoría; producción: 67 cerradas, 24 con caso abierto, 16 sin auditoría. Mismo fenómeno, escala mayor.
6. **Implicaciones de producto (P-01/P-02)**: la matriz de transiciones, la puerta única de escritura y la limpieza de `closed_at` (P-01) tienen respaldo directo; la política de cierre con compromisos abiertos y de asignación de handoff (P-02) también. **La elegibilidad de conversaciones es un problema nuevo**: el catálogo exige `operador` y no existe ninguno (HN-01).
7. **Limitaciones**: no se exportó contenido de mensajes; la atribución "sin auditoría" se establece por diferencia de cobertura de conversaciones (evento sí, auditoría no) y no por igualdad de timestamps; no se distingue "transición de nodo" de "transición de seed" en el 23 % sin auditoría.
8. **Evidencia adicional**: no bloquea.

### Q-13 — Clientes archivados
**Dependencias**: P-03 / B-13 / D11 · **Estado**: COMPLETE (n pequeño)

1. **Objetivo**: volumen y exposición real de clientes archivados y del auto-unarchive de F2.
2. **Ejecutado**: totales y archivados; archivados con casos abiertos, visitas futuras `booked`, conversaciones activas y `human`; auditoría `customer.*`; duplicados de email/teléfono; fusiones; mensajes entrantes a archivados comparados con `archived_at`; eventos históricos de archivado.
3. **Resultado agregado**:
   - 10 clientes; **1 archivado actualmente (10 %)**; estados: pendiente 5, en_evaluacion 2, agendado 1, nuevo 1, contactado 1.
   - Archivados con casos abiertos **0**; con visitas futuras `booked` **0**; con conversaciones activas **0**; con conversaciones `human` **0**.
   - Auditoría: `customer.archived` **1**, `customer.cycle_restarted` **1**, `customer.state_change` 5, `customer.state_derived` 24, `customer.auto_created` 11, **`customer.auto_unarchived` 0**, **`customer.unarchived` 0**.
   - Clientes que estuvieron archivados alguna vez: **1**.
   - Mensajes entrantes al cliente hoy archivado: **1**, y ocurrió **antes** de `archived_at` (0 posteriores).
   - Duplicados: email **0 grupos**, teléfono **0 grupos**; fusiones (`merged_into_customer_id`): **0**.
4. **Interpretación técnica**: **el auto-unarchive de F2 nunca se disparó** en producción: no hay un solo `customer.auto_unarchived`. El único archivado está limpio (sin compromisos) y no recibió mensajes después de archivar. La contradicción con D11 existe en el código (H-30) pero **su remoción no tiene impacto observado**.
5. **Contraste local**: local tenía 10 clientes también, 0 archivados, y discrepancia auditoría↔flag (3 archived vs 0 flags) que era limitación de la réplica. Producción: 1 archivado real consistente con 1 evento.
6. **Implicaciones de producto (P-03)**: se puede decidir el catálogo de operaciones restringidas con la evidencia de que **hoy no hay compromisos en archivados**; la reactivación es un evento raro (1 archivado, 1 ciclo reiniciado). La muestra es muy chica (10 clientes), así que la decisión de producto debe sostenerse en la política, no en la frecuencia.
7. **Limitaciones**: n=1 archivado; no hay analítica de "cuántos clientes estuvieron archivados y se reactivaron" más allá de 1 evento de archivo y 1 de reinicio de ciclo; el estado histórico exacto de archivado durante el período no es reconstruible con precisión (sólo `archived_at` actual + auditoría).
8. **Evidencia adicional**: no bloquea; conviene repetir el monitoreo cuando haya más volumen.

### Q-14 — Telemetría HTTP y errores reales
**Dependencias**: P-11 / B-14 / D14 · **Estado**: COMPLETE (ventana de 5,2 días)

1. **Objetivo**: distribución real de códigos HTTP y errores para dimensionar el contrato de errores.
2. **Ejecutado**: agregación de `access.log` del contenedor nginx (56 915 líneas) y de los logs de acceso de `lumat-api-1` (`docker logs`, 52 704 líneas con `HTTP/1.1`), normalizando rutas (IDs → `:n`, sin query). Se contaron niveles de log y categorías de `ERROR`.
3. **Resultado agregado**:
   - Proxy (nginx): 56 915 solicitudes → **200 28 791 (50,6 %) · 401 25 174 (44,2 %) · 403 1 487 (2,6 %) · 404 672 · 405 422 · 301 189 · 201 79 · 304 40 · 101 36 · 206 11 · 157 3 · 6 sin status**. **0 respuestas 5xx.**
   - API (acceso): 52 704 líneas → **200 43 241 · 401 7 435 · 403 1 487 · 405 421 · 201 79 · 404 28 · 206 11 · 204 1 · 302 1**. **0 × 422, 0 × 409, 0 × 429, 0 × 5xx.**
   - Concentración de 401: `/panel/ws` **17 739**, `/panel/api/chat/active-runs` **7 091** (sondeo sin sesión); 401 en endpoints de datos (users, technicians, cases, clients, conversations, agenda): 14–23 cada uno. 403: `/webhook/whatsapp` 1 487 (rechazo de firma/verificación).
   - Nivel `ERROR` en API: **17 739 líneas, todas idénticas**: `ASGI callable returned without completing handshake` → corresponden 1:1 a los handshakes WebSocket sin sesión. No hay `CRITICAL` ni `WARNING` en la muestra.
   - Reintentos observados: 4 `message.retry_requested` (auditoría), 7 `notification_attempts` con `attempt_number > 1`, 4 `notification_operations` `permanently_failed`. 2 mensajes `failed`.
   - Códigos estructurados de error: **no observables** en los logs de acceso (sólo status HTTP); se conocen por código (~30 códigos). No hay percentiles de latencia disponibles en este formato.
4. **Interpretación técnica**: en 5,2 días **no hay un solo error de validación (422), ni conflicto (409), ni límite de tasa (429), ni error interno (500)** en producción → el contrato de errores de D14 no tiene casos reales que preservar en esta ventana; la compatibilidad se decide por código, no por tráfico. El ruido de 401/403 es autenticación y sondeo, no errores de negocio. Los 500 operativos que la auditoría local mostraba (855) eran drift del entorno local: en producción son 0.
5. **Contraste local**: local 274 706 líneas con 855 × 500 por drift de esquema; producción 0 × 5xx. Diferencia total.
6. **Implicaciones de producto (P-11)**: el catálogo de códigos y el mapeo dominio→HTTP no tienen datos de uso que los restrinjan; la política de compatibilidad aditiva sigue siendo la recomendación, ahora sin presión de tráfico. La sanitización de `input`/`str(exc)` no tiene casos observados pero sigue siendo la recomendación. La falta de telemetría de `code` por consumidor es la única evidencia faltante.
7. **Limitaciones**: ventana de 5,2 días (la retención de logs es la vida de los contenedores, sin rotación larga); sólo status HTTP en logs de acceso; no hay `code` ni duración; sin percentiles de latencia; 401 masivo ensucia el denominador.
8. **Evidencia adicional necesaria**: (i) 30–90 días de logs (requiere activar retención, es un cambio de infraestructura **no autorizado**); (ii) instrumentación de `code` por respuesta (parte de T-08/P-11). Ninguna bloquea la decisión de P-11.

### Q-15 — Uso real de las pantallas del panel
**Dependencias**: P-12 / B-15 / D13 · **Estado**: **PARTIAL**

1. **Objetivo**: priorizar pantallas y componentes de UI según uso real.
2. **Ejecutado**: agregación por prefijo de ruta sobre `access.log` del proxy (5,2 días), todas las ventanas, contando también respuestas 401 (sondeos sin sesión).
3. **Resultado agregado (solicitudes por prefijo en 5,2 días, todas las ventanas)**:

| Prefijo | Total | 2xx | 401 | Notas |
| --- | --- | --- | --- | --- |
| `/panel/api/chat` | 18 652 | 11 546 | 7 105 | 18 155 son `/panel/api/chat/active-runs` (polling) |
| `/panel/ws` | 17 775 | 36 (101) | 17 739 | WebSocket sin sesión |
| `/panel/api/settings` | 345 | 22 | 15 | 308 × 405 = sondas |
| `/panel/app/` | 264 | 210 | 0 | carga de SPA y assets |
| `/panel/api/notifications` | 176 | 145 | 17 | 14 × 405 |
| `/panel/api/conversations` | 153 | 119 (+11 × 206) | 23 | |
| `/panel/api/me` | 85 | 26 | 31 | 28 × 405 |
| `/panel/api/clients` | 58 | 44 | 14 | |
| `/panel/api/appointments` | 47 | 5 | 42 | |
| `/panel/api/users` | 27 | 13 | 14 | |
| `/panel/api/technicians` | 19 | 5 | 14 | |
| `/panel/api/cases` | 16 | 2 | 14 | **2 solicitudes 200 en 5 días** |
| `/panel/api/skills` | 14 | 0 | 14 | |

   - Archivos de pantalla servidos: `/panel/app/settings` 16, `/panel/app/` 33, `sw.js` 24, manifest 21, etc.
   - Sin analítica de aplicaciones/clientes: no hay forma de distinguir visita real a pantalla de refresco automático o precarga.
4. **Interpretación técnica**: con **10 clientes y 55 casos en 3 meses**, el uso del panel es bajísimo; en 5 días el panel de casos recibió 2 lecturas y ninguna escritura. El flujo dominante es chat del asistente (polling). Las pantallas afectadas por F3 que tienen algo de uso: Conversaciones (119×200), Clientes (44×200), Settings (22×200), Usuarios (13×200), Agentes, Técnicos (5×200), Agenda (5×200), Casos (2×200).
5. **Contraste local**: no hay analítica local comparable (los logs locales no tienen valor). En producción se puede afirmar que la pantalla de Casos no se usa en la ventana.
6. **Implicaciones de producto (P-12)**: la priorización por uso real es débil por volumen y ventana: **la evidencia no permite jerarquizar pantallas con confianza**, solo afirma que ninguna tiene tráfico alto y que Casos/Agenda/Técnicos casi no tuvieron. Las decisiones de alcance de UI deberían apoyarse en la gravedad del hallazgo (H-33 selector roto en AppointmentDetail, etc.) y no en frecuencia de uso.
7. **Limitaciones**: 5,2 días; proxy sólo ve endpoints (no navegación de la SPA); 401/405 ensucian; sin analítica de aplicación ni de sesiones humanas; no se puede distinguir navegación de refresco.
8. **Evidencia adicional necesaria**: analítica de pantallas o declaración del owner sobre qué pantallas se usan y cuáles no; ventana más larga. No bloquea la decisión de P-12 (que es de alcance y criterios), sí condiciona la priorización.

---

*(continúa: secciones D–I y veredicto en la segunda parte del archivo)*

## D. Matriz de subdecisiones P-01 a P-13

Leyenda de situación: **READY FOR PRODUCT DECISION** (la evidencia permite decidir la política) · **READY WITH CONDITIONS** (se puede decidir, con condiciones explícitas antes de implementar/desplegar) · **BLOCKED BY MISSING EVIDENCE**.

> **Distinción pedida**: la columna «Evidencia para aprobar» se refiere a lo necesario para que el owner decida la **política**; la columna «Condición para implementar o desplegar» es lo necesario para **autorizar la ejecución** de esa política. Ninguna subdecisión está aprobada.

| ID | Tema | Situación | Evidencia disponible | Respaldan | Evidencia para aprobar | Condición para implementar/desplegar |
| --- | --- | --- | --- | --- | --- | --- |
| **P-01** | Matriz de transiciones y reapertura | **READY FOR PRODUCT DECISION** | 69 conv. (closed 67, human 2); 160 `state_change` en 69 conv. vs 117 auditorías en 53 conv. → 16 conv. sin auditoría; causas de nodo dominantes; 0 mensajes tras cierre; `closed_at` consistente | Q-12, Q-14 | suficiente | cerrar puerta única de escritura (T-01); actualizar el pin de `ConversationThread.test.tsx:348` (T-12) |
| **P-02** | Continuidad y atención humana | **READY FOR PRODUCT DECISION** | 24/67 cerradas con caso abierto; 2 `human`, 1 sin responsable; 37 sin responsable / 32 a admin; 0 conversaciones abiertas múltiples por cliente; 2 con `previous_conversation_id`; 0 futuras | Q-12, Q-05 | suficiente | coordinar con P-04 la elegibilidad de responsables (HN-01) |
| **P-03** | Clientes archivados | **READY WITH CONDITIONS** | 10 clientes, 1 archivado; 0 compromisos en archivados; `auto_unarchived` 0, `unarchived` 0, `archived` 1, `cycle_restarted` 1; 0 duplicados email/teléfono; 1 entrante **antes** de archivar | Q-13, Q-12 | suficiente (muestra chica: n=1 archivado) | retirar auto-unarchive coordina F2 (T-05) + actualizar 3 tests; definir el catálogo de operaciones (decisión de política) |
| **P-04** | Elegibilidad de destino | **READY FOR PRODUCT DECISION** | 5 usuarios (3 admin, 2 técnico, 0 inactivos, **0 operador**); 2 técnicos con horario y disponibilidad completos; 0 configs de no elegibles; 0 futuras | Q-05, Q-06, Q-07 | suficiente | definir el destino de conversaciones cuando no hay `operador` (HN-01); T-13 extiende payloads (requiere P-12) |
| **P-05** | Advertencias de consecuencias | **READY WITH CONDITIONS** | exposición actual 0: sin inactivos, sin visitas futuras, 1 archivado sin compromisos; 25 casos abiertos sin responsable | Q-05, Q-06, Q-08, Q-13 | suficiente | el payload de advertencia debe definirse aunque hoy devuelva listas vacías |
| **P-06** | Referencias que bloquean el borrado | **READY FOR PRODUCT DECISION** | 20 FK (4 CASCADE, 16 NO ACTION) + 15 columnas de actor en texto; conteos por columna; todo usuario tiene referencias; 2 `user.delete` históricos; 0 huérfanos | Q-08, Q-09 | suficiente | fijar los tres niveles del catálogo; `execute_tool` sin `actor.active` sigue siendo decisión de alcance (H-14) |
| **P-07** | Contrato de monto | **READY FOR PRODUCT DECISION** | **55/55 montos NULL**; 0 ceros/negativos/decimales/sobre-límite | Q-03 | suficiente | verificar que la UI no convierta NULL→0 (H-34); sin migración |
| **P-08** | Fallback IA y `service` | **READY WITH CONDITIONS** | service: 21 NULL, máx 32, 0 > 100; 0 valores inválidos; 9 NULL de prioridad de **origen indeterminado**; sin auditoría de clasificación | Q-04, Q-02 | suficiente, salvo el significado de `priority NULL` | implementar T-11 (auditoría de descarte) para poder verificar el fallback; decidir política de `priority NULL` |
| **P-09** | Temporalidad | **READY FOR PRODUCT DECISION** | 0 futuras; 1 `booked` vencida; 2 retrospectivas; 3 reprogramaciones (0 repetidas); 0 desajustes de campos; **8/31 en zona ≠ Santiago**; `hours.timezone=America/Santiago` | Q-10 | suficiente | decidir si la zona del consumidor se ignora (impacto en 26 % histórico); sin cambios automáticos |
| **P-10** | Alcance de idempotencia | **READY WITH CONDITIONS** | 0 duplicados confirmados; 0 colisiones de claves; **0 filas con `after.request`**; 231 filas con `request_id`; 7 pares `(request_id, action)` repetidos | Q-11 | suficiente (la política se puede fijar: catálogo con exposición 0) | investigar por qué el gate del panel no dejó metadata; decidir si el catálogo se limita a operaciones observadas |
| **P-11** | Contrato de errores | **READY WITH CONDITIONS** | 5,2 días: **0 422 / 0 409 / 0 429 / 0 5xx**; 401 44,2 %; 403 2,6 % (webhook); 405 422; 0 códigos estructurados visibles en logs | Q-14 | suficiente para fijar la política (aditiva, compatible) | para dimensionar el catálogo: telemetría de `code` por consumidor (no existe); ventana > 5 días exige cambios de retención no autorizados |
| **P-12** | Alcance de UI | **READY WITH CONDITIONS** | uso por endpoint en 5,2 días: cases 2×200, clients 44×200, appointments 5×200, conversations 119×200, users 13×200, technicians 5×200, settings 22×200; 98 % del panel es polling de chat; sin analítica de pantallas | Q-15, Q-14 | suficiente para fijar criterios (ocultar/deshabilitar/advertir) | priorización: sin analítica de pantallas, el orden por uso es débil; se decide por gravedad del hallazgo |
| **P-13** | Excepciones legacy de vocabulario | **READY FOR PRODUCT DECISION** | **0 estados legacy, 0 NULL, 0 `en_atencion`, 0 `normal`, 0 alias inglés, 0 variantes**; 9 `priority NULL` | Q-01, Q-02, Q-03, Q-10 | suficiente | actualizar `tests/functional/test_api_cases.py:715-738` (T-12); decidir `priority NULL` (P-08) |

### Detalle de las recomendaciones actualizadas (no aprobadas)

**P-01**: mantener la recomendación **A** (matriz sin nuevos estados, puerta única de escritura, limpiar `closed_at` en reapertura, `assign` rechazado en `CLOSED` salvo reapertura explícita, emergencia documentada). La evidencia productiva (16/69 conversaciones con transiciones sin auditoría; causas de nodo) **refuerza** la necesidad. Riesgo: el pin `ConversationThread.test.tsx:348`.

**P-02**: recomendación **A** (una conversación abierta por cliente, responsable + notificación en el handoff, advertencia al cerrar con casos abiertos). La evidencia productiva (24/67 cierres con caso abierto; 1 `human` sin dueño) **refuerza**. Riesgo añadido: la asignación de conversación a `admin` (32 casos) no es "legítima" según el catálogo actual; debe decidirse en P-04/HN-01.

**P-03**: recomendación **A** (catálogo de operaciones + retiro de auto-unarchive + advertencia de archivo + filtro de automatizaciones/notificaciones). La evidencia productiva no muestra exposición (0 `auto_unarchived`, 0 compromisos en archivados), por lo que el retiro es **de riesgo cero** hoy. Condición: muestrear de nuevo con más volumen.

**P-04**: recomendación **A** (`cases` = {admin, operador, tecnico}; técnico habilitado = rol `TECNICO` + `active`; edición de horarios solo técnico activo; técnico sin configuración documentado como agendable) **más una decisión nueva obligatoria** sobre conversaciones: con 0 usuarios `operador`, hay que decidir si (a) se mantiene `{operador}` y la asignación de conversaciones queda vacía salvo reasignación de rol, (b) se amplía a `{admin, operador}`, o (c) se mantiene la regla del panel que permite admin. **HN-01**.

**P-05**: recomendación **A** (advertencia única por API). Con exposición 0 la decisión es de diseño y no de datos; los 25 casos abiertos sin responsable son el único compromiso que mostraría.

**P-06**: recomendación **A** (tres niveles). La evidencia permite fijar los niveles: operativo bloquea (`cases`, `appointments`, `conversations`); histórico conserva atribución en texto (10 columnas con filas); auxiliar se borra con el usuario (4 CASCADE + `panel_notifications`, `settings`, `technician_*`, `memories`, `projects*`, `push_subscriptions`, `mcp_*`). Riesgo: cuerpo de la regla para `panel_sessions` (CASCADE = revocación al borrar; coherente).

**P-07**: recomendación **A** (`null` ≠ `0`; negativos 422; máximo 2^53-1), ahora con **riesgo cero**: no hay valores con que contrastar.

**P-08**: recomendación **A** (fallback por campo, conservar último válido, auditar el descarte). Condición nueva: definir `priority NULL` (16 %) y añadir auditoría de descarte (T-11), sin la cual no se podrá demostrar que el fallback funciona.

**P-09**: recomendación **A** (zona operativa única `America/Santiago` desde el setting, comparación en UTC, estampado con `now` inyectable, reprogramables = `BOOKED` incluidas vencidas, sin retrospectivo, restricciones de anticipación solo en la oferta del chatbot). La evidencia productiva **refuerza**: 26 % de visitas en zonas distintas, 1 vencida a reprogramar.

**P-10**: recomendación **A** (extender el gate a las operaciones con efectos duplicables, `toggle-active` como no idempotente, `bulk-close` por ítem), **condicionada** a: (i) explicar por qué `after.request` está en 0 en producción (0 registros del gate en 3 meses), (ii) decidir si el catálogo se limita a las operaciones con exposición observada (hoy ninguna). Riesgo: extender el gate sin entender por qué no dejó rastro.

**P-11**: recomendación **A** (aditivo `detail: {code, message}`, mapa único, sanitización, `bulk-close` estructurado). La evidencia productiva (0 errores de validación/conflicto/límite/5xx en 5,2 días) reduce el riesgo de compatibilidad, pero la ventana es corta y no hay telemetría de `code`. Condición: registrar el catálogo de códigos en el diseño (T-07) y, si se quiere dimensionar, instrumentar `code`.

**P-12**: recomendación **A** (ampliar proyecciones existentes, criterios ocultar/deshabilitar/advertir). Condición: la priorización no puede basarse en uso (volumen muy bajo y ventana corta); debe basarse en gravedad (H-33/H-34/H-35). Riesgo bajo: `/panel/api/cases` tuvo 2 lecturas en 5 días → cambiar su payload tiene impacto inmediato bajo.

**P-13**: recomendación **A** con **lista de excepciones vacía**, respaldada por Q-01/Q-02: `en_atencion` no existe en producción. Riesgo único: el test `tests/functional/test_api_cases.py:715-738`, que debe actualizarse en el mismo commit. `normal → media`: **sin respaldo en producción → no aprobar**.

---

## E. Impacto sobre las decisiones técnicas T-01 a T-13

| T | Impacto de la evidencia | Detalle |
| --- | --- | --- |
| **T-01** (validación en dominio) | **Refuerza** | 0 valores inválidos en 3 meses confirma que la validación no rompe datos existentes; las 16 conversaciones sin auditoría refuerzan la puerta única de escritura |
| **T-02** (mecanismo de idempotencia) | **Refuerza y condiciona** | El patrón `request_id` en auditoría existe en producción (231 filas) → reutilizable. Pero `after.request` = 0 → el gate actual del panel no tiene uso registrado; hay que revisar su escritura de metadata antes de extenderlo. 7 pares `(request_id, action)` repetidos a clasificar |
| **T-03** (reevaluación al reactivar) | **No verificable hoy** | 0 usuarios inactivos y 0 configs de no elegibles → la lógica no se puede validar contra producción; se diseña igual (D6) |
| **T-04** (exclusión de configs no elegibles) | **Sin efecto actual** | 0 filas de configuraciones de no elegibles; el filtro no tendría nada que excluir hoy, pero es requisito de D6 |
| **T-05** (coordinar F2: retiro de auto-unarchive) | **Refuerza con riesgo cero** | `customer.auto_unarchived` = 0 en toda la historia; `archived` 1, `unarchived` 0 → retirar la rama no cambia datos ni comportamiento observado; solo actualiza 3 tests |
| **T-06** (trim/lowercase de priority) | **Sin casos reales** | 0 variantes de forma en producción; se implementa igual por robustez, con riesgo nulo |
| **T-07** (estructura de error y mapa dominio→HTTP) | **Refuerza** | 0 × 422/409/500 en 5,2 días → ningún consumidor real depende de un mapeo existente que se rompa; catálogo se decide por código |
| **T-08** (sanitización y correlación) | **Refuerza** | Hay 0 casos observados de eco de `input`, pero también 0 correlación request↔sesión (Q-09 lo evidencia): añadir correlación es lo que falta para medir el resto |
| **T-09** (refresco/invalidación de UI) | **Condiciona** | Volumen de uso muy bajo (2 lecturas de cases en 5 días) → la estrategia no se puede medir; se implementa por diseño |
| **T-10** (`request_id` en frontend) | **Refuerza** | El backend ya usa `request_id` en el flujo de mensajes; `cases/clients` no → la retención por operación en UI tiene dónde apoyarse |
| **T-11** (auditoría de descartes y rechazos) | **Refuerza con necesidad nueva** | 0 auditoría de escrituras de campo ⇒ los 9 NULL de prioridad son de origen indeterminado; T-11 es lo que cerraría esa brecha. Prioridad elevada |
| **T-12** (actualizar pines de compatibilidad) | **Refuerza** | Sólo un pin se apoya en datos inexistentes en producción (`en_atencion`, `test_api_cases.py:715-738`); el resto son reglas de comportamiento (operador como técnico, auto-unarchive, botón en CLOSED) que deben revisarse igual |
| **T-13** (proyección aditiva vs endpoint nuevo) | **Condiciona por bajo riesgo** | `/panel/api/cases` 2 lecturas, `clients` 44, `conversations` 119 en 5,2 días → el cambio aditivo tiene impacto inmediato bajo, pero también deja sin validación real el despliegue |

Ninguna decisión técnica se ejecuta ni se aprueba en este documento.

---

## F. Actualización de bloqueos B-01 a B-15

| B | Estado | Evidencia obtenida | ¿Sigue bloqueando? |
| --- | --- | --- | --- |
| **B-01** | **Resuelto** | Q-01: 0 legacy, 0 NULL, 0 fuera de catálogo | no — lista de excepciones vacía |
| **B-02** | **Resuelto** | Q-02: 0 `normal`, 0 alias inglés, 0 variantes; 9 NULL | no — equivalencias vacías |
| **B-03** | **Resuelto** | Q-03: 55/55 NULL, 0 anomalías | no |
| **B-04** | **Resuelto con limitación** | Q-04: service máx 32, 0 > 100, 0 inválidos; 9 NULL de prioridad de origen indeterminado | no bloquea; la atribución queda indeterminada por ausencia de trazabilidad (condición de implementación) |
| **B-05** | **Resuelto** | Q-05: 3 admin, 2 técnico, 0 inactivos, 0 operador; 0 huérfanos | no |
| **B-06** | **Resuelto** | Q-06: 0 futuras; 1 vencida; 5 sin técnico | no (medido: 0 futuras) |
| **B-07** | **Resuelto** | Q-07: 2 técnicos activos con config; 0 de no elegibles | no |
| **B-08** | **Resuelto** | Q-08: 20 FK + 15 columnas de actor con conteos; 0 huérfanos | no |
| **B-09** | **Parcialmente resuelto — condicionante de implementación** | Q-09: 3 ciclos, 0 sesiones/acciones/ejecuciones durante inactividad; sin correlación request↔sesión; 92 sesiones vivas (~60 días) | **sí, parcial**: alcanza para decidir P-06; no alcanza para medir el riesgo. Condiciona implementación (chequeo `actor.active` en `execute_tool`, revocación de sesiones) |
| **B-10** | **Resuelto** | Q-10: 0 futuras, 1 vencida, 2 retrospectivas, 3 reprogramaciones, 8/31 en otra zona, 0 desajustes | no |
| **B-11** | **Resuelto** | Q-11: 0 duplicados, 0 colisiones; 0 `after.request`; 231 `request_id`; 7 pares repetidos | no (condición: explicar el 0 en `after.request`) |
| **B-12** | **Resuelto** | Q-12: 24/67 cierres con caso abierto; 16/69 sin auditoría; 1 `human` sin responsable | no |
| **B-13** | **Resuelto** | Q-13: 1 archivado, 0 compromisos, `auto_unarchived` 0 | no (muestra chica: n=1) |
| **B-14** | **Parcialmente resuelto — condicionante** | Q-14: 5,2 días con 0 × 4xx de negocio y 0 × 5xx; sin telemetría de `code`; ventana corta | **sí, parcial**: la política de P-11 se puede aprobar; dimensionar el catálogo requiere ventana > 30 días y telemetría de `code` (cambio de retención/instrumentación → no autorizado hoy) |
| **B-15** | **Parcialmente resuelto — condicionante** | Q-15: aproximación por endpoints en 5,2 días; sin analítica de pantallas | **sí, parcial**: la política de P-12 se puede aprobar; la priorización por uso no |

**Resumen**: **12 resueltos** (B-01…B-08, B-10, B-11, B-12, B-13, con B-04 documentado como limitación) · **3 parciales/condicionantes** (B-09, B-14, B-15) · **0 pendientes en sentido estricto**.

---

## G. Hallazgos nuevos

Ninguno invalida los 39 hallazgos maestros; los siguientes surgen de la evidencia productiva y no estaban identificados.

### HN-01 — No existen usuarios `operador` y la elegibilidad de conversaciones exige `operador` (gravedad media · pertenece a F3)

- **Evidencia productiva confirmada**: `users`: 5 filas → admin 3 activos, tecnico 2 activos, **0 operador**. `ASSIGNABLE_ROLES_BY_DOMAIN['conversations'] = {UserRole.OPERADOR}` (código, `app/services/users.py:127-130`). `conversations.responsible_id`: 32 conversaciones asignadas a **admin**, 37 sin responsable, 0 a operador.
- **Interpretación**: el dominio considera no elegible para conversaciones al único rol que efectivamente las tiene asignadas. La divergencia ya estaba en la auditoría (BF-57: `BOT→HUMAN` autoasigna responsable al actor y permite admin), pero la ausencia total de `operador` en producción agrava: cualquier validación estricta de elegibilidad dejaría **0 candidatos** para conversaciones.
- **Impacto operativo**: si P-04/P-02 se implementan con el catálogo actual, el panel no podrá asignar conversaciones a nadie y el auto-asignado de `BOT→HUMAN` fallaría para admin.
- **Relación con los maestros**: H-23 (matriz y elegibilidad divergente), H-26 (handoff sin dueño), P-04.
- **Propuesta (no implementar)**: resolverlo dentro de P-04: opción (a) mantener `{operador}` (elegir un usuario, hoy no hay), (b) ampliar `conversations` a `{admin, operador}`, (c) documentar que el panel asigna admin. No agregar roles ni permisos nuevos.

### HN-02 — El 100 % de los casos proviene de conversaciones: la creación manual del panel nunca se usó (informativo · pertenece a F3 como insumo de prioridad)

- **Evidencia productiva confirmada**: 55/55 casos con `conversation_id` no nulo; 0 casos manuales. En 5,2 días, `/panel/api/cases` recibió 16 solicitudes, 2 con 200 y ninguna escritura registrada.
- **Impacto**: el `service` libre de `create_manual_case` (H-01/H-05) y la validación de creación manual tienen riesgo de regresión real muy bajo. El flujo de casos real es el del asistente.
- **Relación**: H-01, P-13, P-12.
- **Propuesta**: usarlo para priorizar; no es un defecto.

### HN-03 — Ruido de logs: 17 739 handshakes WebSocket sin sesión generan 17 739 líneas `ERROR` (gravedad baja · fuera de F3)

- **Evidencia productiva confirmada**: `/panel/ws` 17 775 solicitudes con 401 (17 739) en 5,2 días; la API emite exactamente 17 739 líneas `ERROR: ASGI callable returned without completing handshake`. Además `/panel/api/chat/active-runs` 7 091 × 401 (sondeo sin sesión) y `/webhook/whatsapp` 1 487 × 403.
- **Interpretación**: la SPA mantiene intentos de WebSocket/polling sin sesión válida; el servidor responde 401 y registra cada uno como `ERROR`, contaminando la señal de observabilidad (44,2 % de todas las solicitudes son 401).
- **Relación**: fuera de F3. Tocar el frontend o el logging es cambio de alcance; no se propone hacerlo aquí.
- **Propuesta**: candidato de seguimiento independiente (reducir el sondeo sin sesión y bajar el nivel de log del handshake rechazado). No ampliar F3.

### HN-04 — Sesiones de panel con vida de ~60 días y 92 sesiones vigentes (evidencia nueva para H-14)

- **Evidencia productiva confirmada**: `panel_sessions` 92 filas, **0 vencidas**, expiración 2027-02-19 → 2027-03-25; 3 usuarios distintos referenciados; `ON DELETE CASCADE` al borrar usuario.
- **Interpretación**: la ventana de exposición de una sesión activa es larga; la única barrera tras una desactivación es el chequeo por request descrito en la auditoría (`panel/deps.py:79-84`). No es un hallazgo nuevo de causa (ya está en H-14) pero la magnitud (60 días) sí lo es y dimensiona la decisión sobre revocación.
- **Relación**: H-14, P-06, T-03.
- **Propuesta**: incluir la revocación de sesiones al desactivar como parte de la decisión de P-06; no implementar aquí.

### HN-05 — El gate de idempotencia del panel no dejó metadata en producción (evidencia nueva para P-10)

- **Evidencia productiva confirmada**: `audit_log` 0 filas con clave `after.request`; 231 filas con clave `request_id` (flujo de mensajes/conversación); 7 pares `(request_id, action)` repetidos; 4 `message.retry_requested`.
- **Interpretación**: el gate descrito en H-18 (`idempotency.py`, metadata `after.request`) no tiene ni un registro en 3 meses, mientras el flujo de mensajes sí usa `request_id`. O el gate no se usa, o escribe bajo otra clave, o la auditoría de esas operaciones se pierde. Es una pregunta técnica abierta, no un defecto confirmado.
- **Relación**: H-18, P-10, T-02.
- **Propuesta**: verificarlo en el diseño técnico de T-02 antes de extender el gate.

---

## H. Consultas reproducibles (anexo)

**Invocación** (sin credenciales; la autenticación la resuelve la llave ya instalada del usuario `deploy`):

```
ssh -o BatchMode=yes deploy@agente.lumat.cl \
  'docker exec -i lumat-db-1 psql -U lumat -d lumat -X -v ON_ERROR_STOP=1 -f -' < consulta.sql
```

Cada archivo debe abrir con `BEGIN TRANSACTION READ ONLY;` y cerrar con `COMMIT;`. Formato de salida usado: `\pset format unaligned`, `\pset tuples_only on`.

### Q-01 / Q-02 / Q-03 / Q-04

```sql
BEGIN TRANSACTION READ ONLY;
SELECT now()::timestamp(0), current_setting('TimeZone'), (SELECT max(version) FROM schema_migrations);

-- Q-01
SELECT count(*) FROM cases;
SELECT coalesce(status,'<NULL>') AS v, count(*) AS n FROM cases GROUP BY 2 ORDER BY n DESC;
SELECT count(*) FILTER (WHERE status IS NULL OR status NOT IN ('closed','cerrado','finalizado','cancelado')) AS abiertos,
       count(*) FILTER (WHERE status IN ('closed','cerrado','finalizado','cancelado')) AS cerrados FROM cases;
SELECT coalesce(status,'<NULL>') AS v, count(*) FROM cases
 WHERE status IS NULL OR status NOT IN ('abierto','pendiente','en_evaluacion','escalado','cerrado','closed','finalizado','cancelado')
 GROUP BY 2;
SELECT simulated, count(*) FROM cases GROUP BY 2;
SELECT min(created_at)::date, max(created_at)::date FROM cases;
SELECT count(*) FILTER (WHERE conversation_id IS NOT NULL) AS desde_conversacion, count(*) FROM cases;

-- Q-02
SELECT coalesce(priority,'<NULL>') AS v, count(*) AS n FROM cases GROUP BY 2 ORDER BY n DESC;
SELECT coalesce(priority,'<NULL>') AS v, count(*) FROM cases
 WHERE priority IS NULL OR priority NOT IN ('baja','media','alta','urgente') GROUP BY 2;
SELECT count(*) FILTER (WHERE priority IS NOT NULL AND priority <> lower(btrim(priority))) FROM cases;
SELECT coalesce(status,'<NULL>') AS st, count(*) FILTER (WHERE priority IS NULL) AS nulos, count(*) AS n
 FROM cases GROUP BY 2 ORDER BY 2;

-- Q-03
SELECT count(*) AS total,
  count(*) FILTER (WHERE amount IS NULL) AS nulos,
  count(*) FILTER (WHERE amount = 0) AS ceros,
  count(*) FILTER (WHERE amount < 0) AS negativos,
  count(*) FILTER (WHERE amount <> round(amount)) AS decimales,
  count(*) FILTER (WHERE amount > 9007199254740991) AS sobre_limite,
  min(amount), max(amount) FROM cases;

-- Q-04
SELECT count(*) FILTER (WHERE service IS NULL) nulos,
  count(*) FILTER (WHERE service = '') vacios,
  count(*) FILTER (WHERE service IS NOT NULL AND btrim(service) = '') solo_espacios,
  max(char_length(service)) max_largo,
  count(*) FILTER (WHERE char_length(service) > 100) sobre_100 FROM cases;
SELECT width_bucket(char_length(service), 0, 101, 5) AS bucket, count(*) AS n
  FROM cases WHERE service IS NOT NULL GROUP BY 2 ORDER BY 2;
COMMIT;
```

### Q-05 / Q-06 / Q-07

```sql
BEGIN TRANSACTION READ ONLY;
-- Q-05
SELECT role::text AS r, active, count(*) FROM users GROUP BY 2,3 ORDER BY 2,3;
SELECT CASE WHEN c.responsible_id IS NULL THEN 'sin_responsable' ELSE u.role::text END AS rol,
       CASE WHEN c.responsible_id IS NULL THEN '-' ELSE u.active::text END AS activo,
       CASE WHEN c.status IS NULL OR c.status NOT IN ('closed','cerrado','finalizado','cancelado') THEN 'abierto' ELSE 'cerrado' END AS estado,
       count(*)
  FROM cases c LEFT JOIN users u ON u.id=c.responsible_id GROUP BY 2,3,4 ORDER BY 2,3,4;
SELECT count(*) FROM cases c WHERE c.responsible_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id=c.responsible_id);
SELECT count(DISTINCT c.responsible_id) FROM cases c JOIN users u ON u.id=c.responsible_id
 WHERE u.active=false AND (c.status IS NULL OR c.status NOT IN ('closed','cerrado','finalizado','cancelado'));

-- Q-06
SELECT count(*), count(*) FILTER (WHERE starts_at >= now()) AS futuras, count(*) FILTER (WHERE starts_at < now()) AS pasadas FROM appointments;
SELECT status::text AS v, count(*), count(*) FILTER (WHERE starts_at >= now()) AS futuras FROM appointments GROUP BY 2 ORDER BY 3 DESC;
SELECT a.status::text, coalesce(u.role::text,'<sin_tecnico>'), coalesce(u.active::text,'-'), count(*)
  FROM appointments a LEFT JOIN users u ON u.id=a.technician_id WHERE a.starts_at >= now() GROUP BY 2,3,4;
SELECT count(*), count(DISTINCT a.technician_id) FROM appointments a JOIN users u ON u.id=a.technician_id
 WHERE a.starts_at>=now() AND a.status='booked' AND u.active=false;
SELECT count(*) FROM appointments WHERE technician_id IS NULL;
SELECT status::text, count(*) FROM appointments WHERE technician_id IS NULL GROUP BY 2;

-- Q-07
SELECT u.role::text, u.active, count(DISTINCT s.technician_id), count(s.id)
  FROM users u LEFT JOIN technician_weekly_schedule s ON s.technician_id=u.id GROUP BY 2,3;
SELECT u.role::text, u.active, count(DISTINCT av.technician_id), count(av.id), count(*) FILTER (WHERE av.starts_at>=now())
  FROM users u LEFT JOIN technician_availability av ON av.technician_id=u.id GROUP BY 2,3;
SELECT count(*) FROM users u WHERE u.role::text='tecnico' AND u.active
  AND NOT EXISTS (SELECT 1 FROM technician_weekly_schedule s WHERE s.technician_id=u.id);
SELECT count(*) FROM users u WHERE u.role::text='tecnico' AND u.active
  AND NOT EXISTS (SELECT 1 FROM technician_availability av WHERE av.technician_id=u.id);
COMMIT;
```

### Q-08 (descubrimiento + conteos)

```sql
BEGIN TRANSACTION READ ONLY;
SELECT tc.table_name, kcu.column_name, rc.delete_rule
  FROM information_schema.table_constraints tc
  JOIN information_schema.key_column_usage kcu ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
  JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name=tc.constraint_name
  JOIN information_schema.referential_constraints rc ON rc.constraint_name=tc.constraint_name
 WHERE tc.constraint_type='FOREIGN KEY' AND ccu.table_name='users' ORDER BY 2,3;
SELECT table_name, column_name, data_type FROM information_schema.columns
 WHERE table_schema='public'
   AND column_name IN ('actor','author','created_by','removed_by','updated_by','merged_by','ack_by','evaluation_started_by','user_id','owner_id')
 ORDER BY 2,3;
-- conteo por columna (una rama por tabla; ejemplo con tres)
SELECT 'appointments.technician_id', count(*), count(DISTINCT technician_id) FROM appointments WHERE technician_id IS NOT NULL
UNION ALL SELECT 'cases.responsible_id', count(*), count(DISTINCT responsible_id) FROM cases WHERE responsible_id IS NOT NULL
UNION ALL SELECT 'audit_log.actor', count(*), count(DISTINCT actor) FROM audit_log WHERE actor IS NOT NULL;
COMMIT;
```

### Q-09

```sql
BEGIN TRANSACTION READ ONLY;
WITH t AS (SELECT entity_id::bigint AS uid, created_at, (after->>'active')::boolean AS act
             FROM audit_log WHERE action='user.toggle_active'),
pairs AS (SELECT uid, created_at AS deact_at,
            (SELECT min(t2.created_at) FROM t t2 WHERE t2.uid=t.uid AND t2.act AND t2.created_at>t.created_at) AS react_at
            FROM t WHERE act=false)
SELECT (SELECT count(*) FROM pairs) AS ciclos,
  (SELECT count(*) FROM pairs WHERE react_at IS NOT NULL) AS con_reactivacion,
  (SELECT count(*) FROM panel_sessions s JOIN pairs p ON s.user_id=p.uid
     AND s.created_at > p.deact_at AND (p.react_at IS NULL OR s.created_at < p.react_at)) AS sesiones_en_inactividad,
  (SELECT count(*) FROM audit_log a JOIN pairs p ON a.created_at > p.deact_at
     AND (p.react_at IS NULL OR a.created_at < p.react_at)
     AND a.actor = (SELECT username FROM users u WHERE u.id=p.uid)) AS acciones_en_inactividad,
  (SELECT count(*) FROM audit_log a JOIN pairs p ON a.action='internal_chat.execution_started'
     AND a.created_at > p.deact_at AND (p.react_at IS NULL OR a.created_at < p.react_at)
     AND a.actor = (SELECT username FROM users u WHERE u.id=p.uid)) AS ejecuciones_en_inactividad;
SELECT created_at::date, count(*) FROM audit_log WHERE action='user.toggle_active' GROUP BY 2 ORDER BY 2;
SELECT count(*), count(*) FILTER (WHERE expires_at <= now()) FROM panel_sessions;
COMMIT;
```

### Q-10

```sql
BEGIN TRANSACTION READ ONLY;
SELECT status::text, count(*), count(*) FILTER (WHERE starts_at>=now()), count(*) FILTER (WHERE starts_at<now())
  FROM appointments GROUP BY 2 ORDER BY 3 DESC;
SELECT count(*) FROM appointments WHERE status::text='booked' AND starts_at<now();
SELECT count(*) FROM appointments WHERE starts_at < created_at;
SELECT timezone, count(*) FROM appointments GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*), count(DISTINCT appointment_id),
  (SELECT count(*) FROM (SELECT appointment_id FROM appointment_history WHERE action='rescheduled' GROUP BY 1 HAVING count(*)>1) t)
  FROM appointment_history WHERE action='rescheduled';
SELECT action, count(*) FROM appointment_history GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM appointments WHERE (local_start AT TIME ZONE timezone) <> starts_at;
SELECT count(*) FROM appointments WHERE ends_at <> starts_at + make_interval(mins => duration_minutes);
SELECT key, left(value::text,40) FROM settings WHERE key LIKE 'hours.%';
COMMIT;
```

### Q-11

```sql
BEGIN TRANSACTION READ ONLY;
SELECT count(*) FROM (SELECT conversation_id FROM cases WHERE conversation_id IS NOT NULL GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*) FROM (SELECT customer_id, technician_id, starts_at FROM appointments GROUP BY 1,2,3 HAVING count(*)>1) t;
SELECT count(*), count(DISTINCT dedupe_key) FROM domain_events WHERE dedupe_key IS NOT NULL;
SELECT count(*) FROM (SELECT dedupe_key FROM domain_events WHERE dedupe_key IS NOT NULL GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*), count(DISTINCT idempotency_key) FROM notification_operations WHERE idempotency_key IS NOT NULL;
SELECT count(*) FROM (SELECT idempotency_key FROM notification_operations WHERE idempotency_key IS NOT NULL GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*), count(wamid), count(DISTINCT wamid) FROM messages;
SELECT count(*) FROM messages WHERE request_id IS NOT NULL;
SELECT count(*) FROM messages WHERE delivery_status IS NOT NULL;
SELECT count(*) FROM audit_log WHERE after ? 'request';
SELECT count(*) FROM audit_log WHERE after ? 'request_id';
SELECT action, count(*) FROM audit_log WHERE after ? 'request_id' GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM (SELECT (after->>'request_id') AS rid, action FROM audit_log
  WHERE after ? 'request_id' GROUP BY 1,2 HAVING count(*)>1) t;
SELECT count(*), count(*) FILTER (WHERE attempt_number > 1) FROM notification_attempts;
COMMIT;
```

### Q-12

```sql
BEGIN TRANSACTION READ ONLY;
SELECT state::text, count(*) FROM conversations GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM conversations WHERE state::text='human' AND responsible_id IS NULL;
SELECT count(*) FROM conversations c JOIN users u ON u.id=c.responsible_id WHERE u.active=false;
SELECT coalesce(u.role::text,'sin_responsable'), count(*) FROM conversations c
  LEFT JOIN users u ON u.id=c.responsible_id GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM conversations c WHERE c.state::text='closed' AND EXISTS (
  SELECT 1 FROM cases k WHERE k.conversation_id=c.id
   AND (k.status IS NULL OR k.status NOT IN ('closed','cerrado','finalizado','cancelado')));
SELECT count(*) FROM conversations c WHERE c.state::text='closed' AND EXISTS (
  SELECT 1 FROM appointments a WHERE a.customer_id=c.customer_id AND a.starts_at>=now() AND a.status::text='booked');
SELECT count(*) FILTER (WHERE previous_conversation_id IS NOT NULL), count(*) FROM conversations;
SELECT count(*) FROM (SELECT customer_id FROM conversations WHERE state::text<>'closed' GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*) FILTER (WHERE state::text='closed' AND closed_at IS NULL),
       count(*) FILTER (WHERE state::text<>'closed' AND closed_at IS NOT NULL) FROM conversations;
SELECT count(*) FROM messages m JOIN conversations c ON c.id=m.conversation_id
  WHERE c.closed_at IS NOT NULL AND m.created_at > c.closed_at;
SELECT count(*), count(DISTINCT conversation_id) FROM conversation_events WHERE event='state_change';
SELECT count(*), count(DISTINCT entity_id) FROM audit_log WHERE action='conversation.state_changed';
SELECT coalesce(cause,'<null>'), count(*) FROM conversation_events WHERE event='state_change' GROUP BY 2 ORDER BY 2 DESC LIMIT 12;
SELECT action, count(*) FROM audit_log WHERE action LIKE 'conversation.%' GROUP BY 2 ORDER BY 2 DESC;
COMMIT;
```

### Q-13

```sql
BEGIN TRANSACTION READ ONLY;
SELECT count(*), count(*) FILTER (WHERE archived_at IS NOT NULL) FROM customers;
SELECT state::text, count(*) FROM customers GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM customers cu WHERE cu.archived_at IS NOT NULL AND EXISTS (
  SELECT 1 FROM cases k WHERE k.customer_id=cu.id
   AND (k.status IS NULL OR k.status NOT IN ('closed','cerrado','finalizado','cancelado')));
SELECT count(*) FROM customers cu WHERE cu.archived_at IS NOT NULL AND EXISTS (
  SELECT 1 FROM appointments a WHERE a.customer_id=cu.id AND a.starts_at>=now() AND a.status::text='booked');
SELECT count(*) FROM customers cu WHERE cu.archived_at IS NOT NULL AND EXISTS (
  SELECT 1 FROM conversations c WHERE c.customer_id=cu.id AND c.state::text<>'closed');
SELECT action, count(*) FROM audit_log
 WHERE action IN ('customer.archived','customer.unarchived','customer.auto_unarchived','customer.auto_created',
                  'customer.cycle_restarted','customer.state_change','customer.state_derived')
 GROUP BY 2 ORDER BY 2 DESC;
SELECT count(*) FROM (SELECT lower(btrim(email)) FROM customers
  WHERE email IS NOT NULL AND btrim(email)<>'' GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*) FROM (SELECT phone_e164 FROM customers GROUP BY 1 HAVING count(*)>1) t;
SELECT count(*) FILTER (WHERE merged_into_customer_id IS NOT NULL) FROM customers;
SELECT count(*) FILTER (WHERE m.created_at < cu.archived_at), count(*) FILTER (WHERE m.created_at >= cu.archived_at)
  FROM messages m JOIN conversations c ON c.id=m.conversation_id JOIN customers cu ON cu.id=c.customer_id
 WHERE cu.archived_at IS NOT NULL AND m.direction::text='inbound';
COMMIT;
```

### Q-14 / Q-15 (logs; solo agregados, sin payloads ni IPs)

```bash
# distribución de status y totales del proxy (ventana = vida del contenedor)
docker exec lumat-nginx-1 sh -c 'cat /var/log/nginx/access.log' </dev/null \
 | awk '{c[$9]++} END {for (x in c) print c[x], x}' | sort -rn

# 4xx/5xx por ruta normalizada (IDs -> :n, sin query)
docker exec lumat-nginx-1 sh -c 'cat /var/log/nginx/access.log' </dev/null \
 | awk '{st=$9;p=$7;gsub(/[0-9]+/,":n",p);sub(/\?.*/,"",p); if (st ~ /^[45]/) c[p" "st]++} END {for (x in c) print c[x], x}' | sort -rn | head -15

# volumen por prefijo de endpoint (Q-15)
docker exec lumat-nginx-1 sh -c 'cat /var/log/nginx/access.log' </dev/null \
 | awk 'BEGIN{split("/panel/api/cases /panel/api/clients /panel/api/appointments /panel/api/conversations /panel/api/users /panel/api/technicians /panel/api/settings /panel/api/notifications /panel/api/chat /panel/app/ /panel/ws",pref," ")}
        {p=$7; sub(/\?.*/,"",p); for(i in pref) if (index(p,pref[i])==1) t[pref[i]" "$9]++}
        END {for (x in t) print t[x], x}' | sort -rn | head -40

# distribución de status de acceso de la API y 5xx por ruta
docker logs lumat-api-1 2>&1 | grep 'HTTP/1.1"' \
 | awk '{for(i=1;i<=NF;i++) if ($i ~ /^HTTP\/1\.1"$/) {st=$(i+1); p=$(i-1); break}
        gsub(/[0-9]+/,":n",p); sub(/\?.*/,"",p); s[st]++; if (st ~ /^5/) e[p]++}
        END {for (x in s) print "api_status", x, s[x]; for (x in e) print "api_5xx", e[x], x}'

# categorías de ERROR normalizadas (top 15, truncado a 110 chars)
docker logs lumat-api-1 2>&1 | grep '^ERROR' \
 | sed -E 's/[0-9]+/N/g; s/[0-9a-f-]{8,}/H/g' | cut -c1-110 | sort | uniq -c | sort -rn | head -15
```

### Consultas no ejecutadas (no bloquean, quedan propuestas)

- **Ventana de 30–90 días de logs**: requiere retención de logs mayor a la vida del contenedor (cambio de infraestructura, **no autorizado**).
- **Telemetría de `code` por respuesta**: requiere instrumentación en la API (**no autorizado** en esta etapa).
- **Percentiles de latencia**: no hay `request_time` en el formato de log actual; se propone capturarlo si se autoriza.
- **Analítica de pantallas (Q-15)**: no existe; se propone declaración del owner o analítica de aplicación (**no autorizado** instalar).

---

## I. Documentación y Engram

- **Documento**: `odd/analysis/f3/verificacion-productiva-f3.md` (este archivo; nuevo, no versionado, artefacto separado).
- **Consolidación maestra** (intacta): `odd/analysis/f3/consolidacion-maestra.md`.
- **Observaciones de Engram previas conservadas**: 7570 (handoff F3), 7573 (diagnóstico), 7574 (D1–D14), 7575 (propuesta U1–U6), 7578–7600 (auditorías de los 5 bloques), 7602 (handoff de auditorías), 7605 (consolidación maestra).
- **Observación nueva de Engram**: `odd/asistente-consistencia-f3/verificacion-productiva-f3` — resultados de Q-01…Q-15, impacto sobre P/T/B, hallazgos nuevos HN-01…HN-05, bloqueos restantes, referencias históricas.
- **Resumen de sesión**: registrado en Engram al cierre.

---

## Veredicto

**F3 — PRODUCTION VERIFICATION COMPLETE WITH BLOCKERS**

- **Verificaciones completas sobre 15**: **13** (Q-01, Q-02, Q-03, Q-04, Q-05, Q-06, Q-07, Q-08, Q-10, Q-11, Q-12, Q-13, Q-14).
- **Verificaciones parciales**: **2** (Q-09 sin correlación request↔sesión y con n=3 ciclos; Q-15 sin analítica de pantallas y con ventana de 5,2 días).
- **Verificaciones bloqueadas**: **0**.
- **Verificaciones no aplicables**: **0**.
- **Subdecisiones listas para evaluación sobre 13**: **13** → 7 **READY FOR PRODUCT DECISION** (P-01, P-02, P-04, P-06, P-07, P-09, P-13) y 6 **READY WITH CONDITIONS** (P-03, P-05, P-08, P-10, P-11, P-12). Ninguna **BLOCKED**. Ninguna aprobada.
- **Bloqueos restantes**: 3 condicionantes de implementación — B-09 (sesiones y ejecuciones tras desactivación: falta correlación), B-14 (ventana y telemetría de `code`), B-15 (analítica de pantallas). 12 bloqueos resueltos.
- **Hallazgos nuevos**: HN-01 (sin usuarios `operador` vs elegibilidad de conversaciones), HN-02 (0 casos manuales; todo viene de conversaciones), HN-03 (ruido de 17 739 handshakes WS sin sesión — fuera de F3), HN-04 (sesiones de panel de ~60 días, 92 vigentes), HN-05 (`after.request` en 0: el gate de idempotencia del panel no dejó metadata). Ninguno amplía el alcance automáticamente.
- **Próximo paso recomendado**: llevar al owner las **7 subdecisiones READY** en el orden de las olas de la consolidación (Ola 1: P-13 y P-07; Ola 2: P-09 → aquí ya tienen evidencia productiva) y resolver **HN-01** junto con P-04/P-02, que es la única decisión nueva que exige pronunciamiento de producto antes de poder implementar la matriz de conversaciones. No se implementa nada hasta que el owner apruebe.

**Detenerse aquí. Esperar instrucciones del owner. No comenzar la implementación de F3.**
