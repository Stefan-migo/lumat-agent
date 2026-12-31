# ISSUES-F4 — Histórico de costos LLM (panel-costos-historico)

Iniciativa F4 del programa ISSUES LUMAT. Rama `odd/panel-costos-historico`, base `origin/main` @ `75d8141ba7446905aca9afc5ab952d1eec112a24`.
Dos unidades en una entrega: **F4.1** integridad y cobertura de la medición; **F4.2** visualización histórica en Configuración → Costos.

## Specs

- **S1** — "F4.1 — Integridad y cobertura de la medición de costos." · "El objetivo es conocer el consumo económico estimado de Lumat con la mayor cobertura posible, sin introducir cambios en su comportamiento operativo."
- **S2** — "La medición económica para informes y la política de control de gasto tienen responsabilidades distintas." · "No basta con mantener los mismos valores numéricos de los límites si la nueva contabilización cambia cuándo se activan." · "No permitas que los nuevos costos registrados provoquen bloqueos o alertas que antes no se producían." · "Incluye pruebas de regresión específicas que demuestren esta separación."
- **S3** — "Incorpora la estimación económica del modelo utilizado por el asistente interno, incluyendo google/gemini-2.5-flash mediante OpenRouter." · "No hardcodear supuestos sobre el modelo activo." · "Resolver tarifas considerando modelo y proveedor cuando corresponda." · "No inventar precios." · "Diferenciar tarifa desconocida de costo cero." · "Conservar precisión monetaria y trazabilidad de las tarifas." · "No modificar el historial almacenado cuando cambien los precios."
- **S4** — "Aprovecha assistant_metadata.cost_calls para reconstruir estimaciones económicas históricas cuando existan modelo, tokens y una tarifa de referencia justificable." · "No sobrescribir los registros históricos originales." · "No contabilizar dos veces costos previamente registrados." · "Distinguir valores registrados de estimaciones reconstruidas." · "No presentar una tarifa actual como tarifa histórica verificada." · "Cuando no sea posible reconstruir un costo fiable, indicar cobertura parcial o costo no disponible." · "No modificar datos de producción."
- **S5** — "Incorpora la medición de los consumidores identificados: app/chat/phrasing.py, app/chat/assistant/verification.py, app/services/relations.py." · "Verifica que cada llamada se atribuya al origen correcto, evitando duplicidades y preservando el flujo funcional existente." · "La ausencia de información de consumo o una falla del registro económico no debe interrumpir la atención de clientes ni el funcionamiento del asistente."
- **S6** — "Prioriza la solución más sencilla que permita cubrir correctamente los requisitos." · "No almacenar prompts, respuestas, contenido de conversaciones, credenciales ni API keys." · "Evita una arquitectura contable sobredimensionada." · "Se autorizan migraciones aditivas locales y su prueba sobre bases desechables. No se autorizan migraciones destructivas, modificaciones masivas de datos existentes ni ejecución en producción."
- **S7** — "Ubicación: Configuración → Costos." · "Conservar las funcionalidades actuales de configuración de costos, límites y precio Meta." · "Incorporar una sección integrada denominada \"Histórico de gasto\"."
- **S8** — "Hoy." · "Semana." · "Mes." · "Año." · "Rango personalizado." · "Utilizar la zona horaria configurada para el negocio." · "Implementar agrupaciones temporales adecuadas al periodo seleccionado y documentar claramente los límites de cada periodo." · "Diferenciar el corte horario del histórico del corte operativo UTC existente cuando corresponda."
- **S9** — "Gasto estimado del periodo." · "Gasto del periodo anterior comparable." · "Variación porcentual." · "Gasto acumulado desde el inicio del histórico disponible." · "La comparación debe ser coherente con la duración del periodo transcurrido." · "No mostrar porcentajes engañosos cuando el periodo anterior sea cero o no exista información suficiente."
- **S10** — "Implementar un gráfico de barras integrado con el sistema de diseño actual." · "Sin dependencias nuevas salvo necesidad demostrada." · "Etiquetas y valores legibles." · "Adaptación responsive." · "Accesibilidad mediante información textual equivalente." · "Agrupación temporal según el periodo." · "Sin scroll horizontal de página en móvil."
- **S11** — "Mostrar como mínimo: Chatbot WhatsApp. Asistente interno. Otros procesos LLM, cuando corresponda. Tarifas Meta / WhatsApp. Subtotal LLM. Total estimado." · "Cada origen debe mostrar su monto y participación porcentual cuando la cobertura permita calcularla correctamente." · "Los tokens pueden incluirse como información secundaria cuando estén disponibles, sin mezclar métricas incompletas como si fueran totales." · "Moneda principal: USD."
- **S12** — "Incluir una nota discreta y comprensible que permita identificar: Que los valores son estimaciones. Desde cuándo existe información disponible. Si existen periodos con cobertura incompleta. Si hay modelos sin tarifa conocida. Si existen importes reconstruidos históricamente. Que el consumo externo a Lumat con una API key compartida no está incluido." · "No mostrar $0 como equivalente a información desconocida." · "No saturar la interfaz con explicaciones técnicas."
- **S13** — "Estados de interfaz: Cargando. Sin consumo registrado. Cobertura parcial. Error con reintento. Datos disponibles." · "Respetar web/DESIGN_SYSTEM.md, las convenciones visuales del panel y los componentes existentes." · "Actualizar la entrada de Configuración del sistema de diseño." · "Entregar evidencia visual desktop y mobile de los estados principales."
- **S14** — "Implementar el endpoint administrativo de consulta histórica propuesto: GET /panel/api/costs/history" · "Acceso exclusivo para administradores." · "Validación de rangos y fechas." · "Agregación eficiente en base de datos." · "Consistencia entre serie temporal, subtotales, total y acumulado." · "Separación entre proyectos si corresponde al modelo existente." · "Sin exposición de credenciales ni información conversacional." · "Compatibilidad con los endpoints actuales."
- **S15** — "Evaluar los índices propuestos mediante el patrón real de consulta y evidencia de rendimiento. No agregar índices únicamente por presunción." · "Verificar el número de migración disponible antes de crear nuevas migraciones, considerando el trabajo concurrente de otros agentes."
- **S16** — Criterios: "El gasto del asistente deja de aparecer como cero cuando existe consumo conocido y tarifa disponible." · "Los tres consumidores anteriormente omitidos quedan instrumentados." · "Los costos desconocidos se distinguen de los costos nulos reales." · "La recuperación histórica no duplica ni sobrescribe importes." · "Cambiar tarifas no altera silenciosamente importes históricos registrados." · "Una misma llamada no se contabiliza dos veces." · "Los nuevos registros económicos no modifican el comportamiento de los límites operativos." · "Los resultados respetan la zona horaria del negocio y los cambios de horario." · "Las sumas económicas son consistentes." · "Los permisos administrativos están protegidos." · "La interfaz funciona correctamente en escritorio y móvil." · "Los errores de contabilización no interrumpen los flujos LLM existentes." · "Incluye pruebas de regresión y casos límite relevantes."
- **S17** — Fuera de alcance: "Integración con APIs de facturación de proveedores." · "Consulta de cuentas externas." · "Consumo externo a Lumat." · "Modificación de límites o políticas de bloqueo." · "Editor administrativo de tarifas LLM." · "Exportación CSV." · "Nuevos presupuestos o sistemas de facturación." · "Rediseño completo de Configuración." · "Modificaciones de datos productivos." · "F5–F9."
- **S18** — Decisiones del propietario: D1 "Utilizar explícitamente \"Gasto estimado\". No presentar estimaciones internas como facturación real del proveedor." · D2 "Incluir las tarifas Meta como origen independiente dentro del gasto total, manteniendo visible el subtotal exclusivo de LLM." · D3 rango personalizado aprobado. · D4 "Corregir la medición económica del asistente sin modificar el comportamiento actual de los límites operativos, bloqueos, modos conservadores ni alertas." · D5 "Incorporar la medición de los consumidores identificados que actualmente no están contabilizados."
- **S19** — "No realices push, PR, merge, deploy, acceso al VPS ni operaciones remotas." (rigen también para subagentes: "No deben acceder a raw.githubusercontent.com ni utilizar otros mecanismos remotos sin autorización".)

