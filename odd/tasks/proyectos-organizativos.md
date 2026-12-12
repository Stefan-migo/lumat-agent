# Proyectos organizativos y worktree en el asistente simple

Los proyectos dejan de ser configuración de agente y pasan a ser carpetas con nombre. Cada usuario tiene
su General propio, con worktree visible en el rail izquierdo. El agente conserva sus skills y prompts.

## Specs

### Configuración y permisos

S1. Un proyecto es **nombre + carpeta**. Las `instructions` y `skills` de un proyecto dejan de leerse en el
camino del asistente y dejan de exponerse. El `tool_policy` del proyecto **no** entra en esa retirada: se
sigue leyendo, pero únicamente como **techo que resta** (S12). No es configuración del agente; es una
restricción heredada que se conserva hasta que se normalice de forma explícita.

S2. El agente conserva su configuración propia: `agent/registry.yaml`, `agent/skills/*` y
`agent/prompts/*` siguen cargándose y gobernando persona, prompts, skills y allowlist. Es lo que le
enseña a manejar el panel y no depende del proyecto.

S3. **Configuración común no significa permisos iguales.** Para el mismo usuario y el mismo rol, cambiar
de proyecto no altera la configuración del agente ni sus permisos: el conjunto de herramientas resuelto
es idéntico. Los roles mantienen permisos distintos entre sí, exactamente como hoy
(`ROLE_TOOL_ALLOWLIST`); la uniformidad es entre proyectos, nunca entre roles. No existe camino por el
que un proyecto gane una herramienta que su rol no tiene, ni por el que dos roles converjan.

**Excepción única y declarada:** un proyecto puede seguir **restando** herramientas por un techo heredado
(S12). Es la única diferencia admitida entre dos proyectos del mismo rol, solo puede quitar, y desaparece
cuando el techo se normaliza. Ninguna diferencia entre proyectos puede sumar.

### Aislamiento

S4. Cada usuario tiene un proyecto **General propio**, creado en su primer uso, con su propio worktree.
Ningún usuario puede **listar, abrir ni modificar** proyectos, conversaciones, memorias personales,
archivos ni artefactos de otro usuario, **incluso conociendo sus IDs y llamando los endpoints
directamente**. El aislamiento no se afirma por construcción: se prueba con dos usuarios del mismo rol,
que es el caso más exigente.

### Experiencia

S5. El rail izquierdo del modo simple tiene tres bloques:

1. **Hilos**, con su historial.
2. **Proyectos**: el General y los que el usuario haya creado, con la acción **«Nuevo proyecto» visible en
   la sección**, no escondida en el menú de una fila.
3. **Worktree del proyecto seleccionado**: carpetas, subir archivo, quitar archivo, abrir carpeta.

S6. Seleccionar un proyecto cambia las tres cosas a la vez: la lista de hilos muestra los de ese proyecto,
una conversación nueva nace en él, y el worktree muestra sus carpetas y archivos. Abrir un hilo desde la
lista selecciona su proyecto en el rail. Sin esto, un proyecto creado queda inutilizable.

S7. Los adjuntos del hilo no aparecen en el worktree; los archivos del hilo siguen viviendo en el hilo.

S8. Los artefactos que produce el asistente, incluido el PDF de `artifact.pdf`, se publican en la carpeta
`outputs` del proyecto del hilo. **Excepción explícita:** los hilos heredados con `proyecto = 'default'` no
tienen carpeta y no publican en `outputs`; su artefacto vive en el hilo, como hoy. No se les promete
carpeta.

S9. Cualquier rol —admin, operador, técnico— puede crear proyectos, siempre acotados por S3. Crear es
organizativo; renombrar, archivar, fusionar, borrar y configurar no se exponen.

### Herencia y seguridad

S10. Nada existente se borra por este cambio. `default` queda como espacio heredado y sus 29 hilos siguen
funcionando; no tienen carpeta (S8).

S11. **Lo que se deja de leer no se borra.** Las `instructions` y `skills` guardados en filas de proyecto
permanecen en la base, sin aplicarse, auditables y reversibles. El `tool_policy` no queda inerte: se sigue
aplicando como techo (S12), y su fila tampoco se modifica.

