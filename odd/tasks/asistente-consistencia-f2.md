# Asistente — F2: consistencia operativa entre panel y asistente (ciclo de vida, reapertura y archivado de clientes)

Base local main f6e90c5f1. Worktree ../lumat-agent-odd-asistente-consistencia-f2, rama odd/asistente-consistencia-f2.
Alcance: concurrencia e integridad de clientes/casos/visitas, confirmación explícita de nuevo ciclo, bloqueo de archivados, correcciones de cierre y fusión; F1 y Automatizaciones F8 fuera de alcance.

## Specs

### S1 — Reglas de negocio: clientes activos y cerrados

> "### Clientes activos

- Permitir la creación de casos y visitas normalmente,
  respetando las validaciones existentes.
- Recalcular el estado según el trabajo resultante.

### Clientes cerrados

Aplica a finalizado, cancelado y postventa.

- Crear un caso manual o agendar una visita requiere
  confirmación explícita de inicio de un nuevo ciclo.
- Aplicar la misma regla al panel y al asistente.
- No permitir reaperturas silenciosas.
- Sin confirmación, rechazar la operación sin efectos parciales.
- Con confirmación, iniciar el nuevo ciclo y ejecutar
  la operación solicitada de forma atómica.
- El estado resultante debe derivarse del trabajo creado.
- Registrar quién autorizó la reapertura y su motivo.

No permitir que una confirmación genérica o un valor generado
autónomamente por el LLM sustituya la autorización del usuario."

### S2 — Clientes archivados

> "### Clientes archivados

- El archivado es independiente del estado del ciclo de vida.
- Bloquear la creación manual de casos y visitas sobre clientes
  archivados, tanto desde el panel como desde el asistente.
- Exigir desarchivo explícito antes de iniciar trabajo nuevo.
- Desarchivar no significa reabrir el ciclo.
- Si el cliente está archivado y cerrado, deben respetarse
  ambas decisiones de negocio.
- No modificar silenciosamente su estado al desarchivarlo.
- No impedir las acciones legítimas necesarias para resolver
  trabajo preexistente sin analizar antes sus consecuencias."

### S3 — WhatsApp y flujos automáticos

> "### WhatsApp y flujos automáticos

- Mantener el desarchivo automático ante un contacto entrante
  según el comportamiento vigente.
- Preservar la detección de intención de nuevo ciclo.
- Un simple mensaje entrante no debe convertirse por sí solo
  en autorización para iniciar un nuevo ciclo comercial.
- No introducir confirmaciones manuales que rompan el chatbot.
- Verificar que los flujos automáticos no dejen clientes
  cerrados con trabajo abierto.
- Si existe una contradicción entre estos requisitos y el
  comportamiento actual, presentar evidencia antes de cambiar
  la política de WhatsApp."

### S4 — Panel: confirmación contextual de nuevo ciclo

> "### Panel

Cuando un operador intente crear un caso o agendar una visita
para un cliente cerrado, presentar una confirmación contextual.

Ejemplo:

"Este cliente tiene su ciclo de atención finalizado.
Para agendar una nueva visita se iniciará un nuevo ciclo
de atención. ¿Desea continuar?"

Acciones:
- Cancelar.
- Iniciar nuevo ciclo y agendar.

Adaptar el mensaje a la operación y estado correspondientes.

Al cancelar:
- No modificar el cliente.
- No crear casos ni visitas.
- No registrar auditorías de éxito.
- Conservar los datos ingresados en el formulario.

Utilizar los componentes existentes y respetar el sistema
de diseño, los patrones de interacción y la accesibilidad
del panel."

### S5 — Asistente Lumat: confirmación única en la aprobación

> "### Asistente Lumat

Evitar aprobaciones consecutivas innecesarias.

Una única aprobación explícita puede autorizar el inicio
del nuevo ciclo y la operación solicitada, siempre que ambas
acciones estén claramente incluidas en la propuesta aprobada.

Ejemplo:

"El cliente está finalizado. Para agendar esta visita se
iniciará un nuevo ciclo de atención. ¿Confirmás ambas acciones?"

La aprobación debe incluir las precondiciones y efectos
correspondientes, vinculados al cliente y a la operación exacta.

Si cambia el estado del cliente entre propuesta y ejecución,
invalidar la aprobación cuando corresponda y solicitar una
nueva propuesta.