## Contrato

### Medición (ledger) — fuente de informes

Tabla nueva `llm_usage_events` (migración aditiva `092`). La medición **no** escribe `messages.cost_llm` ni `internal_chat_messages.cost_llm`; esas columnas siguen siendo la única fuente del control operativo (`conversation_cost_state`, `daily_cost_state`, `internal_thread_cost_state`, `maybe_alert_owner`, `daily_spend`, `spend_snapshot`).

| Columna | Tipo | Nota |
|---|---|---|
| `id` | bigserial PK | |
| `created_at` | timestamptz NOT NULL DEFAULT now() | hora UTC de la llamada |
| `origin` | text NOT NULL | `chatbot` \| `assistant` \| `other` |
| `purpose` | text | `classify_intent`, `respond`, `summary`, `phrasing`, `planner`, `planner_repair`, `planner_guardrails_repair`, `memory_capture`, `responder`, `title`, `verification`, `relations_judge` |
| `provider` | text | `deepseek` \| `openrouter` \| `openai` \| NULL |
| `model` | text | cadena tal como se pidió al proveedor |
| `prompt_tokens`, `completion_tokens` | integer NULL | NULL = proveedor no informó usage |
| `cost_usd` | numeric(12,6) NULL | **NULL = tarifa desconocida**; 0 = costo nulo real |
| `rate_in_per_1m`, `rate_out_per_1m` | numeric(12,6) NULL | tarifa aplicada al escribir |
| `rate_source` | text | `builtin:<effective_date>` \| `setting` \| `unknown` |
| `rate_effective_date` | date NULL | vigencia declarada de la tarifa |
| `dedupe_key` | text NOT NULL UNIQUE | idempotencia |
| `message_id` | bigint NULL | vínculo informativo, sin FK; índice parcial para excluir del legacy las llamadas ya registradas en el ledger |

