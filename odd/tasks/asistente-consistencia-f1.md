# Asistente — F1: homologación de reintentos de WhatsApp entre panel y asistente

Base origin/main 806a06074 (F2 + Automatizaciones F8 integradas). Worktree ../lumat-agent-odd-asistente-consistencia-f1, rama odd/asistente-consistencia-f1.
Alcance: política y elegibilidad de reintento de WhatsApp consistentes entre panel y asistente, centralizadas en dominio; sin nuevas herramientas ni capacidades, sin tocar políticas de Automatizaciones, sin reabrir F2.

## Specs

### S1 — Objetivo de F1

> "Garantizar que los reintentos de mensajes de WhatsApp desde
> el panel y el asistente respeten reglas de negocio coherentes,
> seguras y centralizadas.
>
> Eliminar las diferencias accidentales entre consumidores,
> manteniendo las diferencias intencionales de capacidades,
> permisos y políticas.
>
> Evitar:
>
> - Envíos fuera de la ventana permitida.
> - Reintentos en conversaciones no elegibles.
> - Envíos duplicados.
> - Reenvíos a destinatarios incorrectos.
> - Reintentos de operaciones con resultado desconocido.
> - Conversión accidental de plantillas en texto libre.
> - Pérdida de trazabilidad.
> - Regresiones sobre F2, F8 y el hardening anterior.
>
> Esta iniciativa NO busca agregar funcionalidades nuevas
> de mensajería ni ampliar las herramientas del asistente."

### S2 — Estado de la conversación

> "Los reintentos ordinarios de texto y multimedia desde
> el panel requieren una conversación en estado HUMAN.
>
> El asistente deberá mantener la misma restricción para
> sus operaciones permitidas.
>
> Una conversación en BOT no debe permitir un reintento
> manual ordinario.
>
> No transferir automáticamente una conversación a HUMAN
> como efecto secundario de un reintento.
>
> El operador debe tomar el control mediante el flujo
> correspondiente cuando sea necesario."

### S3 — Ventana de atención de 24 horas

> "Los reintentos ordinarios de texto y multimedia requieren
> una ventana de atención vigente.
>
> Una ventana vencida debe impedir el envío ordinario.
>
> La validación debe utilizar la fuente canónica del dominio,
> no cálculos independientes en cada consumidor.
>
> Revisar:
>
> - Qué evento abre o renueva la ventana.
> - Qué timestamp se utiliza.
> - Zona horaria.
> - Límite exacto de expiración.
> - Ausencia de mensajes entrantes elegibles.
> - Eventos recibidos fuera de orden.
> - Diferencia entre el momento del fallo original y el
>   momento del reintento.
>
> Contrastar las restricciones aplicables con documentación
> oficial vigente de Meta cuando sea necesario y exista
> acceso autorizado a documentación pública.
>
> No asumir que un envío saliente renueva la ventana."

### S4 — Mensajes multimedia

> "Mantener las capacidades multimedia existentes del panel.
>
> Aplicar las mismas reglas de estado HUMAN y ventana vigente.
>
> Verificar disponibilidad, pertenencia y validez del recurso
> antes de reintentar.
>
> No transformar archivos multimedia fallidos en texto libre.
>
> No habilitar capacidades multimedia nuevas en el asistente.
>
> El asistente continúa limitado a los tipos de mensajes
> actualmente autorizados."

### S5 — Plantillas de WhatsApp

> "Una plantilla fallida nunca debe reintentarse como texto
> renderizado ordinario.
>
> Conservar la identidad y semántica de la plantilla, incluidos
> sus parámetros e idioma cuando corresponda.
>
> Si existe un mecanismo seguro de reintento de plantillas,
> revisar que respete:
>
> - Plantilla actualmente autorizada.
> - Parámetros válidos.
> - Elegibilidad del destinatario.
> - Permisos.
> - Políticas de consentimiento aplicables.
> - Acción explícita del operador.
> - Trazabilidad del nuevo intento.
>
> Si el mecanismo actual no garantiza estas condiciones,
> bloquear el retry genérico y orientar al operador hacia
> el flujo específico de plantillas aprobadas.
>
> No convertir automáticamente un mensaje de texto fallido
> en una plantilla.
>
> No elegir una plantilla por decisión autónoma del LLM."

### S6 — Fuera de ventana

> "Cuando expire la ventana de atención:
>
> - Rechazar el reintento ordinario.
> - Explicar el motivo de manera comprensible.
> - Orientar al operador hacia el flujo autorizado de plantillas
>   cuando se encuentre disponible.
> - Preservar el historial del mensaje fallido.
> - No enviar nada automáticamente.
> - No reabrir ni modificar silenciosamente la conversación."

### S7 — Estados de entrega

> "Permitir reintentos únicamente sobre fallos inequívocamente
> elegibles según el dominio.
>
> No permitir reintentos ordinarios sobre mensajes:
>
> - Enviados.
> - Entregados.
> - Leídos.
> - Pendientes.
> - En proceso de envío.
> - Con resultado desconocido.
> - Cancelados o no elegibles, si existen esos estados.
>
> No asumir que los nombres anteriores coinciden exactamente
> con los enums existentes. Reconciliar con el modelo real.
>
> Distinguir:
>
> - Error definitivo antes del envío.
> - Rechazo explícito del proveedor.
> - Error potencialmente recuperable.
> - Timeout con entrega desconocida.
> - Interrupción después de enviar pero antes de persistir
>   el resultado.
>
> No prometer exactly-once frente al proveedor externo."

### S8 — Destinatario, permisos y revalidación

> "Garantizar que un reintento nunca termine enviándose
> silenciosamente a un destinatario diferente.
>
> Revisar especialmente:
>
> - Cambio de teléfono del cliente.
> - Fusión de clientes.
> - Cliente absorbido mediante merge.
> - Cambio de asociación de conversación.
> - Cambios en permisos del operador.
> - Desactivación del usuario.
> - Cambio de responsable.
> - Cambios de estado de conversación.
> - Cambios en consentimiento u opt_in cuando corresponda.
> - Archivado y cierre según las políticas existentes.
>
> La autorización debe revalidarse en la última etapa segura
> antes de iniciar el envío.
>
> No confiar exclusivamente en:
>
> - Datos mostrados por el frontend.
> - Datos previamente cargados en memoria.
> - Validaciones efectuadas al emitir una aprobación.
> - El resultado del primer intento de envío.
>
> Mantener las garantías L8 de snapshots, destinatario aprobado
> y rechazo de aprobaciones obsoletas.
>
> No mantener locks de negocio durante llamadas externas.
>
> Documentar cualquier ventana inevitable entre la última
> validación y la llamada al proveedor, sin atribuir garantías
> que el sistema no puede ofrecer."

### S9 — Idempotencia y concurrencia

> "Reutilizar los mecanismos existentes de request_id,
> deduplicación y registro de resultados cuando sean adecuados.
>
> Garantizar:
>
> - Una repetición idéntica autorizada recupera el resultado
>   correspondiente sin duplicar el envío.
> - Un request_id reutilizado con argumentos incompatibles
>   se rechaza.
> - Dos operadores no pueden ejecutar simultáneamente el
>   mismo reintento efectivo.
> - Panel y asistente no pueden duplicar el mismo intento.
> - Un nuevo intento legítimo, después de un fallo definitivo,
>   continúa siendo posible.
> - El resultado persistido del intento no cambia por una
>   lectura posterior de otro intento.
> - Se mantiene la trazabilidad del mensaje original.
> - No se duplican auditorías de éxito.
> - No se pierde la clasificación de entrega desconocida.
>
> Conservar especialmente las garantías implementadas en el
> hardening anterior sobre retry_message, replay y persistencia
> del resultado de entrega.
>
> Probar con PostgreSQL real, sesiones independientes y
> sincronización determinista.
>
> Simular proveedores externos.
>
> No utilizar sleep como única evidencia de concurrencia."

### S10 — Centralización de reglas de negocio

> "Evaluar la mejor forma de centralizar las reglas reutilizables
> en servicios de dominio.
>
> Evitar duplicar lógica entre:
>
> - Rutas HTTP.
> - Componentes del panel.
> - Herramientas del asistente.
> - Servicios de entrega.
> - Procesos de recuperación.
>
> La interfaz puede anticipar y explicar la elegibilidad,
> pero el backend sigue siendo la autoridad definitiva.
>
> No eliminar políticas específicas de cada consumidor cuando
> representen diferencias legítimas de producto.
>
> No imponer las restricciones de mensajería manual a todos
> los envíos automáticos indiscriminadamente."

### S11 — Experiencia del operador

> "Revisar cómo se presenta actualmente la acción de reintento
> en ConversationThread y otros componentes relacionados.
>
> Proponer una experiencia coherente para:
>
> - Reintento disponible.
> - Conversación en modo BOT.
> - Ventana vencida.
> - Mensaje con entrega desconocida.
> - Mensaje actualmente en proceso.
> - Recurso multimedia no disponible.
> - Plantilla que requiere un flujo específico.
> - Reintento exitoso.
> - Reintento fallido.
> - Cambio de elegibilidad mientras el operador interactúa.
>
> Evitar botones que aparenten estar disponibles cuando
> la operación ya es conocida como inválida.
>
> Explicar por qué una acción está bloqueada y cuál es el
> siguiente paso permitido cuando corresponda.
>
> Ejemplos orientativos:
>
> - "Tomá el control de la conversación para reintentar."
> - "La ventana de atención de 24 horas venció. Utilizá
>   una plantilla aprobada para volver a contactar al cliente."
> - "No pudimos confirmar si el mensaje fue entregado.
>   Revisá su estado antes de volver a enviarlo."
>
> Adaptar la redacción al lenguaje existente del producto,
> utilizando español profesional y consistente con el panel.
>
> Respetar:
>
> - web/DESIGN_SYSTEM.md.
> - Tokens y componentes existentes.
> - Accesibilidad.
> - Navegación por teclado.
> - Estados de carga y error.
> - Prevención de doble clic.
> - Comportamiento responsive.
>
> No rediseñar el hilo de conversación ni introducir una
> nueva sección si no resulta necesario."

