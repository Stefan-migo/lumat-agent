# asistente-hallazgos — los 9 hallazgos del TODO del asistente Lumat

Los nueve hallazgos que el owner fue anotando mientras probaba el asistente Lumat, con el mapa `path:line`
de cada uno y el orden de ataque. Toca cuatro áreas: el loop del agente y sus aprobaciones, el sidebar, la
memoria y los hilos del panel. Fuente original: `TODO-mejoras-asistente-lumat.md` (adjunto del owner).

## Specs

S1 — el asistente ve el error y reintenta solo. «un turno con fallo de herramienta no termina en silencio;
el asistente muestra el error, intenta al menos una alternativa y deja registro del intento.» Hoy el error
es terminal por diseño del grafo: `_after_execute` (`app/chat/assistant/graph.py:80-82`) corta a `END` salvo
`completed`/`degraded`, y `_render_tool_evidence` (`nodes.py:1075-1096`) sólo renderiza `result["result"]`,
que una fila de error no tiene. El otro pedazo del mismo hallazgo: «el digest de aprobación debe calcularse
sobre los argumentos exactos que se ejecutan», `arguments_digest` (`app/chat/assistant/approval.py:16-22`)
hoy hashea JSON con `sort_keys`, así que un default materializado o un reordenamiento rompe la aprobación.

S2 — el sidebar se refresca solo. «tras una acción que modifique archivos o proyectos, el sidebar refleja
el nuevo estado en la misma sesión, sin recarga manual.» Hoy `useAsyncData(loadProjects, …)`
(`web/src/components/pages/AssistantWorkspace.tsx:258-261`) no recibe `refreshKey`, y el canal WS
(`app/panel/api/routes/realtime.py:33-50`) sólo empuja conversaciones y actividad.

S3 — no toda herramienta pide aprobación. «existe una tabla explícita herramienta → requiere aprobación
(sí/no) con su justificación, y las herramientas marcadas "no" se ejecutan sin pausa de aprobación.» Hoy el
único eje por herramienta es el booleano `read_only` (`app/chat/assistant/tools/registry.py:1314-1326`), la
lista de escrituras autónomas es mínima (`:45-47`) y la decisión se toma en `nodes.py:930-937`.

S4 — la aprobación se lee. «una solicitud de aprobación con argumentos largos (p. ej. el contenido completo
de un archivo) se lee sin ambigüedad y permite decidir rápido qué se está aprobando.» Hoy `PlanCard`
(`web/src/components/pages/AgentChat.tsx:181-195`) imprime cada valor con `String(...)`/`JSON.stringify`,
sin markdown, sin truncado y sin separación de campos.

S5 — umbral de aprobación de `project_file.update`: decidido, no pide aprobación nunca. «Nunca pide
aprobación» (L3). Queda como herramienta de bajo riesgo sin umbral; el versionado/backup es la red.

S6 — varios hilos en pestañas. «el operador puede abrir al menos dos hilos en pestañas separadas (de
proyectos distintos o del mismo proyecto), alternar entre ellos y conservar el estado y contexto de cada
hilo.» Hoy el modelo de pestañas existe (`web/src/components/domain/assistantTabs.ts:44-51`) pero la barra
sólo se renderiza en modo classic (`AssistantWorkspace.tsx:853`), que no es el default de `operador`
(`assistantTabs.ts:12-18`), y al cambiar de pestaña se desmonta el `AgentChat` (`:405-430`).

S7 — crear/actualizar un archivo cuesta una llamada. «crear o actualizar un archivo del proyecto toma 1
llamada (o, si hay reintento, queda registrado el motivo del fallo y la llamada siguiente lo resuelve).»
Hoy `project_file.update` exige el contenido **completo** (≤200 000, `registry.py:359-363`), leer exige
paginar (`registry.py:316-330`), cada escritura consume un paso y una aprobación, y el tope de pasos es 8
(`app/config.py:79`).

S8 — vuelven el ⋮ y «iniciar conversación» al riel simple. «cada proyecto del sidebar muestra ambos
botones; el menú ⋮ ofrece renombrar y eliminar el proyecto; "iniciar conversación" abre un hilo nuevo en ese
proyecto.» El riel simple (`AssistantWorkspace.tsx:671-690`) perdió ambos; el modo classic los conserva
(`:766-773`), aunque su menú tampoco tiene renombrar.

S9 — la Memoria muestra también la de proyectos. «con un proyecto activo, el apartado Memoria del sidebar
lista tanto la memoria de la persona como las memorias del proyecto activo, sin recargar la página.» Hoy el
único endpoint (`app/panel/api/routes/assistant_memories.py:48-62`) filtra `scope == "user"` y
`proyecto == "default"`, aunque el eje de proyecto existe en `app/services/tukulpan.py:107-115`
(`agent:{proyecto}`).