No crear herramientas nuevas.
No ampliar las capacidades actuales del asistente.
No asumir que el asistente dispone de herramientas de agenda
si no están implementadas.
No relajar el mecanismo de aprobación existente."

### S6 — Atomicidad e integridad (invariantes I1–I9)

> "I1. Ningún operador ni asistente inicia trabajo nuevo sobre
un cliente cerrado sin autorización explícita del nuevo ciclo.

I2. No se puede cerrar un cliente con trabajo abierto.

I3. La reapertura y la creación del trabajo solicitado forman
una única unidad transaccional.

I4. Si falla la creación del trabajo, también se revierte
la reapertura y cualquier auditoría de éxito asociada.

I5. Desarchivar y reabrir son operaciones independientes.

I6. Ninguna operación dentro del alcance puede generar una
nueva inconsistencia de cliente cerrado con trabajo abierto.

I7. Las decisiones deben revalidarse dentro de la transacción,
no únicamente en la interfaz o al emitir una aprobación.

I8. Los reintentos y solicitudes concurrentes no deben duplicar
casos, visitas, reaperturas ni auditorías de éxito.

I9. La auditoría debe distinguir acciones humanas, acciones
aprobadas del asistente y procesos automáticos.

No modificar registros históricos inconsistentes ni ejecutar
reparaciones masivas sin autorización independiente."

### S7 — Concurrencia y reproducción

> "Reproducir primero las hipótesis identificadas en F2 mediante
PostgreSQL real, sesiones independientes y sincronización
determinista.

Cubrir como mínimo:

- Cierre concurrente con creación de caso manual.
- Cierre concurrente con agendamiento de visita.
- Creación desde panel frente a cierre desde asistente.
- Flujos automáticos frente a cierre manual.
- Cambio de estado posterior a una aprobación.
- Archivado concurrente con creación de trabajo.
- Ambos órdenes de ejecución de cada carrera relevante.

Distinguir los defectos secuenciales de los concurrentes.

Centralizar las garantías en servicios de dominio.

Respetar el orden global Customer → Case → User y los demás
órdenes de bloqueo establecidos en el proyecto.

Revisar el orden de locks de todos los caminos afectados,
incluidos los que ya llegan con filas bloqueadas.

Evitar deadlocks, locks globales innecesarios y llamadas
externas mientras se mantienen locks de base de datos.

Si una carrera no se reproduce, registrar el resultado y
no introducir correcciones especulativas sin justificación."

### S8 — Correcciones adicionales: cierre de casos, fusión y cancelación

> "### Cierre de casos

Corregir la inconsistencia de update_case para que todos
los estados reconocidos como cierre por el dominio disparen
el recálculo correspondiente.

Reutilizar una definición canónica de estados de cierre.
Evitar listas duplicadas y divergentes.

### Fusión de clientes

Validar el estado y el trabajo abierto del cliente superviviente
cuando recibe casos o visitas.

No permitir que una fusión genere un cliente cerrado con
trabajo abierto.

Si la fusión requiere iniciar un nuevo ciclo, esa consecuencia
debe estar explícitamente autorizada y auditada.

Preservar la resolución aprobada de la fusión y las garantías
de precondiciones implementadas en L8.

### Cancelación de la última visita

No asumir que cancelar la última visita implica necesariamente
finalizar el ciclo del cliente.

Analizar primero:

- Visita cancelada con necesidad de reagendamiento.
- Visita cancelada con caso abierto.
- Visita cancelada sin trabajo restante.
- Cancelación definitiva del servicio.
- Diferencia entre una visita cancelada y un ciclo finalizado.

Presentar la regla vigente y una recomendación de producto
antes de modificar esta semántica."

### S9 — Contratos y compatibilidad

> "Antes de modificar contratos HTTP, esquemas de herramientas
o mecanismos de aprobación, presentar:

- Contrato actual.
- Cambio propuesto.
- Consumidores afectados.
- Compatibilidad hacia atrás.
- Tratamiento de solicitudes antiguas.
- Consecuencias sobre aprobaciones pendientes.
- Estrategia de reintentos e idempotencia.

Priorizar la reutilización de mecanismos existentes.

No utilizar confirmed_new_cycle=True como bypass genérico
de las validaciones.

No introducir migraciones, dependencias ni cambios de
infraestructura sin justificación y autorización previa."

### S10 — Verificación obligatoria

