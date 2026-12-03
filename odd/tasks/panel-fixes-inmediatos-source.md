# LUMAT: hallazgos y fixes

Documento de traspaso para el equipo implementador

Fecha: 3 de diciembre de 2026. Base analizada: c32b9e2e8.

Corregir los problemas de interacción y presentación descritos, conservando los flujos que ya funcionan. Separar los cambios de dominio y las decisiones pendientes de las correcciones de interfaz.

Alcance de la evidencia: Lectura estática del repositorio. No se ejecutaron pruebas, revisión visual, consultas de base de datos ni accesos a producción. Una causa comprobada en código no equivale a reproducir el incidente en producción.

| ID | Hallazgo o mejora | Clasificación |
| --- | --- | --- |
| F01 | Cierres de visitas vencidas permanecen visibles | Cambio de UX |
| F02 | Aviso fijo del calendario | Bug de presentación |
| F03 | Datos capturados sin estructura | Mejora compartida |
| F04 | Estados automáticos de clientes y casos | Cambio de dominio |
| F05 | Equipos duplicados por conversación | Modelo e interfaz |
| F06 | Memoria ilegible y procedencia confusa | Presentación y semántica |
| F07 | Responsable y monto editables en tarjeta | Mejora de interacción |
| F08 | Historial de visitas sin paginación | Orden y escala |
| F09 | Historial de conversaciones y vista previa | Orden y navegación |
| F10 | Automatizaciones: controles y operación | UX y diagnóstico |
| F11 | Ventana de WhatsApp y motivo de bloqueo | Política y mensajes |
| F12 | Pestaña inicial de notificaciones | Bug de interacción |
| F13 | Experiencia mobile de notificaciones | Consistencia de UX |
| F14 | Preferencias de notificaciones internas | Nueva funcionalidad |

Límite: Las prioridades y soluciones propuestas no autorizan migraciones, limpieza destructiva, cambios de reglas de negocio ni operaciones en producción.

## Agenda y detalle de visita

### F01. Retirar los cierres exitosos de visitas vencidas

Problema: Tras cerrar visitas, queda una fila "Cierre registrado" y el bloque continúa ocupando espacio.

Causa comprobada: OverdueVisitsPanel conserva resultados exitosos en displayedResults y se muestra si hay citas o resultados retenidos. Agenda ya refresca la lista. Las pruebas y el contrato de diseño actual respaldan esta UX anterior.

Evidencia: web/src/components/shared/OverdueVisitsPanel.tsx:32

Fix: Retirar la visita tras confirmación del servidor y anunciar el éxito de forma transitoria. Conservar pendientes y errores reintentables. Ocultar el bloque si no queda trabajo. Separar cierre exitoso de fallo posterior de refresco; no invitar a cerrar dos veces.

Aceptación: Éxito total: bloque desaparece. Éxito parcial: solo quedan fallos/pendientes. Si el refresco falla después de guardar, el mensaje debe explicar ese resultado sin declarar que falló el cierre. Actualizar pruebas y DESIGN_SYSTEM.md.

Recomendación: Mantener la banda destacada para trabajo pendiente y consultar cierres en el historial. Una pestaña adicional requiere decisión de producto; no es necesaria para este fix.

### F02. Eliminar el aviso engañoso del calendario

Causa comprobada: "Estado del calendario no disponible" se renderiza incondicionalmente. El detalle de cita no recibe el estado de sincronización. No demuestra caída de proveedor ni pérdida de la reserva.

Evidencia: web/src/components/pages/AppointmentDetail.tsx:260

Fix: El proveedor actual genera un archivo ICS; no representa sincronización activa con Google u Outlook. Quitar el aviso fijo o exponer el estado real de generación: no generado, generado, error. No ejecutar una sincronización para consultar el estado.

Aceptación: No aparece una advertencia sin una causa real. La reserva y su fecha permanecen intactas. Si se muestra estado, debe provenir de datos reales y describir ICS sin prometer entrega a calendarios externos.

## Información estructurada y edición directa

### F03. Estructurar "Datos capturados" en todas las tarjetas

Causa comprobada: El resumen separa Motivo, Datos capturados, Clasificación y Siguiente paso, pero presenta el contenido de cada bloque como texto único. Esto afecta visita y caso activo.

Evidencia: web/src/components/shared/ConversationSummary.tsx:8

Fix: Crear una presentación compartida con una etiqueta y un valor por fila; preferir datos estructurados originales. Orden recomendado: nombre, correo, teléfono, comuna, dirección, equipo y descripción del problema. Omitir o marcar explícitamente los campos ausentes según el patrón existente.