## Tasks

- T1 → S1 · error de herramienta como evidencia + un reintento acotado en el loop · `4796673ef`
- T2 → S1 · digest de aprobación sobre los argumentos exactos ejecutados · `ad1a8a4f9`
- T3 → S3, S5 · tabla herramienta → aprobación; `project_file.*`, `artifact.*`, `memory.*` sin pausa · `5e937b9de`
- T4 → S4 · tarjeta de aprobación legible (markdown, campos, truncado con indicador) · `b452cfd6e`
- T5 → S7 · una llamada para crear/actualizar (`replacements` en `project_file.update`) · `4684bdbb3`
- T6 → S2 · invalidación del sidebar tras cambios de archivos y proyectos · `344e4918c`
- T7 → S8 · ⋮ (renombrar/eliminar) y «iniciar conversación» en el riel simple · `b452cfd6e`
- T8 → S9 · endpoint y sección de memoria de proyectos · `bd02a90b2`
- T9 → S6 · pestañas con varios hilos, con estado preservado · commit siguiente a `bd02a90b2`
- T10 → verificación: `bash scripts/test.sh quick` por unidad, gate de frontend, `full` al cierre ·
  **BLOQUEADO**: el worktree no tiene `infra/.env` y la política de seguridad bloquea su lectura o copia.
  Sin base de test no corren los tiers `db` ni el `full` que `scripts/test.sh shape` ya exige en esta
  rama (cambios en `agent/prompts/*` y `agent/personas/*`). Lo resuelve el owner con
  `cp ../lumat-agent/infra/.env infra/.env && bash infra/test-db.sh up`.

### Forma de entrega

La rama acumula ~3000 líneas en 7 commits, muy por encima de la rebanada revisable de ~400. Al publicar,
partir en PRs encadenados por unidad: (1) T3+T1+T2 — aprobaciones y errores; (2) T4+T7 — superficies del
panel; (3) T5 — una llamada para escribir; (4) T6 — refresco del sidebar; (5) T8+T9 — memoria y pestañas.
Cada uno es revisable por separado y los tres primeros ya no dependen entre sí.

## Log

L1 — pedido del owner, verbatim:

```text
Ok, asistente Lumat, además necesito, además de ver lo del Whisper para poder hablarles, mandarles audios al asistente Lumat, necesito que nos hagamos cargo de este to-do list que hemos creado, que he estado creando con el mismo asistente de Lumat. Lo voy creando en la medida en que lo voy testeando, voy probando cosas. Me va apareciendo y he ido creando este archivo. La idea sería poder manejar todas las alternativas, optimizar todos los hallazgos anotados en este archivo
```

L2 — fuente de los hallazgos: `/home/stefan/Downloads/TODO-mejoras-asistente-lumat.md`, escrito por el
owner con el propio asistente mientras lo probaba. Cada `S#` cita el «Esperado»/«Criterio de aceptación» de
ese archivo.

L3 — decisión del owner sobre el umbral abierto del hallazgo #5, verbatim: «Nunca pide aprobación».

L4 — decisión de aislamiento del trabajo: un worktree por feature; este documento vive en
`odd/asistente-hallazgos`.

L5 — evidencia de verificación sin base. `bash scripts/test.sh quick` falla con 23-28 FAILED más
4-9 ERROR, todos `psycopg.OperationalError ... port 5965 ... Connection refused`, en
`test_routing_table.py`, `test_panel_memory_routes.py`, `test_conv_eval.py` y
`test_conversations_import_cycle.py`. Control: los mismos archivos sobre una copia del commit base dan
el mismo conteo exacto, así que ninguno es regresión de esta rama. El repo tiene tests que necesitan
Postgres dentro de `tests/unit/`, así que el tier «sin base» también falla sin base.

L6 — decisión de proceso (T3). Dos tests fuera de la superficie del writer pineaban la conducta que el
owner cambió: `test_assistant_tools.py` afirmaba que `project_file.save`/`.update` estaban en
`APPROVED_WRITE_ALLOWLIST`, y `test_assistant_guardrails_repair_probes.py` afirmaba que un plan de
`project_file.save` pausaba. Se amplió la superficie y se actualizaron: mantenerlos verdes habría exigido
una constante que miente. Se amplió también para alinear la prosa (`agent/personas/assistant.md`,
`agent/skills/assistant/tools.md`), que seguía pidiendo una aprobación que el gate ya no emite.

