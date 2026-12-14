# asistente-voz — hablarle y mandarle audios al asistente Lumat

El asistente Lumat del panel suma dos entradas de voz que reusan el `faster-whisper` que ya corre en
producción para las notas de voz de WhatsApp: dictado por micrófono y audio adjunto. Modelo local, sin
proveedor externo. No toca el camino de audios de clientes (`app/services/transcription.py`,
`app/ops/transcribe.py`).

## Specs

S1. «para que el usuario pueda hablarle desde el microfono al asistente lumat».

Hoy el composer del asistente (`web/src/components/pages/AgentChat.tsx`) no tiene micrófono. El dictado
graba en el navegador, manda el audio al backend y devuelve **texto editable** en el composer: el operador
lee y corrige lo que se va a enviar antes de enviarlo. El dictado no envía por sí solo.

S2. «mandarles audios al asistente Lumat».

`POST /chat/threads/{id}/attachments` hoy rechaza audio: `allowed_attachment()`
(`app/chat/assistant/attachments.py:38-49`) sólo conoce documentos e imágenes. Un audio adjunto se acepta,
se transcribe y entra al contexto del turno como el **texto del transcript**, junto al nombre del archivo y
el aviso de que es una transcripción y no una cita literal.

El default de `assistant_attachment_allowed_types` (`app/config.py:73`) ya incluye `audio`, pero un
entorno que declare la variable de forma explícita sin `audio` deja el adjunto deshabilitado sin ningún
error visible: es un paso de deploy, no un detalle de código.

S3. «A definitivamente si ya esta conectado. lo utilizamos».

Se reusa `app/services/transcription.py` (`faster_whisper.WhisperModel`, CPU, int8, modelo
`transcription.model`, default `small`). Sin API key, sin costo por minuto, sin servicio nuevo, sin
dependencia nueva. `transcribe_path` y el barrido de notas de clientes no cambian.

S4. Una transcripción no puede frenar el turno ni el proceso.

El modelo se carga una sola vez (ya es así: `transcription.py:28-44`). La transcripción corre fuera del
hilo del event loop y con un cupo acotado, porque Whisper en CPU con `small` tarda segundos por minuto de
audio y hoy el lock sólo serializa la **carga**, no la **ejecución**. Un audio que excede el límite
configurado se rechaza con un mensaje claro en vez de bloquear el turno.

S5. El modelo no se descarga dentro de una request.

`get_model()` baja los pesos en el primer uso. En producción eso significa que el primer operador que hable
espera la descarga, dentro de una request, sin techo de tiempo. El deploy predescarga el modelo al volumen
(`/home/appuser/.cache`, ya montado para el embedder) y `docs/ops.md` lo documenta como paso de release.

## Tasks

- T1 → S3, S4 · seam de transcripción acotado: executor con cupo, límite de duración reusado, error tipado.
- T2 → S2 · audio en `allowed_attachment` + transcript en `prepare_attachment_context`, con tests de
  aceptación/rechazo y de que un audio no válido no altera mensajes ni contadores.
- T3 → S1 · `POST /chat/threads/{id}/transcribe`: recibe el audio del micrófono, devuelve texto, no persiste
  el audio.
- T4 → S1 · botón de micrófono en el composer: grabar, transcribir, insertar texto editable, estados de
  grabando/transcribiendo/error.
- T5 → S5 · predescarga del modelo en el deploy + `docs/ops.md`.
- T6 → verificación: `bash scripts/test.sh quick`, gate de frontend, y prueba real de un audio en el
  contenedor.

## Log

L1 — pedido del owner, verbatim:

```text
es posible descargar un modelo de transcripcion y montarlo en el vps para que el usuario pueda hablarle desde el microfono al asistente lumat?
```

L2 — decisión de ruta, verbatim:

```text
A definitivamente si ya esta conectado. lo utilizamos
```

L3 — decisión de aislamiento del trabajo (respuesta del owner a la pregunta de proceso): un worktree por
feature; este documento vive en `odd/asistente-voz`.