Ejemplo de presentación:

```text
Nombre: nombre del cliente
Correo: correo del cliente
Comuna: comuna registrada
Dirección: dirección registrada
```

Compatibilidad: Conservar la diferencia entre datos capturados en esa conversación y ficha actual. Para resúmenes antiguos, reconocer etiquetas de forma conservadora y mantener el texto no interpretable. No dividir por comas: direcciones y descripciones las contienen.

Aceptación: Mismo formato en todas las tarjetas consumidoras. Direcciones con comas, valores multilínea y resúmenes antiguos no pierden contenido. Revisión mobile sin desbordamiento.

### F07. Editar responsable y monto desde la tarjeta del caso

Situación comprobada: La edición existe en menús y el backend admite actualizaciones parciales. La tarjeta muestra los valores como texto estático.

Evidencia: app/panel/api/routes/cases.py:98

Fix: Agregar selector de responsable y edición de monto con guardar/cancelar, espera y error por campo. Reutilizar los handlers actuales y conservar el menú como acceso alternativo.

Aceptación: Enviar solo el campo editado. Un campo omitido conserva su valor; null lo limpia. No sobrescribir estado ni responsable con datos viejos. Validar monto y conservar auditoría.

## F04. Flujo automático de clientes y casos

Diagnóstico: La progresión no está integrada con reserva, cancelación y cierre. No se resuelve cambiando únicamente las pestañas del frontend.

Cliente hoy: Estados del cliente: nuevo, contactado, pendiente, agendado, en_evaluacion, finalizado, cancelado y postventa. Existe un mapa de transiciones y setter auditado. La creación inicial y el reinicio del ciclo terminado ante un nuevo mensaje son automáticos; los cambios del panel son manuales.

Evidencia: app/services/customers.py:43

Caso hoy: Los casos ya reciben clasificación automática y escalamiento por derivación o emergencia. Su estado es texto, sin un mapa central equivalente de transiciones. No confundir caso, cliente y visita.

Evidencia: app/services/cases.py:71

| Evento confirmado | Transición candidata o límite |
| --- | --- |
| Primer mensaje entrante | Cliente nuevo; ya existe. |
| Primera respuesta enviada | Cliente contactado; definir confirmación de envío. |
| Derivación humana | Caso escalado; definir efecto en el cliente. |
| Visita reservada | Cliente agendado, considerando otros casos abiertos. |
| Inicio real de evaluación | En evaluación; exige evento verificable. |
| Trabajo terminado | Cerrar el caso; finalizar cliente solo si corresponde. |
| Visita cancelada o no asistida | Cambiar la visita; no cancelar todo el cliente. |

Decisiones previas: La tabla es una propuesta para aprobación. Definir pendiente frente a en evaluación, estados con varios casos simultáneos, prioridad del cambio manual, fin de atención y comienzo de postventa. No eliminar estados ni reescribir datos históricos dentro de una tarea visual.

Fix de arquitectura: Aplicar reglas deterministas sobre hechos de negocio confirmados, reutilizando los servicios auditados y eventos actuales. No depender de una reinterpretación libre del historial por un modelo.

Aceptación: Probar reintentos, eventos repetidos o fuera de orden, varios casos, cancelación con otra reserva vigente, cambios manuales y nuevo contacto después del cierre. Preservar el historial.

## Equipos y memoria del cliente

### F05. Separar equipo físico de menciones en conversaciones

Causa comprobada: La promoción de equipos busca por source_conversation_id. Si cambia la conversación crea otra fila; dentro de la misma conversación reutiliza una sola. La identidad es la conversación, no el aparato físico.

Evidencia: app/services/customers.py:578

Fix: Distinguir equipo físico e información aportada sobre él. Vincular con un equipo existente cuando haya identificación suficiente. Una mención genérica no debe confirmar un aparato nuevo. Permitir que el técnico precise ubicación, identificación, marca y modelo.

Salvaguardas: No fusionar por categoría o modelo: pueden existir equipos iguales. No imponer un máximo arbitrario. No borrar duplicados históricos automáticamente. La limpieza exige revisión, trazabilidad y autorización separadas.

Aceptación: Mismo equipo en varias conversaciones no se duplica; dos aparatos iguales siguen siendo distinguibles; una conversación puede referir más de un aparato. UI con cantidad, vista compacta y acceso paginado o expandible a todos. Probar 20 o más registros.

### F06. Hacer legible la memoria y corregir su procedencia