S12. **Retirar una restricción no puede ampliar permisos, en los dos niveles donde hoy existe.** Dos
fuentes podían restringir el conjunto de herramientas de un rol: el `tool_policy` **del proyecto**
(`ProjectConfig`) y el `tool_policy` **del hilo** (`assistant_state`). Dejar de aplicar cualquiera de las
dos ampliaría lo que un hilo puede hacer. Por lo tanto:

- ambas se siguen aplicando como **techos**: el conjunto efectivo es
  `allowlist del rol ∩ techo del proyecto ∩ techo del hilo`;
- ningún techo puede sumar herramientas que el rol no tiene, ni anular a otro;
- **ninguna de las dos puede crearse en adelante**: S1 y S15 retiran las superficies que las escribían;
- las filas no se modifican; el techo se sigue leyendo de donde está guardado (S11);
- **si un techo está presente pero no puede leerse, la ejecución afectada se impide.** Nunca se recupera
  el conjunto completo del rol: eso reintroduciría justamente las herramientas que el techo quitaba. El
  resultado es un error explícito y registrado, no una degradación silenciosa;
- **un techo ausente no es un techo ilegible.** Ausente significa que no hay restricción que aplicar, y el
  hilo resuelve el conjunto de su rol. Un `tool_policy` presente y **vacío** —`{}`, sin la clave
  `opt_in_enabled`, o `opt_in_enabled: []`— sí es un techo válido: no habilita ninguna herramienta
  opt-in, y las herramientas normales autorizadas al rol siguen disponibles;
- los techos heredados dejan de aplicar solo con una acción explícita, auditada y por proyecto o por hilo.

S13. **Techo y bloqueo son decisiones distintas.** Aplicar el techo de un hilo (S12) protege permisos: no
exige impedir el hilo. Bloquearlo en el modo simple es una decisión de **transparencia**: hoy el rail no
muestra ni permite editar la política, así que ejecutar ese hilo aplicaría configuración invisible. Por eso
se bloquea **mientras la superficie no la muestre**. Si el rail pasa a mostrar la política como línea de
solo lectura, el bloqueo deja de ser necesario y se retira con su propia decisión. Una cosa no implica la
otra, y la spec no las acopla.

S14. La guarda que impide atar un hilo a `default` para roles fuera de `BUSINESS_MEMORY_ROLES` se conserva
tal cual, con su motivo documentado en el código y una prueba que la cubra. `default` es la memoria
compartida del negocio, no una carpeta, y el General de un técnico no la sustituye.

S15. `skill.propose` se depreca: proponer skills deja de ser capacidad del usuario.

S16. El modo simple no expone renombrar, archivar, fusionar, borrar ni configurar proyectos.

## Tareas

| ID | Qué | Specs | Commit |
|---|---|---|---|
| T1 | General por usuario, idempotente; resolución que ignora `instructions`/`skills` y conserva los dos techos | S1-S4, S11, S12 | `5a4493741`, `6461ad6b0` |
| T2 | Rail con proyectos, «Nuevo proyecto» visible, selección que filtra hilos y worktree | S5, S6, S9, S16 | `553046033` |
| T3 | Worktree sobre `ProjectResourcesPanel`; adjuntos fuera | S5, S7 | `553046033` |
| T4 | Publicación en `outputs`, con la excepción de `default` | S8 | `9ebc7f6e6` |
| T5 | **Pruebas de aislamiento** con dos usuarios del mismo rol | S4 | `ae160fa31` |
| T6 | Deprecar `skill.propose`, su allowlist y sus tests | S15 | `cb30690ed`, `c1a9aa0f9` |
| T7 | Conservar la guarda de `default`, con comentario y prueba | S14 | `cb30690ed` |
| T8 | Verificación completa (ver abajo) | todas | `28f3b3d92`, `09be919b9` |

### T5 — matriz de aislamiento obligatoria

Dos usuarios con el **mismo rol**, A y B. B crea proyecto, hilo, memoria personal, carpeta, archivo y
artefacto. Los cuatro bloques se prueban por separado, porque **un listado filtrado y un acceso directo
rechazado son resultados distintos**:

**(a) Listados: 200, filtrados.** A lista proyectos, hilos, memorias personales, carpetas y archivos. La
respuesta es correcta pero **no incluye nada de B**. Un listado vacío o sin los ítems de B es el resultado
esperado; un error no lo es.

