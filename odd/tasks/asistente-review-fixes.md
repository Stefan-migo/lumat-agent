# asistente-review-fixes — los tres hallazgos no bloqueantes de la revisión nativa

Los tres avisos que dejó `review-af23be0bf185dc15` sobre T8+T9 de
`odd/tasks/asistente-hallazgos.md`. Ninguno bloqueó aquel merge; se arreglan acá sobre `main`.

## Specs

S1 (R1-001 · risk) — «El nuevo tipo de evento del sidebar lleva el slug de un proyecto a todos los
clientes realtime del panel cuando se borra una memoria de proyecto. Como el envelope no tiene
destinatario y el canal compartido se difunde a todos los clientes del panel, otro operador
autenticado puede observar el slug y el momento del borrado de un proyecto que no es suyo.»

El canal `/panel/ws` autentica a un operador pero el publisher difunde a todos los suscriptores. El
arreglo no es borrar el slug del payload —el cliente lo usa para refrescar sólo el proyecto afectado—
sino **dirigir la entrega**: el anuncio del sidebar lleva destinatario y sólo llega a las conexiones
de ese operador. Un evento sin destinatario (los que ya existían: mensajes, actividad, notificaciones)
sigue difundiéndose como hoy.

S2 (R3-001 · reliability) — «En modo simple, cerrar la primera pestaña activa o una intermedia con tres
o más pestañas abiertas selecciona la última restante en vez de la vecina [...] el operador puede
terminar en una pestaña sin relación.» Al cerrar la pestaña activa se selecciona la vecina: la
anterior si la hay, y si era la primera, la siguiente.

S3 (R3-002 · reliability) — «Un error de borrado fallido no se limpia cuando `loadMemories` completa
con éxito [...] el mensaje de peligro viejo queda visible al lado de memorias recién cargadas y
válidas, engañando al operador sobre el estado actual.» Una carga exitosa limpia el error de borrado.

## Tasks

- T1 → S1 · entrega dirigida por operador en el publisher + destinatario en el anuncio del sidebar y
  sus llamadores (rutas del panel y el run terminado del asistente).
- T2 → S2 · cerrar la pestaña activa selecciona la vecina.
- T3 → S3 · una carga exitosa limpia el error de borrado.
- T4 → verificación y revisión nativa del commit.

## Log

L1 — pedido del owner, verbatim:

```text
si arranca con R1-001 y los dos realiability
```

L2 — origen de los tres hallazgos: `review-af23be0bf185dc15`, registrada en
`odd/tasks/asistente-hallazgos.md` bajo «Hallazgos de la revisión nativa».
