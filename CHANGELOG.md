# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses CalVer in the `YYYY.MM.N` format.

## [2026.12.11] - 2026-12-20

### Agregado

- **Automatizaciones operables en producción (F0–F7)**: las recetas tienen un ciclo seguro — alta,
  activación con elegibilidad, pausa y eliminación que cancela lo encolado conservando el rastro — y una
  política de frecuencia por receta (#978); los destinatarios del equipo se configuran por instalación
  con reenvío a cada destinatario (#981); el contrato de cada plantilla de Meta queda escrito con su
  sincronización de solo lectura y la pestaña «Plantillas» del panel (#984); la entrega de avisos es
  verificable porque los estados de proveedor (`sent`, `delivered`, `read`, `failed`) se correlacionan con
  el intento que produjo el `wamid` (#985) y la pestaña «Envíos» muestra el historial y permite un envío
  de prueba (#988); y la observabilidad suma un bootstrap de crons versionado e idempotente
  (`infra/cron/install-lumat-crons.sh`) con latidos de worker y sweep y horarios que respetan el cambio
  de hora (#977).
- **Continuidad de conversación y plantillas para el operador (F6)**: un hilo cerrado puede continuarse
  desde su conversación previa (`conversations.previous_conversation_id`, migración `086`) y el operador
  puede elegir una plantilla aprobada de WhatsApp en español para reabrir la ventana de 24 h, con sus
  parámetros y contenido renderizado (#989).
- **El asistente Lumat ya escribe con aprobaciones verificables**: lecturas operativas nuevas de
  conversaciones, casos y clientes (#976), escrituras aprobadas de casos (#979), conversaciones (#980),
  ciclo de vida de clientes (#973) y mensajería externa de la bandeja del operador (#982); las
  aprobaciones quedan ligadas al contexto de ejecución y al actor autenticado (#975), con idempotencia,
  transacciones en savepoint y el interruptor de simulación explícito (#970), proveedores de precondición
  para las catorce escrituras que no los tenían (#993), `settings.read` y capacidades MCP veraces (#972),
  catálogo MCP ampliado a 21 herramientas de solo lectura (#983) y dictado o audio adjunto para hablarle
  al asistente (#968).
- **Espera antes de responder configurable desde el panel**: `Chatbot › Conducta` expone
  `chat.burst_idle_seconds` — 5 s por defecto, entre 0 y 15 s, `0` desactiva la espera — para agrupar
  mensajes seguidos del cliente en un solo turno; el valor guardado manda sobre `BURST_IDLE_SECONDS` y el
  asistente puede proponerlo con aprobación (#994).

### Corregido

- **Un callback de estado tardío ya no retrocede una entrega confirmada**: el espejo de estado del
  proveedor se serializa por operación y el gate audita sus rechazos (#986).
- **El aviso por WhatsApp de un cliente sin nombre cae a «sin nombre»** en vez de fallar, y el `api`
  recibe `META_WABA_ID` y `META_TEMPLATES_ACCESS_TOKEN` para que la pestaña «Plantillas» pueda leer
  Meta (#992).
- **Los anuncios del sidebar llegan solo a su operador** (#971); `cases.list` y la memoria del cliente
  devuelven proyecciones explícitas en vez de filas del ORM (#974); y las escrituras del asistente se
  endurecieron en aprobaciones, mensajería y contratos MCP (#987).

### Cambiado

- **Nuevas migraciones aditivas**: `082_ops_heartbeats`, `083_automation_activation`,
  `084_meta_templates`, `085_notification_provider_status` y `086_conversation_previous`.
- **Configuración de compose**: `META_WABA_ID` y `META_TEMPLATES_ACCESS_TOKEN` se reenvían al servicio
  `api` como opcionales (#992) y se agrega el bootstrap de crons para `worker`, `sweep` y `transcribe`
  (#977).
- **Runbook de Automatizaciones**: `docs/ops.md` §2.8.10 documenta el pase a producción F0–F6 y la
  auditoría de aceptación quedó en `odd/acceptance/automatizaciones-f0-f6.md` (#991).

## [2026.12.10] - 2026-12-14

### Corregido

- **La pantalla de consentimiento ya puede devolver el control al cliente.** Enviaba
  `form-action 'self'` y Chrome aplica esa directiva también a los redireccionamientos de un formulario:
  el POST de aprobación llegaba, el servidor emitía el código y el navegador se negaba a seguir el redirect
  al callback del cliente. La pantalla colgaba sin cargar nada, y el conector nunca veía su código. Ahora
  permite exactamente el origen al que va a redirigir, calculado del `redirect_uri` ya validado.

## [2026.12.9] - 2026-12-14

### Corregido

- **El panel dejó de caerse con el MCP**: una sesión que quedaba abierta a mitad de transacción retenía el
  lock de la cuota de MCP, cada pedido posterior se apilaba detrás y el pool de hilos se agotaba hasta que
  `/health` dejaba de responder. Ahora la espera por ese lock está acotada y Postgres reclama una sesión
  abandonada a los 30 segundos, así que una petición MCP falla sola en lugar de llevarse la superficie entera.

## [2026.12.8] - 2026-12-13

### Corregido

- El borde no tenía ruta para `POST /oauth/register`: la metadata de autorización anunciaba el endpoint de
  registro dinámico y nginx contestaba con su propio 404, así que el conector nunca llegaba a registrarse.
  Ahora el borde lo proxea igual que `/oauth/authorize` y `/oauth/token`.

## [2026.12.7] - 2026-12-13

### Agregado

- **Registro dinámico de clientes (DCR, RFC 7591)** en el servidor MCP: `POST /oauth/register` para clientes
  públicos, con `redirect_uris` acotadas a una allowlist de hosts, diez altas por hora por dirección, auditoría
  con actor `mcp:dcr` y el cliente persistido con revocación. Es lo que le faltaba al conector de ChatGPT para
  identificarse: descubría el servidor, no encontraba cómo registrarse y se detenía antes de autorizar. El
  interruptor `MCP_DCR_ENABLED` gobierna el registro y no invalida a los clientes ya emitidos.

## [2026.12.6] - 2026-12-13

### Cambiado

- El **asistente abre en modo simple para todos los roles**: antes el modo simple era el default sólo de
  `operador` y `admin`/`tecnico` abrían el clásico. La vista clásica sigue disponible con `?modo=clasico`, y
  ese override ahora sobrevive la navegación propia del asistente (restaurar una pestaña guardada, hacer clic
  en una fila del historial), que antes lo descartaba al reescribir la URL.

## [2026.12.5] - 2026-12-13

### Corregido

- El release anterior no propagaba `MCP_PUBLIC_BASE_URL` al contenedor del api: los documentos de
  descubrimiento anunciaban `http://localhost:8000`, una dirección que ningún cliente remoto puede usar.
  Ahora la base pública, el servidor de autorización y las dos variables del conector llegan al proceso.

## [2026.12.4] - 2026-12-13

### Agregado

- **Servidor MCP** en `panel.lumat.cl/mcp` para los agentes personales de dueños y operadores: un adaptador
  delgado sobre `execute_tool`, así que los permisos, el techo de proyecto y la auditoría siguen viviendo en la
  capa compartida y el catálogo de v1 es de sólo lectura (#950-#954). El transporte habla la revisión 2026-07-28
  del protocolo con `server/discover` y metadata por petición.
- **OAuth propio, sin segundo login**: `/oauth/authorize` reusa la sesión del panel, muestra el alcance real que
  se concede y emite códigos de un solo uso atados a cliente, redirect, PKCE y `resource`; `/oauth/token` compara
  el verificador **antes** de gastar el código y rota el refresh con detección de reuso. El conector se registra
  desde configuración: no hay registro dinámico de clientes.
- **Memoria personal por MCP**: `memory.read` y `memory.search` aceptan `scope="personal"`, con la identidad
  derivada del token y `entity_id` rechazado; `limit` y `topic` se aplican en la consulta.
- **Superficie del panel**: el bloque `Acceso MCP` habilita por usuario, lista conexiones y revoca, y reporta el
  veredicto real del servidor (`eligible` con su motivo) en vez del flag solo. Los `tecnico` no son elegibles y
  la pantalla lo dice.
- **Límites y auditoría**: cuota de 60 llamadas por minuto por conexión en base, topes de tamaño con marca de
  truncado, y auditoría con actor `mcp:user:{id}:conn:{id}` — nunca credenciales ni resultados completos.

### Corregido

- El consentimiento de OAuth ya no pierde los parámetros en el POST sin sesión: el `next` del login los conserva
  y el flujo reanuda donde estaba.
- `issue` rechaza un `project_id` que no es del dueño y resuelve la carrera del índice único de conexiones vivas
  revocando a la que ganó, en vez de fallar con un error de integridad.
- El bloque del panel ya no muestra `Acceso habilitado` sobre una cuenta desactivada ni ofrece una habilitación
  que el servidor rechaza, y una conexión nunca usada se lee `—` en vez de 1 de enero de 1970.

## [2026.12.3] - 2026-12-08

### Agregado

- La **ficha del cliente sigue el diseño de referencia**: dos columnas independientes —caso, memoria, notas y
  próximas visitas a la izquierda; datos, equipos e historial a la derecha—, el caso activo con su eyebrow, una
  sola frase y su menú, un único `Editar` en `Datos del cliente` y la memoria como extracto con markdown
  renderizado (#939).
- Las pestañas **`Casos`, `Visitas` y `Conversaciones`** muestran el contenido de la referencia: casos anteriores
  con sus siete columnas a todo el ancho, `Reprogramar` junto al menú de la fila, la columna `Acciones` también en
  el historial y la tarjeta de mensajes del hilo seleccionado (#942).
- El **resumen deja de repetir la identidad del cliente** y los datos capturados se leen como diferencia contra la
  ficha, con `Actualizar ficha` para escribir los valores distintos (#940).
- El **caso y los datos del cliente se editan en el lugar**: responsable desde un desplegable, monto en línea con
  CLP, prioridad como chip, estado y consentimiento dentro de `Datos del cliente`; la actualización parcial del
  caso acepta `priority` (#941).
- **Conversaciones en escritorio**: tabla de cinco columnas y vista partida de cola e hilo desde 80rem (#938).

### Corregido

- Una escritura exitosa seguida de una recarga fallida ya no rebobina el monto ni la prioridad: se conserva el
  valor guardado y el mensaje nombra la recarga. Volver al monto anterior vuelve a enviarse (#942).
- La **memoria del cliente deja de imprimir la identidad** que arrastran los memos guardados antes del cambio de
  resumen, sin tocar lo almacenado y sin ocultar cláusulas operativas como un presupuesto autorizado (#942).
- Las **horas de la ficha se leen en 24 h** también en el diálogo de historial, y el encabezado muestra las
  iniciales del cliente (#942).

## [2026.12.2] - 2026-12-04

### Agregado

- El **equipo físico del cliente se distingue de la mención en la conversación**: cada fila declara si está
  confirmada, pendiente de identificación o sin verificar, se puede confirmar y se puede vincular una mención a un
  equipo confirmado sin perder su procedencia (#928). La unicidad pasa de «una fila por conversación» a «una mención
  pendiente por conversación y tipo de equipo», así que un equipo verificado ya no bloquea una mención nueva.
- Cada usuario **activa o desactiva los avisos internos por evento** desde Configuración (#929), en vez de recibir
  todo lo que el panel genera.
- **Desactivar o quitar una automatización** cancela lo que estaba encolado y conserva historial y auditoría; las
  instalaciones se marcan como removidas en lugar de borrarse (#930).
- El **estado del cliente se deriva de sus hechos vigentes** —casos y visitas— en vez de escribirse a mano, y la
  ficha permite **iniciar la evaluación** y explica **por qué se rechaza un cierre** (#931, #932).
- El **caso se edita desde su propia tarjeta** y el historial de la ficha pagina en el servidor (#926).
- Los **datos capturados se leen como filas etiqueta/valor** y el memo deja de atribuirse una procedencia que no
  tiene (#924); se muestran aunque no exista un resumen guardado (#925).
- La **hora que el cliente escribe** se lee como horario y la misma oferta no se repite (#922); el **pin de WhatsApp
  se toma como dirección** del cliente y se dibuja en el panel (#923).
- La **vista previa de disponibilidad pasa a ser la respuesta** al cliente, y una dirección rechazada se explica con
  su motivo (#919).
- El asistente **separa la navegación lateral de las acciones del proyecto** (#916).

### Corregido

- El **cierre reconoce un «no» que responde su propia pregunta** y despide en vez de repetirla; un **síntoma
  descrito sin el «no» delante** deja de recibir la oferta de KB miss; y los **artefactos fuera de alcance** dejan de
  viajar en el listado de servicios, que era su propio párrafo en la base de conocimiento (#917).
- **Un cierre exitoso sale de la banda de vencidas**, el compositor informa el motivo real del fallo y cambian los
  defaults de notificaciones (#921).
- Vuelve el **acceso manual a conversaciones cerradas** (#918) y la **página de notificaciones filtra con pestañas**
  Todas / No leídas, como el popover (#927).
- Los **tipos de equipo heredados** se etiquetan con su grafía canónica: `calefón` se lee «Calefont» en vez de
  mostrarse crudo, y `calefon` se reconoce como alias del valor guardado (#933).
- La **ficha de cliente cabe en un viewport de 320 px**: su track de contenido se fija a `minmax(0, 1fr)`, la fila
  de identidad envuelve y las cuatro pestañas envuelven en vez de dejar la última detrás de una barra invisible
  (#934).
- Un **síntoma descrito sin el «no» delante** deja de leerse como consulta de horario. En producción (conversación
  54) «no estoy seguro, pero dejo de prender hace un par de días» respondía a la pregunta de diagnóstico del bot y
  recibía la oferta de KB miss («No tengo ese dato. ¿Prefieres que te tome los datos…?»): la palabra «días» alcanzaba
  para clasificar el turno como consulta de agenda, la búsqueda volvía sin fragmentos y el cliente leía una pregunta
  que no correspondía. El vocabulario mixto reconoce ahora `prender`, `encender` y `calentar` sin exigir la negación
  delante, así que el turno sigue en la captura de la visita.
- Los **artefactos fuera de alcance** dejan de viajar en la respuesta del menú. «No reparamos lavadoras,
  lavadoras-secadoras ni refrigeradores» vivía dentro del párrafo «Otros servicios» de la base de conocimiento, así
  que acompañaba la respuesta a «¿qué otros servicios ofrecen?» (conversación 54, mensaje 878). La frase se movió a
  su propia sección: sigue siendo la autoridad para una consulta directa por una lavadora, sin colarse en el listado.
- La **pregunta de cierre se hace una vez**. En producción (conversación 53) el cliente respondió «No» a «¿Te puedo
  ayudar en algo más?» y volvió a leer la misma pregunta, porque la compuerta de cierre exigía dos rechazos
  consecutivos con otro pregunta del bot entre medio. Ahora un rechazo que responde la pregunta de cierre cierra la
  conversación y despide; la pregunta se reconoce por los textos configurados (`messages.smalltalk`,
  `messages.smalltalk_decline`), que producción ya tiene sobreescritos, y no por un default.
- A una **comuna sin cobertura no se le ofrecen horas**: se pregunta la comuna antes de responder con la agenda
  (#920).

## [2026.12.1] - 2026-12-02

### Corregido

- El **resumen guardado** de la conversación y del caso nombra la visita que la agenda tiene. En producción
  (conversación 52) el resumen decía «Siguiente paso: confirmar la coordinación de la visita con el cliente (aún no
  agendada)» mientras la visita estaba reservada para el sábado 05/12 a las 10:00: el resumen se regeneraba al
  confirmar, pero su contexto no incluía la cita, así que el modelo la deducía de la preferencia capturada. Ahora el
  contexto lee la agenda (`booked`, futura, del cliente) y la nombra con fecha, hora local y técnico —«por asignar»
  cuando nadie está asignado— reusando el mismo formateo que la respuesta de visita agendada.
- Una **frase que sólo cuenta cuánto lleva la falla** deja de recibir la política de horarios. «Dejo de encender
  hace un par de días» se respondía con `Las visitas se agendan según la disponibilidad de los técnicos.` porque la
  respuesta de horarios miraba la palabra «días» sin preguntar si el turno era una pregunta. Ahora la respuesta exige
  marca de interrogación o verbo de consulta, o una palabra de horario (`horario`, `abren`, `trabajan`); una duración
  dentro de un relato cae al flujo de captura, que es donde corresponde. Un día nombrado en una pregunta
  («¿hasta qué hora abren el sábado?») sigue recibiendo la semana configurada.

## [2026.11.24] - 2026-11-28

### Corregido

- El **turno del asistente del panel deja de morir a los tres minutos por un lock que se arma contra sí
  mismo**. El corte de `v2026.11.23` cubrió el I/O externo, no el orden de locks: un tool de artefacto toma
  `SELECT … FOR UPDATE` sobre la fila del hilo dentro de la transacción del turno, y el progreso en vivo
  —que corre **entre nodos**, en su propia sesión— actualiza esa misma fila, así que esperaba al turno. El
  turno quedaba `idle in transaction`, PostgreSQL le cortaba la conexión a los 180 s y el commit del nodo
  siguiente moría con `PendingRollbackError`; el camino de fallo, escribiendo sobre la sesión ya envenenada,
  sólo alcanzaba a guardar `PendingRollbackError: [details redacted]` (medido en producción el 28/11: hilo 66
  de `test-del-agente`, mensajes 336 y 337, 188 s y 187 s; el mismo patrón el 24/11 y el 27/11). El progreso en
  vivo toma la fila con `NOWAIT` y se saltea cuando el turno la tiene lockeada, que es lo que su contrato
  "best-effort" ya decía; el turno fallido hace `rollback` antes de registrar —y sólo cuando su trabajo de base
  murió, para no perder el uso ya medido— y `_failed_run_reason` nombra la causa raíz. Para que el próximo
  atasco se atribuya solo, **todo** despacho de tool deja su fila `internal_chat.execution_started` (antes
  sólo los marcados como I/O externo) y `run_assistant` loguea `Slow assistant step`, que es el hueco entre
  nodos donde ocurrió la espera.

## [2026.11.23] - 2026-11-27

### Corregido

- El **bot responde las consultas sobre una visita ya agendada**. Antes no tenía forma de hacerlo: «Tengo una visita
  para el lunes, puedes confirmarme que técnico va?» recibía tres horarios libres, y «Tengo una hora agendada para el
  lunes» se guardaba como preferencia de día y se contestaba «todavía no queda agendada» — con la visita `booked` en
  la base todo el tiempo (conversación 50 de producción, 27/11, visita 24 del 30/11 a las 14:00 con técnico
  asignado). Ahora la pregunta tiene respuesta determinística, sin llamada al modelo: fecha y hora en la hora local del
  cliente, servicio y **técnico**, con todas las visitas próximas (hasta tres) numeradas, «por asignar» cuando la visita
  todavía no tiene técnico nombrado, y el hecho de no tener visitas cuando no las hay. Sólo responde a la consulta: un
  pedido explícito de cambiar o cancelar sigue yendo al flujo de gestión, y las preguntas de disponibilidad y de horario
  de atención conservan su respuesta. El contexto del modelo (`<booking>`) ahora lleva el técnico y la regla de que una
  visita registrada existe: se nombra, no se niega y no se vuelve a ofrecer como si no estuviera agendada.
- El **turno del asistente del panel deja de morir cuando un tool hace I/O externo** con la transacción del turno
  abierta. PostgreSQL cortaba la conexión por `idle_in_transaction_session_timeout` (180 s) y el turno recién se
  enteraba en el siguiente borde de nodo, donde el `INSERT` de auditoría levantaba `PendingRollbackError`: el operador
  sólo veía «El agente no pudo procesar este mensaje. Reinténtalo.» (medido en producción el 27/11: hilo 65, mensaje
  333, 192 s; 8/31 turnos el 24/11). Los tools que hacen I/O externo quedan marcados, registran la fila de arranque y
  liberan la transacción antes de despacharse; el corte anterior cubría las llamadas al proveedor y el despacho de
  tools había quedado afuera. La simulación de chatbot corre en su propia sesión y deja de commitear la del turno.

## [2026.11.22] - 2026-11-27

### Corregido

- El **reagendamiento deja de rechazar lo que el cliente responde**: cuando contesta el menú de horarios con un día
  (`¿Puede ser para la próxima semana? Lunes quizás en la mañana?`), con una semana relativa (`necesito reagendar
  para la próxima semana`) o con un rechazo (`ninguno me sirve, necesito otro día`), la oferta se rearma desde la
  agenda real en vez de responder «No pude identificar un único horario. Responde con el número de una opción.» y
  escalar a una persona en el turno siguiente. «La próxima semana», sin día, conserva el día y la franja de la
  visita que se está moviendo, siete días adelante; un rechazo sin día avanza un día. La compuerta previa al modelo
  y el nodo de reagendamiento por fin coinciden en qué es una respuesta válida.

## [2026.11.21] - 2026-11-26

### Corregido

- El **día que el bot acaba de ofrecer** deja de perderse: cuando el cliente responde «Perfecto! El sábado 28 anda
  súper bien», el día se guarda como preferencia, se nombra de vuelta como preferencia —nunca como cita agendada— y
  la oferta que se construye después de la captura queda restringida a ese día. Antes esa respuesta no traía término
  de disponibilidad, caía a la respuesta de horarios y recibía la frase genérica `Las visitas se agendan según la
  disponibilidad de los técnicos.`, así que el cliente tenía que preguntar de nuevo para ver las horas del sábado.
- Una **pregunta que nombra un día** se responde desde la agenda real (`¿Pueden el sábado?`, «tener hora el sábado»),
  y un día sin cupo responde un texto configurado propio en vez de la política genérica. Una pregunta sobre la
  **semana configurada** (`¿hasta qué hora abren el sábado?`, `¿trabajan en domingo?`) conserva la semana, y un día
  que la semana cierra responde con la semana mientras un día lleno dice que no quedan horarios: son hechos distintos.
- Una **cita previa del mismo cliente** deja de aparecer en la oferta de reserva: la elegibilidad del cliente se
  aplica antes del límite de resultados y antes de asignar técnico, de modo que un conflicto del cliente no ocupa un
  lugar del menú. La reserva final ya lo rechazaba; la oferta no lo consultaba.

## [2026.11.20] - 2026-11-26

### Agregado

- Una **ruptura de relación explícita** escala a una persona antes de cualquier respuesta del modelo: un cliente
  que declara que la relación de trabajo termina —o que ya contrató a otra persona— recibe una derivación con
  **texto propio**, editable desde el panel como las otras, en vez de un saludo y una oferta para tomar sus datos.
  Un enojo que sigue pidiendo algo queda en el camino de reclamo de siempre.
- `av` pasa a **18.1.1**: 18.1.0 estaba *yanked* por un *double-free* al decodificar audio con layouts custom, y la
  restricción anterior lo permitía.

### Corregido

- **«Próximo martes» ya no resuelve al martes de hoy**, y `am`/`pm` se leen como reloj de doce horas: «a las 3 pm»
  es 15:00, no las 03:00 que el aviso ofrecía. Un «martes» sin marca sigue incluyendo hoy.
- Un **acuse breve** del cliente («Eso!», «dale», «listo») ya no se registra como incomprensión cuando responde al
  turno anterior del bot. La media de captura, la oferta de agenda y la de gestión quedan excluidas, y `sí`/`no`
  no entran en el vocabulario.
- **Cobertura y precio se contestan antes de capturar**: una apertura que dice dónde vive el equipo, o que
  pregunta el precio, recibe la respuesta y la captura se reanuda en el mismo turno, sin volver a pedir lo que el
  cliente ya entregó.
- Una **despedida con captura pendiente cierra** la conversación en vez de responder con una pregunta más.

### Cambiado

- El arnés de evaluación **siembra la redacción de captura de producción** (`llm`) en vez de declarar la que
  encuentre, así que el corpus mide el bot que atiende a los clientes. Baseline citable del árbol mergeado:
  **37 de 43 escenarios, ningún gate fallido**.

## [2026.11.19] - 2026-11-25

### Agregado

- El informe de la evaluación conversacional declara la **redacción de captura que midió**: «Redacción de captura:
  `llm` · N pregunta(s) por mensaje · derivaciones `cobertura` · fingerprint». Producción corre `chat.conduct
  .redaccion = "llm"`, y ese interruptor decide si el modelo reescribe la pregunta de captura; hasta ahora dos
  corridas que le ponían palabras distintas al bot compartían el mismo sello.

### Corregido

- El cliente deja de leer el **nombre interno del campo** en la pregunta de captura: con la redacción por modelo
  activa el asistente llegaba a preguntar «¿name?» o «¿equipment?». La reescritura ya no recibe los
  identificadores —recibe cuántas preguntas conservar— y una reescritura que los contenga se descarta, así que
  la pregunta vuelve a leer la frase original en español.
- El **acuse de horario** ya no afirma una fecha: dice «Sobre tu horario: el sábado» en vez de «el sábado
  28/11», que el juez del corpus leía como una promesa de visita que nadie hizo. El día, la franja y la hora se
  conservan; el aviso de disponibilidad sin cupo sí mantiene la fecha, porque ahí la fecha es el día que no
  tiene lugar.

## [2026.11.18] - 2026-11-24

### Agregado

- El asistente deja de esquivar la pregunta de disponibilidad: «¿qué días tienen disponibles?» se responde
  desde la agenda real del técnico, nombrando los días que tienen lugar, y las horas sólo cuando el cliente
  nombra el día que le interesa. La frase anterior —«Tengo estas horas libres: martes 24 a las 13:00»— el
  juez del corpus la leía como una promesa inventada, y además rompía el gate G6 porque «horas libres» no
  contiene ninguno de sus anclajes. El documento de KB que decía que «los días y las horas los confirmamos
  al coordinar la visita» contradecía esa conducta, así que se alineó: informa los días con lugar y deja la
  hora y la reserva para la coordinación (#880). El fingerprint de la KB pasa de `34670f5b3d75` a
  `99a2bbabbeb1`, y por eso este release **re-siembra la KB** antes de go-live.
- El panel puede responder con datos una pregunta que hasta ahora sólo tenía intuición: cada proyección de
  evidencia que descarta o recorta contenido deja una fila `assistant.evidence_truncated` con el run, la
  superficie (`planner` o `responder`), las tools implicadas, los caracteres perdidos, cuántos resultados se
  conservaron y cuántos se omitieron, y el presupuesto vigente. Nunca contenido, y la fila vive dentro de un
  `SAVEPOINT`: su fallo no puede romper un turno. Es la medición que faltaba para decidir si la cuota de
  lectura de archivos debe subir (#879).

### Corregido

- Un turno del panel moría a los tres minutos cuando una llamada al modelo tardaba o reintentaba: el turno
  esperaba al proveedor con la transacción abierta, el guard de la base
  (`idle_in_transaction_session_timeout`, 180 s) le mataba la conexión, y el commit del nodo siguiente
  fallaba. El operador sólo veía «El agente no pudo procesar este mensaje. Reinténtalo.» Coincidían dos
  números de módulos distintos que nadie había atado: `LLM_TIMEOUT_SECONDS = 60` por los 3 intentos del SDK
  es exactamente 180 s. La transacción se libera ahora inmediatamente antes de cada llamada al proveedor
  —planner, su reparación, el responder y el verificador de efectos—, el tope de reintentos deja el peor
  caso en 120 s, y un turno fallido guarda en `live.reason` y en `internal_chat.run_failed` qué pasó, sin
  cambiar el texto que ve el operador (#878).
- El arnés del evaluador de conversaciones relaja su propia sesión en vez del guard de la base, siembra la
  ventana configurada para que el gate de disponibilidad pueda pasar, y mantiene la opción de sesión dentro
  del proceso del arnés (#877).

### Cambiado

- Sin migraciones: el schema queda en `071_simulation_isolation`, y el rollback es sólo de código.
- `odd/evals/` suma las corridas 2026-11-24a y 24b con sus lecturas: 36/43 sin gate fallido y, sobre la KB
  alineada, 35/43 con un gate fallido. El documento dice explícitamente que no son comparables entre sí
  porque el fingerprint de la KB cambió: no es una regresión, es otro bot.

## [2026.11.17] - 2026-11-24

### Corregido

- El asistente gastaba la cadena de pasos releyendo y cerraba el turno prometiendo escribir «el próximo
  turno», o directamente respondiendo que el harness no lo dejaba usar herramientas. Cinco turnos del
  hilo 54 ejecutaron seis `read_project_file` cada uno y **cero** escrituras sobre un archivo de 5.899 B.
  La causa no era el tope de pasos: la caja de evidencia de 5.500 caracteres conservaba el resultado más
  nuevo y descartaba el anterior, así que leer la segunda página **expulsaba la primera** (4.063
  caracteres para la página 1 sola; 2.323 con las dos y la página 1 ausente) y el planner releía la mitad
  que acababa de perder. Las páginas de un mismo archivo se agrupan ahora en un solo bloque, el
  presupuesto sube a 12.000 caracteres, el último paso de un turno que pidió escribir no puede ser otra
  lectura, la tercera lectura del mismo archivo se rechaza aunque cambie el `offset`, el prompt pide como
  máximo dos páginas por turno y el tope de pasos es configurable (`assistant_tool_step_limit`, 8).
- Un hilo largo podía descartar en silencio el archivo que el operador acababa de adjuntar: los adjuntos
  se inyectan ahora antes que la historia, y cada uno informa cuántos caracteres entraron y si quedó
  truncado.
- La auditoría de cada paso guarda `arguments_sha256` y las claves de cursor, nunca contenido ni datos
  del operador. Sin eso, la secuencia de seis lecturas no se pudo reconstruir en producción.

### Cambiado

- Sin migraciones: el schema queda en `071_simulation_isolation`. El rollback es sólo de código.

## [2026.11.16] - 2026-11-23

### Corregido

- `view_image` **seguía** fallando con `thread image not found` después de `v2026.11.15`. El arreglo
  anterior puso los ids de las imágenes en el bloque de adjuntos del **responder**, pero quien decide
  llamar la herramienta es el **planner**, y el planner nunca recibió nada de los adjuntos:
  `assemble_context` descartaba cada fila en silencio porque busca un atributo de texto que los
  adjuntos no tienen. El prompt del plan ahora lleva un inventario de los adjuntos del turno con `id`,
  nombre y tipo, que es contra lo que la herramienta resuelve.
- Una pregunta sobre la **llave de agua** de un calefont dejaba de responderse con una instrucción para
  que el cliente manipulara el artefacto. El escenario `real-claudio-caldera-valvula` marcaba 0.00 en
  las últimas tres corridas del corpus.
- Un saludo en medio del hilo **reiniciaba la presentación** del bot cuando no había captura pendiente,
  el residuo que `captura-pregunta` (#854) había dejado declarado. El texto de retorno es configurable.

### Cambiado

- Sin migraciones: el schema queda en `071_simulation_isolation`. El rollback es sólo de código.

## [2026.11.15] - 2026-11-23

### Corregido

- El asistente dejaba una copia `.bak` visible en **Archivos del proyecto** cada vez que reescribía un
  documento, y como el respaldo se publicaba por hilo, dos hilos actualizando el mismo archivo dejaban
  dos filas duplicadas en `/outputs`. El respaldo sigue existiendo como artefacto recuperable del hilo,
  pero ya no se publica como archivo del proyecto.
- Un `artifact.update` con texto podía reemplazar un PDF válido por markdown servido como
  `application/pdf`: el archivo se descargaba corrupto y el visor del panel no lo abría. Ahora un
  artefacto declarado binario rechaza contenido de texto, y un `.pdf` exige la firma `%PDF-`. El rechazo
  no deja fila, ni blob, ni revisión.
- `view_image` fallaba siempre con `thread image not found`. El asistente lo atribuía al entorno, pero
  era del harness: las imágenes se adjuntaban y se veían en el chat sin que su `id` llegara nunca al
  turno. Ahora los adjuntos aparecen en el contexto con `id`, nombre y tipo, sin duplicar bytes.
- `conversations.search` no encontraba texto que sí estaba en la conversación: sólo miraba nombre de
  cliente y teléfono, nunca el resumen.
- `chatbot.eval_regression` no podía correr en producción con ningún tag: resolvía los baselines desde
  `odd/evals/`, que está versionado en `.gitignore` y nunca entraba a la imagen. El repositorio ahora
  versiona **un** baseline de referencia —tag `baseline`, derivado del run medido del 2026-11-20, 42
  escenarios puntuados y sin transcripciones— y ambas imágenes del api lo copian. Un tag inexistente
  enumera los disponibles en vez de leerse como falla de entorno.

### Agregado

- Gestión de proyectos en el panel: **eliminar** un proyecto con vista previa de lo que se destruye
  —hilos, mensajes, archivos, carpetas, documentos y chunks de KB, memorias, artefactos y adjuntos—,
  **mover** archivos y carpetas a otro proyecto fusionando carpetas del mismo nombre y reasignando el
  documento de KB, y **archivar/reactivar**. El borrado es definitivo, exige escribir el nombre exacto
  del proyecto y protege `default`.
- `Administrar proyectos` (`/panel/app/projects`) reconstruida: la creación pasa a un diálogo, la tabla
  suma filtro `Activos / Archivados / Todos`, búsqueda y un menú por fila con abrir, renombrar,
  archivar/reactivar, mover y eliminar. Cada proyecto del worktree gana el mismo menú junto al botón de
  chat, y los proyectos archivados dejan de listarse como activos.

### Cambiado

- `PATCH` y `DELETE` sobre `/panel/api/projects/{slug}` existen ahora; antes devolvían `405`. El resto
  de los endpoints nuevos son aditivos.
- Sin migraciones de esquema: el schema queda en `071_simulation_isolation`. El rollback es sólo de
  código.

## [2026.11.14] - 2026-11-22

### Corregido

- El bot contestaba una pregunta de disponibilidad con la pregunta de diagnóstico. «¿Qué días tienen
  disponibles?» y «¿Tienen hora disponible esta semana?» volvían como «Cuéntame qué pasa con la caldera:
  ¿no enciende, no calienta o muestra algún código de error?», en dos conversaciones reales de
  producción. Una pregunta ahora gana siempre al paso de captura, con o sin datos pendientes, y la
  respuesta configurada de horarios reconoce cómo se pide hora de verdad —`disponible`, `días`, `hora`,
  `semana`, `agenda`— sin tragarse un mensaje que además reporta una falla.
- Las conversaciones simuladas del panel dejaban filas reales: un cliente con teléfono reservado, dos
  conversaciones, doce mensajes y **dos casos abiertos** en la cola del operador, que además contaba el
  resumen diario. Ahora cada simulación marca lo que escribe y las superficies de operación —casos,
  bandeja y resumen— excluyen lo simulado con un único predicado, y la herramienta viene **deshabilitada
  por defecto**: se habilita con `chatbot.simulation_enabled` cuando el operador lo decide.

### Cambiado

- `071_simulation_isolation`: dos columnas aditivas, `conversations.simulated` y `cases.simulated`, con
  valor por defecto `false`, así que ninguna fila existente cambia de significado. `070_session_safety`
  entra en el mismo despliegue.

## [2026.11.13] - 2026-11-21

### Agregado

- El Asistente Lumat del panel ahora puede operar el chatbot, no sólo leerlo. Propone un documento
  para la base de conocimiento (`kb.propose_document`), escribe los settings de comportamiento que
  antes sólo podía mirar, simula conversaciones sobre el cerebro real (`chatbot.simulate`), corre la
  regresión conversacional contra una baseline nombrada (`chatbot.eval_regression`) y revierte
  cualquier cambio de settings con la aprobación del operador y el historial auditado
  (`settings.revert`). Todo pasa por el mismo camino de aprobación exacta que ya usaban las demás
  herramientas: el operador ve el plan y los valores reales, y ninguna escritura ocurre sin su
  decisión.

### Corregido

- La captura ya no gasta el turno en su propio ritual. Un saludo que llega en medio de una
  conversación con datos pendientes vuelve a preguntar lo que falta en vez de responder la
  presentación (y sin llamar al clasificador), una cortesía contesta lo social y retoma el dato
  pendiente en lugar de cerrar con «¿En qué más te puedo ayudar?», y un cliente que contesta sobre
  el horario deja de ser contado como si no hubiera respondido. Un pedido explícito de cambiar la
  fecha —«Favor cambiar la fecha de la mantención para el próximo martes»— ahora sale de la captura
  en vez de agotar el campo pendiente y derivar con «Veo que esa pregunta no te acomoda».
- Una pregunta sobre disponibilidad se contesta y conserva el día u hora que propone, en lugar de
  guardarse como una visita prometida. La confirmación de un horario dice que es una **preferencia**
  y que la visita aún no queda agendada, y una derivación por cambio de fecha reconoce el pedido
  antes de ofrecer un asesor. `madrugada` y una franja después del día («viernes tarde») dejan de
  perderse al interpretar el horario pedido; «mañana» suelto sigue significando *mañana*.

## [2026.11.12] - 2026-11-19

### Corregido

- La sección Configuración no se podía usar en el panel móvil. El rail de secciones se ocultaba pero su
  columna de 13rem seguía en la grilla, así que todas las tarjetas se dibujaban en una franja de ~200px con
  medio ancho vacío al lado; el encabezado de cada tarjeta aplastaba el título a una palabra por línea cuando
  llevaba un badge, una fecha o un botón; la tabla de preguntas de captura estiraba el documento a 620px en una
  pantalla de 390 por sus etiquetas fuera de flujo; y en «Horarios y avisos» el campo «Fin» y las acciones de la
  fila quedaban fuera de la tarjeta. En móvil el contenido ocupa el ancho completo, el encabezado conserva una
  columna de texto legible y las dos tablas se apilan en un bloque por fila con sus etiquetas visibles.

## [2026.11.11] - 2026-11-19

### Corregido

- `project.create` desde el chat nunca llegaba a ejecutarse: el operador aprobaba el plan, la tool recibía
  la aprobación consumida y el runtime la rechazaba con *"project create approval is missing an explicit
  decision"*. El problema no era el clic: ninguna superficie del chat podía expresar la decisión que el
  boundary exige. La aprobación pendiente ahora publica sus opciones y los candidatos reales que el servidor
  encontró, el panel los presenta, y la decisión elegida queda vinculada al payload aprobado con su digest,
  dentro de la misma transacción que consume la aprobación. `project.find` con candidatos se destraba por la
  misma vía, y un slug que la aprobación no ofreció se rechaza sin consumirla.
- Crear un proyecto con el mismo propósito que uno existente ya no crea un duplicado en silencio: el primer
  gate es consentimiento, y el segundo muestra el proyecto en conflicto para elegir entre reusarlo o crear un
  duplicado a propósito.
- El bot afirmaba servicios que Lumat no hace —«trabajamos con quemadores de cocina a gas», «mantención de
  bomba de calor de piscina»— y ofrecía la visita sin respaldo en la base de conocimiento. El catálogo de
  servicios es una lista cerrada y la respuesta se revisa antes de salir: un reclamo de alcance sobre un
  artefacto fuera de esa lista se reemplaza por un texto editable desde el panel, y la persona declara el
  límite. Se corrige también el error simétrico: un servicio del catálogo sin tarifa publicada —aire
  acondicionado— ya no se niega; se informa que lo evaluamos en la visita técnica y que el trabajo se
  presupuesta según el diagnóstico.
- El cliente podía recibir un «caso abierto» inventado por el equipo que acababa de mencionar. La ficha del
  caso presentaba el caso de la conversación en curso como si fuera historial previo; ahora ese caso queda
  fuera de la ficha, y el bot solo afirma historial que la ficha registra para ese equipo.
- Un saludo escrito con letras repetidas —«Holaa», «holaaa», «buenaaas»— ya no se lee como contenido. En el
  primer contacto el bot contestaba el saludo con la variante que asume que el cliente ya contó qué necesita
  («Hola, Max Escanilla. Soy Max, de Lumat. Ya te ayudo con eso.») y le pegaba detrás el cierre de cortesía, así
  que la respuesta no respondía a nada. El saludo se reconoce ahora por la forma reducida de sus palabras: el
  primer contacto contesta el saludo que pregunta y responde la pregunta social, sin llegar al clasificador y
  sin sumar un fallo de comprensión. Un mensaje con contenido real sigue su camino —«holaa necesito una
  visita» se clasifica como siempre—.
- Cuando el cliente dice que no entendió al bot, el bot ya no le contesta «Perdón. No entendí tu mensaje.»
  —el espejo de su propio reclamo— ni gasta uno de los fallos que derivan la conversación a una persona.
  Contesta un texto nuevo, editable desde el panel en «Mensajes» → «Cuando el cliente no entendió», que se
  hace cargo del malentendido y ofrece contarlo de nuevo con otras palabras o pasar con una persona de Lumat.
  Un reclamo que empieza igual —«no entiendo por qué me cobraron eso»— conserva su camino de siempre.

## [2026.11.10] - 2026-11-18

### Corregido

- Una ráfaga de mensajes del cliente es un solo turno. Antes, "Hola" y luego "¿Cómo estás?" antes de la
  respuesta producían dos mensajes del bot —el segundo una línea enlatada que no respondía nada— y podían
  correr dos turnos en paralelo sobre la misma conversación, el segundo con el historial incompleto. El
  pipeline ahora espera una ventana corta de silencio (`BURST_IDLE_SECONDS`, 3 s por defecto), serializa los
  turnos por conversación y responde una sola vez con la ráfaga completa.
- El número de turno cuenta turnos contestados y no mensajes persistidos (migración
  `064_conversation_turn_count`), así un primer contacto que llega en dos mensajes ya no pierde el saludo de
  primer contacto.
- Enviar un documento —o cualquier archivo de más de 1 MB— desde la conversación del panel fallaba: nginx
  cortaba el cuerpo con su límite por defecto de 1 MB antes de que la API viera la petición, así que el
  operador recibía un error sin explicación y el intento no dejaba rastro en la auditoría. El techo del panel
  queda en 100 MB, alineado con el límite de documentos de Meta, y el panel ahora dice qué pasó en vez de
  mostrar la página del proxy.

### Agregado

- Línea base de calidad conversacional medida y versionada: 42 escenarios con juez sobre el cerebro del chat.
  Cierra en **35 de 42**, sin gates fallidos y con la dimensión `conversational` como la más floja, y el informe
  viaja con sus transcripts. El corpus dejó de mentir antes de medir: un turno de media ya no entra como texto,
  y varias expectativas que contradecían al resto del corpus se corrigieron con su razón escrita.
- Las listas de Clientes y Conversaciones del panel funcionan en teléfono: la tarjeta de cliente abre la ficha
  por nombre y teléfono sin arrastrar el checkbox de selección, un filtro que deja cero resultados ofrece la
  recuperación que corresponde, la selección dice "Seleccionar esta página" y opera exactamente lo que muestra,
  y al volver de una ficha o de un hilo se recuperan búsqueda, filtros, pestaña y página (nunca la selección).
- El asistente publica el techo de páginas y repara una sola vez un plan rechazado.
- Las notificaciones llegan a la persona correcta, a algún canal, y se actualizan solas.

- Respuesta propia para las preguntas sociales sin contenido: "¿Cómo estás?" deja de recibir la línea de
  cortesía y se contesta con un mensaje fijo editable desde la configuración (`messages.social`), fusionado con
  el saludo cuando es el primer contacto.
- El camino de respuesta ya no le dice al cliente que manipule gas. Una regla en el prompt existía y el
  modelo la violó igual, así que ahora hay además un guard determinístico que reemplaza esa instrucción por un
  mensaje seguro y registra el evento en el hilo, para que el panel lo muestre y las métricas no lo escondan.
  La base de conocimiento de servicios, a su vez, enumera qué **no** se repara (lavadoras, lavadoras-secadoras,
  refrigeradores y cualquier artefacto fuera de la lista), que es la única fuente de la que el bot puede sacar
  su alcance.
- La captura nombra lo que el cliente pidió. Ante "quiero mantención" el bot contestaba sólo con su siguiente
  pregunta y el motivo declarado no aparecía nunca; ante "me gustaría tener una nueva evaluación y cotización"
  hacía lo mismo. Ahora la primera respuesta posterior nombra el servicio pedido, una sola vez, y un fallo
  reportado después retira la mención de mantención porque el cliente ya cambió de pedido.
- Un reagendamiento sin visitas próximas ya no termina en "No tienes visitas próximas para reagendar": deriva a
  una persona con causa `booking_unavailable`. Cancelar conserva su respuesta, porque ahí esa frase **es** la
  respuesta.
- Una pregunta de cobertura se contesta siempre igual: se compara el lugar que el cliente nombró contra la
  lista configurada y, si no está, se dice que no es cobertura habitual y que igual un asesor coordina la
  visita. Antes caía al modelo y la respuesta cambiaba entre corridas.
- Una nota de voz que reporta una fuga recibe el protocolo de seguridad, y después de una emergencia el bot
  deriva con causa y deja de escribir, también en el canal.
- La dirección se valida contra el callejero oficial de forma offline, incluida una corrección posterior a la
  oferta de contacto, en el flujo que de verdad corre.
- El handler de errores del websocket del panel ya no se cierra a sí mismo en un desborde de pila.

### Cambiado

- `pyproject.toml [project] version` pasa a `2026.11.10`, el tag anotado `v2026.11.10` y el changelog quedan
  con el mismo número, que es el que leen la imagen, `/health` y el propio panel.


## [2026.11.7] - 2026-11-06

El panel deja de esconder lo que no tiene estilo y lo que no avisa. Las notificaciones se leen en el teléfono
sobre una superficie diseñada y el marcado como leída actualiza en el acto; las alertas de costo y las
operaciones de notificación agotadas pasan a avisar a los administradores. La conversación suma su player de
audio y el asistente publica los artefactos del hilo como salidas del proyecto.

### Agregado

- Player de nota de voz dentro de la burbuja de la conversación: play/pausa, búsqueda por teclado y duración
  real leída del archivo, con el tono invertido en la burbuja saliente. Reemplaza el widget nativo del navegador,
  que dibujaba una píldora blanca y se quedaba en `0:00 / 0:00` hasta tener el archivo completo.
- Página de notificaciones diseñada: título, contenido, origen y canal en español de operador, hora legible,
  etiqueta `Sin leer` en lugar de sólo color, y estados de carga, sin permiso, error, vacío y filtro vacío.
- Push para las alertas de costo, que hasta ahora llegaban sólo por correo al owner, y aviso en el panel cuando
  una operación de notificación agota sus reintentos en vez de morir detrás del fallback.
- Los artefactos del hilo del asistente se publican como salidas del proyecto y queda registrado el artefacto
  del que vino cada archivo publicado (migración `063_artifact_outputs`).

### Corregido

- El header de la conversación cierra la fila con el menú de tres puntos, y en mobile ya no ofrece el botón de
  información: prendía un panel oculto por debajo del breakpoint. La información del chat vive en el menú.
- Marcar una notificación como leída actualiza la fila y el contador del shell sin recargar. El contador se
  deriva de la lista: incrementarlo bajaba de a dos cuando la respuesta y el valor optimista llegaban juntos.
- El asistente responde con la evidencia del turno en lugar de una negativa cuando hay material, y la
  publicación queda acotada.

## [2026.11.6] - 2026-11-06

El audio que se envía desde el panel llega al cliente. La causa no era el contenedor ni el códec: Meta aceptaba
el archivo y lo rechazaba al procesarlo, y lo que distinguía a los archivos rechazados era cómo se habían
producido.

### Corregido

- `normalize_audio` convierte en **dos pasos**, decodificando a PCM antes de encodear Ogg/Opus. Medido: la
  grabación del navegador convertida en un paso la rechazaba Meta siempre, y la misma grabación pasando por WAV
  la aceptaba siempre; los envíos se intercalaron para descartar el azar. El archivo de entrada arranca en un
  timestamp negativo (retardo del codificador) y la conversión directa conservaba ese origen. Se retira el camino
  de copia de samples: conservar los bytes de Opus era lo que arrastraba el problema.

## [2026.11.5] - 2026-11-06

Un fallo de entrega deja de llegar al operador como un código sin motivo: Meta pone la causa real en
`error_data.details` y repetía «Media upload error» en `title` y `message`, que era el campo que se leía.

### Corregido

- El motivo de un fallo de entrega prefiere `error_data.details`, y el array crudo de errores queda guardado en la
  auditoría (`meta_errors`), para que un formateador equivocado no vuelva a destruir la evidencia. Medido con el
  131053 de audio: antes el operador leía `131053: Media upload error — Media upload error`, sin causa.

## [2026.11.4] - 2026-11-06

El audio que se envía desde el panel vuelve a llegar al WhatsApp del cliente. Fallaba en el contenedor, no en el
códec: el navegador graba un MP4 **fragmentado** (`moof`), Meta acepta la subida y rechaza el envío con 131053.

### Corregido

- `normalize_audio` deja de confiar en la lista de contenedores que Meta documenta como aceptados: sólo devuelve
  intacto un archivo que ya es Ogg/Opus, y todo lo demás se remuxea (copia los samples cuando ya son Opus,
  reencodea cuando no). Medido en producción: un MP4 fragmentado de AAC 48 kHz mono, 5,38 s y 124 KB fallaba
  con `131053: Media upload error`, y el mismo archivo remuxeado sale Ogg/Opus de 42 KB.
- Un fallo de entrega ya se puede reintentar cuando el mensaje lleva medios: el `meta_media_id` cacheado apuntaba
  a un medio que Meta nunca iba a procesar y «Reintentar entrega» reenviaba ese mismo id. Se limpia en los dos
  caminos que pueden producir un fallo — el envío rechazado y el callback de estado, que es por donde llega el
  131053 real. Un resultado `unknown` conserva su id, para no duplicar un mensaje que quizá salió.

## [2026.11.3] - 2026-11-04

El bot deja de saludar dos veces en la primera pregunta de diagnóstico, y el panel deja de dar por enviado un
mensaje que Meta rechazó: los estados de entrega del webhook ya no se descartan, así que un fallo de audio
aparece con su código en vez de quedar como «enviado».

### Corregido

- Captura: la primera pregunta de diagnóstico saludaba dos veces y nombraba el equipo dos veces
  («Entiendo, es un problema con tu caldera. Entiendo. Cuéntame qué falla tiene la caldera: …»). El
  reconocimiento configurable y el prefijo de equipo de T5b se sumaban; ahora hay uno solo: si la pregunta ya
  nombra el equipo se usa el texto configurable, y si no, la frase del equipo es el reconocimiento. El equipo
  sigue nombrado (G6 no regresa) y la supresión de repeticiones se mantiene.
- Webhook: los callbacks de estado de Meta llegan como `value.statuses` y el filtro de ingesta los descartaba
  antes de que nada pudiera leerlos. Consecuencia medida en producción: cuatro audios salientes quedaron en
  `delivery_status = sent`, con `wamid` y sin error, mientras el cliente no los recibía. Ahora `failed`
  actualiza la fila, guarda el motivo desde `errors[]` (código, título y detalle, hasta 2000 caracteres) y deja
  auditoría; `delivered` y `read` escriben `delivered_at`.

### Cambiado

- Un `sent` tardío ya no devuelve a `sent` una fila `failed`: Meta confirma el envío antes de intentar la
  entrega, así que un `sent` posterior no es evidencia de que el fallo no ocurrió. Un `wamid` desconocido no
  crea filas y el router sigue respondiendo 200, porque un no-200 hace que Meta reintente.

## [2026.11.2] - 2026-11-04

El bot cierra la conversación cuando el cliente insiste en irse; el panel deja de culpar al navegador por un
push que al servidor le faltaba configurar; la band de visitas vencidas entra al sistema de diseño; y el
próximo cambio de panel ya no puede inventar diseño sin que un chequeo lo frene.

### Corregido

- Cierre: una despedida con calificador temporal ("no, eso sería todo **por ahora**") vuelve a cerrar, y dos
  negativas seguidas separadas por una pregunta del bot cierran la conversación reusando la causa `farewell`.
  Antes, el único cierre era ``chao``: la conversación #25 de producción pasó cuatro negativas contestadas con
  "¿Te puedo ayudar en algo más?". Una negativa con contenido ("no tengo agua caliente") no cuenta, y una
  negativa a mitad de captura tampoco.
- Push: `PushSettings` distingue tres causas —el navegador no tiene las APIs, el servidor no tiene clave
  VAPID, el operador denegó el permiso— y sólo la primera culpa al navegador. Producción llevaba semanas
  diciendo "este navegador no admite push" con cero variables `VAPID_*` en el `.env`.
- Agenda: la band de visitas vencidas deja de ser markup sin clases y sigue el contrato de
  `web/DESIGN_SYSTEM.md`; el link "Configurar horarios de técnicos" sale de la página, porque los horarios se
  configuran en Configuración.

### Agregado

- `infra/docker-compose.yml` reenvía `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` y `VAPID_SUBJECT` al servicio
  `api`. Sin ese reenvío las claves del `.env` nunca llegan al contenedor: es la segunda mitad del defecto de
  push. `docs/ops.md` §2.8.3 documenta generación, forma de la clave privada, verificación y rotación.
- `web/src/components/panelSurfaces.test.ts`: falla cuando un contenedor de lista de `pages/` o `shared/` no
  declara `className`, con la deuda previa registrada en un baseline que falla en las dos direcciones.

### Cambiado

- La skill `design-system` se reescribe contra este repositorio (`web/DESIGN_SYSTEM.md`, `tokens.css`,
  primitives, Storybook, BEM) en lugar de un `DESIGN.md` inexistente y Tailwind, que este panel no usa.
  `AGENTS.md` nombra `web/DESIGN_SYSTEM.md` como lectura obligatoria para trabajo de panel, y
  `DESIGN_SYSTEM.md` documenta el contrato de visitas vencidas de Agenda.

## [2026.11.1] - 2026-11-04

El chatbot deja de tropezar en los cuatro puntos donde se perdía una conversación: la cobertura ya
no rechaza una comuna por un punto o una letra mal escrita; las preguntas de captura dejan de
repetir el resumen completo en cada turno; una hora pedida ("después de las 17") se interpreta y se
responde con los cupos que quedan a esa hora, o con el día siguiente y el motivo; y la despedida
cierra la conversación en vez de contestar "Con gusto" en loop. Con la visita agendada, el bot ya no
vuelve a ofrecer horarios.

### Corregido

- Cobertura: `normalize_comuna` descarta la puntuación y `comuna_cubierta` tolera un typo cuando
  exactamente una comuna configurada está a esa distancia; un empate no resuelve hacia "sí". Un
  cliente que escribía "Huechuraba." o "Huchuraba" recibía "no tenemos visitas técnicas ahí".
- Captura: el rewrite de las preguntas recibe un solo hecho, el de la última respuesta, y no repite
  los que el cliente ya dio.
- Agenda: `SlotWindow` gana un piso de hora ("después de las 17", "cerca de las 17", "más tarde"),
  `booking` filtra por ese piso y, si ese día no queda cupo, dice por qué y propone el día
  siguiente. Con la franja dicha, los dígitos se leen en reloj de doce horas ("a las 3 de la tarde"
  es 15:00).
- Agenda: los cupos y las visitas se muestran con el día de la semana — `Viernes 06/11 a las 13:00`
  — en la oferta, la reprogramación, la confirmación y el contexto del panel.
- Cierre: "no, eso sería todo gracias" ya es una despedida (un "no" delante no la cancela) y el
  farewell pasa la conversación a `closed`.
- Cierre: un rechazo se contesta sin el prefijo "Con gusto", con el mensaje nuevo
  `messages.smalltalk_decline`.
- Reservas: con una visita ya confirmada, `booking` no abre otra oferta salvo pedido explícito de
  otra visita.
- Tests: los dos tests de precio dependían del mes (fijaban la tarifa de marzo-octubre) y dejaban
  `main` rojo desde el 1 de noviembre.

### Notas de despliegue

- **Sin migraciones nuevas**: deploy sólo de código. Rollback disponible: `v2026.10.14` (`84f0a7bc`).

## [2026.10.14] - 2026-10-31

El panel del asistente y la ventana de conversación quedan usables de punta a punta: se ve el
historial completo, se abren los archivos del sidebar, se versionan y se borran artefactos, se
borran usuarios de verdad y se puede enviar un audio. Dos migraciones aditivas acompañan el
release: el versionado de artefactos (061) y el borrado real de usuarios (062).

### Added

- **Versionado append-only de artefactos** (`061_artifact_revisions.sql`). Editar un artefacto ya
  no crea un archivo suelto al lado: es una fila nueva con el mismo `root_id` y la versión
  siguiente, y la anterior nunca se actualiza ni se borra, así que su blob y su sha256 siguen
  verificables. Un índice único impide que dos ediciones concurrentes produzcan dos filas con la
  misma versión. El panel muestra el badge `vN` y un historial colapsado, y el download acepta
  `?version=`.
- **Borrado real de usuarios** (`062_user_nullable_refs.sql`). `appointments.technician_id` y
  `project_files.owner_id` pasan a nullable para que un usuario se pueda borrar sin perder el
  turno ni el archivo: se desvincula la atribución y se borra lo personal. Un turno `booked` sigue
  bloqueando con `409` y pide reasignar antes.
- **Envío de audio desde la ventana de conversación.** Chromium graba `audio/webm;codecs=opus` y
  Meta acepta sólo aac, amr, mpeg, mp4 y ogg con Opus. El api normaliza con un remux
  (`ffmpeg -c:a copy`): el audio no se re-encodea y lo que Meta ya acepta se sube intacto.
- **Visor de archivos dentro del panel** y **sidebar de contexto del asistente** con árbol de
  recursos, upload, drag entre carpetas y chips de referencia al composer.
- **Visitas vencidas**: la agenda lista las visitas que siguen abiertas y se pueden cerrar en una
  sola acción.

### Changed

- **El panel del asistente se reconstruyó** sobre la referencia del owner.
- **La ventana de conversación le da el protagonismo al hilo**: un header de una banda, el panel de
  cliente flotando sobre la conversación y colapsado al abrir, toda la altura disponible para el
  hilo, el control de "ver todos" arriba y fuera del scroller, y burbujas a las orillas con
  separador de día y hora adentro.
- **Todo feedback de acción del panel es el toast de la esquina inferior derecha.** Configuración
  tenía cuatro mecanismos distintos y ninguno era el toast. Quedan inline los estados de página
  (carga, permiso, stale), la validación de campo, el error dentro del `Dialog` que originó la
  acción y el micro-feedback pegado a un control.
- **La ventana de 24 horas** pasó de bloque ámbar a una línea fina: informa sin competir con la
  conversación.

### Fixed

- **El fallback de retrieval del asistente** se normaliza y la pregunta de evidencia se mueve
  (S14, S2).
- **Los blobs de un artefacto borrado se eliminan después del commit**, no antes: si el commit
  fallaba quedaban filas vivas apuntando a archivos ya destruidos.
- **Los anclajes de reloj de los tests de slots** dejan de depender del momento de la corrida.

## [2026.10.13] - 2026-10-29

The assistant can now remember the person it works for, and the owner can see and delete what
it remembers. One default that reached production wrong is corrected in the same release.

### Added

- **A per-user, cross-project memory axis.** Tukulpan gains a fourth axis: `scope='user'`,
  `entity_id='user:<owner_id>'`, written and read with `proyecto='default'`. A fact about the
  person is readable from the default project and from every named project that user owns, and
  it is filtered by the authenticated user — never by the project's owner, which is a different
  identity the moment a project has more than one person around it. `memory.read` and
  `memory.search` union it inside `own` under its own two-row budget, so a person's memory
  cannot hide the thread or the project axis; `memory.search` keeps ranking by fused score.
- **An audit screen for that memory.** "Memorias sobre ti" in the assistant workspace lists what
  the assistant remembers about the owner, with type and date, and deletes a row. The API answers
  `404` — not `403` — for another user's id, so it never confirms that the record exists.
- **MEM-14 in the memory spec**, plus the assistant persona and the `memoria-tukulpan` skill now
  say which fact belongs to the person and which to the project.

### Changed

- **The capture acknowledgement no longer thanks a customer who gave nothing.** The shipped
  default `Gracias {{nombre}}. ` left production greeting a customer before they had answered
  anything. Migration 060 rewrites the stored setting only while it still equals that old
  default, so a text the owner edited in the panel is never overwritten.

### Fixed

- **Four scheduling tests no longer depend on the hour they run.** Their fixtures kept the
  current hour, so an availability created after 23:00 UTC spilled past midnight and the
  scheduler legitimately offered the following day, failing an assertion about the requested
  one. The fixtures now pin a business hour; no assertion was loosened. This is what makes
  `main` green at night, and it is why this release could be cut at 23:xx UTC at all.

### Migrations

- `059_memory_user_scope.sql` — widens the `memories` visibility/scope coherence constraint to
  `(visibility = 'global') = (scope IN ('agent','user'))`. The biconditional is preserved, so the
  incoherent rows it used to reject are still rejected, and the WhatsApp customer axis (which
  writes `scope='customer'` with `visibility='thread'`) keeps working.
- `060_capture_ack_plain.sql` — the guarded settings rewrite described above, with its reverse
  `UPDATE` documented in the file.

### Also in this release (merged while it was being cut)

Three chatbot-realism branches landed between `v2026.10.12` and this tag. Summarized from their
commit subjects by the release cut; not re-verified one by one here.

- **A returning customer confirms their contact data once** instead of being asked again.
- **The capture and consent flow answers what the customer actually wrote**: consent answers a real
  customer sends are accepted, the consent question is skipped when consent was already granted, a
  reschedule request escapes the capture question, and "manutención" reads as a preventive request
  while a technical visit does not.
- **Offers and coverage say only what they can honour**: slot offers read the afternoon window and
  abbreviated month names, a preference the offer cannot serve is no longer answered with the same
  list, the out-of-coverage reply drops what it was overstating, and the state only counts visits
  that have not started.
- **Answer shape**: a knowledge-base answer that itself asks something no longer carries a second
  question, a long courtesy closing still closes, and an acknowledgement follows a delivered answer
  rather than the opening capture turn.

## [2026.10.12] - 2026-10-29

A release for one operator-visible failure of the panel assistant and the two defect
classes behind it, plus the instrument that measures tool health.

### Fixed

- **The assistant no longer reports that a tool never arrived when it did.** The turn
  bootstrap ran `memory.read(scope=own)` and appended the result to the tool-results list,
  so the planner saw a fake "Prior tool evidence" block on its first plan and the responder
  saw that memory blob inside `<tool_evidence>` as the output of whatever tool the operator
  had asked for. Production said "project.find never arrived" while `audit_log` shows it
  completed three times. Own memory is now labelled context that states the harness read it
  before the turn, rendered tool results carry tool, status and arguments, a budget-truncated
  chain still lists every executed step, and a recorded execution stall reaches the responder.
- **A cold import cycle no longer kills the first `conversations.*` tool call of a process.**
  `app.services.conversations` imported a panel serializer at module level, which loaded every
  route module, which imported the conversation service back.
- **The panel API router assembles on first access.** `app.services.dashboard` had the same
  cycle, intermittently, because the same eager package init dragged all 20 route modules
  behind any serializer import. Two occurrences made it a class, so it is fixed at the
  amplifier instead of per service.
- **`assistant.capabilities` reports the turn's effective catalog** (role allowlist and
  enabled opt-in tools) instead of the global 33, so it no longer claims tools that
  `guardrails` will refuse.

### Added

- `scripts/probe_assistant_tools.py` reports, tool by tool, what actually works in a given
  environment: status, latency and a shape-only summary, never row values. Writes are never
  executed and report `requires-approval`. A test ties its fixtures to the live registry so
  coverage cannot rot silently.

## [2026.10.9] - 2026-10-28

A patch release for one defect that the previous deploy's own verification found:
a knowledge-base search filtered by topic could return nothing while rows matched
the filter.

### Fixed

- **A filtered KB search cannot come back empty while its filter matches rows.**
  `retrieve(..., source_ids=[...])` returned 0 chunks in production with 2 rows
  matching: pgvector's HNSW scan hands back `hnsw.ef_search` neighbours and the
  `WHERE` applies afterwards, so one 258-chunk document dominating the
  neighbourhood left nothing for the topic filter to keep. The filtered path now
  filters in SQL and ranks in Python — the matching set is one document — so the
  answer no longer depends on which plan the planner picks. The unfiltered path
  keeps the index, where the ordering is the selection itself.

### Changed

- **The release record carries what verification found.** `docs/ops.md` gains the
  `v2026.10.8` row and change-log entry, including the operator action that left no
  audit trail (the four customer KB documents were renamed with `psql`) and the
  retrieval defect this release fixes.

## [2026.10.8] - 2026-10-28

This release makes the bot's words and the bot's calendar come from the same
place. The knowledge base now says Saturday can be booked because Saturday can
be booked, the offer engine only proposes days and hours the business actually
sells, and a document that restates a configured value fails a check instead of
drifting until a customer notices. The assistant panel also settles down: tabs
survive navigation, a background run can be reattached, and the retired
planning feature is gone from both the backend and the UI.

### Added

- **Reschedule onto the day the customer asks for.** Slot offers filter by the
  day and franja resolved from the request, move forward when that window is
  empty, and format choices as `dd/mm/yyyy a las HH:MM` instead of raw ISO.
- **The business window narrows every offer.** A visit is proposed only when it
  starts and ends inside `hours.schedule`; a 60-minute visit is never offered at
  17:30 by a business that closes at 18:00. An empty schedule means no
  restriction, which is what the setting ships with.
- **KB drift control.** `scripts/kb_doc_drift.py` flags values in `docs/kb/*.md`
  that the configuration owns — covered communes, clock literals, prices,
  durations, weekday ranges — and fails on a finding that is not in the
  checked-in baseline, so today's accepted restatements are visible debt rather
  than silent drift. The seed report prints the same summary.
- **Panel assistant runs.** Workspace tabs survive section changes and reloads,
  a background run raises an alert and a toast when it ends, and opening the
  thread again reattaches to a run in flight.
- **Project files without auto-indexing.** Uploads are stored locally instead of
  being ingested into the project knowledge base, and the upload path no longer
  touches a project's existing documents.

### Changed

- **Out-of-hours closure is an explicit opt-in.** `hours.closure_enabled`,
  `false` by default. The window narrows the offers; the switch decides whether
  the chat also goes quiet outside it. The panel reads the state and cannot flip
  it — that stays an operator action, documented in `docs/ops.md` §2.6.
- **The release check for the knowledge base can run in production.** The image
  ships `scripts/` and `docs/kb/`, `.dockerignore` keeps `docs/kb` in the build
  context, and `docs/ops.md` §2.5 states what the customer KB is, how it is
  seeded, and why a seeded document must not be hand-edited in the panel.
- **Planning is retired.** The planner's sessions, UI and documentation are gone;
  planner JSON is read tolerantly so one malformed plan no longer poisons a run.

### Fixed

- **A new version of a KB document kept its topic routing.**
  `kb.update_document` wrote the new version without `source_meta`, and topic
  routing filters on exactly that key: a re-seeded or panel-edited document
  stopped being eligible for its own topic and the turn fell back to the
  similarity threshold, answering "no tengo ese dato" with the document sitting
  right there. The new version now inherits the metadata, and the seed repairs a
  document that lost it in place — no re-embedding, no invented version, with an
  audit row.
- **A re-wrapped document is the same document.** The seed's digest compared line
  by line, so a document the panel textarea re-wrapped read as drifted; combined
  with a title that no longer matched the repository heading, the next seed would
  have created a duplicate document instead of re-versioning it.
- **An answer to a slot offer no longer falls into the complaint gate.** Naming a
  day or a window in reply to an offer is read as an answer, not as a complaint
  about the offer.
- **The knowledge base says Saturday is bookable online**, and keeps Sunday and
  holidays with an advisor, matching what the agenda can actually staff.

## [2026.10.7] - 2026-10-27

This release ships a conversation evaluator and the defects it measured: the
chatbot now greets, understands courtesy, rephrases and offers paths before it
derives, and never stores a capture answer that does not answer the question.
The human conversation thread gains WhatsApp media in both directions, and the
Configuración section is regrouped into four super-sections and redesigned.

### Added

- **Conversation evaluator.** A versioned corpus of customer conversations, a
  runner against `run_conversation` with no channel, and a two-layer evaluation
  (deterministic gates plus a rubric judge run with repetitions) that produces a
  report comparable between versions, with transcripts, a diff against the
  previous run, and a stamp naming the tree a run actually measured.
- **WhatsApp media in the conversation thread.** Images, audio, video and
  documents arrive in the thread and are served by an authenticated panel
  endpoint instead of Meta's temporary lookaside URL; the operator attaches and
  sends media, records audio, and keeps the same `pending`/`sent`/`failed`
  states and retry as text. A media that cannot be downloaded from Meta stops
  after a bounded number of attempts and says so instead of showing a file that
  will never arrive. Migration `058` adds the metadata to `messages`.
- **Settings super-sections.** The eleven flat tabs become four groups —
  Chatbot, Operación, Integraciones, Costos — with vertical sub-tabs. Tab ids and
  labels do not change, so the existing deep links keep working.
- **Chatbot settings redesign.** Agente with a sticky save bar and version
  history, Persona with markdown preview, Conducta with a data table, the capture
  questions and a derivation editor with preview, Mensajes with search and a
  WhatsApp preview.
- **Operación settings.** A compact team-hours editor, one technician schedule
  selected at a time, and hours, coverage and rates integrated on one surface.
- **Capture phrasing switch in the panel.** `chat.conduct.redaccion` gets its
  control; a payload that omits the key preserves the stored value.
- **Visits assigned on a 30-minute grid by daily load**, a paginated slot offer
  that names the technician in the confirmation, and a greeting that uses the
  customer's name and asks for it when missing.
- **A panel surface that explains the chatbot**, and an urgent-cases card that
  counts only open emergencies without an acknowledgement, shows at most three
  rows, and opens the conversation or the customer's cases tab.

### Changed

- **The chatbot treats a conversation as a conversation.** A greeting and a
  courtesy are understood turns instead of comprehension failures, platform
  messages are ignored, one detector decides when the customer is asking for a
  human, and consecutive unknowns are counted so the third one derives.
- **Rephrase before deriving.** After a failure the bot rephrases, then offers
  the two paths, and derives only after three failures; a knowledge miss offers
  the two paths instead of deriving immediately.
- **Retrieval runs once per turn** and falls back to the classified service on a
  miss, so the measurement and the answer describe the same retrieval.
- **Capture asks a validated answer.** Consent is a decision, not another field:
  nothing is persisted or reserved without an explicit yes, a refusal derives,
  and an unclear answer is re-asked up to the limit. The capture never stores
  the current message as the answer to a question it did not answer. The model
  may word the question behind a validator.
- **One owner for `reply.texts`.** The 25 keys are edited only in Conducta, with
  one save covering all of them; the duplicated block leaves Mensajes, and the
  dead conduct key is removed.
- **The five customer-facing derivations have their own text**, and the coverage
  rule outranks an exhausted pending field.

### Fixed

- **Published prices are answered from the tariff** instead of the knowledge base.
- **A schedule question is answered mid-capture** and the capture resumes, even
  without a question mark.
- **An explicit email refusal is honoured** while another field is pending.
- **The emergency no longer hides its escalation**: the case records the
  `escalation` event the analytics and the panel read, and the goodbye no longer
  gets a sales pitch on top.
- **A soft knowledge miss is recorded as activity** without inventing a
  conversation that was never persisted.
- **A knowledge answer is retrieved from the routed topic document**, including
  when the raw message missed.

### Development

- **The project runs on Pi through Gentle Shell**, with the agent contract in
  `AGENTS.md` and its skills and extensions in `.agents/` and `.pi/`.
- **Tiered backend verification.** `scripts/test.sh gate|unit|quick|db|shape|full`
  replaces "always the full suite", and `shape` decides mechanically when the
  full suite becomes mandatory.

## [2026.10.6] - 2026-10-22

This release turns the customer chatbot's behavior into configuration: the price
list, the fixed copy, the conduct rules, the capture questions, and the persona
with its emergency protocol now live in settings instead of code. It also pins the
five invariants that must never be switchable and makes retrieval fall back to the
classified service when the raw message misses.

### Added

- **Price list in settings.** `tarifa.precios` resolves by date in
  `America/Santiago` and injects only the prices in force as a `<tarifario>` block,
  so the customer knowledge base no longer carries a price document.
- **Configurable copy.** The fixed messages, including `greeting_short`, the capture
  questions, and the booking, cancellation, and derivation texts move to settings on
  top of the preset-message catalog.
- **Conduct object.** `chat.conduct` holds the capture order, the wording source
  (`llm` or `template`), the question budget per message, and the derivation rules,
  with closed options validated on save.
- **Editable persona and emergency protocol.** Admins edit both with version, diff,
  and restore; mustache placeholders and unknown body fields are rejected.
- **Panel surface for conduct and capture.** The panel exposes conduct, capture
  questions, flow replies, and service durations, and lists only the derivation
  rules that have a reader.

### Changed

- **One capture question per message.** Capture asks one field at a time in the
  configured order, answers a mid-capture question before resuming the field, and
  derives after a single reformulation.
- **Customer retrieval order.** The chat embeds the raw message first and falls back
  to the classified `service` only on a miss, so conversational filler no longer
  causes a handoff on a question the knowledge base can answer.

### Fixed

- **Spend limit and emergency keywords could be switched off.** A zero limit
  returned a permanent `0.0` percentage and an empty keyword list compiled a pattern
  that never matched. Both are refused on write and fail closed on read.
- **Derivation rules without a reader.** The panel no longer offers the four rules
  the bot never consults, and legacy rows are sanitized.
- **Message-catalog slot contract.** The documentation now matches the code: a
  template skips empty slots instead of failing.

## [2026.10.5] - 2026-10-17

This release adds configurable email delivery, the technician field workflow, and
Meta template delivery for automation recipes. It also turns the assistant into a
project-scoped configuration layer with multi-step write chains, and finishes the
panel's role-scoped shell and project workspace.

### Added

- **Configurable email (SMTP).** Settings gains a Correo tab for the server, port,
  sender, user, TLS mode, and a write-only password, with the password kept in the
  encrypted panel secret store. Notifications deliver through one SMTP transport
  instead of the previous hardcoded localhost relay, so WhatsApp is no longer the
  only configured channel.
- **Technician field workflow.** Technicians get field quick actions with WhatsApp
  send and a resend cooldown, a visit close action, and a privacy-scoped detail
  view. The office sees a field-state semaphore on the agenda and the visit
  detail, and the technician contract no longer carries the customer phone.
- **Project folders and knowledge-base scope.** Create, rename, and move project
  files through a folder tree, and keep panel knowledge-base documents and
  retrieval scoped to global or single-project documents.
- **Project-scoped assistant configuration.** Personality, response format, memory
  behavior, knowledge-base relationship, skills, agents, and planning sessions are
  configurable per project on top of a global baseline. The seven opt-in tools ship
  enabled by default, the role and tier gates still apply to destructive ones, and
  the capabilities panel reflects the resolved policy.
- **Assistant tools and media.** Attach docx, xlsx, and markdown files to threads;
  inspect images on demand with `view_image` and multimodal tool results; page
  through project files with `read_project_file`; pin project resources and read
  planning reports on demand; and add the TecnicoLumat agent for the technician
  role.
- **Write chains.** An approved tool write re-enters the assistant graph instead of
  ending the turn, chains further writes behind a fresh approval per step, settles a
  rejected step as terminal with an audit record, and emits each executed step in
  the chain timeline before the next approval.
- **Chatbot operations.** Admins get a metrics view for containment, handoffs,
  knowledge-base hits, resolution turns, and conversation costs; inspection tools
  read recent conversations; the assistant can propose settings writes behind
  approval; and guided planning sessions offer the SDB handoff on close.
- **Automation templates.** Recipe notifications deliver through their Meta
  template, appointment reminders and follow-ups run from the recipe engine, booking
  confirmations are scoped to panel origin, and installed recipe installations can
  be uninstalled.

### Changed

- **Panel shell.** One role-scoped shell and navigation serves every role, with
  shared project chrome, a Contexto tab, redesigned Agentes and Skills tabs, a wired
  Hilos tab, and a file manager that moves files between folders.
- **Panel layout and feedback.** Global toasts, corrected page headers, a tab bar
  that holds at smaller sizes, stacked skill rows, and an embedded project tab that
  scrolls instead of clipping.
- **Assistant loop budget.** The tool loop now fits a three-step write chain.

### Fixed

- **Knowledge-base panel scope.** The document list and the admin retrieval probe now
  read global documents as well as the selected project's.
- **Assistant turn hygiene.** Handoff verification persists on the normal turn,
  message values are bounded, and transcript events are capped to the latest window.
- **Automation uninstall dialog.** Removed the duplicate error banner behind it.

## [2026.10.4] - 2026-10-14

This release improves WhatsApp conversation quality, expands the panel assistant,
and adds safer controls for model credentials, knowledge-base documents, users,
and customer cases.

### Added

- **Tukulpan memory handoff.** Mark persistent memories as handoff points, read
  the assistant's own memories at the start of a turn, and keep the
  `memoria-tukulpan` guidance available to the responder.
- **Model API key settings.** Admins can configure, validate, replace, and clear
  the encrypted DeepSeek key from the panel; the chatbot and panel assistant use
  it without a restart, while the UI exposes only masked status.
- **Curated chatbot messages.** Add approved preset responses in Settings for
  the bot to select and fill with real customer and visit details.
- **Chatbot performance metrics.** The panel assistant can read bounded-window
  metrics for containment, handoffs, knowledge-base hits, resolution turns, and
  conversation costs.
- **Knowledge-base and account controls.** Admins can permanently delete
  visible knowledge-base documents and guardedly delete users; closed customer
  cases can be archived and restored from the ficha.

### Changed

- **WhatsApp conversation flow.** Replies now use the message being processed
  and recent conversation and booking context, format appointment slots for
  people, and recognize conversational farewells.
- **First-turn greeting.** The bot combines its introduction with the answer in
  one message and skips the redundant opening question when the customer has
  already explained their need.
- **Panel assistant behavior.** The assistant is prompted to use tools for
  requests that need data or action, treating the knowledge base as one source
  rather than a prerequisite.

### Fixed

- **Panel status and customer views.** Realtime connection banners reflect the
  current socket state, prior cases are paginated, and conversation summaries
  display labeled details without dropping unrecognized content.
- **Model key cache consistency.** Key changes invalidate the resolver cache
  only after the database transaction commits, and both assistant consumers use
  the configured key.

## [2026.10.3] - 2026-10-13

This release brings the phone layout of Asistente Lumat: a dedicated mobile
control header, bottom sheets for navigation, projects, and thread detail, and a
composer sized for phones — while preserving the tablet and desktop behavior it
builds on.

### Added

- **Asistente Lumat on phones.** A dedicated mobile control header, a bottom
  navigation sheet (new conversation, history, projects), a project picker
  sheet, and a thread-detail sheet, all reachable from the assistant view below
  the phone breakpoint.
- **Mobile composer and empty state.** A composer and empty state sized for
  phones, with the reference empty-state copy scoped below the breakpoint.

### Changed

- **Single-column assistant workspace below the breakpoint.** The phone and
  tablet workspace collapses to a single column, thread tabs are hidden on
  phones, and the thread's project is shown in the mobile header.

### Fixed

- **Assistant navigation.** Restore the app drawer in the assistant view and
  drop obsolete assistant actions from the panel shell.
- **Mobile project selection.** Load projects from the mobile selector and
  streamline the project picker.

### Docs

- Record the mobile redesign work units (M1–M6), the D2/D4 decisions, and the
  visual-pass and native-review outcomes.

## [2026.10.2] - 2026-10-13

This release turns the automation catalog into real time- and calendar-driven
triggers on the worker tick, redesigns the Asistente Lumat workspace, reworks
Agenda booking around per-technician schedules, and adds panel web push.

### Added

- **Time- and calendar-driven automation recipes.** The worker tick now
  evaluates time-offset recipes (appointment review requests, post-visit
  maintenance) and calendar summary recipes (daily and weekly summaries),
  alongside the event-driven recipes.
- **Per-technician weekly schedules.** Define and edit each technician's weekly
  availability from the Agenda, in a register tab with an inline editor, and use
  it to drive booking.
- **Panel web push.** Deliver real Web Push notifications for panel alerts, with
  a PWA install path and hardened subscription reliability.
- **Per-service chatbot visit duration.** Configure how long the chatbot treats
  a visit as lasting, per service.

### Changed

- **Automatizaciones redesigned.** Reworked the recipe catalog page with real
  recipe descriptions.
- **Asistente Lumat redesigned.** New workspace and composer, a left sidebar
  with tabs, history, and planning sessions plus a compact rail, and a
  redesigned thread detail panel.
- **Conversaciones queue.** Closed conversations are excluded from the live
  queue and paginated at 10.

### Fixed

- **Automation configuration errors in the dialog.** Surface configuration
  errors inside the open recipe dialog instead of only outside it.
- **Cooperative-stop follow-ups.** Close the terminal race and revoke stale
  approvals.
- **Development seeder re-runs.** Purge child rows when the development seeder
  re-runs.
- **Worker observability.** Log one summary line per worker run, so the
  standalone cron log gains evidence on each tick.

## [2026.10.1] - 2026-10-09

This catch-up release brings a broad redesign of the administration panel and a project-scoped workspace for Asistente Lumat. It also expands the knowledge base, customer intake, notifications, and automation recipes, alongside usability and reliability fixes across the panel and assistant.

### Added

- **Project-scoped Asistente Lumat.** Manage project files and attachments with extraction and knowledge-base ingestion, scoped knowledge and skills, assistant artifacts, project agents, and project-specific assistant configuration.
- **Assistant run controls.** Configure tool access by role and thread, toggle tools per thread, and cooperatively stop active runs.
- **Panel notifications.** Receive transactional alerts for emergencies and appointment events, with live unread-count updates.
- **Automation recipe catalog.** Browse curated recipes and install them through the agent tool, panel API, and recipe-card interface.
- **Post-visit follow-ups.** Send a follow-up after an Agenda visit is closed.
- **User profiles and account controls.** View user details, manage profiles, and change your own password.
- **More useful development data.** Seed a realistic unified development environment and render markdown summaries.

### Changed

- **Conversaciones rebuilt.** Reworked the conversation workspace and its responsive interactions.
- **Clientes redesigned.** Added a customer list and tabbed ficha, with lifecycle and archive controls, duplicate merging, and improved customer history and details.
- **Configuración reorganized.** Rebuilt the five tabs for Agente, Mensajes, Horarios y avisos, Costos, and Capacidades.
- **Agenda redesigned.** Added a calendar roll-up, visit details, and a new-visit dialog.
- **Dashboard refined.** Added a functional activity-period selector, clearer HOY cards, and seeded demo data with readable charts across date ranges.
- **Knowledge base unified.** Redesigned the landing and document-detail views, audience and availability controls, content and version management, and markdown preview.
- **Customer intake streamlined.** Start with an open greeting, group capture questions, and resume after mid-capture reclassification; require email and explicit consent, and treat media as case evidence rather than a handoff trigger.
- **Panel shell and visual system refreshed.** Adopted the approved design tokens and updated desktop, tablet, and mobile navigation and shared interface components.
- **Panel access broadened.** Make agent chat available to panel roles, with assistant capabilities and upcoming appointments scoped to the caller's role and technician.

### Fixed

- **Technician selection and lookup.** Guard Agenda against missing technician-directory data, use readable names in the technician picker, and surface lookup failures during rescheduling.
- **Authenticated message authorship.** Derive message authors from the authenticated role rather than client-supplied identity.
- **User account dialogs and details.** Improve the admin password-reset dialog and ensure profile names appear in the users list and ficha.
- **Panel navigation at smaller sizes.** Correct the tablet breadcrumb, center the mobile logo, and refine responsive navigation and header controls.
- **Dashboard HOY layout.** Correct the cards grid, shortcuts layout, and surface styling.
- **Localized follow-up email fallback.** Preserve the appropriate language when a follow-up email uses its fallback text.

## [2026.09.5] - 2026-09-23

This release carries the operational fix that lets the assistant answer at all in production,
plus the retrieval-calibration harness correction merged since `v2026.09.4`.

### Fixed

- **The production image now ships the assistant's declarative configuration.** The prod
  `Dockerfile` copied `app/` and `db/` but never `agent/`, so `app/agent_registry.py:223`
  resolved `/app/agent/registry.yaml` to nothing and `load_registry()` raised
  `registry file not found` on the first assistant turn: the panel answered with the raw error
  and the turn produced no reply. The failure was never at boot — `build_graph()` runs per
  message (`app/chat/graph.py:300`), so the container started, `/health` returned 200 and the
  webhook handshake passed while every turn failed. `prompts.load()` degrades silently to its
  literal `FALLBACKS` when a file is missing (`app/services/prompts.py:113-120`), so a fix that
  shipped only `registry.yaml` would have left production on the hardcoded fallback personas and
  prompts without a word; the whole tree is shipped now. The prod image has never contained
  `agent/`, so `v2026.09.1` through `v2026.09.4` fail identically on this path: **there is no
  known-good tag to roll back to.** A regression test asserts the image copies every repo-root
  path the runtime resolves.
- **The retrieval-calibration harness restores the module state it overrides.** `run()` replaced
  `kb.chunk_text` (via `--chunk-size` / `--chunk-overlap`) and `kb.EMBED_MODEL` / `kb._embedder`
  (via `--model`) for the duration of a measurement and never put them back, so a second
  programmatic `run()` without overrides reported the defaults while still using the previous
  call's values. An `override_kb(...)` context manager restores all three on every exit path,
  including an exception mid-run, and the report is built inside the scope so it keeps recording
  what was actually measured. The documented CLI use, one `run()` per process, was never affected.

## [2026.09.4] - 2026-09-23

This release carries the correction for the admin panel's blank screen, and nothing else.

### Fixed

- **A case without a service no longer blanks the admin panel.** An escalated case is created with `Case.service` unset, the KPI aggregate published that `NULL` raw, and the panel's motive chip then called `.length` on it inside render; with no error boundary in the SPA, one unclassified case blanked the whole panel. The aggregate now buckets it as `sin clasificar`, and the chip tolerates a null motive as a second line of defence. A latent defect uncovered by the first real production data, not a regression of `v2026.09.3`.

## [2026.09.3] - 2026-09-23

This release carries the operational fix that lets the bot answer at all in
production, plus a batch of chat, memory, assistant and panel corrections
merged since `v2026.09.2`.

### Added

- The assistant's declared capability inventory is exposed as a tool, so the operator can see what the agent can actually do.
- Autonomous memory correction tools, under the existing audit trail.
- Agent memory is scoped to the chat thread's project namespace, keeping unrelated projects out of a thread's recall.
- Panel knowledge answers are gated on retrieved evidence instead of being answered without a source.
- A customer turn closes on a farewell or outside business hours instead of running on.
- The panel keeps watching a run whose stream gave up, so a long turn no longer looks abandoned.
- The local embedder is prewarmed off the boot path, so no operator turn pays the model load.

### Changed

- The retrieval chunking axis is now measurable with the calibration harness, and it was measured: production stays at the shipped 500/50, because smaller chunks are strictly worse. No production behavior change.
- The opencode tools lockfile is tracked, which stops it from reappearing as untracked noise in every new worktree.

### Fixed

- **Production can now write the embedding model cache.** The prod compose override replaced the api volume list and silently lost the fastembed cache mount, so the first real inbound message failed with `Read-only file system` and was marked `failed`. The container now has a writable, durable cache volume, pinned by a regression test.
- The deterministic emergency gate escalates first-person gas-smell phrasings ("huelo gas"), which previously fell through to commercial classification.
- Panel assistant reads no longer end the turn when a read-only tool fails; they degrade instead.
- An unavailable knowledge base is reported honestly on both chat paths.
- Memory recall admits literal phrases per channel, and a memory's review schedule is recomputed when its type changes.
- Duplicate weekdays within a schedule entry are rejected.
- The panel shell is served network-first, so a deploy can no longer strand a browser on a stale service worker.
- The VPS backup, monitor and certificate-renewal tooling was repaired: it could not write the backups volume, could not send alerts, and had no crons installed.

## [2026.09.2] - 2026-09-22

This catch-up release contains the product changes merged since `v2026.09.1`,
including the new assistant, project, technician, and memory capability areas,
plus the operational fixes delivered during that period.

### Added

- Admin assistant operations with typed tools, approval-controlled actions, auditable automation authoring, recoverable live execution, capability visibility, and private attachment context.
- A technician role with a privacy-bounded agenda, visit status and safety information, actionable addresses, and field-oriented refresh and contact controls.
- Admin user management for listing users, creating accounts, changing activation, and resetting passwords.
- Project registration and lifecycle controls with approval-safe project-scoped assistant operations and a read-only Projects panel.
- Planning sessions with durable artifacts, authenticated session access, handoff support, and native structured-data operations that can execute and recover approved reads and writes.
- Agent memory tools and durable memory controls: bounded search, autonomous thread-safe writes, provenance, thread/global visibility, lifecycle staleness, relation judgment, and a human resolution queue.
- Owner-configurable customer-chat tone and standard messages through the Settings panel.

### Changed

- Replaced the basic conversation view with a case-aware queue and workspace supporting search, pagination, realtime updates, ownership actions, and customer/case context.
- Reworked the panel assistant into an asynchronous conversation surface with thread identity and titles, live progress, markdown replies, focus and recovery behavior, and visible capabilities.
- Made the knowledge-base workspace usable for first-document upload and safe editing, added an admin retrieval probe, and enforced customer versus internal document audiences at retrieval time.
- Expanded operational dashboard behavior with today-focused projections, role-specific views, seven-day summaries, and the technician agenda surface.

### Fixed

- Panel tool calls no longer stop at the misleading `Tool <name> completed.` placeholder; completed results are now narrated to the operator.
- Failed panel planning is no longer presented as an ordinary successful answer; failure reasons are retained and surfaced for diagnosis.
- KB administrators can now upload the first document from an empty workspace, and editing no longer overwrites stored content with an invented placeholder.
- Customer chat can no longer retrieve internal-only KB documents, and previously unreachable `valores` and `postventa` intents can reach the KB path.
- Cancelled technician visits remain visible and are explicitly marked instead of appearing as ordinary booked visits.
- Escalated cases now retain a deterministic non-empty narrative when summary generation is blocked, fails, or returns empty content.
- Triage no longer duplicates replies, and routine commercial questions containing bare `gas` no longer trigger emergency escalation.
- Panel assistant memory reads are bound to the trusted thread, and own reads no longer hide global memories when the thread axis is full.
- Planner snapshots are persisted per turn, and planner failures no longer lose their diagnostic state between turns.

### Removed

- The misleading `kb_scope` topic-scope axis was retired; the enforced customer/internal audience boundary is now the KB retrieval control.

## [2026.09.1] - 2026-09-08

This is a retroactive release tag: `v2026.09.1` was created on 2026-09-20 for
the production deploy that began on 2026-09-08 and was not tagged at the time.

### Added

- Production WhatsApp webhook ingestion with verification, signed requests, and durable message handling.
- Conversational agent workflows for intake, intent routing, knowledge-based responses, emergency detection, and human handoff.
- Customer records, conversation history, cases, and operator controls in the authenticated administration panel.
- Knowledge-base ingestion and retrieval for customer-facing answers and operator management.
- Appointment scheduling with technician availability, conflict prevention, cancellation, rebooking, and calendar export.
- Durable notification delivery with retries, emergency fallbacks, and versioned channel templates.
- Realtime conversation updates and internal agent chat for authorized panel users.
- Event outbox processing, deterministic automation rules, notification center, and browser push fallback flows.
- Operational dashboards with configurable summaries, trends, and metric drill-downs.
- Installable React panel shell with service-worker caching for the static application shell.
- Production operations and security controls covering deployment, hardening, backups, monitoring, and audit logging.