**(b) Accesos directos: rechazados.** A pide por ID el proyecto de B, el hilo de B, su transcripción, sus
artefactos, la descarga de su archivo y su memoria personal. Cada uno responde **404 o 403, nunca 200 ni
datos de B**.

**(c) Mutaciones rechazadas sin efecto.** A intenta escribir un archivo en el proyecto de B, borrar el
proyecto de B, borrar el hilo de B y borrar la memoria de B. Todas se rechazan **y** después del intento
se verifica que B conserva exactamente las mismas filas y el mismo contenido: contadores iguales, hash del
archivo igual, memoria intacta.

**(d) Los recursos propios siguen accesibles.** Con la misma sesión de A se verifica el caso legítimo: A
lista, abre, sube un archivo, descarga y borra lo suyo, incluyendo un proyecto propio con la misma
estructura que el de B. Un rechazo que además rompa el caso propio no es un aislamiento correcto.

Cruce de roles: un técnico no puede atar un hilo a `default` (S14), y ningún rol obtiene por proyecto una
herramienta que su rol no tiene (S3).

### T8 — techos heredados: tres casos por nivel

Se prueban en los **dos niveles** —proyecto y hilo— porque un techo puede existir en cualquiera:

**(a) Ausente.** Sin la clave: no hay restricción que aplicar, el hilo resuelve el conjunto de su rol.

**(b) Vacía.** `{}` y `opt_in_enabled: []`: es un techo válido y excluye **todas** las herramientas
opt-in. El hilo no gana ninguna; las del tier `default` siguen disponibles.

**(c) Inválida.** Presente y corrupta — tipo erróneo, clave desconocida, JSON roto, contenido no
interpretable: **la ejecución afectada se impide** con un error explícito y registrado. No se cae al
conjunto del rol, ni se ignora la clave, ni se interpreta como "sin restricción".

Se verifica además que los tres casos producen resultados distintos entre sí: si ausente e inválida
resuelven lo mismo, la prueba no está midiendo nada.

### T8 — verificación

- Matriz T5 completa en verde, con los cuatro bloques y la integridad posterior a cada rechazo.
- Invariancia de S3: dos proyectos distintos del mismo usuario y rol resuelven **el mismo** conjunto de
  herramientas, salvo el techo heredado declarado.
- S12 en los dos niveles con los tres casos por nivel: ausente, vacía e inválida.
- S13: el bloqueo del hilo con techo se prueba por separado del techo.
- Gate frontend íntegro: `npm ci`, `npm run build` (`tsc -b`) y `npm test`.
- `bash scripts/test.sh quick` al iterar y **`full` al cierre**, según la política del proyecto.
- Verificación independiente, obligatoria por tratarse de cambios de seguridad y de configuración
  compartida: no la reemplaza el assessment nativo.

## Riesgos

- **S1 toca `resolve_effective_config`**, el camino de cada turno, incluidos los 29 hilos heredados.
- **S4 es el requisito central del dueño**: la matriz de T5 con los cuatro bloques es el entregable, no un
  extra.
- **S12 es una trampa silenciosa y de dos filos**: ignorar un techo de proyecto parece limpieza y amplía
  permisos igual que ignorar el del hilo. Y su peor variante es el fallback: caer al conjunto del rol ante
  un techo ilegible reintroduce las herramientas que el techo quitaba.
- **S13 acoplaría dos decisiones** si se implementa como una sola: el bloqueo no debe ser la forma de
  aplicar el techo.
- **S14 borrable por error**: parece código muerto ahora que todos tienen proyecto.
- **S6 es acoplamiento de UI**: si seleccionar un proyecto no filtra hilos, el worktree y las
  conversaciones quedan desincronizados.

## Log

L1 — «Okay, ¿y qué tal si mantenemos la lógica de los proyectos pero solamente desde una lógica
organizacional […]? Todo lo que sea configuración de proyecto queda escondido, es decir, se pueden crear
proyectos nuevos, pero todos los proyectos nuevos van a partir como el general. […] que pueda manejar a
través de sus herramientas el panel de LUMAT. Así se puede crear más de un proyecto si es que llegara a
ser necesario y todo se mantiene solamente en el sidebar de la izquierda.»