Sin prompts, respuestas, contenido, credenciales ni API keys.

`dedupe_key`:
- chatbot (`classify_intent`/`respond`/`summary`): `chatbot:<purpose>:<message_id>` si `message_id > 0`, si no `chatbot:<purpose>:<uuid4>`.
- assistant: `assistant:<purpose>:<request_id>:<call_key>` (reutiliza el `call_key` existente, p. ej. `assistant:planner:123:run-abc:planner`).
- phrasing: `chatbot:phrasing:<uuid4>`; verification: `assistant:verification:<uuid4>`; relations: `other:relations_judge:<uuid4>`.
- Inserción con `INSERT ... ON CONFLICT (dedupe_key) DO NOTHING` dentro de savepoint; **nunca** lanza hacia el llamador (loguea y devuelve None).

`record_llm_cost(...)` (control) conserva exactamente su comportamiento actual y además, cuando se le pasa `origin`/`purpose`/`provider`, escribe la fila del ledger. Los tres consumidores nuevos llaman **solo** a `record_llm_usage(...)` (nunca a `record_llm_cost`).

### Tarifas de medición (`MEASUREMENT_RATES` + setting `cost.measurement_rates`)

Independientes de `cost.llm_rates`/`LLM_RATES` (control). Resolución: setting `cost.measurement_rates[model]` o `[provider:model]` → `MEASUREMENT_RATES[model]` → `MEASUREMENT_RATES[provider:model]` → desconocida (`cost_usd = NULL`, `rate_source = 'unknown'`).

| model | provider | input /1M | output /1M | rate_source | effective_date | procedencia |
|---|---|---|---|---|---|---|
| `deepseek-chat` | deepseek | 0.27 | 1.10 | `builtin:2026-09-11` | 2026-09-11 | tarifa de referencia del repo desde 2026-09-11; la página pública de DeepSeek al 2026-12-30 lista `deepseek-flash`/`deepseek-v4-pro`, no `deepseek-chat` |
| `gpt-4o-mini` | openai | 0.15 | 0.60 | `builtin:2026-09-11` | 2026-09-11 | tarifa de referencia del repo desde 2026-09-11 |
| `google/gemini-2.5-flash` | openrouter | 0.30 | 2.50 | `builtin:2026-09-25` | 2026-09-25 | precio de lista de Google Gemini API para Gemini 2.5 Flash (texto/imagen/video), observado 2026-09-25; modelo retirado de los listados de Google y OpenRouter al 2026-12-30 |