### S12 — Separación respecto de Automatizaciones

> "No modificar su worktree, sus procesos ni su base de datos.
>
> Analizar las posibles superficies compartidas con F1,
> especialmente:
>
> - send.py.
> - notifications.py.
> - notify.py.
> - conversations.py.
> - api.ts.
> - types.ts.
> - Componentes de mensajería.
>
> Distinguir explícitamente:
>
> - Reintento manual de conversación.
> - Reintento aprobado del asistente.
> - Reintento administrativo de notificación.
> - Reintento automático de NotificationOperation.
> - Recuperación de alertas de emergencia.
> - Envíos iniciados por el negocio mediante plantillas.
>
> No modificar las políticas independientes de Automatizaciones
> sin una decisión de producto específica.
>
> Preservar las garantías de F2 y F8:
>
> - Persistencia durable de emergencias.
> - Recuperación mediante sweep.
> - Claim atómico.
> - Clasificación de resultados desconocidos.
> - Fallback autorizado.
> - Ausencia de llamadas externas bajo locks de negocio.
>
> No bloquear automáticamente F1 por la existencia de otra
> iniciativa si las superficies pueden mantenerse independientes."

### S13 — Contratos y compatibilidad

> "Antes de modificar comportamiento permitido actualmente,
> presentar una matriz de contratos con:
>
> - Endpoint u operación afectada.
> - Contrato actual.
> - Contrato propuesto.
> - Código HTTP esperado.
> - Código de error de dominio.
> - Comportamiento del frontend.
> - Impacto en consumidores existentes.
> - Compatibilidad hacia atrás.
> - Estrategia de transición.
>
> Distinguir claramente:
>
> - Cambios internos de implementación.
> - Restricciones de comportamiento.
> - Cambios del contrato público.
> - Cambios de experiencia de usuario.
>
> No modificar silenciosamente contratos existentes.
>
> No introducir nuevas herramientas del asistente.
> No ampliar las capacidades del MCP.
> Mantener el catálogo MCP de solo lectura."

### S14 — Plan de pruebas

> "Preparar el plan RED → GREEN → REFACTOR con:
>
> - Pruebas unitarias de elegibilidad.
> - Pruebas funcionales de endpoints reales.
> - Pruebas de integración con PostgreSQL.
> - Pruebas concurrentes.
> - Reintentos con destinatario modificado.
> - Ventana de 24 horas y límites temporales.
> - Reintentos multimedia.
> - Plantillas fallidas.
> - Aprobaciones obsoletas.
> - Idempotencia y replay.
> - Interrupciones y resultados desconocidos.
> - Regresión del hardening anterior.
> - Regresión de F2 y F8.
> - Pruebas frontend y accesibilidad.
> - Verificación visual en Storybook o entorno local.
>
> Aplicar la política de tests del proyecto:
>
> - bash scripts/test.sh quick
> - bash scripts/test.sh shape
> - bash scripts/test.sh full en los límites establecidos.
> - npm ci && npm run build && npm test si se modifica web/.
> - Verificación independiente por riesgos de concurrencia,
>   permisos y contratos.
> - Revisión RDD según evaluación nativa y consentimiento.
>
> Nunca realizar envíos externos reales durante las pruebas."

### S15 — Restricciones generales

> "- Respetar AGENTS.md y las skills aplicables.
> - Utilizar Graphify.
> - Aplicar ODD y mantener la ficha y Engram actualizados.
> - Mantener RDD según la configuración vigente.
> - No desactivar revisiones.
> - No introducir migraciones o dependencias nuevas sin
>   autorización.
> - No modificar datos históricos.
> - No acceder a producción.
> - No enviar mensajes reales.
> - No utilizar credenciales de producción.
> - No modificar otros worktrees.
> - No intervenir en Automatizaciones-Notificaciones.
> - No modificar el main local con cambios ajenos.
> - No reabrir F2.
> - No comenzar F3, F4, F5, F6 ni F7."

### S16 — Autorización inicial de esta etapa

> "Autorizo:
>
> 1. Recuperar y reconciliar el contexto.
> 2. Verificar las referencias Git disponibles localmente.
> 3. Crear el worktree independiente de F1 mediante rapso,
>    tomando como base origin/main que incluya F2 y F8,
>    sin modificar el checkout principal.
> 4. Crear la ficha ODD de F1 y su mirror en Engram.
> 5. Realizar el diagnóstico técnico y funcional.
> 6. Documentar las diferencias de comportamiento.
> 7. Ejecutar reproducciones locales aisladas y pruebas
>    diagnósticas sin modificar el código de producción.
> 8. Preparar la propuesta de contratos, interfaz e
>    implementación.
>
> No autorizo todavía:
>
> - Implementación de cambios funcionales.
> - Modificaciones del comportamiento del panel.
> - Cambios en contratos HTTP.
> - Cambios en políticas de autorización.
> - Push, PR ni merge.
> - Operaciones remotas.
> - Despliegues.
>
> Si la referencia local origin/main no contiene F2 y F8,
> detener la creación del worktree y comunicarlo."

### S17 — Entregable de esta primera etapa

> "Presentar:
>
> 1. Estado real de la base de F1.
> 2. Mapa de los flujos actuales de envío y reintento.
> 3. Matriz comparativa panel/asistente/automatizaciones.
> 4. Defectos confirmados con evidencia.
> 5. Hipótesis pendientes de reproducción.
> 6. Riesgos de concurrencia y duplicación.
> 7. Propuesta de reglas centralizadas.
> 8. Propuesta de contratos HTTP.
> 9. Propuesta de experiencia del operador.
> 10. Impacto sobre la iniciativa de notificaciones.
> 11. Plan de implementación por unidades funcionales.
> 12. Plan de verificación.
> 13. Decisiones de producto realmente pendientes.
>
> Finalizar con una recomendación fundamentada sobre cómo
> implementar F1.
>
> Esperar mi aprobación del diagnóstico y de los cambios
> de contrato antes de comenzar la implementación funcional.
>
> No volver a consultarme las decisiones de producto que
> ya están expresamente resueltas, salvo que exista evidencia
> nueva que las contradiga."

### S18 — Matriz comparativa obligatoria (escenarios mínimos)

> "Incluir como mínimo:
>
> 1. Texto fallido en HUMAN dentro de ventana.
> 2. Texto fallido en HUMAN fuera de ventana.
> 3. Texto fallido en BOT dentro de ventana.
> 4. Texto fallido en BOT fuera de ventana.
> 5. Multimedia fallida dentro de ventana.
> 6. Multimedia fallida fuera de ventana.
> 7. Plantilla fallida dentro de ventana.
> 8. Plantilla fallida fuera de ventana.
> 9. Mensaje con resultado desconocido.
> 10. Mensaje enviado correctamente.
> 11. Mensaje pendiente.
> 12. Mensaje actualmente en proceso de envío.
> 13. Destinatario modificado después del intento original.
> 14. Conversación transferida durante el reintento.
> 15. Ventana expirada entre validación y envío.
> 16. Dos operadores reintentando simultáneamente.
> 17. Panel y asistente reintentando el mismo mensaje.
> 18. Repetición de solicitud después de perder la respuesta HTTP.
> 19. Aprobación del asistente que quedó obsoleta.
> 20. Notificación automática independiente de la conversación.
> 21. Conversación cerrada o archivada, si aplica al modelo.
> 22. Mensaje multimedia cuyo recurso ya no está disponible."

### S19 — D1: plantillas fallidas (Opción B, aprobada)

> "APRUEBO LA OPCIÓN B.
>
> Separar explícitamente el reintento ordinario del flujo
> de envío de plantillas aprobadas.
>
> Una plantilla no debe tratarse como un mensaje de texto
> ordinario, aunque internamente se almacene como TEXT.
>
> ### Reglas
>
> - Identificar correctamente las plantillas mediante su
>   representación real, incluyendo payload.template.
> - Bloquear el reintento genérico de plantillas.
> - Devolver un código de dominio específico:
>   template_requires_template_flow.
> - Orientar al operador hacia el flujo existente de plantillas
>   aprobadas.
> - Reutilizar el endpoint y componentes específicos existentes
>   cuando resuelvan correctamente el caso.
> - No crear un endpoint adicional si no es necesario.
> - Nunca convertir una plantilla fallida en texto libre.
> - Nunca transformar automáticamente un texto fallido
>   en una plantilla.
> - No reenviar automáticamente una plantilla.
> - No habilitar reintentos de plantillas en el asistente.
>
> El operador deberá iniciar explícitamente el nuevo envío
> mediante el flujo autorizado de plantillas.
>
> Validar nuevamente:
> - Disponibilidad y aprobación vigente de la plantilla.
> - Identidad e idioma.
> - Parámetros.
> - Destinatario.
> - Permisos.
> - Consentimiento aplicable.
> - Elegibilidad según las reglas del negocio.
>
> Preservar las diferencias legítimas entre plantillas
> y mensajes ordinarios respecto de la ventana de atención.
>
> El flujo debe conservar la trazabilidad del mensaje original
> sin sobrescribir ni falsificar su resultado de entrega.
>
> Si la entrega anterior tiene resultado desconocido, no
> presentar el nuevo envío como un reintento seguro ni ofrecer
> una vía que eluda la reconciliación requerida."

### S20 — D2: persistencia del destinatario original (Opción B, aprobada)