L2 — «es importante que aún las memorias se guarden por usuario, que no se combinen las conversaciones que
tiene un usuario con las de otro.»

L3 — «el usuario ya no va a poder crear skills, ya no va a poder configurar prompts, el agente tiene que
seguir leyéndolos porque por debajo nosotros vamos a estructurar el agente.»

L4 — «cualquiera puede crear proyectos. Cualquier usuario, ya sea administrador o u operador. Incluso el
técnico. Pero claro, el proyecto tiene que estar acotado a la configuración que establezcamos como
default.»

L5 — «si el proyecto test-del agente se va con toda su informacion» → ejecutado en producción el
2026-12-09 con dump previo.

L6 — «1. si, nace como proyecto por usuario.» → General propio por usuario, no compartido.

L7 — Herramientas a deprecar: `skill.propose`. Herramienta faltante detectada: mergear dos clientes, que
el panel sí permite y el asistente no tiene. Anotado, no se implementa acá.

L8 — Correcciones del dueño sobre esta spec: «Configuración común no significa permisos iguales […] para
el mismo usuario y rol, cambiar de proyecto no modifica la configuración del agente ni sus permisos.» ·
«El aislamiento necesita pruebas explícitas […] con dos usuarios del mismo rol que ninguno puede listar,
abrir o modificar proyectos, conversaciones, memorias personales, archivos y artefactos del otro, incluso
usando sus IDs directamente.» · «Falta definir cómo se utilizan los proyectos adicionales […] Pondría
“Nuevo proyecto” como acción visible en la sección Proyectos, no escondido en el menú de una fila.» ·
«Conservar datos no equivale a conservar comportamiento […] Debe explicitar qué ocurre con instrucciones,
skills y políticas anteriores, incluyendo las políticas guardadas en el hilo […] Retirar restricciones
particulares no debe ampliar permisos inadvertidamente […] los hilos heredados default permanecen sin
carpeta; S6 no debería prometerles publicación en outputs.»

L9 — Segunda ronda de correcciones: «corregí la protección de las políticas heredadas de proyecto, no solo
las de hilo» · «distingí listados filtrados de accesos directos rechazados en T5» · «comprobación de que
las mutaciones rechazadas no alteran datos y que los recursos propios siguen accesibles» · «aclarar también
por qué conservar el techo de un hilo requiere bloquearlo: son decisiones distintas» · «No amplíes el
alcance ni rediseñes el resto.»

L10 — Tercera ronda: «Corregí el fallback de S12: una política presente pero ilegible debe impedir la
ejecución afectada, nunca recuperar todas las herramientas del rol» · «Agregá pruebas para política
ausente, vacía e inválida» · «Reconciliá S1/S11 con la conservación de techos heredados, explicitá esa
excepción en S3 y corregí la doble negación sobre crear políticas.»

L11 — Evidencia de la sesión de implementación (2026-12-10). T1: resolución con los dos techos y
General por usuario, con `tests/unit/test_effective_config.py` (ausente/vacía/inválida en ambos
niveles, intersección, S3) y `tests/integration/test_assistant_general_project.py`. T5:
`tests/functional/test_isolation_matrix.py` con los cuatro bloques; comprobado por falsificación —
quitar el filtro de dueño de `_owned_project` pone rojos (b) y (c) y revertirlo los devuelve verdes.
T4: la publicación ya existía; el defecto era que resolvía por slug y dueño sin exigir proyecto
activo. T6/S15: retirada completa del tool, su escritor y sus fixtures, con el test de rechazo
reescrito sobre un tool vigente para no perder `internal_chat.approval_rejected`. Un techo guardado
que nombre la herramienta retirada sigue siendo legible (S12 no lo convierte en ilegible).
Pendiente al escribir esta línea: T8 (full, gate frontend, verificación independiente) y la
exposición de `instructions`/`skills` en el panel clásico (`PATCH /projects/{slug}/config` y el
serializador), que S1 retira y que ninguna tarea reclamó todavía.