Nunca se recalcula una fila ya escrita.

### Histórico — `GET /panel/api/costs/history`

Admin only (`require_admin_json`). Query: `range=day|week|month|year|custom`, `from`, `to` (YYYY-MM-DD, solo `custom`).
422 si: `custom` sin `from`/`to`; fecha inválida; `to < from`; `from < 2000-01-01`; span > 1096 días. `range` inválido → 422.

Ventanas (fechas locales en `get_hours_timezone(session)`, inclusivas):

| range | from..to | previous | bucket |
|---|---|---|---|
| day | hoy..hoy | ayer | `hour` (24) |
| week | hoy-6..hoy | hoy-13..hoy-7 | `day` |
| month | día 1 del mes local..hoy | día 1 del mes anterior..mismo día (clampeado) | `day` |
| year | 1 ene del año local..hoy | 1 ene del año anterior..mismo mes/día (clampeado) | `month` |
| custom | from..to | ventana previa de igual largo | `day` si N≤62, `week` si N≤366, `month` si no |

`week` bucket `day` = días locales; `month` bucket `week` = semanas ISO (lunes).

Respuesta 200:

```json
{
  "range": "month",
  "timezone": "America/Santiago",
  "from": "2026-12-01",
  "to": "2026-12-30",
  "bucket": "day",
  "series": [
    {"start": "2026-12-01", "chatbot_usd": 0.0, "assistant_usd": 0.0, "other_usd": 0.0,
     "llm_usd": 0.0, "meta_usd": 0.0, "total_usd": 0.0, "unknown_events": 0}
  ],
  "totals": {"chatbot_usd": 0.0, "assistant_usd": 0.0, "other_usd": 0.0, "llm_usd": 0.0,
             "meta_usd": 0.0, "total_usd": 0.0, "unknown_events": 0},
  "previous": {"from": "2026-11-01", "to": "2026-11-30", "total_usd": 0.0,
               "delta_percent": null, "available": true},
  "lifetime": {"total_usd": 0.0, "llm_usd": 0.0, "meta_usd": 0.0, "first_recorded_date": "2026-09-11"},
  "tokens": {"prompt": 0, "completion": 0, "partial": true},
  "coverage": {"history_start": "2026-09-11", "partial": false, "unknown_rate_events": 0,
               "reconstructed_events": 0, "includes_legacy": true}
}
```

- `series[].start`: fecha local `YYYY-MM-DD` (bucket `hour`: `YYYY-MM-DDTHH:00` local).
- `totals.llm_usd = chatbot_usd + assistant_usd + other_usd`; `totals.total_usd = llm_usd + meta_usd`; idem cada bucket.
- `previous.delta_percent = round((total - prev) / prev * 100, 1)` si `prev > 0` y `available`, si no `null`.
- `previous.available = false` si la ventana previa empieza antes de `history_start` o no tiene datos.
- `lifetime`: acumulado desde el inicio del histórico disponible (legacy + ledger + meta).
- `coverage.history_start`: primera fecha local con cualquier dato (legacy, ledger o meta), `null` si no hay ninguno.
- `coverage.partial = from < history_start`.
- `coverage.unknown_rate_events`: filas del ledger en la ventana con `cost_usd IS NULL`.
- `coverage.reconstructed_events`: entradas `cost_calls` reconstruidas en la ventana.
- `coverage.includes_legacy`: la ventana incluye algún monto derivado de columnas legacy.
- `tokens.partial = true` siempre (solo existen tokens de ledger + `cost_calls` legacy).