> "APRUEBO LA OPCIÓN B.
>
> Autorizo específicamente una migración de base de datos
> para conservar el destinatario original de los mensajes
> salientes cuando corresponda.
>
> Nombre propuesto: recipient_phone
>
> Utilizar un tipo compatible con la representación canónica
> de teléfonos del proyecto.
>
> ### Requisitos de migración
> - Campo nullable para compatibilidad histórica.
> - Migración aditiva y compatible con despliegues progresivos.
> - Sin eliminación ni transformación destructiva de datos.
> - No rellenar registros históricos con el teléfono actual.
> - No inventar información histórica.
> - No modificar mensajes entrantes innecesariamente.
> - No agregar índices sin justificar su utilización.
> - Respetar las convenciones existentes de migraciones.
> - Verificar compatibilidad con instalaciones nuevas y bases
>   de datos ya migradas.
> - Coordinar la numeración de la migración con las referencias
>   locales disponibles de automatizaciones-notificaciones y
>   otras iniciativas concurrentes.
> - No modificar migraciones ajenas.
> - No aplicar migraciones en producción.
>
> ### Persistencia del destinatario
> - Registrar el destinatario efectivo del intento original
>   antes de realizar la llamada externa, dentro del mecanismo
>   transaccional correspondiente.
> - La captura debe ser consistente con el destinatario que
>   efectivamente se enviará al proveedor.
> - No sobrescribir el destinatario original en reintentos
>   posteriores.
> - Cubrir texto, multimedia, plantillas, mensajería del
>   asistente y otros mensajes salientes gestionados por la
>   misma infraestructura cuando corresponda.
> - No ampliar innecesariamente el alcance a sistemas de
>   notificaciones independientes.
>
> ### Política de reintento
> - Destinatario original conocido y coincidente con el actual:
>   permitir continuar con las demás validaciones.
> - Destinatario modificado: bloquear con recipient_changed.
> - Destinatario original desconocido: bloquear con
>   original_recipient_unknown.
> - Cliente fusionado: revalidar identidad, conversación y
>   destinatario.
> - Destinatario incompatible o inválido: impedir el envío.
> - Para mensajes históricos sin destinatario verificable,
>   permitir al operador iniciar un nuevo envío explícito
>   mediante el flujo normal, no un replay automático del
>   mensaje anterior.
> - No confundir un nuevo envío con un reintento idempotente.
>
> ### Privacidad
> - No exponer recipient_phone en respuestas públicas,
>   auditorías, logs o argumentos del LLM si no es necesario.
> - No incluir teléfonos completos en mensajes de error.
> - Respetar los mecanismos de protección y tratamiento
>   de datos personales existentes.
> - Verificar permisos y aislamiento entre usuarios.
>
> Esta autorización se limita a la migración necesaria para
> persistir el destinatario original. Cualquier cambio de
> esquema adicional requiere justificación y aprobación."

### S21 — D3: clientes archivados

> "NO apruebo mantener habilitados los reintentos manuales
> sobre clientes archivados.
>
> Decisión de producto:
> - Bloquear reintentos desde el panel.
> - Bloquear reintentos desde el asistente.
> - Utilizar customer_archived como motivo de dominio,
>   reutilizando el contrato de F2 cuando corresponda.
> - Permitir consultar el historial.
> - Exigir desarchivo explícito antes de volver a evaluar
>   la elegibilidad.
> - Nunca desarchivar automáticamente como efecto secundario
>   de un reintento.
> - Desarchivar no implica iniciar un nuevo ciclo comercial
>   ni reabrir automáticamente la conversación.
> - Una vez desarchivado, deberán cumplirse igualmente todas
>   las demás reglas de elegibilidad.
> - Mantener separados cliente archivado, ciclo comercial
>   cerrado, conversación BOT, HUMAN y cerrada.
> - No bloquear automáticamente los reintentos por el solo
>   hecho de que el ciclo comercial esté finalizado, salvo
>   que otra regla vigente lo requiera.
>
> ### Fuera del alcance
> No modifica automáticamente envíos manuales nuevos,
> recepción de mensajes entrantes, desarchivo automático por
> contacto entrante, alertas de emergencia, automatizaciones
> ni notificaciones administrativas. Documentar cualquier
> inconsistencia adicional detectada como follow-up independiente."

### S22 — D4: contrato HTTP (aprobado)

> "APRUEBO alinear los fallos de entrega multimedia con el
> comportamiento de mensajería de texto y reintentos.
>
> Contrato general aprobado:
> - 200: operación aceptada correctamente según el contrato
>   de entrega; no equivale necesariamente a lectura o
>   entrega final al dispositivo.
> - 409: conflicto con el estado actual, operación en curso,
>   replay incompatible, cliente archivado u otra condición
>   de conflicto.
> - 422: operación no elegible o regla de negocio incumplida.
> - 502: fallo confirmado de comunicación o rechazo del
>   proveedor cuando corresponda.
> - UNKNOWN: resultado de entrega explícitamente desconocido,
>   diferenciado de un fallo confirmado y sin reintento
>   automático.
>
> Mantener los contratos existentes de autenticación,
> autorización y recursos inexistentes. Utilizar reason
> estructurado y detail legible cuando sea compatible con los
> patrones existentes. No depender exclusivamente del código
> HTTP para determinar si un mensaje puede reenviarse. No
> devolver un error que provoque reintentos automáticos
> inseguros desde el frontend cuando la entrega sea incierta.
> Actualizar conjuntamente los consumidores frontend, tipos,
> pruebas y documentación correspondientes."

### S23 — Reglas comunes, revalidación, clasificación, idempotencia, asistente, UX y verificación (secciones 6–16 del pedido)

> "Centralizar estas reglas en el dominio compartido. El backend será la autoridad definitiva."

> "Revalidar en la última etapa transaccional segura anterior a la llamada al proveedor: Estado del mensaje, Estado de la conversación, Ventana de atención, Destinatario, Cliente y archivado, Permisos relevantes, Condiciones de aprobación del asistente. Mantener los locks únicamente durante las operaciones transaccionales necesarias. No mantener locks de negocio durante llamadas externas. Preservar el orden global de locks establecido por F2. No realizar una llamada al proveedor si alguna de las precondiciones dejó de cumplirse."

> "Corregir el comportamiento identificado en deliver_template_message. No convertir indiscriminadamente cualquier excepción en DeliveryStatus.FAILED. (…) Cuando no exista certeza suficiente sobre la entrega, clasificar conservadoramente como UNKNOWN."

> "Garantizar: Mismo request_id y argumentos compatibles: devolver el resultado persistido del intento original sin repetir el envío. Mismo request_id y argumentos incompatibles: HTTP 409 request_id_reused. Dos operadores intentando simultáneamente el mismo mensaje: un único intento efectivo para el mismo estado de fallo observado. Panel y asistente compitiendo por el mismo mensaje: evitar entregas duplicadas. Un intento posterior legítimo debe ser posible después de un nuevo fallo confirmado. Un replay no puede devolver el estado de un intento posterior como si fuera el resultado original. No duplicar auditorías de éxito ni efectos externos."

> "Mantener conversations.retry_message como escritura aprobada de los tipos actualmente permitidos. Corregir la posibilidad de reintentar plantillas almacenadas como mensajes TEXT. La autorización tiene que quedar vinculada a: Actor, Conversación, Mensaje, Intento o generación de entrega correspondiente, Destinatario, Estado y precondiciones relevantes."

> "Implementar una proyección estructurada de elegibilidad por mensaje desde el backend, evitando duplicar reglas de negocio en TypeScript. La interfaz debe indicar qué acción está disponible y explicar los bloqueos conocidos."

> "Aplicar TDD RED → GREEN → REFACTOR. Usar PostgreSQL real en un entorno local aislado del worktree de F1. Preparar un mecanismo seguro de configuración de pruebas similar al utilizado en F2, sin copiar secretos ni archivos de producción. Cubrir como mínimo los 22 escenarios del diagnóstico inicial y las decisiones D1–D4 aprobadas. (…) No utilizar sleep como única prueba de concurrencia. No efectuar envíos reales de WhatsApp, correo o notificaciones."

> "Ejecutar los gates del proyecto: bash scripts/test.sh quick; bash scripts/test.sh shape contra la base correspondiente; bash scripts/test.sh full; npm ci; npm run build; npm test; git diff --check. (…) Si el runner oficial queda bloqueado exclusivamente por infra/.env, se permite la ejecución equivalente documentada en F2 mediante tests/_testdb.py y pytest completo sobre PostgreSQL aislado. No excluir pruebas para obtener resultados verdes. No reducir los timeouts del proyecto. No modificar el runner para eludir controles."

> "F1 tiene riesgos explícitos relacionados con: Migraciones e integridad de datos. Privacidad del destinatario. Concurrencia. Autorizaciones. Contratos HTTP. Envíos externos. Idempotencia. Aplicar verificación independiente sobre estos riesgos. Mantener RDD activo según la configuración vigente. Planificar revisiones nativas por unidades funcionales desde el comienzo, evitando acumular una única revisión gigante como ocurrió inicialmente con F2."

> "No autorizo: Push. Creación de PR. Merge hacia main. Fetch ni operaciones remotas. Acceso a producción. Aplicación de migraciones fuera del entorno local aislado. Modificación de datos históricos. Migraciones adicionales. Dependencias nuevas sin aprobación. Envíos reales. Reescritura de historial. Eliminación de worktrees. Intervención en otras iniciativas. Desactivación de RDD. Inicio de F3, F4, F5, F6 o F7."

## Diseño técnico y contrato F1 (aprobado — autoridad para U1–U7)