L12 — Cierre de superficies y revisiones (2026-12-10). Decisión del dueño: retirar **ahora**, en
este branch, las dos superficies que todavía podían escribir un techo. `28f3b3d92` quita
`PATCH /projects/{slug}/config`, `PUT|DELETE /chat/threads/{id}/tool-policy`, sus servicios y wrappers,
y el campo `config` de la respuesta de proyecto; `GET .../tool-policy` queda de solo lectura (S13).
Commits de corrección de revisión: `5b4dadb7d` (el General se provisionaba llamando al embedder y podía
tumbar el listado) y `09be919b9` (la política de hilo se mostraba como conteo, no como política).

Revisiones nativas: `review-9b5d9f413faf1112` y `review-77fefaf66824cde8`, ambas **aprobadas y
acreditadas**, cada una con un CRITICAL corregido y verificado por su validador. Gates: backend
`pytest tests/` con 4749 tests recolectados y exit 0 sobre el árbol anterior y sobre el de la retirada;
frontend `npm ci` → `npm run build` (`tsc -b`) → `npm test` con 126 archivos / 1614 tests.

Verificación independiente: S3, S8, S14 y S15 sostienen; S4 sostiene con la salvedad de un General
archivado que no se reprovisiona; S12 estaba incumplido por las dos superficies vivas y quedó cerrado.
Huecos declarados y **no** hechos: aserciones vacuas del bloque (a) de T5 y el snapshot sin
`ProjectFolder` (R3-003); General archivado sin recuperación automática; carreras y estados del rail
(R2-002, R2-003, R3-002, R4-archived-project-worktree, R4-simple-thread-list-race); `R2-001` discute la
letra de S12 sobre `tool_policy` presente y vacío. En `R2-003` la afirmación de un import muerto es
falsa: `Button` se usa en el reintento del catálogo.

L13 — Ronda de corrección acotada (2026-12-10). `6e425c0fe`: la lista de hilos del rail simple
lleva su proyecto y cada pedido una generación, así que una respuesta tardía no pisa la selección
actual y no se ven hilos de un proyecto bajo otro. `f4470f56b`: el General archivado se reaviva en
su propia fila por el camino auditado (`project.reactivate`, actor `system`), conservando id y
contenido, sin escribir cuando ya está activo; el bloque (a) de T5 deja de tener aserciones vacuas
(proyecto propio con carpeta y archivo, más el caso de slug `general` compartido) y el snapshot del
bloque (c) incluye `ProjectFolder`; regresiones nuevas para carrera de dos primeros usos con
barrera, provisioning sin embedder y consistencia whitelist/registro por rol. Falsificación rehecha
por el padre: con el filtro de dueño roto, (a) pasa a rojo.

Tercera revisión nativa `review-49a2cf5468257eba`: **aprobada y acreditada** sin corrección.
Advisories abiertos: `R3-ARCHIVE-CONCURRENCY` (dos reavivaciones concurrentes pueden duplicar la
entrada de auditoría, sin daño de datos), `R3-ARCHIVE-WINDOW` (la garantía de S4 no se cumple en el
camino de creación de hilo hasta que un listado reaviva la fila) y `R3-EMBEDDER-REVIVAL` (falta el
caso de reavivación con el embedder caído). Semántica de `tool_policy: {}` **sin modificar**,
pendiente de decisión del dueño junto con la consulta de impacto sobre filas existentes.

Gates de cierre: backend `pytest tests/` exit 0 y frontend `npm ci` → `npm run build` (`tsc -b`) →
`npm test` con 126 archivos / 1616 tests, ambos sobre el árbol final.

L14 — Decisión del dueño sobre la política vacía (2026-12-10), confirmada y aplicada en proyecto e hilo:
ausente = sin restricción adicional al rol; `tool_policy: {}` y `opt_in_enabled: []` = techo vacío de
opt-in, con las herramientas normales autorizadas al rol intactas; presente e inválida = ejecución
afectada rechazada con error explícito; los dos techos se intersectan y ninguno amplía permisos. No se
reescriben políticas almacenadas ni se hace migración de datos. Cierra la ambigüedad que quedaba abierta
en L12/L13.

L15 — Unidad de cierre (2026-12-10). `5733a669d`: L14 aplicado en `read_tool_ceiling` (`{}` y
`opt_in_enabled: []` son techo vacío; ausente sigue sin restricción; inválida rechaza). `f7a25acf2`:
crear una conversación en General lo reaviva sin listado previo (`projects.thread_context`, sólo para
el General; un proyecto archivado no-General sigue rechazando), la reavivación toma la fila bajo
`with_for_update` y re-lee el estado, así que dos recuperaciones convergen con una sola auditoría
`project.reactivate`, y no usa el embedder en ninguno de los dos caminos. `2a9612524`: tres regresiones
más — un bind a un proyecto inexistente no provisiona nada, reavivar un General no toca la fila
homónima de otro dueño, y un `{}` guardado sobrevive a cualquier escritura de estado del hilo.