Fuentes:
1. Ledger `llm_usage_events` para `created_at >= ledger_start` (`MIN(created_at)` del ledger).
2. Legacy `< ledger_start`:
   - chatbot: `SUM(messages.cost_llm)` por `messages.created_at`.
   - assistant: `internal_chat_messages.assistant_metadata->'cost_calls'` expandido: `cost > 0` → registrado; `cost == 0` con tokens → reconstruido con la tarifa de medición (si la tarifa es desconocida → `unknown_events`, no $0); filas con `cost_llm > 0` sin `cost_calls` → registrado.
   - other: 0 (sin historia).
3. `SUM(messages.cost_meta)` → `meta_usd` en **todos** los periodos.

Sin cambios de datos: no hay backfill; la reconstrucción es de lectura.

### Frontend

Componente nuevo `web/src/components/domain/CostHistoryCard.tsx` montado en `Settings.tsx` sección `costs`, debajo de la card "Gasto actual". Sin dependencias nuevas. Gráfico de barras propio (CSS/SVG) con tabla equivalente para lectores de pantalla. La card "Gasto actual" se conserva intacta en números (es la vista de control) y su descripción aclara que es la cifra usada para los límites.

## Tasks

- **T1** (S1–S6, S14) Ledger `llm_usage_events` + migración 092 + modelo + tarifas de medición + `record_llm_usage` + instrumentación de 5 call sites existentes y 3 nuevos + pruebas de separación control/medición. Route: worker A. Commits (PR 1): `cf09a686f` (ledger, migración e instrumentación) y `be071eaf5` (transacción operativa viva ante fallo de tarifa).
- **T2** (S4, S14, S15) `cost_history` (ledger + legacy reconstruido + meta) + `GET /panel/api/costs/history` + validación + permisos + evidencia EXPLAIN de índices + tests. Route: worker A. Commits (PR 2): `bf4b94de2` (endpoint histórico) y `cf1ef8f94` (comparación previa no disponible), `0337fe2ed` (fila del ledger anclada al reloj del test).
- **T3** (S7–S13) `CostHistoryCard` + tipos + estados + CSS responsive + stories + tests + entrada `DESIGN_SYSTEM.md`. Route: worker B. Commits (PR 3): `d989f59b9` (card y estados), `ac4ed44de` (script de captura verificado), `0dd90512f` (gráfico, jerarquía y móvil), `f412f7495` (etiquetas del año y fixtures coherentes), `48b055dd4` (rango tipado), `268a060c1` (acumulado del año alineado con el periodo) y `9c1eaf5a1` (bucket sin tarifa rotulado).
- **T4** (S16, S19) Integración, gates backend/frontend, evidencia visual desktop/mobile, verificación independiente, commits por slice y review nativa. Route: parent. Commit: este mismo commit de docs (ficha + 18 PNG). Base final integrada: `origin/main` `4a48ffa16`.

Slice boundary: T1, T2 y T3 superan la guía de ~400 líneas por slice (1093 / 1379 / 973 líneas con tests); la entrega se publica como **4 PRs encadenados por responsabilidad** (ledger → endpoint → interfaz → documentación y evidencia), cada uno funcional sobre su base, sin dependencias hacia código aún no disponible.

## Log

- **L11** — Entrega (2026-12-31, continuación). El propietario aceptó el resultado funcional y visual y **deshabilitó RDD solo para este clon** (`clone-local: off`); no se reactiva, no se abren reviews nuevas y las lineages anteriores quedan como están, sin atribuirles aprobaciones. **Integración**: `origin/main` `4a48ffa16` mergeado en la rama; sin conflictos (main no tocó archivos de F4 ni agregó migraciones, así que `092` no colisiona); chequeo semántico: los módulos nuevos de main (`contextual_contexts`, `contextual_resolver`) no hacen llamadas LLM, no abren call sites sin instrumentar. **Corrección de datos**: en la evidencia anual el periodo mostraba USD 179.45 y el acumulado USD 214.90 aunque ambos arrancan el 2026-01-01; el endpoint real ya hacía coincidir ambas ventanas cuando `history_start` cae en el mismo año, así que era una **inconsistencia del fixture sintético** de la story `year`. `lifetime` corregido a `{ total_usd: 179.45, llm_usd: 162.05, meta_usd: 17.4 }` (la aritmética de las semillas: chatbot 120.508 + assistant 39.742 + other 1.800 = 162.050; meta 17.400) y el script de captura ahora **falla** si el acumulado y el periodo difieren; evidencia anual regenerada. **Gates sobre el candidato definitivo** (`origin/main` `4a48ffa16`): ver informe de entrega. **RDD**: `receipt-driven development: off (decided by clone_local)`.