> "- TDD con RED → GREEN → REFACTOR.
- Pruebas unitarias, integración, funcionales y concurrencia.
- PostgreSQL real en entorno aislado.
- Pruebas de rollback y ausencia de efectos parciales.
- Pruebas de auditoría e idempotencia.
- Regresión de las garantías de L8.
- Verificación independiente por riesgo de concurrencia,
  seguridad y contratos.
- Revisión nativa RDD según configuración y consentimiento.
- bash scripts/test.sh quick
- bash scripts/test.sh shape
- bash scripts/test.sh full en los límites establecidos.
- Si se modifica web/: npm ci, npm run build y npm test.
- Verificación visual de las nuevas interacciones del panel.

No declarar una prueba aprobada sin evidencia de ejecución."

### S11 — Restricciones, organización y resultado esperado

> "Autorizo comenzar F2 como iniciativa independiente.

Autorizo la creación de su worktree mediante rapso, con
rama y ficha ODD propias, respetando AGENTS.md.

Slug sugerido:
asistente-consistencia-f2

...
Podés avanzar autónomamente con las reproducciones y las
correcciones cuyo comportamiento ya está definido.

Las decisiones pendientes de cancelación, contratos públicos
o cambios de alcance requieren mi aprobación antes de modificar
el comportamiento correspondiente.

No detener el resto del trabajo independiente por una decisión
pendiente que no lo afecte."

> "## 9. Restricciones

- No intervenir en Automatizaciones F8.
- No comenzar F1 ni las fases siguientes.
- No incorporar correcciones ajenas a F2.
- No agregar herramientas al asistente ni al MCP.
- Mantener el MCP de solo lectura.
- No desactivar RDD.
- No modificar producción.
- No realizar envíos externos reales.
- No ejecutar operaciones remotas ni transferencias de archivos.
- No tocar cambios locales ajenos.
- No realizar push, PR ni merge sin autorización explícita.

Autorizados los commits locales de trabajo en la rama de F2,
con mensajes convencionales y sin atribución de IA."

> "Al finalizar F2, presentar:

- Inconsistencias secuenciales confirmadas.
- Carreras reproducidas y no reproducidas.
- Correcciones implementadas.
- Matriz final de comportamiento.
- Evidencia de atomicidad y concurrencia.
- Resultados reales de pruebas y revisiones.
- Cambios de contratos aprobados.
- Riesgos residuales.
- Pendientes reales.
- Estado de la rama y estrategia de entrega.

Mantener actualizado Engram durante todo el proceso."

## Tasks

T0 | S1-S11 | preparación: worktree, ficha, mirror Engram, Graph Check, superficies compartidas F8, riesgos, unidades | bc940fcfd
T1 | S7 | reproducciones RED con PostgreSQL real, sesiones independientes y sincronización determinista; secuenciales y carreras, ambos órdenes; registrar reproducidas/no reproducidas | TBD
T2 | S1,S2,S6,S8 | dominio: definición canónica de estados de cierre y recálculo de update_case; confirmación explícita de nuevo ciclo; bloqueo de archivados; desarchivo independiente; auditoría | TBD
T3 | S6,S7 | concurrencia y locks en caminos afectados (panel, asistente, chat/flujos automáticos, merge): orden Customer → Case → User, revalidación, rollback, idempotencia | TBD
T4 | S5,S9 | asistente: confirmación única en la propuesta/aprobación existente con precondiciones y efectos exactos; stale por cambio de estado; sin herramientas nuevas; presentar contrato antes de cambiar | TBD
T5 | S4 | panel: confirmación contextual de nuevo ciclo y bloqueo de archivados; componentes existentes; tests frontend y verificación visual | TBD
T6 | S9 | contratos HTTP/herramientas/aprobaciones: análisis, propuesta y compatibilidad; solicitudes antiguas, aprobaciones pendientes, reintentos e idempotencia | TBD
T7 | S8 | fusión de clientes: validar estado y trabajo abierto del superviviente; autorización y auditoría de nuevo ciclo; preservar resolución y precondiciones L8 | TBD
T8 | S8 | cancelación de última visita: documentar regla vigente y recomendación de producto; no cambiar semántica hasta aprobación | TBD
T9 | S10,S11 | verificación integral F2, quick+shape+full, verificación independiente, revisión nativa RDD y reporte final | TBD

## Log