### D1 — Plantillas
- Detección de plantilla: `payload.template` presente ⇒ es plantilla aunque `msg_type = TEXT`. Una plantilla nunca se reintenta como texto.
- Reintento genérico (panel y asistente) rechaza con código `template_requires_template_flow`.
- El nuevo envío se hace por el flujo existente `POST /panel/api/conversations/{id}/messages/template` (HUMAN, sin ventana, plantilla aprobada vigente, idioma/variables, permiso de operador); crea un mensaje nuevo y preserva el fallido original. No se agrega endpoint nuevo.
- El asistente nunca reintenta plantillas (ni como texto).

### D2 — recipient_phone
- Migración `db/migrations/090_message_recipient_phone.sql`: `ALTER TABLE messages ADD COLUMN IF NOT EXISTS recipient_phone VARCHAR(20);` (mismo tipo que `Conversation.wa_phone`; nullable; sin backfill; sin índice).
- Modelo: `Message.recipient_phone: Mapped[str | None] = mapped_column(String(20))`.
- Persistencia: en la transacción de claim de `send.deliver_message`, `send.deliver_template_message` y `send.deliver_outbound`, solo si es NULL, con el teléfono efectivo que se envía al proveedor (`recipient` si viene; si no, `Conversation.wa_phone`). Nunca se sobrescribe. Privacidad: nunca exponer `recipient_phone` en respuestas públicas, dicts de mensaje, auditorías, logs, mensajes de error ni argumentos del LLM (en aprobaciones usar digest SHA-256 si hace falta).
- Reglas de retry: NULL ⇒ `original_recipient_unknown` (422); distinto de `Conversation.wa_phone` ⇒ `recipient_changed` (409); `Customer.merged_into_customer_id` no NULL ⇒ `customer_merged` (409).

### D3 — Archivado
- `Customer.archived_at IS NOT NULL` ⇒ `customer_archived` (409) en panel y asistente. Nunca desarchivar; desarchivar no reabre ciclo ni cambia la conversación. No bloquear por ciclo comercial cerrado ni por `CustomerState`. No cambia envíos nuevos, recepción, desarchivo automático, emergencias, automatizaciones ni notificaciones.

### D4 — Contrato HTTP y proyección
Formato de error estructurado (patrón `app/panel/api/routes/notifications.py:272`): `HTTPException(status_code=..., detail={"code": <code>, "message": <detalle legible>})` en rechazos de retry y en el mapeo de resultado de entrega. 400/401/403/404 conservan su contrato actual.

Mapeo de resultado de entrega en rutas del panel (send texto, media, template, retry):
- SENT ⇒ 200 `{"ok": true, "message": <proyección>}`
- FAILED ⇒ 502 `{"code": "delivery_failed", "message": "No pudimos entregar el mensaje."}`
- UNKNOWN ⇒ 409 `{"code": "message_outcome_unknown", "message": "No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo."}`
- PENDING/SENDING ⇒ 409 `{"code": "message_in_progress", "message": "El mensaje se está enviando. Esperá a que termine antes de reintentarlo."}`

Códigos de elegibilidad (precedencia: se devuelve el primero que aplica):
| # | code | condición | HTTP | next_step |
|---|---|---|---|---|
| 1 | `message_outcome_unknown` | `delivery_status == UNKNOWN` | 409 | `reconcile_delivery` |
| 2 | `message_in_progress` | `delivery_status in (PENDING, SENDING)` | 409 | `wait_in_progress` |
| 3 | `message_not_failed` | `delivery_status != FAILED` | 409 | `none` |
| 4 | `template_requires_template_flow` | `payload.template` presente | 422 | `use_approved_template` |
| 5 | `customer_merged` | `customer.merged_into_customer_id` no NULL | 409 | `new_send_required` |
| 6 | `customer_archived` | `customer.archived_at` no NULL | 409 | `unarchive_customer` |
| 7 | `conversation_closed` | `conversation.state == CLOSED` | 422 | `reactivate_attention` |
| 8 | `conversation_not_human` | `conversation.state != HUMAN` | 422 | `take_control` |
| 9 | `reply_window_expired` | ventana 24 h vencida o sin inbound | 422 | `use_approved_template` |
| 10 | `original_recipient_unknown` | `message.recipient_phone` NULL | 422 | `new_send_required` |
| 11 | `recipient_changed` | `message.recipient_phone != conversation.wa_phone` | 409 | `new_send_required` |
| 12 | `media_not_supported` | consumidor `assistant` y `msg_type != TEXT` | 422 | `none` |
| 13 | `media_unavailable` | `msg_type != TEXT` y (`stored_path` nulo o archivo inexistente/ilegible) | 422 | `attach_media_again` |

Otros códigos: `request_id_reused` (409), `expected_status_mismatch` (409), `retry_outcome_unavailable` (409), `delivery_failed` (502).

Detalles legibles (español profesional, consistentes con el panel):
- `message_outcome_unknown`: "No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo."
- `message_in_progress`: "El mensaje se está enviando. Esperá a que termine antes de reintentarlo."
- `message_not_failed`: "Solo se pueden reintentar mensajes con entrega fallida."
- `template_requires_template_flow`: "Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas."
- `customer_merged`: "El cliente fue fusionado con otro registro. Iniciá un nuevo envío verificado."
- `customer_archived`: "El cliente está archivado. Desarchivalo antes de reintentar el envío."
- `conversation_closed`: "La conversación está cerrada. Reactivá la atención desde el flujo correspondiente antes de reintentar."
- `conversation_not_human`: "Tomá el control de la conversación para reintentar."
- `reply_window_expired`: "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente."
- `original_recipient_unknown`: "No podemos verificar el destinatario del mensaje anterior. Iniciá un nuevo envío verificado."
- `recipient_changed`: "El destinatario cambió desde el intento anterior. Iniciá un nuevo envío verificado."
- `media_not_supported`: "El asistente solo puede reintentar mensajes de texto."
- `media_unavailable`: "El archivo original ya no está disponible. Adjuntalo nuevamente para enviar el mensaje."
- `request_id_reused`: "El identificador de solicitud ya se usó para otra operación."
- `expected_status_mismatch`: "El estado esperado del mensaje no coincide."
- `retry_outcome_unavailable`: "No pudimos recuperar el resultado del reintento anterior. Revisá el estado del mensaje."
- `delivery_failed`: "No pudimos entregar el mensaje."

Proyección aditiva en `GET /panel/api/conversations/{id}`: por cada mensaje `retry_eligible: bool`, `retry_reason: str|null`, `retry_detail: str|null`, `retry_next_step: str|null` (consumidor panel); en la conversación `reply_window_expires_at: ISO|null`. `recipient_phone` NO se expone.

### Revalidación, idempotencia y concurrencia
- Retry atómico: la transacción de retry (bajo lock fila Message → Conversación, orden existente) valida elegibilidad, verifica dedupe/`request_id`, audita `message.retry_requested` y **reclama el intento** (`delivery_status = SENDING`, `delivery_attempts += 1`, `last_attempt_at`, sin tocar `recipient_phone`), luego commit; después ejecuta el I/O con `deliver_message(..., preclaimed_attempt=attempt, recipient=<teléfono aprobado>, on_finalized=record_retry_outcome)`.
- Segundo retry concurrente con otro `request_id` encuentra SENDING ⇒ `message_in_progress` (409), sin auditoría ni envío.
- Mismo `request_id` en el mismo mensaje: replay sin auditoría ni envío; devuelve el outcome grabado (`message.retry_outcome`) mapeado a HTTP; si no hay outcome y el estado no concluye, `retry_outcome_unavailable` (409). Mismo `request_id` para otro mensaje ⇒ `request_id_reused` (409). `expected_status != "failed"` ⇒ `expected_status_mismatch` (409).
- `message.retry_outcome` se graba atómicamente con la finalización (callback `on_finalized`) en panel y asistente, con la proyección de escritura del asistente: `id, conversation_id, direction, msg_type, text, delivery_status, delivery_error, delivery_attempts, last_attempt_at, delivered_at`.
- Tras un nuevo FAILED confirmado, un `request_id` nuevo reintenta normalmente.
- Claim de envío directo (no retry, no preclaimed): dentro de la transacción de claim revalidar HUMAN, ventana (no plantilla), cliente no archivado/no fusionado, destinatario igual al aprobado si se pasó, archivo multimedia existente, aprobación de plantilla vigente (re-resolver `resolve_stored_template_retry`). Si falla: persistir FAILED con `delivery_error` claro y auditoría, sin llamada al proveedor. Los servicios de envío manual pasan `recipient=<wa_phone capturado bajo lock>` a `deliver_message`/`deliver_template_message`.
- Orden de locks permitido: Message → Conversation (el existente). No mantener locks durante el I/O externo. Documentar la ventana inevitable commit→I/O.
- Limitación conocida a documentar (no implementar recuperación nueva): un crash tras el commit del claim deja el mensaje en SENDING sin sweep de recuperación.

### Clasificación de errores (`send.py`)
- Pre-I/O local (sin `stored_path`, archivo inexistente/ilegible): `ValueError` ⇒ FAILED con error legible; nunca UNKNOWN.
- Proveedor (texto, multimedia y plantilla): `httpx.HTTPStatusError` o `ValueError` ⇒ FAILED; `httpx.HTTPError` (timeouts/transporte) ⇒ UNKNOWN; cualquier otra `Exception` ⇒ UNKNOWN. Aplicar también en `deliver_template_message`.
- Preservar attempt fencing, auditoría, estado persistido y la contención de errores post-commit.
- No tocar `NotificationOperation` ni `notify.py` (salvo reutilizar `notify.send_template` tal cual).

### Asistente
- `conversations.retry_message`: contexto y ejecución usan `retry_eligibility(consumer="assistant")`; plantilla ⇒ `template_requires_template_flow`; sin multimedia; conserva aprobaciones exactas, `ApprovalStaleError` → 409, replay con outcome, no consumo indebido, permisos, aislamiento.
- Preconditions de aprobación incluyen `delivery_attempts` (generación del intento) y digest SHA-256 de `recipient_phone` (nunca el teléfono en claro en el contexto de aprobación ni en argumentos del LLM); el `precondition_check` bajo lock rechaza si cambiaron.
- Handler: domain claim con `commit=False` → flush → `session.commit()` → `deliver_message(..., preclaimed_attempt=attempt, recipient=approved_phone, on_finalized=record_retry_outcome)`.
- Sin nuevas tools; catálogo MCP sin cambios.