Causa comprobada: La memoria incluye contexto reciente, memos de cierre y otros registros. La tarjeta muestra un memo completo en negrita y puede etiquetarlo con la última conversación aunque abarque varias.

Evidencia: web/src/components/domain/ClientMemories.tsx:48

Fix: Separar resumen del cliente, observaciones y entradas históricas fechadas. Mantener párrafos y límites entre entradas. Mostrar un extracto y "Ver historial de memoria". Identificar la fuente solo cuando sea real.

Aceptación: No perder contenido ni cambiar la memoria que consume el chatbot. Si solo hay contexto reciente, etiquetarlo como tal. Markdown seguro es opcional; convertir la persistencia en archivos no es necesario.

## Historiales en la ficha del cliente

### F08. Paginar visitas y mostrar las recientes primero

Causa comprobada: El servicio carga todas las visitas en orden ascendente y el frontend mantiene ese orden. La lista crece sin límite visible.

Evidencia: app/services/customers.py:767

Fix: Consultar el historial con orden starts_at descendente e id descendente como desempate. Implementar paginación del servidor con rango y total; reutilizar Pagination en desktop y mobile.

Límites: Mantener próximas visitas independientes y con su orden operativo. No reclasificar como completadas las visitas antiguas que todavía están reservadas. Un selector de orden adicional es opcional.

Aceptación: Con más de una página se puede recorrer todo el historial, sin repetir ni perder filas. Verificar empates de fecha, lista vacía, conteos y versión mobile. No cargar todo para recortar solo en el navegador.

### F09. Paginar conversaciones y aclarar la vista previa

Causa comprobada: La ficha carga todas las conversaciones en orden ascendente. La tabla inferior muestra deliberadamente los últimos diez mensajes de la conversación seleccionada; ya existe acceso al hilo completo.

Evidencia: app/services/customers.py:736

Evidencia: web/src/components/pages/ClientFicha.tsx:203

Fix necesario: Paginar conversaciones del lado servidor y mostrar las recientes primero. Conservar "Abrir conversación". Ajustar la selección inicial: hoy presupone que el último elemento es el más reciente.

Recomendación: Mantener una vista previa compacta con "Últimos 10 mensajes" y un acceso inequívoco a "Ver conversación completa". No construir un segundo visor completo dentro de la ficha.

Aceptación: Recorrer más de 30 conversaciones sin una tabla interminable. Abrir el hilo correcto y volver conservando el contexto de la lista. Ninguna lectura cambia estado, responsable ni envía mensajes.

Fuera de alcance: La eliminación de la vista previa no quedó decidida. No quitarla sin validar esa decisión. Tampoco modificar el archivado de casos: el usuario confirmó que funciona tras cerrar el caso.

## F10. Automatizaciones: controles y estado real

Corrección del diagnóstico inicial: No faltan todas las operaciones: en Instaladas ya hay Activar/Desactivar, Editar y Quitar. El catálogo solo indica Instalada y Editar, lo que oculta si la receta está activa. Las instalaciones se crean desactivadas.

Evidencia: web/src/components/pages/AutomationRecipesPage.tsx:174

Fix de interacción: Agregar un switch accesible en la presentación de cada receta configurada. Reutilizar las operaciones existentes y reflejar la respuesta del servidor; bloquear envíos repetidos y restaurar el estado ante error.

Fix de información: Mostrar estados diferentes: sin configurar, configurada e inactiva, activa, configuración incompleta y última ejecución fallida. No usar Instalada como sinónimo de funcionando.

Seguridad: Desactivar conserva parámetros. Quitar elimina instalación, regla y también historial de ejecución. Mantener esta última operación separada y confirmada; el switch nunca debe invocar la eliminación.

Evidencia: app/services/automation_installations.py:104

Decisión funcional pendiente: Desactivar evita evaluaciones nuevas, pero la entrega de operaciones ya encoladas no vuelve a comprobar el estado activo. Definir si se cancelan las pendientes no enviadas o se informa que terminarán. No prometer interrupción inmediata sin implementarla.

### Destinos y salud de la ejecución

Causa posible de falta de envío: Los resúmenes administrativos resuelven destino desde notify.owner_email o notify.owner_whatsapp. La falta de destinatario puede producir una ejecución omitida. Se necesitan tanto evaluación/programación como entrega de pendientes.

Evidencia: app/services/automation.py:109

Fix: Mostrar destino efectivo, enlace a su configuración, próxima ejecución, último resultado, motivo de omisión y estado de entrega. Diagnosticar por separado activación, destinatario, programación, transporte y resultado.

