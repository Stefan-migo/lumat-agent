# Asistente Lumat — modo simple (entrega 1)

Experiencia simplificada del asistente del panel para usuarios no técnicos. Solo presentación: no cambia
capacidades, no toca `agent/registry.yaml` ni el backend. Reversible por override de URL.

## Specs

S1. El modo simple se activa **por defecto para todos los roles**. La experiencia clásica se conserva y se
alcanza con el override `?modo=clasico` (S8). *(Reescrita el 2026-12-13 por pedido del dueño, L11: la versión
anterior lo activaba sólo para `operador`.)*

S2. El modo no altera capacidades: para el mismo rol y el mismo hilo, el conjunto de herramientas resuelto es
idéntico en modo simple y clásico. No se modifica `agent/registry.yaml`, ni `ROLE_TOOL_ALLOWLIST`, ni ningún
archivo de `app/`.

S3. En modo simple el usuario ve el chat y la lista de hilos. No ve: selector de proyecto, pestañas de
contexto/historial, panel de skills, control de política de herramientas, ni las palabras «proyecto»,
«contexto», «skill» o «política».

S4. En modo simple, crear un hilo no muestra ningún selector ni paso previo: el hilo nace con
`proyecto="default"`.

S5. La lista de hilos del modo simple consulta `GET /panel/api/chat/threads?proyecto=default` (parámetro que ya
existe en `app/panel/api/routes/chat.py:207-224`). No se agrega backend.

S6. Al abrir un hilo, si `GET /panel/api/chat/threads/{id}/tool-policy` responde `inherited === false`
(`app/services/project_config.py:147-161`), el modo simple **no** ejecuta el hilo: muestra un aviso de una línea
y un enlace a la vista clásica.

S7. Ningún hilo existente se modifica: el modo simple no escribe `proyecto` ni `assistant_state`. Sin migraciones.

S8. Reversibilidad: con el override `?modo=clasico`, la experiencia es idéntica a la actual.

S9. No se elimina ningún archivo ni capacidad. No se toca `app/panel/api/serializers.py` (shape surface).

S10. La vista clásica sigue mostrando y resolviendo proyectos, skills y política de hilos como hoy.

## Tasks

| ID | Qué | Specs | Commit |
|---|---|---|---|
| T1 | Modo simple + override de URL en `AgentChat` y `AssistantWorkspace` | S1, S2, S8 | único |
| T2 | Guardas de presentación: sin picker, sin pestañas, sin skills, sin política | S3, S4 | único |
| T3 | Lista de hilos filtrada a `default` | S5 | único |
| T4 | Aviso de hilo con política guardada | S6 | único |
| T5 | Tests U1/U3/P3/P4/P6 | S3-S8 | único |
| T6 | Gate frontend íntegro + `scripts/test.sh quick` | S9 | único |
| T7 | Modo simple por defecto para todos los roles, clásico por `?modo=clasico` | S1, S8 | único |

## Log

L1 (2026-12-08) — «Quiero reorientar tu propuesta. […] Queremos simplificar el Asistente Lumat como un asistente
operativo preconfigurado, listo para que usuarios no técnicos consulten y gestionen el chatbot de WhatsApp y sus
capacidades de negocio. […] El usuario configura el negocio […] Nosotros mantenemos el agente […] MCP sigue siendo
una interfaz adicional para agentes externos, no un reemplazo obligatorio del chat interno.»

L2 — «La definición del producto está alineada, pero no apruebo todavía los retiros ni el catálogo de 14
herramientas. Queremos reducir configuración y complejidad visible, no eliminar capacidades operativas útiles.
[…] distingui ocultar de eliminar y conservá las escrituras que aporten valor con controles adecuados. Proponé
primero una simplificación reversible de la experiencia. No conviertas accesos MCP en un administrador compartido
ni asumas que componentes opcionales pueden eliminarse sin efectos.»

L3 — «Antes de implementar, resolvé cómo se selecciona su configuración, cómo se preservan los hilos existentes y
qué tareas puede completar cada rol. No conserves ni elimines herramientas por cantidad. Separá la simplificación
del panel del acceso MCP y no accedas a producción sin autorización.»

L4 — «Presentá la matriz concreta de tareas y herramientas por rol. Conservá los permisos actuales; cualquier
ampliación requiere una decisión aparte.» → retirada la ampliación de T2 para `tecnico`.

L5 — «Mi preferencia para la primera entrega es modo simple por defecto solo para operador, conservando la
experiencia clásica para los demás roles.»

L6 — «ok procede. comparacion completa.» → autoriza la comparación completa de U2 (~60-90k tokens).

L7 — Proveedor verificado en el stack local de desarrollo (`infra/docker-compose.yml`): clave DeepSeek válida
(HTTP 200), catálogo `deepseek-flash` / `deepseek-v4-pro`, `deepseek-flash` presente y `deepseek-chat` ausente.

L8 — Verificación independiente (Risk: item 3) APROBADA con paridad de DOM byte a byte en cuatro estados
(admin con datos, admin vacío, técnico, operador clásico). Encontró un hueco real: en un hilo con política
guardada todavía se podía adjuntar un archivo. Corregido con tres guardas y dos tests (uno bloqueado, uno de
control con el drop vivo).

L9 — Diseño corregido tras revisión del owner con capturas: el título del hilo desbordaba el rail porque las
reglas base de la fila clásica están scopeadas a los contenedores de historial, de modo que la fila del rail
simple caía en el estilo nativo del navegador y su título no podía encoger. La fila simple ahora tiene estilos
propios con `min-width: 0` y elipsis; el clásico no se tocó. La entrada de memoria pasa a «Memoria».

L10 — Corte de la unidad: 695 líneas de autoría en dos commits (`00d69935f` modo simple, `e46041a3c` diseño
del rail) más un tercero con el cierre del hueco de adjuntos. Excede el slice de ~400 líneas: la entrega se
parte en esos commits revisables, con los tests y la ficha en el primero.

L11 — **Cambio de default pedido por el dueño (2026-12-13)**, verbatim: «podemos dejarlo como default el modo
simple? y forzar por url el modo classic?». Reescribe S1: el modo simple pasa a ser el default de todos los
roles y la vista clásica queda detrás de `?modo=clasico` (S8, que no cambia). Reabre T1 bajo T7. No toca S2
(capacidades idénticas) ni el resto de las specs: es un cambio de presentación, una línea en
`resolveAssistantMode` más sus tests y la documentación de diseño.