L2: Preparación F2 (21-12-2026): base main local f6e90c5f1; worktree sibling ../lumat-agent-odd-asistente-consistencia-f2 creado con rapso worktree create asistente-consistencia-f2 --yes, rama odd/asistente-consistencia-f2; commit inicial de ficha bc940fcfd; mirror Engram odd/asistente-consistencia-f2/tasks (obs 7527). Graph Check ejecutado con graphify query sobre recalculate_customer_state/create_manual_case/book/Customer/lock y customer.state_derived/aprobación (nodos consultados: recalculate_customer_state, create_manual_case, book, record_audit, CustomerStateDerivation, issue_approval, consume_approval, registry.py, agent_chat.py, chat.py, conversations.py). Superficies compartidas con Automatizaciones F8 (rama odd/automatizaciones-f8 en ../lumat-agent-odd-automatizaciones-f8, HEAD 7f00cb760): app/services/cases.py (diff de 10 líneas en create_handoff_case que sincroniza Conversation.summary), app/chat/state.py, app/webhook/ingest.py, web/DESIGN_SYSTEM.md; no tocar F8, coordinar al integrar (especialmente create_handoff_case/cases.py y DESIGN_SYSTEM.md si se edita). Riesgos registrados: concurrencia y deadlocks (orden Customer → Case → User, caminos de panel/chat sin lock); aprobaciones del asistente (una sola aprobación debe cubrir nuevo ciclo + operación sin crear tools ni relajar esquema); contratos HTTP/panel (nuevo campo/estado/códigos requieren propuesta y aprobación previa); compatibilidad (solicitudes antiguas, aprobaciones pendientes, reintentos/idempotencia); datos históricos inconsistentes sin reparación masiva; superficies F8. RDD activo (global on). DB de test aislada del worktree en puerto 6371 (proyecto lumat-test-lumat-agent-odd-asistente-consistencia-f2) levantada con variables locales dummy sin leer infra/.env; .venv enlazado al de main. Unidades T0–T9 registradas.

L1: Pedido del owner (21-12-2026), aprobación de opción A y condiciones para F2:

Continuemos con F2 de la iniciativa de Consistencia operativa
entre el panel y el asistente Lumat.

Recuperar el contexto de Engram:
- Observación 7524: cierre de la iniciativa original.
- Observación 7525: programa de consistencia operativa.
- Observación 7526: diagnóstico detallado de F2.

Apruebo la opción A — Confirmación explícita de nuevo ciclo,
con las siguientes decisiones de producto y condiciones.

## 1. Reglas de negocio aprobadas

### Clientes activos

- Permitir la creación de casos y visitas normalmente,
  respetando las validaciones existentes.
- Recalcular el estado según el trabajo resultante.

### Clientes cerrados

Aplica a finalizado, cancelado y postventa.

- Crear un caso manual o agendar una visita requiere
  confirmación explícita de inicio de un nuevo ciclo.
- Aplicar la misma regla al panel y al asistente.
- No permitir reaperturas silenciosas.
- Sin confirmación, rechazar la operación sin efectos parciales.
- Con confirmación, iniciar el nuevo ciclo y ejecutar
  la operación solicitada de forma atómica.
- El estado resultante debe derivarse del trabajo creado.
- Registrar quién autorizó la reapertura y su motivo.

No permitir que una confirmación genérica o un valor generado
autónomamente por el LLM sustituya la autorización del usuario.

### Clientes archivados

- El archivado es independiente del estado del ciclo de vida.
- Bloquear la creación manual de casos y visitas sobre clientes
  archivados, tanto desde el panel como desde el asistente.
- Exigir desarchivo explícito antes de iniciar trabajo nuevo.
- Desarchivar no significa reabrir el ciclo.
- Si el cliente está archivado y cerrado, deben respetarse
  ambas decisiones de negocio.
- No modificar silenciosamente su estado al desarchivarlo.
- No impedir las acciones legítimas necesarias para resolver
  trabajo preexistente sin analizar antes sus consecuencias.

### WhatsApp y flujos automáticos

- Mantener el desarchivo automático ante un contacto entrante
  según el comportamiento vigente.
- Preservar la detección de intención de nuevo ciclo.
- Un simple mensaje entrante no debe convertirse por sí solo
  en autorización para iniciar un nuevo ciclo comercial.
- No introducir confirmaciones manuales que rompan el chatbot.
- Verificar que los flujos automáticos no dejen clientes
  cerrados con trabajo abierto.
- Si existe una contradicción entre estos requisitos y el
  comportamiento actual, presentar evidencia antes de cambiar
  la política de WhatsApp.

## 2. Experiencia de usuario

### Panel