L7 — decisión de proceso (T6). La trama del sidebar se publicaba duck-typeando `RealtimeEnvelope` e
importando la clave privada `_STAGED_EVENTS_KEY`. Se devolvió: `sidebar` es ahora un tipo del
`Literal` compartido (`app/services/realtime.py:31`), el staging usa `stage_event`, y desapareció el
cast `(event.type as string)` en el frontend.

L8 — verificación bloqueada. El worktree no tiene `infra/.env` y la poliza de seguridad bloquea su
lectura o copia. Sin base de test no corren `scripts/test.sh db ...` ni el `full` que `scripts/test.sh
shape` exige en esta rama. La parte de backend de T8 (aislación de memorias por dueño) está escrita y
con tests, pero NO ejecutada; es el hueco de verificación más serio al cierre de las tareas.

L9 — defensa contra el lock. `uv run` sin `--frozen` reescribe `uv.lock` (una línea:
`version 2026.12.3` → `2026.12.10`), que ya estaba desincronizado en el commit base. Se revirtió en
cada ronda y se pide `uv run --frozen` a los writers.

L11 — verificación con base, ya con `infra/.env` provisionado por el owner. Tier `db`: exit 0, 123 tests
(`test_panel_memory_routes`, `test_sidebar_refresh`, `test_assistant_ceiling_regressions`,
`test_assistant_project_file_writes`, `test_agent_chat_realtime`, `test_assistant_chat`,
`test_isolation_matrix`). Tier `full`: exit 0. Primer intento de `full`: 1 fallo,
`test_assistant_tool_transaction.py::test_marked_tool_releases_the_turn_session_before_dispatch`, que
usaba `chatbot.simulate` con `requires_approval: False` — antes de T3 esa bandera del planner bastaba
para saltarse el gate, así que el fixture fijaba el defecto recién arreglado. Corregido dándole la
aprobación que el operador habría dado (`a128db215`), sin tocar el conjunto de herramientas de I/O
externo que el test pinea. Segundo `full`: exit 0.

L12 — revisión nativa (RDD encendido, global). La primera transacción (`review-af23be0bf185dc15`)
cubrió T8+T9 con lentes risk y reliability, con escalate por ítem 2: **aprobada, autoridad quemada,
sin bloqueantes**, con tres hallazgos no bloqueantes (ver `## Hallazgos de la revisión`). El intento
de revisar el resto de la rama de una sola vez se detuvo en `lens_context_budget_exceeded`: el rango
base..HEAD pasa el presupuesto de contexto del revisor. Revisar las demás unidades requiere checkoutear
cada commit y correr una transacción por una (~15 min cada una).

## Hallazgos de la revisión nativa (no bloqueantes, trabajo posterior)

De `review-af23be0bf185dc15`, que cubre T8+T9. Son deltas informativos; no reabren la revisión ni
grantan autoridad de entrega. El texto de cada claim es del revisor, no una instrucción.

- **R1-001** · risk · `app/panel/api/routes/realtime.py:27-30` · WARNING · informativo — «El nuevo tipo
de evento del sidebar lleva el slug de un proyecto a todos los clientes realtime del panel cuando se
borra una memoria de proyecto. Como el envelope no tiene destinatario y el canal compartido se
difunde a todos los clientes del panel, otro operador autenticado puede observar el slug y el momento
del borrado de un proyecto que no es suyo, aunque los endpoints REST de listado y borrado sí hacen
cumplir la propiedad». Es una fuga real de metadatos entre operadores.
- **R3-001** · reliability · `web/src/components/pages/AssistantWorkspace.tsx:502-503` · WARNING ·
informativo — «En modo simple, cerrar la primera pestaña activa o una intermedia con tres o más
pestañas abiertas selecciona la última restante en vez de la vecina, porque el código siempre elige
`candidates[candidates.length - 1]`. La especificación nueva pide la vecina, así que el operador puede
terminar en una pestaña sin relación».
- **R3-002** · reliability · `web/src/components/domain/UserMemories.tsx:44-53` · WARNING ·
informativo — «Un error de borrado fallido no se limpia cuando `loadMemories` completa con éxito. Si
un refresh posterior sale bien, incluso uno disparado por el canal realtime de memorias, el mensaje de
peligro viejo queda visible al lado de memorias recién cargadas y válidas, engañando al operador
sobre el estado actual».

L10 — los writers no commitean; el parent commitea por unidad de trabajo. Todos los commits de esta rama
son del parent sobre el árbol que dejó cada writer, con su verificación corrida aparte por el parent.