Recorrido verificado en navegador sobre el código final (vite en 5174 contra el API en 8011 y una base
efímera migrada): con el General **archivado** y sin listado previo, `POST /chat/threads
{"proyecto":"general"}` → 201 y la misma fila vuelve a `active`; en el panel, el rail muestra General
en Proyectos (reavivado por el listado, +1 auditoría), «Nuevo proyecto» crea «Demo Clientes», la
selección mueve el encabezado y el worktree a DEMO CLIENTES, y una conversación nueva nace en el
proyecto seleccionado (`proyecto = demo-clientes`).

Revisión nativa `review-578293dbd162c962`: aprobada y acreditada, sin hallazgos. Verificación
independiente: las cinco afirmaciones sostienen; ningún camino amplía permisos ni toca datos ajenos.
Seguimiento explícito, fuera de esta unidad por decisión del dueño: `PATCH /chat/threads/{id}` sigue
rechazando un General archivado (A1), los textos secundarios del rail y retirar el bloqueo visual S13.

L16 — A1 y worktree archivado (2026-12-10). `8a8d6a798`: `PATCH /chat/threads/{id}` reasigna por
`projects.thread_context`, la misma función que la creación, así que un General archivado se reaviva en
su fila con lock y una sola auditoría, sin listado previo y sin embedder; un proyecto archivado
no-General sigue rechazándose y `default` conserva su guarda. Cinco pruebas, tres de ellas en RED con
`assert 400 == 200`. `f2b41597e`: el worktree de un proyecto archivado queda en estado explícito de
solo lectura (lista, abre y descarga; sin subir, crear carpeta, reemplazar ni eliminar; sin reactivar al
abrir) y el panel se monta con `key={slug}`, así que una respuesta lenta no pinta archivos de otro
proyecto; `web/DESIGN_SYSTEM.md` actualizado en el mismo cambio. `5272ea0a7`: pin de que un hilo cuyo
proyecto responde tarde conserva su worktree archivado.

Verificado en navegador sobre el código final. Worktree archivado: el archivo propio listado y abrible,
«Solo lectura» visible, sin «Subir archivo», y muestreo de 24 s con la selección estable en el proyecto
del hilo. A1: desde el selector del panel clásico el hilo 2 pasó de `movible` a `general`, la fila 2
volvió a `active` con el mismo id y `project_audit` registró una sola `project.reactivate`. Una
transición a «General» vista una vez durante el recorrido no se reprodujo en 24 s de muestreo ni en
jsdom, y ninguna ruta del código la explica (`activeProjectSlug` viene del hilo); queda anotada como
observación no atribuida, no como defecto corregido.

Revisión nativa `review-9a44e9781869abfe`: aprobada y acreditada; una sugerencia no bloqueante
(`R2-MAGIC-TUPLE`, la tupla de siete campos del helper `_project_snapshot`). Verificación independiente:
las cuatro afirmaciones sostienen, con falsificación en la base (sin estos commits, PATCH da 400 y el
worktree archivado muestra «Subir archivo»).

Seguimiento explícito, no hecho acá: el backend sigue aceptando escrituras a un proyecto archivado por
API directa (`_owned_project` no mira el estado; las guardas existentes no se tocaron); «Nueva
conversación» con un proyecto archivado seleccionado sigue apuntando ahí y el backend la rechaza;
cursor de arrastre cosmético en filas de solo lectura; textos secundarios del rail y retiro del bloqueo
S13.

L17 — Solo lectura de proyectos archivados, del backend (2026-12-10). `7c041f31f`: una sola
`require_writable_project` en `app/services/project_files.py`, llamada al comienzo de las seis
funciones de escritura (subir, mover/reemplazar, borrar archivo, crear, renombrar y borrar carpeta);
las lecturas no la llaman y no reactivan nada; las rutas de borrado de archivo y carpeta ahora
convierten el rechazo en 400; y `project_file.update`, que reescribe los bytes por su cuenta, la
consulta antes de tocar nada. `f7d5f11f5`: «Nueva conversación» no se ofrece con un proyecto archivado
seleccionado, con `Badge` y motivo. La fusión (`projects.move_files`) sigue vaciando un proyecto
archivado hacia uno activo: reparenta filas y no escribe dentro.