Cuando un operador intente crear un caso o agendar una visita
para un cliente cerrado, presentar una confirmación contextual.

Ejemplo:

"Este cliente tiene su ciclo de atención finalizado.
Para agendar una nueva visita se iniciará un nuevo ciclo
de atención. ¿Desea continuar?"

Acciones:
- Cancelar.
- Iniciar nuevo ciclo y agendar.

Adaptar el mensaje a la operación y estado correspondientes.

Al cancelar:
- No modificar el cliente.
- No crear casos ni visitas.
- No registrar auditorías de éxito.
- Conservar los datos ingresados en el formulario.

Utilizar los componentes existentes y respetar el sistema
de diseño, los patrones de interacción y la accesibilidad
del panel.

### Asistente Lumat

Evitar aprobaciones consecutivas innecesarias.

Una única aprobación explícita puede autorizar el inicio
del nuevo ciclo y la operación solicitada, siempre que ambas
acciones estén claramente incluidas en la propuesta aprobada.

Ejemplo:

"El cliente está finalizado. Para agendar esta visita se
iniciará un nuevo ciclo de atención. ¿Confirmás ambas acciones?"

La aprobación debe incluir las precondiciones y efectos
correspondientes, vinculados al cliente y a la operación exacta.

Si cambia el estado del cliente entre propuesta y ejecución,
invalidar la aprobación cuando corresponda y solicitar una
nueva propuesta.

No crear herramientas nuevas.
No ampliar las capacidades actuales del asistente.
No asumir que el asistente dispone de herramientas de agenda
si no están implementadas.
No relajar el mecanismo de aprobación existente.

## 3. Atomicidad e integridad

Establecer los siguientes invariantes:

I1. Ningún operador ni asistente inicia trabajo nuevo sobre
un cliente cerrado sin autorización explícita del nuevo ciclo.

I2. No se puede cerrar un cliente con trabajo abierto.

I3. La reapertura y la creación del trabajo solicitado forman
una única unidad transaccional.

I4. Si falla la creación del trabajo, también se revierte
la reapertura y cualquier auditoría de éxito asociada.

I5. Desarchivar y reabrir son operaciones independientes.

I6. Ninguna operación dentro del alcance puede generar una
nueva inconsistencia de cliente cerrado con trabajo abierto.

I7. Las decisiones deben revalidarse dentro de la transacción,
no únicamente en la interfaz o al emitir una aprobación.

I8. Los reintentos y solicitudes concurrentes no deben duplicar
casos, visitas, reaperturas ni auditorías de éxito.

I9. La auditoría debe distinguir acciones humanas, acciones
aprobadas del asistente y procesos automáticos.

No modificar registros históricos inconsistentes ni ejecutar
reparaciones masivas sin autorización independiente.

## 4. Concurrencia

Reproducir primero las hipótesis identificadas en F2 mediante
PostgreSQL real, sesiones independientes y sincronización
determinista.

Cubrir como mínimo:

- Cierre concurrente con creación de caso manual.
- Cierre concurrente con agendamiento de visita.
- Creación desde panel frente a cierre desde asistente.
- Flujos automáticos frente a cierre manual.
- Cambio de estado posterior a una aprobación.
- Archivado concurrente con creación de trabajo.
- Ambos órdenes de ejecución de cada carrera relevante.

Distinguir los defectos secuenciales de los concurrentes.

Centralizar las garantías en servicios de dominio.

Respetar el orden global Customer → Case → User y los demás
órdenes de bloqueo establecidos en el proyecto.

Revisar el orden de locks de todos los caminos afectados,
incluidos los que ya llegan con filas bloqueadas.

Evitar deadlocks, locks globales innecesarios y llamadas
externas mientras se mantienen locks de base de datos.

Si una carrera no se reproduce, registrar el resultado y
no introducir correcciones especulativas sin justificación.

## 5. Correcciones adicionales de F2

### Cierre de casos

Corregir la inconsistencia de update_case para que todos
los estados reconocidos como cierre por el dominio disparen
el recálculo correspondiente.

Reutilizar una definición canónica de estados de cierre.
Evitar listas duplicadas y divergentes.

### Fusión de clientes

Validar el estado y el trabajo abierto del cliente superviviente
cuando recibe casos o visitas.

No permitir que una fusión genere un cliente cerrado con
trabajo abierto.

Si la fusión requiere iniciar un nuevo ciclo, esa consecuencia
debe estar explícitamente autorizada y auditada.