### Frontend
- `web/src/types.ts`: `Message` gana campos aditivos `retry_eligible?`, `retry_reason?`, `retry_detail?`, `retry_next_step?`; `Conversation` gana `reply_window_expires_at?`.
- `web/src/api.ts`: parsear `detail` objeto `{code, message}` y string; error con `code` opcional.
- `ConversationThread.tsx`: mostrar "Reintentar entrega" solo si `retry_eligible`; si no y el mensaje es saliente con `delivery_status` `failed` o `unknown`, mostrar motivo y siguiente paso según `retry_reason`/`retry_next_step`: BOT ⇒ tomar control; CLOSED ⇒ reactivar atención; ventana ⇒ flujo de plantillas; archivado ⇒ desarchivar; plantilla ⇒ flujo de plantillas existente; destinatario cambiado/desconocido/fusión ⇒ nuevo envío; UNKNOWN ⇒ reconciliación; PENDING/SENDING ⇒ envío en curso; multimedia no disponible ⇒ adjuntar nuevamente. No mostrar errores internos del proveedor ni datos sensibles.
- Doble clic: ref + estado busy; operación pendiente; refrescar la conversación tras 409/422 (invalidar query); 502 con error genérico legible; UNKNOWN tratado como incierto; refresco al vencer `reply_window_expires_at` mientras el hilo está abierto; accesibilidad (`aria-disabled`, foco, `role="alert"`, teclado); responsive.
- Respetar `web/DESIGN_SYSTEM.md` (leer antes de tocar y actualizar la entrada del hilo); stories y tests actualizados.

### Consentimiento y opt_in
- `opt_in` del asistente = elegibilidad de tool en `project_config` (ya vigente). `Customer.consent_status` no es hoy compuerta de mensajería manual; F1 no inventa una regla nueva: preservar los mecanismos existentes y registrar como follow-up cualquier brecha detectada.

## Tasks

- T0 — S16 · Recuperación de contexto, verificación Git y worktree F1 sobre origin/main 806a06074 · inline · ba55b42d3
- T1 — S17, S18 · Diagnóstico del código integrado y matriz comparativa de 22 escenarios · explorer · b91276448
- T2 — S13, S17 · Propuesta de reglas centralizadas, contratos HTTP, UX e impacto en notificaciones · inline · b91276448
- T3 (U1) — S1–S3, S6, S23 · Dominio de elegibilidad `RetryEligibility` + unificación ventana · done · 918f275a6
- T4 (U2) — S20 · Migración 090 `recipient_phone` + modelo + persistencia en claims · done · 49479d04b
- T5 (U3) — S23 · Entrega, clasificación de resultados, revalidación en claim, idempotencia · done · c056d7248 (correcciones c87dcfb9f, f364113ec)
- T6 (U4) — S22, S23 · Flujo retry atómico, replay/outcome, panel routes, proyección de elegibilidad · done · 00f469be5 (correcciones ee8d61d1b, d2eba7b30, 627874827, 12646c6eb)
- T7 (U5) — S23 · Asistente y aprobaciones (plantillas bloqueadas, preconditions de intento/destinatario) · done · e19406584, 5f373e283, 64e170ffa (corrección c57873d18)
- T8 (U6) — S23, S11 · Frontend, estados, accesibilidad, stories, DESIGN_SYSTEM · done · 7163ab3c5
- T9 (U7) — S14, S23 · Verificación integral (quick, shape, full, frontend, diff-check), verificación independiente, RDD, cierre · done · 12646c6eb (ver L8)
- T10 — S9, S23 · Ronda acotada F1-bis: alternativa A de R4-002 (entrada única `deliver_retry_message`, un solo dueño del intento, advisory lock de `request_id`), autorización de replay, causas de auditoría locales, descripciones del asistente, idempotencia migración 090, matriz de interrupciones · done · d2eba7b30, 627874827, c57873d18, 12646c6eb

## Log

### L1 — Solicitud original del owner (inicio de F1)