RED → GREEN observado: las seis escrituras devolvían 201/200/204 y la herramienta `project_file.update`
devolvía `completed` escribiendo en el archivado; ahora 400 con `project '<slug>' is archived and
read-only` y `status: error` sin escribir fila, byte ni auditoría. El verificador reprodujo el RED con
`git archive` de la base: seis escrituras mutando estado.

Gates: backend `pytest tests/` exit 0; frontend `npm ci` → `npm run build` (`tsc -b`) → `npm test` con
126 archivos / 1623 tests. Revisión nativa `review-029c50eee83e3d65`: aprobada y acreditada, sin
hallazgos. Verificación independiente: las seis afirmaciones sostienen.

Navegador (código final): con un hilo del proyecto archivado abierto, el rail muestra «Nueva
conversación» deshabilitada, el `Badge` «Archivado» con el motivo, «Solo lectura» y el archivo propio
listado y abrible; con un hilo de un proyecto activo, la acción está habilitada y «Subir archivo»
presente.

Advisories abiertos del verificador: `A1` la guarda lee el estado de la fila cargada al inicio de la
petición y sin lock, así que un archivado que commitea entre la carga y el INSERT todavía escribiría
(derivado, no observado); `A2` un id inexistente en un proyecto archivado ahora responde 400 archivado
en vez de 404, consecuencia deliberada de aplicar la regla antes de resolver el recurso; `A3`
`publish_artifact` reescribe bytes de republicación por su cuenta y sólo está a salvo por su filtro de
proyecto activo; `A4` cierre del docstring del módulo (hecho en este mismo cierre).

L18 — Aceptación y semántica concurrente (2026-12-10). «Iniciar conversación», el estado vacío del
hilo, es la misma acción que «Nueva conversación» desde otra superficie: ahora respeta la misma
condición y no termina en un error previsible del backend, con la misma razón que muestra el rail.
La semántica concurrente de la guarda queda registrada junto al código y acá: la guarda decide con el
estado de la fila que la petición ya cargó y no toma lock, así que una escritura cuya fila se leyó
**después** del archivado se rechaza, y una que la leyó **antes** de que el archivado commitee todavía
puede entrar; cerrar esa ventana pertenece al archivado, que sí toma su lock, y la consecuencia
aceptada es que archivar no es serializable contra escrituras en vuelo: nunca borra contenido ni
convierte un rechazo en una ampliación de permisos. No se implementa lock adicional en la guarda.

L19 — «Iniciar conversación» y aceptación final (2026-12-10). `2d873c87a`: el estado vacío usa la
misma condición que «Nueva conversación» (deshabilitado con el mismo motivo) y la frase queda en un
único lugar (`ARCHIVED_PROJECT_NOTE` en `assistantTabs`). `ce5910ac0`: un enlace guardado a un proyecto
archivado ya no crea el hilo al montar —se resuelve el estado antes de crear— y el rail deja de
publicar su selección inferida, que tapaba el proyecto del enlace. RED observado en los dos: botón
habilitado y POST disparado con 400. Gates: frontend 126 archivos / 1626 tests; el backend no cambió
en estas dos correcciones y el `full` previo sigue vigente.

Aceptación final independiente sobre `bbfa7d221..ce5910ac0`: **S1 a S16 satisfechas, sin
bloqueantes**, con una limitación declarada en S12 — la acción explícita de normalizar un techo
heredado no existe porque L12 retiró las dos superficies que los escribían; ninguna restricción se
retira de forma implícita, así que la cláusula se cumple de forma vacía y la normalización sigue
siendo una decisión pendiente. Advisories registrados: `A2` (400 archivado antes que 404 para ids
inexistentes), `ProjectConfig`/`ProjectSkill` quedaron como modelos sin uso, S7 no tiene aserción
dedicada, y los hilos heredados `default` sólo aparecen en el rail simple cuando uno está abierto.