- **L10** — Cierre técnico local (2026-12-31, continuación). **Recuperación oficial** de `review-926da79e0fc4386c`: `recover` con los seis inputs nativos (`disposition=scope_changed`, `successorLineage=review-f4-history-20261231`, `actor=stefan`), aprobada en la UI del host; predecesora intacta. La sucesora quedó en `stop` terminal por `lens_context_budget_exceeded` (39 paths / 5015 líneas, incluye los merges de main): el contrato manda reducir alcance y abrir transacción nueva. Se abrió una review nueva del rango de correcciones (`review-5abe78e92380b2b3`, 9 archivos / 724 líneas, lentes resilience/readability/reliability): 3 revisores + refuter corrieron; el refuter reportó R3-001 BLOCKER **falso positivo** (afirmaba que faltaba el import de `CostHistoryRange`, que sí existe en la línea 17 y compila); se aplicó una corrección mínima real (constante tipada `COSTS_STORY_RANGE` en vez de `as CostHistoryRange`, commit `b7f07cb9f`) y se capturó el plan (4 líneas). El **validador dirigido volvió a fallar por `binding_mismatch` del proveedor** (recibido `4ac9846c…`, esperado `8634c3ae…`), el mismo defecto observado en la lineage predecesora. **Gráfico anual móvil**: bucket `month` con eje distribuido y valores por barra ocultos en pantallas angostas con >7 barras (`data-many-values`), tabla accesible intacta. **Fixtures**: año coherente (historial 2026-01-01, acumulado 214.90, sin comparación 2025); el endpoint real ya exigía `prev_start >= history_start` y se añadió la regresión `test_previous_comparison_requires_history_covering_the_previous_window`. **Merge local** de `origin/main` `18f4b81ef` (PRs #1053–#1055): único conflicto en `tests/integration/test_migrations.py`, resuelto conservando 091 y 092; referencia de respaldo `f4-backup-pre-close`. **Gates** sobre el árbol integrado: `shape` exit 3 (superficies de forma), `quick` verde, `full` EXIT=0 (24m35s), `npm ci` offline + `npm run build` + `npm test` (137 archivos / 1914 tests) verdes, capturas 18 verificadas.

- **L9** — Cierre técnico local (2026-12-31). (a) **Recuperación oficial**: `recover` con los seis inputs nativos (`predecessorLineage=review-926da79e0fc4386c`, revisión `0db2e0fa…`, `disposition=scope_changed`, `successorLineage=review-f4-history-20261231`, `actor=stefan`), autorizado en UI del host; la predecesora quedó intacta. La sucesora quedó en `stop` terminal con `lens_context_budget_exceeded` (candidato de 39 paths / 5015 líneas porque incluía los merges de main): el contrato indica reducir el alcance y abrir una transacción nueva. (b) **Gráfico anual móvil**: el bucket `month` usa el eje distribuido (ene/abr/ago/dic 2026) y los valores por barra se ocultan en pantallas angostas cuando hay más de 7 barras (`data-many-values`), conservando la tabla accesible con los importes exactos. (c) **Consistencia de fixtures**: el fixture anual comparaba contra 2025 con historial iniciado en sep-2026 y acumulado menor que el año; corregido (historial desde 2026-01-01, acumulado 214.90, `previous.available=false`). El endpoint real ya exige `prev_start >= history_start`; se añadió la regresión `test_previous_comparison_requires_history_covering_the_previous_window`. (d) **Merge local** de `origin/main` `18f4b81ef` (PRs #1053–#1055) con conflicto solo en `tests/integration/test_migrations.py`, resuelto conservando 091 y 092; referencia de respaldo `f4-backup-pre-close`.

- **L8** — Ronda acotada de refinamiento visual y estabilización (2026-12-31). (a) **Desborde horizontal**: causa `table.visually-hidden` (una tabla expande su ancho mínimo aunque tenga `width:1px`); se envolvió la tabla en un `div.visually-hidden` y se conservó la información equivalente. Medido en 320/375/390/768/1280 px: `scrollWidth == clientWidth` en card y sección (antes: 1314–1448 px en 390 y 1314–1924 px en 1280). El script de captura ahora **falla** ante desborde. (b) **Gráfico**: eje distribuido para series densas (>16 barras) con marcas cada ~1/3 (sin rótulos cortados), valores compactos adaptativos y etiquetas por barra solo cuando caben (≤14); 30 barras de mes, 7 de semana, 12 de año. (c) **Jerarquía**: el importe del periodo es la métrica principal (hero), con periodo anterior y acumulado como secundarias separadas. (d) **Densidad**: las notas metodológicas se agruparon en el desplegable "Cómo calculamos estos costos"; quedan siempre visibles la identificación de estimación, la cobertura parcial y los eventos sin tarifa conocida. (e) **Móvil**: selector en grilla 3+2 (Personalizado ya no queda aislado), importes con `white-space: nowrap`, desglose compacto, menos altura. Los dos selectores "Costos" consecutivos son la arquitectura compartida de Configuración (grupo `cost-group` con una única sección `Costos`), no una redundancia de F4: se documenta como seguimiento y no se toca la navegación global. (f) **R3-001/R4-003**: test determinista reprodujo que un error de BD al resolver la tarifa abortaba la transacción operativa; corregido moviendo la resolución dentro del savepoint. Además `test_missing_usage_is_unknown_not_zero` era dependiente del reloj y se ancló al reloj del test. (g) **Lineage** `review-926da79e0fc4386c`: sigue en `correction_required`; el workspace cambió de alcance (`action: recover`, `scope_changed`) y el proveedor pide selección de untracked; requiere decisión del propietario, no se tocó.

- **L7** — Evidencia visual regenerada (2026-12-31). Causa raíz de las 10 capturas inválidas: el script de captura usaba el slug `domain-cost-history-card--<estado>`, pero Storybook deriva el id del título `domain/CostHistoryCard` sin guion intermedio → id real `domain-costhistorycard--<estado>`; Storybook respondía con su página de error y el PNG se escribía igual. Se añadió la story `pages-settings--costs` (sección integrada con datos sintéticos vía stub de `fetch`), el script reproducible `web/scripts/capture-cost-history.mjs` (resuelve los ids desde `storybook-static/index.json`, exige componente y estado renderizados, rechaza páginas de error de Storybook y errores de consola, y termina con código 1 si algo falla) y se regeneraron 12 capturas verificadas (5 estados × escritorio/móvil + sección integrada × escritorio/móvil). **Defecto de producto detectado y no corregido (fuera de la autorización de esta ronda)**: la tabla accesible `.cost-history__series-table.visually-hidden` provoca desborde horizontal (`scrollWidth` 1314-1448 px en viewport de 390 px y 1314-1924 px en 1280 px); la captura registra la métrica como WARN. Requiere una corrección de CSS (p. ej. contenedor con `overflow: hidden` o `clip`), que cambia diseño y queda pendiente de autorización.

- **L6** — Review nativa (RDD, por commit; el rango completo dio `lens_context_budget_exceeded`). (a) Commit de medición `f7fb6a239`: lineage `review-d4333e0cd90875a2`, 3 lentes (risk/resilience/reliability), **APPROVED** y acknowledgement quemado; 5 hallazgos informativos no bloqueantes registrados como seguimiento: R3-001/R4-003 (resolución de tarifa fuera del savepoint puede dejar la transacción abortada), R3-002 (clave de modelo genérica eclipsa la de proveedor), R4-001 (`CREATE INDEX` no concurrente bloquea las tablas de mensajes durante el build), R4-002 (la fila del ledger vive en la transacción del llamador y un rollback la descarta). (b) Commit del endpoint histórico `618b356d5` → corregido `c9ddf894e`: lineage `review-926da79e0fc4386c`; los 3 revisores + refuter encontraron R3-001 CRITICAL (anti-join legacy/ledger sin acotar por familia de mensajes: `Message.id` e `InternalChatMessage.id` son secuencias independientes). Corrección aplicada: anti-join acotado por `origin` en las tres consultas + test de regresión `test_ledger_anti_join_is_scoped_by_message_family` (50 líneas de diff, presupuesto 200). La captura del validador dirigido queda **bloqueada por el proveedor**: `gentle_review_capture` rechaza el `collectBinding` emitido por el propio STATUS (`binding_mismatch`: recibido `sha256:02bf17fcc…`, esperado `sha256:dc4be71c…`), sin reintento automático. (c) Commit de frontend `ceb4233de`: review no iniciada (bloqueada por el estado de la lineage anterior y el presupuesto de contexto).

- **L5** — Verificación independiente (gentle-ai-verify, 2026-12-30) encontró 4 defectos bloqueantes y 1 advisory: (F1) usage ausente se registraba como $0 real en vez de desconocido; (F2) el corte legacy/ledger duplicaba llamadas en vuelo cuyo mensaje es anterior a `ledger_start`; (F3) colisión del número de migración `091` con la rama concurrente `odd/f1e1-*` (`091_contextual_engine_core.sql`); (F4) identidades aditivas rotas por redondeo independiente a 1e-6; (F5 advisory) `cost_calls` malformado descartaba un `cost_llm` ya registrado. Todos corregidos en el mismo slice: migración renumerada a `092` con índice parcial en `llm_usage_events(message_id)`; `cost_usd` NULL cuando faltan tokens; `NOT EXISTS` sobre el ledger en las consultas legacy; entradas `cost_calls` sin tokens contadas como desconocidas; totales derivados de componentes cuantizados; fallback a `cost_llm` cuando no hay entradas válidas. Pruebas de regresión añadidas en `tests/integration/test_cost_history.py` y `test_migration_numbers_unique` en `test_migrations.py`.

- **L1** — Pedido original del propietario (mensaje de autorización de implementación, 2026-12-30): "He evaluado tu informe ejecutivo y apruebo avanzar con la implementación completa de ISSUES-F4 — Histórico de costos LLM. … La iniciativa tendrá dos unidades funcionales dentro de una misma entrega: F4.1 — Integridad y cobertura de la medición de costos. F4.2 — Visualización histórica en Configuración → Costos. …" (texto íntegro en el informe de sesión; decisiones D1–D5 transcriptas en S18).
- **L2** — Fase de investigación previa (read-only, `origin/main` 75d8141ba): informe ejecutivo entregado; hechos verificados — `record_llm_cost` escribe USD en `messages.cost_llm` / `internal_chat_messages.cost_llm`; tokens y modelo por llamada solo en `internal_chat_messages.assistant_metadata.cost_calls`; `DEFAULT_LLM_RATES` sin `google/gemini-2.5-flash`; `cost.llm_rates` sin ruta de panel; `messages` sin índice en `created_at` (solo parcial de audio, migración 067); `daily_spend` corta en UTC; sin retención/purga. Memoria Engram 7692.
- **L3** — Autorización de consulta externa (2026-12-30): el propietario autorizó leer páginas oficiales de precios (OpenRouter, Google Gemini API, DeepSeek). Precios observados: Gemini 2.5 Flash $0.30 in / $2.50 out por 1M (listado de Google y agregadores, sep-2026; retirado de los listados al 2026-12-30); DeepSeek publica `deepseek-flash` $0.15/$0.60 off-peak y $0.30/$1.20 peak, sin `deepseek-chat`.
- **L4** — Decisión técnica (parent): la medición se separa del control en una tabla ledger nueva; las columnas operativas no cambian; la tarifa del asistente vive solo en `MEASUREMENT_RATES` para no alterar bloqueos ni alertas (S2, S18-D4). La reconstrucción histórica es de lectura, sin backfill (S4, S6).