> "Memoria guardada: obs 7559 (odd/asistente-consistencia-f1/handoff) con el handoff de F1; el estado de F2 ya quedó en obs 7527 (sección 11), obs 7525 (programa actualizado: F2 entregada, próxima F1), obs 7557 (handoffs A y B) y obs 7558 (resumen de sesión).
> Handoff — continuar en chat nuevo con F1
> 0. Recuperación obligatoria (Engram, proyecto lumat-agent)
> obs 7559 — este handoff (odd/asistente-consistencia-f1/handoff). Fuente principal.
> obs 7525 — programa "Consistencia operativa panel ↔ asistente": decisiones aprobadas F1–F7 + estado (F2 entregada). odd/asistente-consistencia-operativa/programa
> obs 7557 — handoffs de cierre F2 (A: automatizaciones-notificaciones · B: F1).
> obs 7527 — registro completo de F2 (sección 11: entrega, CI, merge, limpieza, riesgos).
> obs 7558 — resumen de sesión de la entrega.
> Ficha en main: odd/tasks/asistente-consistencia-f2.md (S1–S19, T0–T10, L1–L17) — reutilizar patrones ya establecidos.
> 1. Dónde estamos
> F2 cerrada, publicada y mergeada: PR #998 (https://github.com/Stefan-migo/lumat-agent/pull/998), merge commit 806a06074f9b7c823cf809a6e4a57333395e039d, origin/main = 806a06074.
> main contiene F2 + Automatizaciones F8 (PR #997). Árbol de main idéntico al head probado (c0cdf3a95). CI: test pass, panel pass; GitGuardian fail por falso positivo de credencial de test aceptado explícitamente por el owner (no es check requerido).
> Limpieza hecha: sin worktrees ni ramas de F2 (ni local ni remota); contenedor/red de test F2 eliminados. Worktrees ajenos intactos: lumat-agent-odd-automatizaciones-notificaciones, lumat-agent-odd-panel-respaldos-f2.
> main local NO actualizado: /home/stefan/repos/lumat-agent está en f6e90c5f1 (65 commits detrás) con modificaciones ajenas sin commitear (ClientFicha.tsx, ClientFicha.test.tsx, web/src/types.ts, .agents/skills/*, mcp.md, uv.lock, handoffs sin trackear) → no tocar.
> Sin despliegue a producción.
> Orden del programa: F2 → F1 → F3 → F4 → F5 → F6 → F7.
> 2. Objetivo de F1
> Homologar los reintentos de WhatsApp entre panel y asistente: misma política de reintento y elegibilidad en ambos consumidores, sobre la base integrada F2+F8.
> 3. Política F1 ya aprobada por el owner (obs 7525 — no re-decidir)
> Reintentos de texto y multimedia del panel exigen estado HUMAN + ventana 24h; preservar multimedia.
> El asistente solo texto.
> Revalidar elegibilidad, destinatario, permisos, estado y ventana inmediatamente antes de enviar.
> Mantener protección de duplicados y concurrencia.
> No reintentar entregas de resultado desconocido.
> No convertir automáticamente a plantilla; nunca reenviar una plantilla fallida como texto renderizado.
> Plantillas fallidas: solo por el flujo específico de plantillas aprobadas (validaciones propias + acción explícita del operador) o bloquear el retry genérico y ofrecer ese flujo.
> Fuera de ventana: impedir el retry ordinario y orientar a plantillas autorizado.
> No modificar políticas independientes de Automatizaciones sin decisión explícita.
> Reevaluar la política contra el código integrado (F2 aporta request_id/challenges, guardas de nuevo ciclo, clasificación de resultado desconocido, locks post-I/O en send.py; F8 aporta operaciones de notificación y auto-fallback).
> 4. Primeros pasos en el chat nuevo
> Recuperar memoria (arriba) y verificar Git real (git fetch solo si el owner lo autoriza; confirmar tip de origin/main).
> Explorar el código vigente de envío/reintento de WhatsApp en panel y asistente sobre 806a06074 (el diagnóstico F0/F1 está resumido en obs 7525; los paths concretos hay que mapearlos en el código actual). Exploración proporcional: si excede un batch acotado, delegar a un explorer.
> Antes de escribir código: presentar al owner la matriz operación / regla panel / regla asistente / regla dominio / impacto HTTP y UX (aprobación explícita obligatoria antes de restringir operaciones permitidas) y confirmar el comportamiento fuera de ventana y de plantillas fallidas.
> Abrir ficha ODD odd/tasks/asistente-consistencia-f1.md y worktree hermano ../lumat-agent-odd-<slug> en rama odd/<slug> solo con consentimiento explícito del owner por feature (rapso worktree create --yes es la consecuencia de esa aprobación, no un atajo).
> RDD activo (no desactivar). Gates según AGENTS.md: focalizados + quick por cambio, shape con la base correcta, full en los límites obligatorios, frontend (npm ci → npm run build → npm test) si toca web/, verificación visual si cambia UI, git diff --check, verificación independiente y revisión RDD aplicable. Si el runner oficial se bloquea solo por la copia local no versionada del archivo de entorno, usar la derivación equivalente con tests/_testdb.py (nunca leer ni copiar secretos).
> Sin migraciones ni dependencias nuevas sin autorización; sin producción ni envíos reales; sin tocar ramas/worktrees/contenedores ajenos.
> 5. Lecciones operativas de F2
> GitGuardian: escanea todos los commits de la PR y ancla el hallazgo al commit que introdujo el patrón; quitar el literal en un commit posterior no limpia el check (salvo reescritura de historial, que requiere autorización nueva). En tests: no declarar credenciales como default de parámetro password.
> RDD: copiar los collectBinding exactos del STATUS/archivo de sesión; el de correction-plan usa el schema gentle-ai.review-correction-plan/v1; candidatos acotados (~1.2k líneas / 7 archivos) pasan el presupuesto de contexto, los gigantes (10k+ líneas) no.
> Tests: una suite a la vez por worktree (cada worktree deriva su propia DB de test); contenedor por worktree y limpiarlo al cerrar.
> Publicación: verificar origin/main antes, esperar checks requeridos (test, panel), merge con merge commit sin --admin ni force push; merge ≠ despliegue.
> 6. Fuera de alcance (backlog)
> Postventa/garantías (obs 7533), scheduling.reschedule (obs 7534), hardening R2 de execution_context, observabilidad, nuevas tools/MCP, requisitos de automatizaciones-notificaciones, y F3–F7. Advisories informativos de F2 sin cambios (R4-002, A1, A2, challenge ante cambio de digest, body obsoleto en reapertura, newRequestId duplicado, rama request_id_reused muerta, deliver_all_pending con lock en I/O).
> Cerramos acá. Próximo chat: F1 desde este handoff.
>
> Iniciemos F1 — Homologación de reintentos de WhatsApp entre el panel y el asistente Lumat." (continúa con el prompt completo de F1; secciones 2–15 transcriptas en S1–S18)

### L2 — Hechos verificados en la recuperación (2026-12-22)

- `git rev-parse origin/main` = `806a06074f9b7c823cf809a6e4a57333395e039d` (merge PR #998, 2026-12-21 14:21:46 -0300). Contiene `odd/tasks/asistente-consistencia-f2.md` y `odd/tasks/automatizaciones-f8.md`.
- main local `/home/stefan/repos/lumat-agent` en `f6e90c5f1` con modificaciones ajenas sin commitear; no se tocó.
- Worktree creado con `rapso worktree create --yes asistente-consistencia-f1`: `/home/stefan/repos/lumat-agent-odd-asistente-consistencia-f1`, rama `odd/asistente-consistencia-f1`, HEAD `806a06074`.
- `graphify-out/` copiado por rapso desde la sesión previa (grafo del 2026-12-15, previo a F2/F8); se lanzó `graphify . --update` en el worktree.
- Worktrees ajenos presentes: `lumat-agent-odd-automatizaciones-notificaciones`, `lumat-agent-odd-panel-respaldos-f2`. No se tocaron.

### L3 — Diagnóstico T1 ejecutado (2026-12-22, read-only + reproducciones aisladas)

Evidencia principal (base 806a06074):
- Dominio: `app/services/conversations.py:782-803` (`RetryPolicy`, `PANEL_RETRY_POLICY` solo FAILED; `ASSISTANT_RETRY_POLICY` HUMAN+ventana+texto), `:1027-1109` (`_retry_operator_message`), `:357-407` (`reply_window`), `:459-481` (`reply_window_rejection`/`reply_eligibility_detail`), `:972-1024` (ventana duplicada inline en media), `:547-590` (`resolve_stored_template_retry` falla cerrado).
- Envío: `app/services/send.py:152-340` (`deliver_message`; claim SENDING+attempt antes de I/O, fencing, UNKNOWN por transporte/inesperado, recálculo F2 bajo lock Customer), `:373-487` (`deliver_template_message`: todo `Exception` → FAILED), `:73-85` (`upload_media`: archivo faltante → FileNotFoundError → UNKNOWN), `:509-571` (sweep legacy `deliver_outbound` sin claim/estado/ventana).
- Panel: `app/panel/api/routes/conversations.py:318-401` (send, media, template, retry); media devuelve 200 aunque FAILED (:387-392).
- Asistente: `app/chat/assistant/tools/registry.py:4412-4430` (tools), `:2418-2445` (contexto/preconditions/recipient), `:2862-2915` (handler), `:4878-4964` (replay con outcome grabado); `approval.py:308-367`, `app/services/agent_chat.py:1106-1230`, `routes/chat.py:525-553`.
- Automatizaciones: `app/services/notifications.py:587-771` (claim/sweep/backoff/unknown), `routes/notifications.py:250-281` (retry admin), `notify.py:333-445` (emergencia/fallback). Independiente; solo comparte constantes/`send_text` de send.py.
- UI: `web/src/components/pages/ConversationThread.tsx:454-473` (botón reintentar en todo `failed`, sin mirar estado/ventana/tipo), `web/src/api.ts:242`, `web/src/types.ts:453,531-532`.

Reproducciones aisladas (sin tocar código de producción):
- `PYTHON=/home/stefan/repos/lumat-agent/.venv/bin/python bash scripts/test.sh focused tests/unit/test_assistant_messaging_policy.py` → 19 passed.
- Snippet Python contra `retry_policy_rejection` (sin DB): `ASSISTANT_RETRY_POLICY` devuelve None para fila con `payload.template` (msg_type TEXT) → fuga de plantilla en el asistente CONFIRMADA; `PANEL_RETRY_POLICY` devuelve None para BOT + sin ventana + IMAGE → brecha panel CONFIRMADA; `reply_window_rejection` rechaza exactamente a las 24h.
- NO ejecutadas aún (bloqueo de entorno: el worktree no tiene `.venv` propio ni el archivo de entorno local no versionado; no se leen ni copian secretos): pruebas con PostgreSQL real (concurrencia dos operadores, race de auditoría, TOCTOU ventana/estado en claim, plantilla timeout→FAILED, media faltante→UNKNOWN). Quedan como hipótesis a reproducir en la implementación (RED).

Hallazgos confirmados (detalle en la entrega de la etapa): (1) panel permite retry en BOT/CLOSED/fuera de ventana y multimedia en esos estados; (2) panel no revalida destinatario aprobado (recipient=None → teléfono actual); (3) asistente puede reintentar plantilla almacenada pese a `text_only`; (4) `deliver_template_message` clasifica todo error como FAILED (pierde UNKNOWN); (5) ni panel ni asistente revalidan HUMAN/ventana en el último paso seguro (claim); (6) media faltante o error inesperado previo al I/O se clasifica UNKNOWN; (7) panel replay devuelve fila viva; (8) media send duplica la regla 24h inline; (9) media route 200 vs 502; (10) docstring falso "reopens the window" en routes:324.

Estado: T1 y T2 cerrados en diagnóstico; T3–T7 pendientes de aprobación explícita del owner.

### L4 — Aprobación del owner: D1–D4 y autorización de implementación (2026-12-22)

Decisión del owner (textual):

> "Apruebo el diagnóstico inicial y autorizo comenzar la implementación funcional con las decisiones D1–D4 detalladas a continuación."
>
> "D1 — Plantillas fallidas: APRUEBO LA OPCIÓN B. Separar explícitamente el reintento ordinario del flujo de envío de plantillas aprobadas. (…) Bloquear el reintento genérico de plantillas. Devolver un código de dominio específico: template_requires_template_flow. Orientar al operador hacia el flujo existente de plantillas aprobadas. Reutilizar el endpoint y componentes específicos existentes cuando resuelvan correctamente el caso. No crear un endpoint adicional si no es necesario. (…) No habilitar reintentos de plantillas en el asistente."
>
> "D2 — Persistencia del destinatario original: APRUEBO LA OPCIÓN B. Autorizo específicamente una migración de base de datos para conservar el destinatario original de los mensajes salientes cuando corresponda. Nombre propuesto: recipient_phone. (…) Campo nullable para compatibilidad histórica. Migración aditiva y compatible con despliegues progresivos. (…) No rellenar registros históricos con el teléfono actual. (…) Coordinar la numeración de la migración con las referencias locales disponibles de automatizaciones-notificaciones y otras iniciativas concurrentes. (…) Destinatario original conocido y coincidente con el actual: permitir continuar. Destinatario modificado: bloquear con recipient_changed. Destinatario original desconocido: bloquear con original_recipient_unknown. (…) No exponer recipient_phone en respuestas públicas, auditorías, logs o argumentos del LLM si no es necesario."
>
> "D3 — Clientes archivados: NO apruebo mantener habilitados los reintentos manuales sobre clientes archivados. (…) Bloquear reintentos desde el panel. Bloquear reintentos desde el asistente. Utilizar customer_archived como motivo de dominio, reutilizando el contrato de F2 cuando corresponda. (…) Exigir desarchivo explícito antes de volver a evaluar la elegibilidad. Nunca desarchivar automáticamente como efecto secundario de un reintento. (…) No bloquear automáticamente los reintentos por el solo hecho de que el ciclo comercial esté finalizado, salvo que otra regla vigente lo requiera."
>
> "D4 — Contrato HTTP de multimedia: APRUEBO alinear los fallos de entrega multimedia con el comportamiento de mensajería de texto y reintentos. (…) 200: operación aceptada; 409: conflicto con el estado actual, operación en curso, replay incompatible, cliente archivado u otra condición de conflicto; 422: operación no elegible o regla de negocio incumplida; 502: fallo confirmado de comunicación o rechazo del proveedor; UNKNOWN: resultado de entrega explícitamente desconocido, diferenciado de un fallo confirmado y sin reintento automático. (…) Utilizar reason estructurado y detail legible cuando sea compatible con los patrones existentes. (…) Actualizar conjuntamente los consumidores frontend, tipos, pruebas y documentación correspondientes."
>
> "Unidades: U1 Dominio de elegibilidad y ventana; U2 Migración y persistencia del destinatario original; U3 Entrega, clasificación de resultados e idempotencia; U4 Contratos y endpoints del panel; U5 Asistente y aprobaciones; U6 Frontend, UX y accesibilidad; U7 Verificación integral, revisión y cierre técnico."
>
> "Verificación obligatoria: (…) PostgreSQL real en un entorno local aislado del worktree de F1. Preparar un mecanismo seguro de configuración de pruebas similar al utilizado en F2, sin copiar secretos ni archivos de producción. (…) La migración y app/models.py hacen obligatoria la evaluación de forma y la suite completa. Si el runner oficial queda bloqueado exclusivamente por infra/.env, se permite la ejecución equivalente documentada en F2 mediante tests/_testdb.py y pytest completo sobre PostgreSQL aislado. No excluir pruebas para obtener resultados verdes."
>
> "Autorizo: Implementación funcional completa de F1. Modificaciones necesarias de backend y frontend. Migración aditiva específica de recipient_phone. Pruebas locales aisladas. Verificación visual local. Correcciones dentro del alcance aprobado. Commits locales convencionales. Actualización de la ficha ODD y Engram. Verificación independiente. Revisiones RDD sujetas al consentimiento nativo. No autorizo: Push. Creación de PR. Merge hacia main. Fetch ni operaciones remotas. Acceso a producción. Aplicación de migraciones fuera del entorno local aislado. Modificación de datos históricos. Migraciones adicionales. Dependencias nuevas sin aprobación. Envíos reales. Reescritura de historial. Eliminación de worktrees. Intervención en otras iniciativas. Desactivación de RDD. Inicio de F3, F4, F5, F6 o F7."

Hechos operativos de la sesión: worktree sin recrear; HEAD previo `b91276448`; `.venv` enlazado al venv local y contenedor PostgreSQL aislado `lumat-test-lumat-agent-odd-asistente-consistencia-f1-db-test-1` en puerto derivado 5520 (credenciales efímeras generadas para el test, sin leer ni copiar archivos de entorno; se limpia al cerrar). Numeración de migración: 087–088 usadas por automatizaciones-notificaciones y 089 por panel-respaldos-f2 ⇒ F1 usa **090**.

### L5 — Implementación U1–U6 y evidencia (2026-12-22)

Commits (rama `odd/asistente-consistencia-f1` sobre `806a06074`):
- `ba55b42d3` docs(odd): ficha F1; `b91276448` docs(odd): evidencia diagnóstico; `5d547a7f6` docs(odd): D1–D4 y contrato técnico.
- `49479d04b` **U2** feat(messaging): migración 090 `recipient_phone VARCHAR(20)` nullable sin backfill ni índice; modelo; persistencia en claims de `deliver_message`, `deliver_template_message` y `deliver_outbound` solo si NULL; nunca sobrescribe ni se expone. Tests: `tests/integration/test_recipient_phone_f1.py` (9) + `test_migrations.py` actualizado.
- `c056d7248` **U3** feat(messaging): `_revalidate_claim` bajo locks Message→Conversation (HUMAN, ventana canónica, cliente no archivado/no fusionado, destinatario aprobado, archivo multimedia existente/legible, aprobación de plantilla vigente); `preclaimed_attempt` (salta claim, exige recipient, verifica SENDING+attempt, fencing) y `on_finalized` en `deliver_message`/`deliver_template_message`; clasificación: pre-I/O local ⇒ FAILED; proveedor HTTPStatusError/ValueError ⇒ FAILED, HTTPError/otro ⇒ UNKNOWN (también plantillas, reutilizando `_finalize_delivery`). Tests: `tests/integration/test_send_delivery_f1.py` (19); regresión 105+54 verdes.
- `918f275a6` **U1** feat(messaging): `RetryEligibility`, constantes `RETRY_REASON_DETAILS`/`RETRY_REASON_NEXT_STEP`/`RETRY_REASON_HTTP_STATUS`, `retry_http_status`, `is_template_message`, `retry_eligibility` (precedencia 1–13), `retry_eligibility_for_message` (cliente, inbound, archivo real); ventana inline de media reemplazada por `reply_window_rejection`. Tests: `tests/unit/test_retry_eligibility_f1.py` (43), unit completo 3275 passed.
- `7163ab3c5` **U6** feat(panel): `types.ts`/`api.ts` (detail objeto/string, `ApiError.code`, `apiErrorMessage`), `ConversationThread` guiado por proyección (estados bloqueados, plantilla→flujo aprobado, doble clic con ref, refresco 409/422, 502 genérico, vencimiento de ventana con refetch, a11y), stories/estados y `DESIGN_SYSTEM.md`. Evidencia: `npm run build` OK; ConversationThread (4 archivos) 103 passed; `npm test` completo 1802 passed / 1 failed intermitente ajeno `AgentChat.test.tsx` (pasa aislado).
- `00f469be5` **U4** feat(messaging): `claim_operator_retry` (claim atómico SENDING+attempt+audit bajo Message→Conversation), dedupe global de `request_id` (`request_id_reused`), replay con outcome grabado (`retry_outcome_unavailable` si falta), `expected_status_mismatch`, `RetryRejectedError`, `record_retry_outcome`/`recorded_retry_outcome`/`message_write_projection`/`delivery_outcome_http_error`; rutas panel con error estructurado `{code,message}` y mapeo 200/409/422/502 en send/media/template/retry; replay fusiona outcome grabado sobre fila viva; proyección `retry_*` por mensaje + `reply_window_expires_at`; envíos manuales pasan recipient capturado bajo lock; docstring corregido; handler asistente adaptado. Tests: `test_retry_flow_f1.py` (14, concurrencia determinista con eventos), `test_panel_retry_f1.py` (21); regresión 225 verdes; corregidos `test_api_conversation_media_send.py` (D4 502) y `test_realtime_writers.py`.
- `e19406584` **U5** feat(assistant): contexto/preconditions con `delivery_attempts` y `recipient_phone_sha256` (digest, nunca teléfono claro); `ToolValidationError.code`; plantilla rechazada con `template_requires_template_flow`; rechazos stale de intento/destinatario/estado/ventana/archivo. Tests nuevos/actualizados en `test_assistant_messaging_db.py`, `test_api_assistant_messaging_hardening.py`, `test_assistant_messaging_hardening.py`; regresión 356 verdes.
- `5f373e283` y `64e170ffa`: proyección `conversations.failed_messages` migrada a `retry_eligibility(consumer="assistant")` (consistencia con dominio) y fixtures de lecturas/evidence-budget actualizados.

Estado de gates al cerrar esta entrada: `quick` exit 0; `shape origin/main` exit 3 (app/models.py, app/panel/api/serializers.py, db/migrations/090… ⇒ full obligatoria). Primera corrida de suite completa abortada por timeout de 120 s en `tests/functional/test_seed_dev.py:42` (subprocess de seed); en investigación/reproducción. Resto de resultados finales en L6.

### L6 — Verificación, revisión nativa RDD y estado final (2026-12-23)

**Gates (evidencia real)**:
- `bash scripts/test.sh quick`: exit 0 (pre y post correcciones, HEAD `ee8d61d1b`).
- `bash scripts/test.sh shape origin/main`: exit 3 (surfaces: app/models.py, app/panel/api/serializers.py, db/migrations/090_message_recipient_phone.sql).
- Suite backend completa (PostgreSQL aislado puerto 5520, contenedor efímero propio): primera corrida abortada por timeout de 120 s en `test_seed_dev` (transitorio; `tests/functional` completo después 754 passed en 8:51); corrida completa pre-corrección (HEAD `64e170ffa`) exit 0 (6781 tests); corrida completa post-corrección (HEAD `f364113ec`) exit 0 (~21 min, log `/tmp/f1-full-suite3.log`). HEAD final `ee8d61d1b` (fix replay R4-001) verificado con quick exit 0 + 36 tests focalizados (test_panel_retry_f1 + test_retry_flow_f1).
- Frontend (`web/`): `npm ci` exit 0, `npm run build` (tsc -b + vite) exit 0, `npm test` 131 archivos / 1803 tests passed exit 0 (log `/tmp/f1-frontend-gates.log`). Un `npm test` intermedio tuvo 1 fallo intermitente ajeno (`AgentChat.test.tsx`, timeout 500 ms) que pasó aislado y en la corrida final completa.
- `git diff --check`: limpio.

**Verificación independiente (`gentle-ai-verify`)**: PASS en riesgos 1–8 (migración 090/privacidad; precedencia dominio; claim atómico/idempotencia; revalidación en claim y clasificación; contrato HTTP panel; asistente; notificaciones sin cambios; evidencia de concurrencia con `threading.Event`). Advisories: (a) `request_id_reused` es secuencial; dos claims simultáneos de mensajes distintos con mismo `request_id` pueden pasar el escaneo (no hay unique en auditoría; requiere migración o lock asesor); (b) descripciones de tools `conversations.reply/retry_message` (registry ~4374/4411) aún no reflejan reglas nuevas; (c) test extra de idempotencia de migración 090 sugerido (aplicar 090 dos veces); (d) recomendó commitear el test de idempotencia en test_recipient_phone_f1 (no aplicado).

**RDD (modo on, consentimiento nativo)**:
- Assess rango completo (`806a06074..65de001b6`): high, reviewDue true. START rechazado con `lens_context_budget_exceeded` (34 archivos / 6988 líneas; sin autoridad creada). Se dividió en slices por unidad.
- **Slice A (U2+U3+U1, `5d547a7f6..918f275a6`) lineage `review-560707629011ad8d`**: 3 lenses + refuter encontraron 2 findings CRITICAL: R3-001 (media con `meta_media_id` cacheado y archivo local ausente rechazada en claim y ejecución) y R4-001 (`httpx.ConnectError/ConnectTimeout/PoolTimeout/ProxyError/UnsupportedProtocol` clasificados UNKNOWN; regresión para plantillas). Corrección aplicada en worktree temporal y commiteada en rama: `c87dcfb9f` (persistencia/uso de media cacheado; clasificador `_transport_delivery_status`; tests nuevos en `test_send_delivery_f1.py`; fixtures UNKNOWN cambiadas a timeouts ambiguos en `f364113ec`). Validator targetizado APROBÓ (advisory R4-002: `_reject_claim_delivery` audita cause "Meta rejected delivery" también para rechazos locales pre-proveedor). Autoridad reconocida y quemada (approved).
- **Slice C (U4, `7163ab3c5..00f469be5`) lineage `review-fa4b24edc7f37ffb`**: 3 lenses + refuter; estado `correction_required` con 2 findings CRITICAL: R4-001 (replay de panel sobrescribía campos inmutables con la proyección de 10 campos truncada a 120/200 chars → texto corrupto) — **corregido en rama en `ee8d61d1b`** (merge preserva campos completos del mensaje; overlay solo de delivery_status/attempts/timestamps; delivery_error completo si mismo intento; test `test_replay_keeps_full_message_text_for_long_messages`); R4-002 (claim de retry commitea SENDING antes de `deliver_message`; si el proceso muere en esa ventana la fila queda SENDING sin outcome y sin recuperación; baseline mantenía FAILED hasta el claim de delivery y permitía nuevo request_id) — **NO corregido**: exige rediseño del claim (mover dedupe/auditoría/claim a la transacción de claim de `deliver_message`) o un mecanismo de lease/recuperación de SENDING, que el owner condicionó a autorización explícita. Línea no aprobada; autoridad no quemada.
- Slices restantes (U6 web `918f275a6..7163ab3c5`, U5 asistente `00f469be5..64e170ffa` + docs) no revisadas nativamente aún.

**Cierre operativo**: worktrees temporales de revisión `/tmp/f1-rv-sliceA` y `/tmp/f1-rv-sliceC` eliminados; contenedor/red de test aislados `lumat-test-lumat-agent-odd-asistente-consistencia-f1` eliminados; worktrees ajenos intactos; sin push/PR/merge/remoto; sin producción ni envíos reales. Veredicto: **PARTIAL** (implementación y gates verdes; revisiones RDD por unidad pendientes/slice C con R4-002 abierto que requiere decisión del owner; advisories de verificación independiente).

### L7 — Ronda acotada F1-bis: aprobación del owner y alcance (2026-12-23)

El owner aprobó la alternativa A para R4-002 de Slice C (`review-fa4b24edc7f37ffb`), el advisory lock transaccional de `request_id`, la centralización del mecanismo de entrega y las correcciones restantes autorizadas. Sin push/PR/merge/remoto; sin migraciones adicionales; sin leases ni sweeps nuevos.

Decisiones de diseño aprobadas para T10:
- Entrada única `send.deliver_retry_message` (claim + dedupe + autorización + elegibilidad + incremento de generación + captura de destinatario + auditoría `message.retry_requested` en una sola transacción; I/O y finalización con fencing después; `message.retry_outcome` en la transacción de finalización). Se eliminan `claim_operator_retry`, `RetryClaimResult` y `preclaimed_attempt`.
- Ámbito de idempotencia del reintento: `(actor, operación de reintento, request_id)`. Advisory lock `pg_advisory_xact_lock(hashtext('message-retry:<actor_id>:<request_id>'))` adquirido antes de cualquier lock de fila (orden Advisory → Message → Conversation), liberado al commitear el claim, nunca durante el I/O.
- Replay: verifica autorización vigente (usuario activo con rol admin/operador; vínculo mensaje→conversación) antes de devolver el outcome grabado; no reenvía, no audita, no reevalúa elegibilidad temporal. Elegibilidad solo aplica a un intento nuevo.
- D2 en reintento: `recipient_phone` nunca se backfillea ni se sobrescribe en un reintento; `original_recipient_unknown` rechaza antes del claim.
- Auditoría local: `_reject_claim_delivery` y el fallo pre-envío de multimedia registran causa local (`local precondition: ...`, `Meta transport failed before delivery`) en vez de "Meta rejected delivery"; el rechazo explícito del proveedor conserva "Meta rejected delivery".
- Descripciones de tools del asistente (`conversations.retry_message` y `conversations.reply` cuando corresponda) actualizadas al contrato F1 sin cambiar esquemas, permisos, aprobaciones, opt-in ni L8.
- Test de idempotencia de la migración 090 (aplicar dos veces) y verificación de colisiones de numeración con `odd/automatizaciones-notificaciones` (087, 088) y `odd/panel-respaldos-f2` (089): 090 no colisiona.
- Limitación residual preexistente (SENDING sin recuperación tras el claim) documentada como iniciativa separada "Recuperación y reconciliación de mensajes PENDING/SENDING interrumpidos"; no se implementa.

### L8 — Cierre técnico F1: R4-002 resuelto, RDD completo y gates finales (2026-12-23)

**Commits de la ronda (sobre `d8c1c4100`, rama `odd/asistente-consistencia-f1`)**:
- `d2eba7b30` fix(messaging): claim de reintento dentro de la transacción de entrega + advisory lock `request_id` (alternativa A de R4-002), autorización de replay, ámbito de idempotencia `(actor, reintento, request_id)`, causas de auditoría locales, descripciones de tools, idempotencia 090.
- `627874827` fix(messaging): el claim corre en la sesión del llamador cuando se pasa (corrección de R3-001/R4-001 del refuter de Slice C).
- `d8c1c4100` docs(odd): alcance de la corrección y ficha de la iniciativa de mensajes interrumpidos.
- `c57873d18` fix(assistant): `conversations.failed_messages` evalúa elegibilidad con `retry_eligibility_for_message` (corrección de R3-001 de U5).
- `12646c6eb` fix(messaging): una finalización tardía (fencing) no atribuye el outcome de un intento posterior al `request_id` viejo; el atajo de replay del asistente revalida `active`.

**Gates finales (candidato `12646c6eb`)**:
- `bash scripts/test.sh quick`: exit 0.
- `bash scripts/test.sh shape origin/main`: exit 3 (surfaces: `app/models.py`, `app/panel/api/serializers.py`, `db/migrations/090_message_recipient_phone.sql`) ⇒ suite completa obligatoria.
- Suite backend completa (PostgreSQL aislado puerto 5520, contenedor efímero propio; `pytest tests/ -q`, log `/tmp/f1-full-suite6.log`): exit 0, 6819 recolectadas / 6819 passed, 0 failed, 0 skipped, 3 warnings (pydantic non-serializable default, coroutine `_publish_all` no awaited, fastembed pooling), duración 25m58s.
- Frontend (`web/`, árbol sin cambios desde `7163ab3c5`): `npm run build` exit 0; `npm test` 131 archivos / 1803 passed exit 0 (un primer intento tuvo el flake preexistente `AgentChat.test.tsx`, que pasó aislado 100/100 y en la corrida completa).
- `git diff --check`: limpio.

**RDD (modo on)**:
- Slice C original `review-fa4b24edc7f37ffb` (`correction_required`) → `review.recover` con disposición `scope_changed` (actor `owner`), sucesor `review-7efd4c90f5c7e4c9`; el rango completo 7163ab3c5..HEAD excedió `lens_context_budget`, se revisó el commit de corrección `b782cc817..627874827` en `review-da4b2f417218dbdd` (3 lentes + refuter + validador targetizado): refuter halló R3-001/R4-001 (el wrapper legacy ignoraba la sesión del llamador) → corregido en `627874827` → validador APROBÓ → autoridad quemada.
- U6 (frontend, `918f275a6..7163ab3c5`) en `review-c6420ca5b37a434b`: 3 lentes + refuter → APROBADA y quemada; 1 CRITICAL refutada y 6 advisories informativas (R2-001…R2-004, R3-002, R3-003).
- U5 (asistente, `00f469be5..64e170ffa`) en `review-61a1faf5060def19`: 3 lentes + refuter → R3-001 BLOCKER (`_failed_messages` con la firma equivocada) → corregido en `aea104fa5` (cherry-pick `c57873d18`) → validador APROBÓ → autoridad quemada; 2 advisories informativas (R1-001, R4-001).
- Fix posterior `12646c6eb`: `assess` riesgo medio, `reviewDue=false` (bajo presupuesto), sin revisión nueva obligatoria; verificación independiente re-ejecutada PASS.

**Verificación independiente (`gentle-ai-verify`)**: primera pasada FAIL por un defecto bloqueante introducido en la ronda (una finalización tardía con fencing invocaba el callback de outcome con la fila del intento posterior y escribía `message.retry_outcome` para el `request_id` viejo); corregido en `12646c6eb` con guarda de generación (`_record_retry_outcome_if_current`) y regresión en `test_retry_interruption_f1.py`; segunda pasada PASS (riesgos 1–6, sin bloqueantes).

**Riesgos residuales**: limitación preexistente de `PENDING/SENDING` sin recuperación (documentada en `odd/tasks/recuperacion-mensajes-interrumpidos.md`, Engram obs 7567, no implementada); advisories informativas de U6/U5 (copy de 502 en `mutate` genérico, `retryPendingId` único vs Set de in-flight, acoplamiento de substring en `retryNextStep`, `ApiError.code` sin uso, timer de ventana que no se reprograma, digest SHA-256 sin sal del teléfono en precondiciones, compatibilidad de esquema de aprobaciones pendientes).

**Migraciones**: 090 no colisiona con otras iniciativas locales (`odd/automatizaciones-notificaciones` usa 087/088; `odd/panel-respaldos-f2` usa 089); test de idempotencia en `tests/integration/test_recipient_phone_f1.py`.

**Cierre operativo**: worktrees temporales `/tmp/f1-rv-u5` y `/tmp/f1-rv-u6` eliminados; contenedor de test aislado eliminado; worktrees ajenos y main local intactos; sin push/PR/merge/remoto. Veredicto: **READY FOR DELIVERY** (publicación pendiente de decisión del owner).
