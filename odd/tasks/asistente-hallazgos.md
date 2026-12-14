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

- T1 → S1 · error de herramienta como evidencia + un reintento acotado en el loop.
- T2 → S1 · digest de aprobación sobre los argumentos exactos ejecutados.
- T3 → S3, S5 · tabla herramienta → aprobación; `project_file.*`, `artifact.*`, `memory.*` sin pausa.
- T4 → S4 · tarjeta de aprobación legible (markdown, campos, truncado con indicador).
- T5 → S7 · una llamada para crear/actualizar (rango/append en `project_file.update`).
- T6 → S2 · invalidación del sidebar tras cambios de archivos y proyectos.
- T7 → S8 · ⋮ (renombrar/eliminar) y «iniciar conversación» en el riel simple.
- T8 → S9 · endpoint y sección de memoria de proyectos.
- T9 → S6 · pestañas con varios hilos, con estado preservado.
- T10 → verificación: `bash scripts/test.sh quick` por unidad, gate de frontend, `full` al cierre.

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