Resend: El registro operativo documenta Resend por SMTP configurado y probado en el pasado. Esto no confirma su estado actual ni permite concluir que falta instalarlo. No reinstalar por suposición. Revisar ajustes, remitente, procesos y errores solo con autorización para el entorno.

Evidencia: docs/ops.md:866

## F10. Automatizaciones: alcance funcional por receta

Las doce recetas tienen implementación en el repositorio. Esta matriz describe rutas de código, no certifica entregas en producción.

Evidencia: app/services/recipes.py:170

| Receta | Ruta y condición relevante |
| --- | --- |
| Confirmación de reserva | Evento de reserva; texto WhatsApp. La receta filtra origen panel. |
| Aviso de cancelación | Evento de cancelación; texto WhatsApp. |
| Reprogramación | Evento de reprogramación; texto WhatsApp. |
| Aviso de no presentación | Evento de no-show; destino administrativo por WhatsApp/correo. |
| Recordatorio de visita | Programación temporal; ruta de plantilla aprobada y respaldo por correo. |
| Seguimiento de visita | Visita completada más 24 h; ruta de plantilla y respaldo. |
| Seguimiento no asistida | No-show más 24 h; ruta de plantilla y respaldo. |
| Nueva solicitud al equipo | Caso creado; destino administrativo. |
| Pedir evaluación | Programación posterior a visita; texto genérico, revisar ventana WhatsApp. |
| Mantención periódica | Programación a meses; texto genérico, revisar ventana WhatsApp. |
| Resumen diario | Generador y programación implementados; destino administrativo. |
| Resumen semanal | Generador y programación implementados; destino administrativo. |

WhatsApp: Las rutas especializadas requieren versiones publicadas y nombres de plantilla de Meta configurados. Las rutas genéricas envían texto, por lo que no resuelven por sí solas el contacto fuera de ventana. Ver F11.

Evidencia: app/services/notifications.py:114

Aceptación funcional: Una receta activa sin destino o transporte preparado explica claramente por qué no puede entregar. Las omisiones y fallos no se muestran como éxito. La configuración de correo no expone secretos. Evaluación y entrega recurrentes se verifican como procesos separados.

Pendiente operativo: No se inspeccionaron credenciales, DNS, destinatarios, colas ni logs de producción. No se enviaron mensajes de prueba. Esas verificaciones requieren autorización específica.

## F11. WhatsApp: ventana y motivo del bloqueo

Regla verificada: La ventana de 24 horas proviene de WhatsApp Business Platform. No desaparece porque escriba un operador humano desde el panel. La política permite respuesta libre dentro de la ventana que abre o renueva cada mensaje del usuario; fuera de ella exige plantillas aprobadas.