Preservar la resolución aprobada de la fusión y las garantías
de precondiciones implementadas en L8.

### Cancelación de la última visita

No asumir que cancelar la última visita implica necesariamente
finalizar el ciclo del cliente.

Analizar primero:

- Visita cancelada con necesidad de reagendamiento.
- Visita cancelada con caso abierto.
- Visita cancelada sin trabajo restante.
- Cancelación definitiva del servicio.
- Diferencia entre una visita cancelada y un ciclo finalizado.

Presentar la regla vigente y una recomendación de producto
antes de modificar esta semántica.

## 6. Contratos y compatibilidad

Antes de modificar contratos HTTP, esquemas de herramientas
o mecanismos de aprobación, presentar:

- Contrato actual.
- Cambio propuesto.
- Consumidores afectados.
- Compatibilidad hacia atrás.
- Tratamiento de solicitudes antiguas.
- Consecuencias sobre aprobaciones pendientes.
- Estrategia de reintentos e idempotencia.

Priorizar la reutilización de mecanismos existentes.

No utilizar confirmed_new_cycle=True como bypass genérico
de las validaciones.

No introducir migraciones, dependencias ni cambios de
infraestructura sin justificación y autorización previa.

## 7. Organización de la implementación

Autorizo comenzar F2 como iniciativa independiente.

Autorizo la creación de su worktree mediante rapso, con
rama y ficha ODD propias, respetando AGENTS.md.

Slug sugerido:
asistente-consistencia-f2

Antes del primer cambio de código:

- Verificar la base local de main disponible.
- Recuperar y reconciliar las observaciones de Engram.
- Realizar Graph Check.
- Crear la ficha ODD y su mirror en Engram.
- Incorporar las decisiones de producto de este mensaje.
- Identificar superficies compartidas con Automatizaciones F8.
- Dividir el trabajo en unidades coherentes y verificables.
- Registrar los riesgos de concurrencia, aprobaciones,
  contratos y compatibilidad.

Podés avanzar autónomamente con las reproducciones y las
correcciones cuyo comportamiento ya está definido.

Las decisiones pendientes de cancelación, contratos públicos
o cambios de alcance requieren mi aprobación antes de modificar
el comportamiento correspondiente.

No detener el resto del trabajo independiente por una decisión
pendiente que no lo afecte.

## 8. Verificación obligatoria

- TDD con RED → GREEN → REFACTOR.
- Pruebas unitarias, integración, funcionales y concurrencia.
- PostgreSQL real en entorno aislado.
- Pruebas de rollback y ausencia de efectos parciales.
- Pruebas de auditoría e idempotencia.
- Regresión de las garantías de L8.
- Verificación independiente por riesgo de concurrencia,
  seguridad y contratos.
- Revisión nativa RDD según configuración y consentimiento.
- bash scripts/test.sh quick
- bash scripts/test.sh shape
- bash scripts/test.sh full en los límites establecidos.
- Si se modifica web/: npm ci, npm run build y npm test.
- Verificación visual de las nuevas interacciones del panel.

No declarar una prueba aprobada sin evidencia de ejecución.

## 9. Restricciones

- No intervenir en Automatizaciones F8.
- No comenzar F1 ni las fases siguientes.
- No incorporar correcciones ajenas a F2.
- No agregar herramientas al asistente ni al MCP.
- Mantener el MCP de solo lectura.
- No desactivar RDD.
- No modificar producción.
- No realizar envíos externos reales.
- No ejecutar operaciones remotas ni transferencias de archivos.
- No tocar cambios locales ajenos.
- No realizar push, PR ni merge sin autorización explícita.

Autorizados los commits locales de trabajo en la rama de F2,
con mensajes convencionales y sin atribución de IA.

## 10. Resultado esperado

Al finalizar F2, presentar:

- Inconsistencias secuenciales confirmadas.
- Carreras reproducidas y no reproducidas.
- Correcciones implementadas.
- Matriz final de comportamiento.
- Evidencia de atomicidad y concurrencia.
- Resultados reales de pruebas y revisiones.
- Cambios de contratos aprobados.
- Riesgos residuales.
- Pendientes reales.
- Estado de la rama y estrategia de entrega.

Mantener actualizado Engram durante todo el proceso.

Comenzá por la preparación de F2 y la reproducción de los
defectos identificados. No vuelvas a solicitar aprobación
sobre decisiones que ya están explícitamente resueltas.