Fuente oficial: [WhatsApp Business Messaging Policy, sección 2](https://whatsappbusiness.com/policy/)

La política fue consultada el 3 de diciembre de 2026; la página indicaba actualización del 23 de septiembre de 2026. El equipo debe verificar su vigencia antes de implementar cambios del canal.

Implementación actual: El backend valida estado humano y ventana antes de enviar. El frontend también deshabilita mensajes libres. Quitar el control local no habilita una excepción en WhatsApp: solo desplaza la restricción a un intento fallido.

Evidencia: app/services/conversations.py:253

Fix recomendado: Mantener la validación del envío libre y explicar que la restricción corresponde al canal. No confundirla con permisos o estado de la conversación. El envío mediante plantillas aprobadas fuera de ventana sería una capacidad adicional, no simplemente retirar el bloqueo.

Bug de comunicación comprobado: La rama del compositor no disponible puede mostrar el aviso de ventana de 24 horas sin comprobar que esa sea la causa. Debe informar el motivo real: conversación cerrada, falta tomarla o ventana vencida.

Evidencia: web/src/components/pages/ConversationThread.tsx:323

Aceptación: Una conversación humana dentro de ventana puede responder si cumple permisos y estado. Fuera de ventana no se ofrece envío libre como si fuera viable. Una conversación cerrada no se presenta como ventana vencida si esa no es la causa. Probar el límite de 24 horas y el cambio tras un mensaje entrante.

Extensión separada: Si se incorpora envío por plantilla, exigir selección y confirmación, nombre aprobado, parámetros válidos y resultado de entrega. No alterar consentimiento ni permisos como efecto secundario.

Dependencia con F10: Aplicar la misma distinción a recetas y resúmenes automáticos: un destinatario válido y una receta activa no autorizan texto genérico fuera de ventana.

## Notificaciones: apertura, lectura y mobile

### F12. Abrir en No leídas cuando corresponda

Causa comprobada: Desktop inicia en Todas y abrir la campana solo alterna visibilidad. El centro mobile también inicia sin el filtro de no leídas.

Evidencia: web/src/components/domain/PanelShell.tsx:397

Fix: En cada apertura explícita, elegir No leídas si el contador cargado es mayor que cero; en caso contrario, Todas. Resolver la selección cuando se conozca el dato, una vez por apertura. No cambiarla después por variaciones del contador.

Flujo de lectura: El hook ya aplica marcado optimista, bloqueo de solicitudes duplicadas y rollback. Conservarlo: en No leídas desaparece la fila; en Todas permanece marcada. Si falla, restaurarla y mostrar error. Mantener foco coherente y estado vacío "todo leído", sin saltar de pestaña.

Evidencia: web/src/hooks/useNotifications.ts:75

Aceptación: Probar apertura con cero y varias no leídas, carga tardía, reapertura, lectura individual y total, rollback y aislamiento entre usuarios. No borrar el historial.

### F13. Unificar la experiencia mobile sin copiar el popover

Diagnóstico comprobado: Mobile usa un centro de notificaciones propio con estilos responsive. La inconsistencia está en su composición: filtro con checkbox, metadatos más extensos y otra jerarquía. No se reprodujo un desbordamiento específico en navegador.

Evidencia: web/src/components/pages/NotificationCenter.tsx:49

Fix: Mantener pantalla completa en mobile; alinear Todas/No leídas y las reglas de lectura con desktop. Priorizar título, fecha breve y vista previa; reducir el protagonismo de fuente/canal. Acciones claras, foco visible y objetivos táctiles amplios.

Aceptación: Validar 320 px, teléfono habitual y desktop; texto largo, zoom, carga, error y vacío. Marcar como leído no causa saltos inesperados ni pérdida de foco. No insertar el popover absoluto de desktop dentro del encabezado mobile.

## F14. Preferencias y condiciones de entrega

Situación comprobada: No hay preferencias persistidas por usuario y tipo de notificación interna. La configuración de push del navegador no resuelve esta necesidad.

Evidencia: app/panel/api/routes/notifications.py:46

| Categoría actual | Origen y audiencia |
| --- | --- |
| Visitas | Reserva, cancelación, reprogramación y no presentación; administradores y técnico asignado cuando corresponde. |
| Emergencias | Detección de emergencia; administradores y operador asignado. |
| Costos | Alertas de umbrales; administradores. |
| Fallos de entrega | Fallo definitivo de operaciones; administradores. |

Fix: Crear Configuración → Notificaciones con controles por usuario. Persistir mediante API con permisos y aplicar las preferencias en las rutas de generación de notificaciones del panel; no basta ocultarlas en frontend.

Límite de canal: Mantener separados notificaciones internas, permiso/configuración de push y automatizaciones por correo o WhatsApp. No desactivar estos otros canales accidentalmente al filtrar un helper compartido. Conservar historial previo.

Decisión pendiente: Definir granularidad: categoría completa o eventos individuales. Para controlar reserva y cancelación por separado se necesitan identificadores estables de evento; la categoría appointment no alcanza.

Aceptación: Preferencias aisladas por usuario, persistentes tras recarga y aplicadas en backend. Cubrir todos los productores, sin omitir fallos de entrega. Desactivar un tipo no borra sus registros anteriores ni afecta canales externos.

### Orden de ejecución y prueba común

Primero F01–F03 y los mensajes de F11; después F06–F09 y F12–F13. Tratar F10 operativo, F14 y los cambios de dominio F04–F05 como unidades separadas con sus decisiones y riesgos.

Reproducir antes de corregir; observar RED → GREEN cuando exista prueba determinista. Frontend: npm ci → npm run build → npm test. Backend: pruebas enfocadas y los niveles de scripts/test.sh aplicables; full en los límites exigidos por AGENTS.md.

Inspeccionar superficies renderizadas en desktop y mobile. Entregar archivos afectados, comandos y resultados reales, evidencia visual, decisiones pendientes y Risk line. No afirmar verificaciones no ejecutadas. No publicar ni acceder a producción sin autorización.

Fuera de alcance: Preservar datos y consentimiento del cliente, notas, próximas visitas, archivado de casos y navegación completa de conversaciones. Este documento especifica el trabajo; no certifica que se haya implementado.
