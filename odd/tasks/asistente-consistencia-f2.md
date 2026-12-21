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

### S12 — Contratos HTTP del panel (A)

> "Aprobado incorporar en la creación de casos y visitas:
- confirm_new_cycle: bool = False
- request_id: str | None = None
Aprobados los siguientes comportamientos:
- Cliente activo: comportamiento normal.
- Cliente archivado: HTTP 409 customer_archived.
- Cliente cerrado sin confirmación: HTTP 409 new_cycle_confirmation_required.
- Cliente cerrado con confirmación válida: reapertura y creación de trabajo en una única transacción.
- Cliente archivado y cerrado: primero desarchivo explícito y posteriormente confirmación del nuevo ciclo.
- Resolver trabajo preexistente seguirá permitido cuando corresponda según las reglas de negocio.
Preservar los contratos de éxito existentes."

> "La confirmación debe estar vinculada al cliente, al estado observado y a la operación concreta presentada al operador. No aceptar confirm_new_cycle=True como autorización genérica para cualquier estado o cualquier operación posterior. Si cambia una precondición relevante entre la presentación del diálogo y la ejecución, invalidar la confirmación y solicitar una nueva cuando corresponda."

> "Utilizar el sistema de diseño y componentes existentes. Mostrar confirmación contextual y comprensible. Conservar todos los datos del formulario al cancelar. No generar efectos secundarios al cancelar. Evitar dobles envíos. Diferenciar claramente desarchivo e inicio de nuevo ciclo. No exponer mensajes técnicos internos al operador."

### S13 — Idempotencia (B)

> "Aprobado request_id opcional en el backend para mantener compatibilidad con consumidores antiguos. El panel actualizado deberá enviarlo siempre.
Garantías:
- Misma identidad de actor + operación + request_id y mismos argumentos: recuperar el resultado original sin duplicar trabajo, reaperturas ni auditorías.
- Mismo request_id dentro de ese ámbito con argumentos incompatibles: HTTP 409 request_id_reused.
- Solicitudes simultáneas con la misma identidad de operación no pueden producir duplicados.
- Los consumidores antiguos sin request_id mantienen compatibilidad, documentando que no disponen de esta garantía adicional.
- Un rechazo inicial por necesidad de confirmación no debe impedir completar posteriormente la operación confirmada.
- Definir explícitamente el ciclo de vida del request_id entre solicitud inicial, confirmación, cancelación, reintento y modificación de datos.
- Un replay exitoso no debe volver a ejecutar la operación ni iniciar un nuevo ciclo adicional.
La deduplicación debe ser transaccional y demostrable mediante pruebas concurrentes reales. No considerar suficiente una consulta previa a audit_log o domain_events seguida de una inserción sin protección frente a operaciones simultáneas. Verificar que las estructuras existentes permiten garantizar la idempotencia, incluyendo su política de retención. Si no es posible garantizarla correctamente sin migraciones, presentar la limitación y la propuesta técnica antes de introducir una migración."

### S14 — Asistente Lumat (C)

> "Aprobada la opción A propuesta: utilizar precondiciones, efectos y aprobación humana existentes. No agregar argumentos de confirmación controlados por el LLM.
Para cases.create:
- Capturar identidad, estado y archivado del cliente.
- Determinar en servidor si se requiere un nuevo ciclo.
- Incluir esa consecuencia en los efectos aprobados.
- Mostrarla explícitamente en PlanCard antes de aprobar.
- Permitir una única aprobación humana que autorice ambas acciones.
- Vincular la aprobación al cliente, estado, operación y argumentos exactos.
- Revalidar bajo lock antes de ejecutar.
- Si cambia el contexto relevante, rechazar como stale sin consumir indebidamente la aprobación ni ejecutar.
Para customers.merge:
- Aplicar las mismas garantías.
- Capturar el superviviente aprobado.
- Capturar el trabajo abierto relevante que recibe.
- Mostrar explícitamente si la fusión inicia un nuevo ciclo.
- Preservar expected_survivor_id y las garantías de L8.
Para clientes archivados:
- Requerir desarchivo explícito mediante la capacidad existente y una nueva propuesta cuando corresponda.
- No combinar silenciosamente el desarchivo con la creación de trabajo.
Apruebo que las aprobaciones anteriores incompatibles con las nuevas precondiciones queden obsoletas y deban emitirse nuevamente, sin ejecución ni consumo indebido.
No agregar herramientas nuevas. No ampliar las capacidades del asistente. No modificar el catálogo MCP de solo lectura."

### S15 — Fusión de clientes en el panel (D)

> "Aprobado incorporar confirm_new_cycle al contrato de merge.
- Si el superviviente está cerrado y recibe trabajo abierto, exigir confirmación explícita.
- Sin confirmación, rechazar sin efectos parciales.
- Con confirmación válida, realizar la fusión y la reapertura atómicamente.
- Revalidar bajo lock la identidad del superviviente, su estado y el trabajo que recibe.
- Si cambia la resolución presentada al operador, invalidar la confirmación.
- Preservar los casos, visitas, relaciones e historial.
- Auditar correctamente el cambio de estado y su causa.
- Evitar duplicaciones ante reintentos.
- No reabrir clientes cuando la fusión no lo requiera.
Verificar también las combinaciones con clientes archivados. No introducir desarchivos implícitos como efecto secundario de una fusión sin una decisión de producto explícita."

### S16 — Cancelación de visitas y reschedule

> "Aprobado mantener la semántica actual de cancelación. Cancelar una visita no equivale automáticamente a finalizar el ciclo de atención.
Mantener:
- Caso abierto sin otra visita vigente: PENDIENTE, cuando corresponda según la derivación del dominio.
- Otras visitas vigentes: derivar el estado correspondiente.
- Último caso explícitamente cerrado y sin trabajo abierto: FINALIZADO cuando corresponda.
- Sin evidencia de cierre: mantener la derivación existente.
No introducir estados, columnas ni marcas nuevas de reagendamiento en esta iniciativa.
Registrar scheduling.reschedule como hallazgo independiente y verificar si puede romper los invariantes de F2. Si produce una inconsistencia directamente relacionada con F2, presentar evidencia y propuesta antes de ampliar alcance."

### S17 — Política de flujos automáticos de WhatsApp

> "Recibir un mensaje no constituye por sí mismo autorización para iniciar un nuevo ciclo de atención. La creación legítima de trabajo operativo puede justificar una reapertura automática, siempre que exista una causa de dominio identificable, validada y auditada."

> "6.1 Contacto entrante simple ... Mantener el desarchivo automático existente. No reabrir automáticamente el ciclo. No crear trabajo nuevo sin una intención que lo justifique."

> "6.2 Nueva necesidad confirmada ... Permitir iniciar un nuevo ciclo automáticamente. Crear el trabajo correspondiente. Recalcular el estado. Ejecutar estos efectos de manera atómica. Registrar el origen y motivo de la reapertura. Preservar la clasificación existente cuando sea compatible con estas reglas."

> "6.3 Intención ambigua ... No iniciar automáticamente un nuevo ciclo. Mantener possible_new_cycle o el mecanismo vigente. Solicitar aclaración o derivar a revisión según corresponda. No fabricar una intención comercial."

> "6.4 Emergencias ... La protección de consistencia de datos no debe retrasar ni impedir las acciones críticas de seguridad. ... Preservar íntegramente el flujo de seguridad existente. Preservar alertas, instrucciones y escalamiento. Si se crea trabajo abierto sobre un cliente cerrado, permitir la reapertura automática correspondiente. Registrar una causa específica de emergencia. Evitar casos duplicados ante reintentos. No interpretar automáticamente la emergencia como una nueva oportunidad comercial."

> "6.5 Handoff a operador ... La transferencia de conversación por sí sola no debe iniciar un nuevo ciclo. Si el flujo necesita crear un caso abierto para gestionar el handoff, permitir una reapertura automática auditada por esa causa operativa. Reutilizar trabajo existente cuando corresponda. No generar casos adicionales innecesarios. No considerar automáticamente el handoff como una nueva oportunidad comercial."

> "6.6 Agendamiento del chatbot ... Cuando el cliente confirma efectivamente una nueva visita mediante el flujo vigente: Permitir la reapertura automática si estaba cerrado. Crear la visita y actualizar el ciclo atómicamente. No reabrir por una simple consulta de disponibilidad. No reabrir si el agendamiento falla. Evitar duplicados ante reintentos o mensajes repetidos. Conservar todas las validaciones de agenda existentes."

### S18 — Postventa, garantía y continuidad de servicio

> "Antes de modificar las reglas automáticas relacionadas, realizar una investigación específica de este escenario: 'Vinieron ayer a reparar la caldera y sigue perdiendo agua'. Determinar cómo distingue actualmente Lumat entre: una nueva solicitud comercial; una continuación de un servicio anterior; un reclamo; una garantía; una atención de postventa; una emergencia relacionada con un servicio anterior. Revisar: Estado POSTVENTA y sus transiciones; clasificación de intención; creación y reutilización de casos; relaciones entre clientes, conversaciones, casos y visitas; historial del servicio anterior; auditoría; métricas comerciales y operativas; comportamiento actual del chatbot y del operador. Principios que deben preservarse: no perder la trazabilidad del servicio anterior; no transformar automáticamente una garantía en una nueva venta; no duplicar oportunidades comerciales injustificadamente; no impedir la atención de una reclamación o emergencia; diferenciar reapertura operativa de nueva oportunidad comercial cuando el modelo actual lo permita. Presentar un diagnóstico y una recomendación fundamentada. Si el modelo existente no permite distinguir estos conceptos sin cambios de producto, registrar la limitación y consultarme antes de introducir nuevos estados, relaciones, migraciones, clasificadores o políticas comerciales. No convertir F2 en un rediseño del sistema de garantías."

### S19 — Auditoría, trazabilidad, verificación y autorización

> "Toda reapertura debe poder identificar: cliente afectado; estado anterior y posterior; operación que motivó la reapertura; actor responsable; canal de origen; motivo; relación con el caso, visita o fusión cuando corresponda. Distinguir como mínimo: operador desde el panel; aprobación humana mediante el asistente; clasificación automática de nueva necesidad; emergencia; handoff; reserva confirmada desde el chatbot. Utilizar las estructuras existentes cuando sean suficientes. No introducir auditorías duplicadas ni registrar éxito sobre operaciones revertidas."

> "Completar las reproducciones y pruebas de F2: resolver los RED correspondientes a reglas aprobadas; conservar los casos que ya pasan como regresiones; mantener las pruebas de concurrencia con PostgreSQL real; probar ambos órdenes de ejecución; probar solicitudes simultáneas con el mismo request_id; verificar rollback ante fallos intermedios; verificar aprobaciones obsoletas; verificar que el servidor determina los efectos aprobados; verificar la presentación de confirmaciones en el panel; probar emergencias, handoffs, reservas y contactos ambiguos; comprobar que la recepción automática de WhatsApp no produce regresiones; verificar las garantías de L8; verificar que MCP permanece sin cambios de capacidades."

> "Ejecutar los gates establecidos en AGENTS.md: tests focalizados RED → GREEN; bash scripts/test.sh quick; bash scripts/test.sh shape; bash scripts/test.sh full en los límites establecidos; npm ci, npm run build y npm test si se modifica web/; verificación visual de los flujos modificados; verificación independiente por riesgos de concurrencia, seguridad y contratos; revisión nativa RDD cuando corresponda. No rebajar criterios de aceptación para conseguir tests verdes. Si una reproducción inicial necesita adaptarse porque la decisión de producto cambió, documentar la diferencia y preservar la cobertura del riesgo original."

> "Autorizo continuar la implementación local de F2 dentro del worktree existente, incluyendo cambios de backend y frontend necesarios, contratos A–D, correcciones de concurrencia, flujos automáticos según la política aprobada, pruebas, documentación y commits locales, actualización de la ficha ODD y Engram. ... No intervenir en Automatizaciones F8. No comenzar F1 ni las demás fases. No agregar herramientas al asistente o MCP. No relajar permisos ni aprobaciones. No introducir migraciones o dependencias sin autorización. No modificar datos históricos. No acceder a producción. No efectuar envíos externos reales. No ejecutar operaciones remotas. No realizar push, PR ni merge. No desactivar RDD. Si aparece una decisión nueva de producto, presentar la evidencia, la recomendación y sus consecuencias, sin detener el trabajo independiente autorizado."

## Tasks

T0 | S1-S19 | preparación: worktree, ficha, mirror Engram, Graph Check, superficies compartidas F8, riesgos, unidades | bc940fcfd, cebb58c2f
T1 | S1,S2,S4-S8 | reproducciones RED con PostgreSQL real, sesiones independientes y sincronización determinista; secuenciales y carreras, ambos órdenes; registrar reproducidas/no reproducidas | tests en tests/integration/test_customer_consistency_f2.py y tests/functional/test_customer_consistency_f2.py (37: 34 RED / 3 PASS antes de correcciones; se ajustan al contrato final y se commitean con las correcciones)
T2 | S1,S2,S6,S8,S12,S14,S15,S19 | dominio: estados de cierre canónicos y update_case; nuevo ciclo explícito vinculado a cliente/estado/operación; bloqueo de archivados con desarchivo explícito independiente; invariantes de merge; auditoría de reapertura con actor/canal/motivo/relación | TBD
T3 | S6,S7,S13 | concurrencia, locks e idempotencia: orden Customer → Case → User; revalidación bajo transacción; request_id transaccional con pruebas concurrentes reales; rollback/efectos parciales; sin duplicados ni auditorías falsas | TBD
T4 | S12,S13,S15 | backend panel: contratos A y D (confirm_new_cycle, request_id, 409 customer_archived/new_cycle_confirmation_required/request_id_reused), merge con confirmación y revalidación de resolución, compatibilidad con clientes activos y solicitudes antiguas | TBD
T5 | S14 | asistente: precondiciones/efectos de cases.create y customers.merge, autorización única por aprobación humana, stale por cambio de contexto, PlanCard con mensaje/efecto generado por servidor, sin nuevas tools/argumentos LLM, preservar expected_survivor_id/L8 | TBD
T6 | S4,S12,S13 | frontend panel: diálogos contextuales, conservar formulario al cancelar, evitar doble envío, request_id lifecycle, bloqueo de archivados con orientación de desarchivo, tests frontend y verificación visual/DESIGN_SYSTEM | TBD
T7 | S17,S19 | flujos automáticos WhatsApp/chat: contacto simple, nueva necesidad, ambigua, emergencia, handoff, reserva confirmada; atomicidad, dedupe, causas y auditoría; pruebas pinneadas y nuevas | TBD
T8 | S16 | cancelación: mantener semántica aprobada sin cambios; verificar scheduling.reschedule como hallazgo independiente y presentar evidencia/propuesta si rompe invariantes F2 | TBD
T9 | S18 | postventa/garantía/continuidad: investigación de "Vinieron ayer a reparar la caldera y sigue perdiendo agua", diagnóstico y recomendación; sin rediseño ni estados/migraciones sin aprobación | TBD
T10 | S19 | verificación integral: focalizados RED→GREEN, quick, shape, full en límites, frontend gates, evidencia de concurrencia/idempotencia/rollback/stale/L8/MCP, verificación independiente, RDD y reporte final | TBD

## Log

L3: Reproducción F2 (21-12-2026) con PostgreSQL real aislado (puerto 6371, project lumat-test-lumat-agent-odd-asistente-consistencia-f2): 37 tests nuevos en tests/integration/test_customer_consistency_f2.py y tests/functional/test_customer_consistency_f2.py; comando DATABASE_URL=postgresql+psycopg://app:app@localhost:6371/lumat TEST_ADMIN_DB_URL=postgresql://lumat:lumat@localhost:6371/lumat .venv/bin/python -m pytest ... -q; resultado real 34 failed / 3 passed (exit 1), log /tmp/f2-run.log. Secuenciales reproducidos: panel booking sobre finalizado/postventa/cancelado devuelve 200 y deja cliente cerrado con visita BOOKED; caso manual de panel sobre cerrado devuelve 200 y reabre silenciosamente a pendiente; archivado permite caso/visita en panel y cases.create del asistente sobre archivado; update_case con finalizado/cancelado no recalcula ni audita; merge de superviviente cerrado hereda caso abierto/visita BOOKED; emergencia/handoff sobre cerrado dejan FINALIZADO con caso escalado abierto; chat booking sobre cerrado deja FINALIZADO con visita BOOKED; cases.create del asistente sobre cerrado sin confirmación ejecuta y reabre. Evidencia pinneada que pasa: contacto entrante auto-desarchiva sin cambiar FINALIZADO; nueva necesidad clasificada en ciclo cerrado crea caso nuevo y reabre a pendiente. Carreras reproducidas con dos sesiones: caso manual→cierre, cierre→caso manual, booking→cierre, cierre→booking, cierre asistente→caso panel, handoff automático→cierre y cierre→handoff, archivado→creación de caso/booking; todas terminan en cerrado+abierto o archivado+abierto. Carrera NO reproducida: caso panel primero→cierre asistente (el FK KEY SHARE bloquea lock_customer del asistente; tras commit el asistente revalida trabajo abierto y rechaza; test queda como guardia de regresión). Aprobación obsoleta reproducida: aprobación cases.create emitida con cliente pendiente, cliente finalizado antes de aprobar, approve_plan recomputa contexto {id, archived} idéntico, consume y ejecuta, crea caso y reabre. Decisiones de contrato pendientes de aprobación del owner; tests sin commit.

L4: Corrección no contractual aprobada S8 aplicada: update_case ahora recalcula con CLOSING_CASE_STATUSES y customers.recalculate_customer_state reutiliza la misma definición canónica en lugar de listas literales duplicadas (app/services/cases.py y app/services/customers.py). 4 tests focalizados de update_case (integración y funcional, finalizado/cancelado) pasan GREEN. Resto de F2 (nuevo ciclo/archivado/merge/aprobaciones/carreras) espera aprobación de propuesta de contratos y de semántica de cancelación; sin cambios en HTTP, tools, MCP ni web todavía.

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

L5: Aprobaciones del owner (21-12-2026) para implementación local de F2: aprobadas propuestas A–D con condiciones de binding de confirmación a cliente/estado/operación, request_id opcional con garantías transaccionales y 409 request_id_reused, opción A para asistente con precondiciones/efectos y PlanCard, merge con confirm_new_cycle y revalidación de resolución, semántica actual de cancelación sin cambios y registro de reschedule como hallazgo independiente, política de flujos automáticos WhatsApp (simple no reabre, nueva necesidad/emergencia/handoff/reserva confirmada reabren con causa auditada, ambigua no), investigación obligatoria de postventa/garantía antes de cambiar reglas automáticas relacionadas, auditoría completa de reapertura por actor/canal/motivo/relación y verificación obligatoria. No migraciones/dependencias/producción/envíos reales/remotos/push/PR/merge; RDD activo.

L6: Hallazgos de investigación previa (read-only, 21-12-2026). Postventa/garantía: POSTVENTA solo es alcanzable desde FINALIZADO y es terminal; la derivación nunca produce POSTVENTA y el recálculo se detiene en clientes cerrados. Existe linaje de casos (origin_case_id), historial cliente/casos/visitas, ventana de garantía derivada de casos cerrados + service (case_ficha.py) y estados/fechas; pero el mensaje de una reparación reciente que sigue fallando ("Vinieron ayer a reparar la caldera y sigue perdiendo agua") no se clasifica determinísticamente como postventa/garantía: el gate de emergencia excluye "de agua" y el gate de reclamo no cubre garantía/postventa; la clasificación rescue solo reconoce garantia|postventa, y cualquier intención conocida no-cortesía sobre cliente cerrado fuerza caso nuevo y reapertura. No existe métrica que distinga nueva oportunidad de continuación (analytics cuenta conversaciones/handoffs/containment; possible_new_cycle es solo badge; origin_case_id no se usa analíticamente). Recomendación: no introducir estados/relaciones/migraciones/clasificadores nuevos en F2; preservar linaje/servicio/ventana de garantía y el comportamiento de clasificación existente, registrar la limitación y proponer política/ventana comercial en iniciativa separada. Reschedule: scheduling.reschedule no recalcula estado del cliente y no valida tiempo futuro; no crea BOOKED desde no-BOOKED (no produce nueva inconsistencia cerrado+BOOKED) pero mover una última visita futura al pasado deja cliente AGENDADO con derivación stale (debería ser PENDIENTE), y el chat manage no valida cerrado/archivado. Es hallazgo independiente adyacente; no se modifica en F2 sin propuesta/aprobación de ampliación.

L7: Decisión nueva de producto detectada al integrar panel (21-12-2026): el guard de dominio de update_case impide reabrir silenciosamente un caso cerrado cuando el cliente está en estado cerrado (NewCycleConfirmationRequired), para cumplir I1/I6. El test existente tests/functional/test_api_cases.py:214 (test_case_update_reopening_clears_close_time_and_restores_case) espera el comportamiento legado 200 al reabrir un caso de un cliente que quedó finalizado, y falla ahora. Recomendación: extender el mismo contrato de confirmación de nuevo ciclo a POST /panel/api/cases/{id}/update agregando confirm_new_cycle opcional (y request_id si se desea idempotencia) o, alternativamente, prohibir reabrir casos cerrados sobre clientes cerrados y exigir crear un caso nuevo con la confirmación ya aprobada; el asistente cases.update requeriría la misma precondición/efecto de nuevo ciclo que cases.create. Requiere aprobación de producto por ampliar el contrato aprobado A/C. No se modifica el contrato ni el test hasta decisión; el guard permanece para no dejar una vía de reapertura silenciosa.

L8: Implementación F2 integrada (21-12-2026): dominio T2+T3 (app/services/{customers,cases,scheduling,idempotency}.py, classify_intent): errores tipados, NewCycleAuthorization, guards archivado/cerrado, locks Customer→Case→User, recálculo con auditoría única state_derived (before/after, channel, reason, operation, relation), merge con resolución/expected_survivor_id y desafío, idempotencia transaccional request_id (advisory xact lock + auditoría permanente, replay/409 request_id_reused, challenges). Panel T4 (routes cases/appointments/clients): contratos A/B/D con 409 {code,message,customer_state} y commit de challenge; merge confirm_new_cycle; 131 passed + 1 fallo legado update_case (decisión pendiente L7). Asistente T5 (registry/agent_chat/cases audit): precondiciones cases.create {id,archived,state}, efectos server new_cycle/new_cycle_message, aprobación única, stale, archivado rechazado con unarchive explícito, merge con survivor/incoming_open_work/expected_survivor_id; effects expuestos en approval/PlanCard; 210 passed; unit merge actualizado GREEN. Frontend T6: request_id exportado y siempre enviado en createCase/createAppointment; confirm_new_cycle en merge; NewCycleConfirmationDialog contextual; AgendaPage/ClientFicha conservan datos al cancelar, evitan doble envío, rotan request_id según ciclo definido; PlanCard muestra solo effects.new_cycle_message del servidor; npm ci/build/test: 130 archivos/1750 tests GREEN; verificación visual Storybook de Agenda y merge OK (capturas /tmp/gentle-browser-1098481-g7.png y -g13.png). Flujos automáticos T7: classify_intent nueva necesidad con lock/auth auto_new_need; emergency auto_emergency con notificación post-commit/dedupe; handoff auto_handoff reutilizando caso; booking auto_chat_booking solo al confirmar, fallos/consultas no reabren; simple/ambiguous sin reabrir; pinned tests preservados; 278 tests focalizados GREEN. Gates: quick exit 0; shape HEAD exit 0; git diff --check 0; suite focalizada integrada solo falla test_api_cases update_case (decisión pendiente). Postventa y reschedule documentados en L6 (sin cambios de producto). MCP/catálogo y herramientas sin cambios. Pendiente: resolver decisión cases.update, full suite, verificación independiente y revisión RDD.

L9: Decisión del owner (21-12-2026) — OPCIÓN A aprobada para cases.update (no volver a preguntar):
"Reabrir un caso existente reactiva atención operativa del cliente, preservando identidad, historial, relaciones, visitas y trazabilidad; no crear caso nuevo ni nueva oportunidad comercial.
Caso cerrado + cliente activo: permitir reapertura con reglas existentes; recalcular estado; sin confirmación adicional de nuevo ciclo.
Caso cerrado + cliente cerrado: exigir confirmación explícita; sin ella panel responde 409 new_cycle_confirmation_required y no modifica caso/cliente/closed_at ni audita éxito; con confirmación válida reabrir mismo caso, limpiar closed_at vigente, reactivar cliente y recalcular estado en una única transacción; rollback completo ante fallo.
Caso cerrado + cliente archivado: primero regla de desarchivo explícito; no auto-desarchivar desde cases.update; desarchivar no implica reabrir caso/ciclo.
Ediciones que no generan trabajo abierto no piden confirmación. Detectar transición con estados de cierre canónicos/trabajo abierto.
Panel POST /panel/api/cases/{id}/update: ampliar con confirm_new_cycle opcional y request_id opcional; reutilizar mecanismo de challenge/idempotencia existente; vinculación a actor autenticado, cliente, caso, estado original cliente, estado original caso, operación y argumentos; si cambia precondición invalidar confirmación y reconsultar; no booleano aislado.
UI: reutilizar NewCycleConfirmationDialog; copy adaptado (ej.: “Este caso pertenece a un cliente finalizado. Al reabrirlo, el cliente volverá a tener atención activa. Se conservará el historial del caso.”; acciones Cancelar / Reabrir caso y reactivar atención); identificar caso/cliente, conservar formulario al cancelar, evitar dobles envíos, accesibilidad/design system.
Asistente cases.update: mismo mecanismo de precondiciones/efectos que cases.create; estado caso+cliente en contexto aprobado; efecto visible en PlanCard; una aprobación humana; revalidación bajo lock; stale sin efectos; preservar L8; sin nuevas tools/argumentos LLM/MCP.
Actualizar el test legado (sin eliminar/debilitar) y agregar cobertura: sin confirmación, con confirmación, cliente activo/cerrado/archivado, confirmación obsoleta, aprobación obsoleta asistente, cancelar diálogo, rollback fallo intermedio, reintentos mismo request_id, concurrencia, ausencia de casos/auditorías duplicadas, ediciones sin reapertura.
Persistencia/auditoría: distinguir creación de caso, nuevo ciclo operativo, reapertura de caso existente, continuación, nueva oportunidad; usar auditoría existente; no nuevas métricas comerciales/estados/garantías/migraciones."

L10: Instrucciones del owner (21-12-2026) para el cierre de F2 tras implementar cases.update: actualizar ficha/Engram (odd/asistente-consistencia-f2/tasks) con evidencia final; ejecutar focalizados nuevos + suites integradas F2/L8/concurrencia; ejecutar bash scripts/test.sh quick, shape y full sin exclusiones; si web cambia, npm ci, npm run build, npm test; verificación visual; verificación independiente de alto riesgo (concurrencia, locks, contratos, aprobaciones, idempotencia, flujos automáticos, regresiones); revisión nativa RDD vigente (RDD está on; no desactivar ni eludir); organizar commits locales coherentes en la rama F2 (Conventional Commits, sin Co-Authored-By/IA), incluyendo archivos nuevos sin trackear; no push/PR/merge; entregar informe final con requisitos MET/PARTIAL/NOT MET, matriz de comportamiento, evidencia exacta de tests/revisiones, riesgos residuales y pendientes transferidos (postventa/garantías y scheduling.reschedule). No implementar en F2 los hallazgos independientes registrados en L6 (postventa/garantías obs 7533 y scheduling.reschedule obs 7534).

L11: Implementación F2 completa y evidencia (21-12-2026):
- Opción A cases.update implementada (backend y frontend): dominio (app/services/cases.py update_case con request_id/confirm_new_cycle/challenge context={case_id, case_status}, Customer→Case locks, archived bloquea reapertura sin auto-desarchivar, reapertura mismo caso sin case.created, closed_at limpiado, estado derivado atómico, auditoría case.updated con reopen/channel/reason/operation/approved_customer_id/request y customer.state_derived con relation case_id; start_case_evaluation ahora bloquea Customer→Case y revalida bajo lock), idempotency (authorize_panel_new_cycle con context opcional en challenge), panel POST /panel/api/cases/{id}/update con request_id/confirm_new_cycle y request_args priority (gate de idempotencia también para priority-only con request_id), 409 new_cycle_confirmation_required (commit solo del challenge)/customer_archived/request_id_reused, asistente cases.update con precondiciones case+customer solo al reabrir, efectos reopen/new_cycle/new_cycle_message, una sola aprobación, stale sin efectos y pending unconsumed, sin nuevas tools/argumentos/MCP, frontend NewCycleConfirmationDialog case_reopen (label Reabrir caso y reactivar atención, caseLabel), ClientFicha conserva formulario al cancelar, reusa request_id en confirmación, evita doble envío, PlanCard solo muestra effects.new_cycle_message del servidor. Test legado test_api_cases.py actualizado al contrato confirmado. Corrección H4: recipient del evento case.created se lee por session.get(Customer, ...) como antes.
- Evidencia de verificación: focalizados F2/L8/concurrencia exit 0; bash scripts/test.sh quick exit 0; bash scripts/test.sh shape HEAD exit 0; bash scripts/test.sh full devuelve límite de entorno (infra/.env ausente en el worktree, no se leen/copian secretos) y la suite completa equivalente sin exclusiones (.venv/bin/python -m pytest tests/ -q con DATABASE_URL/TEST_ADMIN_DB_URL del contenedor aislado puerto 6371) exit 0; frontend npm ci, npm run build (tsc -b + vite) y npm test 130 archivos/1758 tests exit 0; verificación visual Storybook del diálogo case_reopen OK (/tmp/gentle-browser-1098481-g28.png). Verificación independiente gentle-ai-verify: S1–S19/L9-L10 MET salvo S13 PARTIAL por blocker F1 corregido (priority-only con request_id ahora pasa por idempotencia con tests de replay/409) y F2 preexistente de recálculo sin lock corregido en start_case_evaluation; send.py unlocked recalculate race verificado idéntico en baseline queda follow-up fuera de alcance; F3 _has_pending_instance_changes se conserva (protege ediciones en memoria con autoflush=False, sin defecto reproducible); F4-F7 menores/follow-ups.
- Límite de slice de commits: 11704 líneas cambiadas en 16 commits sobre origin/main (3 docs bc940fcfd..eee6e02c3 + 13 implementación 22b0354e9..dfd52bf69). Excede la guía de ~400 líneas por slice; límites registrados por área para publicación: dominio 22b0354e9..09d143802, panel API+contratos 663e76354..eda96ea6f, tests de dominio 0b4fee9fb, asistente+tests d1d7fc52d..d49de63d5, automatizaciones ead87038f, web panel fb52bab0d..c95d87281, web asistente dfd52bf69, docs. Sin push/PR/merge (decisión del owner). Riesgos residuales y pendientes transferidos: iniciativa postventa/garantías/continuidad (obs 7533), hallazgo scheduling.reschedule (obs 7534), race preexistente de recalculate_customer_state sin lock en send.py (idéntico en baseline), exposición de execution_context en _public_approval (preexistente), MergeBody sin request_id (contrato D aprobado solo confirm_new_cycle), ventana de crash entre commit y notificación en emergency post-commit (retry-safe por dedupe).

L12: Revisión nativa RDD y correcciones finales (21-12-2026): RDD on (global), no desactivado ni eludido. assess sobre el rango de implementación (baseRef eee6e02c3, committedOnly, escalate item 4 concurrencia) → reviewDue true (high_risk). inspect OK (37 paths); START del slice completo (lenses risk/resilience/readability/reliability) paró en lens_context_budget_exceeded (terminal: no se creó autoridad; continuación provista: revisar candidatos más pequeños por commit de trabajo). Se ejecutó la continuación ofrecida con el commit de dominio 22b0354e9 (checkout detached temporal, restaurado a la rama): lineage review-2c1ddea58a18f6fd, tier medium, 678 líneas, lentes risk/resilience/reliability con forecast pi_host_relay/model_runs 3 y refuter (1 run); cierre escalated (unknown_causality; acción del mantenedor informativa), sin aprobación. Hallazgos del refuter: R1-001 y R4-001 corroborados (refresh condicional de lock_customers/merge_customers podía ocultar un tombstone concurrente si otro cliente del par tenía edición pendiente), R3-001 corroborado (el digest de replay de merge_customers excluía new_cycle), R3-002 y R4-002 inconclusos. Correcciones aplicadas en commit 59f304988: lock_customers y merge_customers con populate_existing incondicional (refresh de todas las filas, como baseline); preservación de ediciones pendientes solo en locks de una fila (lock_customer/lock_case) para mantener el contrato autoflush=False y los tests pinneados de clientes; new_cycle incluido en merge_success_digest vía customers.new_cycle_authorization_identity; tests nuevos test_merge_rejects_concurrent_tombstone_even_with_pending_local_edit y test_merge_request_id_replay_binds_new_cycle_authorization. Gates tras el fix: focalizados (14 archivos) exit 0; bash scripts/test.sh quick exit 0; bash scripts/test.sh shape HEAD exit 0; suite completa .venv/bin/python -m pytest tests/ -q sin exclusiones exit 0. Los commits de trabajo restantes no se revisaron nativamente por el límite de presupuesto de contexto del proveedor (lens_context_budget_exceeded en el slice; cada revisión individual exige transacción y consentimiento propios): límite del proveedor registrado, cubierto por verificación independiente gentle-ai-verify y gates; RDD sigue on sin autoridad de revisión aprobada para los demás commits. Estado final rama odd/asistente-consistencia-f2: HEAD incluye el commit de fixes 59f304988 y este docs commit; sin push/PR/merge.

L13: Decisiones del owner (22-12-2026) para cerrar técnicamente F2 (acepta informe PARTIAL): (a) AUTORIZA eliminar la ventana de pérdida silenciosa de alertas de emergencia introducida por F2: registrar la NotificationOperation pendiente dentro de la misma transacción de seguridad (clave determinista compatible con la identidad real de la emergencia), procesarla inmediatamente después del commit, permitir recuperación por sweep, sin locks de negocio durante llamadas externas, sin envíos duplicados por competencia, sin nueva infraestructura de outbox si las estructuras actuales resuelven, sin registrar entregada una alerta solo encolada o intentada, sin migraciones/dependencias; distinguir persistencia durable / envío intentado / entrega confirmada / resultado desconocido / recuperación pendiente / fallo definitivo; pruebas RED/GREEN obligatorias con PG real y proveedores simulados (12 escenarios). (b) AUTORIZA continuar el lineage existente review-badc05e7f5cad915 sin abandonarlo ni desactivar RDD, por operaciones ofrecidas por el proveedor; no mezclar el R4 de emergencia con R4-001/R4-002 de la revisión nativa; completar primero el lineage si el orden técnico lo exige. (c) AUTORIZA corregir locks individuales (lock_customer, lock_case, populate_existing, identity map, ediciones pendientes, autoflush=False): refrescar tras el lock sin decisiones de autorización sobre estado obsoleto y sin descartar silenciosamente modificaciones locales legítimas; mantener orden global de locks; pruebas obligatorias listadas. (d) AUTORIZA completar merge: expected_survivor_id en la información de confirmación/validación (vincular actor, ambos clientes, estados, trabajo abierto, nuevo ciclo, operación y argumentos; invalidar si cambia la resolución) e idempotencia del endpoint merge con request_id: str | None = None en MergeBody (frontend actualizado lo envía; replay recupera resultado original, 409 request_id_reused, sin duplicados, sin requerir que el absorbido vuelva a estar activo para reconocer replay; compatibilidad con consumidores antiguos; sin migraciones). (e) AUTORIZA verificar/cerrar R4-001 mediante el flujo HTTP público de las 4 rutas (caso crear/reabrir, visita, merge) con sesión independiente; no cambiar comportamiento correcto solo por una interpretación histórica del candidato. (f) AUTORIZA investigar y corregir R1 (recalculate_customer_state sin lock en ambos caminos de send.py) si se demuestra que vulnera invariantes F2; no alterar entrega/dedupe/finalización/reintento; si es independiente, follow-up con evidencia. (g) R2 (execution_context) como iniciativa independiente de hardening si F2 no introduce ni agrava exposición; comparación defensiva baseline vs candidato; no registrar valores reales de tokens/datos sensibles; si F2 agrega exposición innecesaria, corregir la proyección nueva dentro de F2. (h) AUTORIZA merge local normal de origin/main local (9a9917692, PR #997 F8) en odd/asistente-consistencia-f2 una vez resueltas las correcciones, sin fetch ni operaciones remotas, verificando que F8 sigue siendo ancestro, árbol limpio, y preservando garantías F2+F8 (handoff, emergencias, notificaciones, reapertura, casos, continuidad, dedupe, contratos/tipos frontend). (i) Gates finales sobre árbol combinado: focalizados, regresión F2/F8/L8, concurrencia, quick, shape, full (equivalente aceptado con tests/_testdb.py si falta infra/.env, sin exclusiones/skips/timeouts reducidos/secretos/runner modificado), frontend npm ci/build/test, verificación visual, git diff --check, verificación independiente final de alto riesgo y revisión RDD aplicable; reportar recolectadas vs ejecutadas. (j) Completar cobertura RDD con matriz por unidad funcional y candidatos acotados; no inventar aprobaciones ni considerar aprobados lineages escalated o correction_required. (k) Permitido: implementación y correcciones locales, tests, commits locales convencionales, integración local de origin/main, worktrees temporales de revisión si el protocolo lo permite, actualización de ficha y Engram. Prohibido: push, PR, merge de F2 a main, operaciones remotas, producción, envíos reales, migraciones/dependencias, reescritura de historial, eliminar worktrees existentes, desactivar RDD, ampliar tools/MCP, comenzar F1/F3–F7, implementar postventa/garantías/reschedule como funcionalidades nuevas. Entregar informe de 16 puntos con veredicto READY FOR DELIVERY | PARTIAL | BLOCKED.

L14: Lineage RDD review-badc05e7f5cad915 COMPLETADO y aprobado (22-12-2026): candidato congelado f6e90c5f1..a5fe12142 (tier medium, 2077 líneas, 4 paths) con corrección acotada de 135 líneas de diff (presupuesto 200) en app/services/customers.py (+75/-35) y app/services/idempotency.py (+16/-9), commiteada en el worktree temporal /tmp/f2-rv-a5fe12142 como 051f992de (detached; la rama F2 no fue tocada). Contenido de la corrección: (1) locks: lock_customer/lock_customers/merge_customers refrescan siempre con populate_existing=True tras FOR UPDATE; antes capturan los valores pendientes propios de la sesión (_pending_local_values) y los reaplican tras el refresh (_reapply_pending), de modo que no se decide autorización con estado obsoleto y no se descartan ediciones locales legítimas; se eliminó la supresión condicional all-or-nothing de _has_pending_instance_changes; (2) R3-002: new_cycle_authorization_identity entra en merge_success_digest y expected_survivor_id entra en merge_base_digest/challenge; (3) R4-001: _write_challenge persiste el challenge en transacción propia corta (SessionLocal) para que sobreviva al rollback del 409. Flujo nativo: status -> correction plan (correction_lines 135) -> targeted validation (1 run) -> acknowledge-approved: authority burned, estado approved. Nota operativa: el collectBinding impreso se transcribió con un error de schema (https://gentle-ai.dev/schema/review-correction-plan/v1 vs gentle-ai.review-correction-plan/v1); la coincidencia exacta se verificó contra el archivo de sesión. Advisory findings no bloqueantes del validador (informativos, follow-up): R3-003 (challenge flushed y luego raise; depende de handler externo que commitee — en la rama las rutas commitean antes del 409; en el candidato congelado la corrección lo hace durable), R3-004 (tests unitarios del candidato sólo cubren canonicalización), R4-003 (recalculate_customer_state quitó el keyword confirmed_new_cycle sin shim de compatibilidad; ningún caller del repo lo usa).

L15: Cobertura de revisión nativa RDD por unidad (22-12-2026), todos los lineages con autoridad consumida y sin inventar aprobaciones:
| Unidad funcional | Commit/range candidato | Lineage | Resultado |
|---|---|---|---|
| Dominio clientes (T2) | 22b0354e9 | review-2c1ddea58a18f6fd (escalado previo) | escalated sin aprobación; hallazgos R1-001/R4-001/R3-001 corregidos en 59f304988; cubierto además por el lineage siguiente |
| Dominio + idempotencia | f6e90c5f1..a5fe12142 | review-badc05e7f5cad915 | approved con corrección acotada de 135 líneas (locks refresco+reaplicación, digests new_cycle/expected_survivor_id, challenge durable) |
| Locks + challenge digest | 761dbc7e7 (base 54c6e86ae) | review-9deb35ad0ca57d1c | approved, 0 correcciones; advisories informativos de compatibilidad rolling (challenge digest cambia) |
| Emergencia durable | 54c6e86ae (base a119be1ae) | review-90a32569d1211a03 | correction_required (R3-001/R3-002/R4-UNGURADED) → corrección 55 líneas (guard post-commit + clasificación SMTP) → approved |
| Merge request_id + challenges HTTP | bf6c4438a (base 761dbc7e7) | review-e0dd2ab4c7a60f7a | approved, 0 hallazgos |
| Merge + send lock | bace2fc6c (base bf6c4438a) | review-980ac3b7fa224ed4 | approved; advisory informativo sobre un test de concurrencia |
| Panel API + guardas dominio | a5fe12142..dfcad4cfc (09d143802+663e76354+dfcad4cfc) | review-d1e9c7a63a80e126 | correction_required (3 hallazgos CRITICAL sobre replay de priority) → corrección 9 líneas (priority dentro del gate idempotente) → approved |
| Flujos automáticos WhatsApp | ead87038f (base d49de63d5) | review-ca53560dca5fd438 → recover scope_changed → review-3646386759831962 | correction_required (R4-001 pérdida de alerta) → correcciones 114 + 32 líneas (enqueue durable en tx de seguridad, despacho sweep, notice admin en entrega confirmada, guard duplicados) → approved |
| Asistente aprobaciones | d1d7fc52d (base 0b4fee9fb) | review-06281e26df1a3438 | correction_required (whitelist de effects rompía contrato público) → corrección 13 líneas (preservar todos los effects) → approved |
| Frontend web | ead87038f..dfd52bf69 | review-3e71dde35e0c9db3 | approved; advisories informativos (body obsoleto en confirmación de reapertura, second requestId en AgendaPage, rama request_id_reused muerta en preview) |
| Fix 59f304988 | 3e608a019..59f304988 | assess: medium, under_budget, reviewDue false | no requerida; lógica refinada y aprobada en 761dbc7e7 |
| Tests dominio 0b4fee9fb | 3443 líneas | assess: medium, under_budget, reviewDue false | no requerida (solo tests) |
| Tests panel eda96ea6f | 1251 líneas | assess: medium, under_budget, reviewDue false | no requerida (solo tests) |
| Merge local origin/main (F8) | 2e2ff38ce..8a470bdfe (4008 líneas, 48 paths) | intento de revisión | assess high (hot_path webhook ingest) reviewDue true; ejecución terminó en "native process timed out" del proveedor, sin lineage ni autoridad; F8 ya venía revisada y mergeada a origin/main vía PR #997; el diff de entrega F2 vs origin/main no incluye F8. Integración verificada por 361 tests focalizados, suite completa y verificación independiente. |
Correcciones derivadas de las revisiones aplicadas a la rama: 03c7e6680 (guard post-commit + SMTP ambiguo), 86a538c7b (priority dentro del gate idempotente), ae2590665 (clasificación SMTP refinada: conexión rechazada definitiva), b52764b4d (preservar todos los effects públicos). El lineage review-ca53560dca5fd438->review-3646386759831962 usó recover de alcance (scope_changed) documentado; la corrección compacta de ese candidato histórico no se replicó en la rama porque la rama ya contiene la implementación completa aprobada (54c6e86ae + 03c7e6680).

L16: Gates finales y estado de entrega (22-12-2026) sobre HEAD b52764b4d (árbol combinado F2+F8 + correcciones derivadas de las revisiones nativas): `bash scripts/test.sh quick` exit 0; `bash scripts/test.sh shape f6e90c5f1` exit 3 (superficies de forma app/models.py y db/migrations/082_ops_heartbeats.sql, provistas por F8/main → full obligatorio); suite completa con derivación oficial `eval "$(TEST_POSTGRES_PASSWORD=lumat .venv/bin/python tests/_testdb.py env)"` + `.venv/bin/python -m pytest tests/ -o addopts="" -q` → 6652 passed, 0 failed, 0 skipped, 3 warnings, exit 0, 1421s (23:41), log /tmp/f2-final3-full.log (6652 tests recolectados; `bash scripts/test.sh full` sigue bloqueado sólo por require_env_file al faltar la copia local del archivo de entorno del worktree, no leída ni copiada); frontend sobre árbol combinado npm test 130 archivos/1775 passed y npm run build OK (sin cambios web posteriores al merge); git diff --check exit 0; verificación visual Storybook del diálogo case_reopen OK en sesión previa (/tmp/gentle-browser-1098481-g28.png; sin cambios de markup/CSS posteriores). Antecedente: ejecución sobre 86a538c7b dio 6646 passed/3 failed (2 de test_emergency_notify por clasificación OSError demasiado amplia → corregida en ae2590665; 1 de test_api_conversation_media_send por interferencia de un `quick` concurrente sobre la misma DB) y el reintento siguiente sufrió timeouts de test por carga extrema del host (load ~60, otras suites de otros worktrees); ambos reintentos y el resultado final limpio quedan registrados. Verificación independiente gentle-ai-verify (133 probes propias + suites focalizadas, sobre 8a470bdfe): emergencia durable MET, locks MET, merge idempotencia MET, challenges HTTP MET, send.py MET (advisory deliver_all_pending sin caller productivo), integración F8 MET, restricciones MET (60 ToolDefinition sin cambios; F2 no agrega migraciones/dependencias/MCP; sin secretos); sin bloqueantes. Estrategia de entrega propuesta (no ejecutada, sin push/PR/merge): PRs encadenados por unidad funcional con revisión nativa por slice ya cubierta: (1) dominio+locks+idempotencia+senda (22b0354e9..bace2fc6c + fixes), (2) panel API+contratos+frontend (663e76354..dfd52bf69 + bf6c4438a + 86a538c7b), (3) asistente+aprobaciones (d1d7fc52d, d49de63d5, b52764b4d), (4) automatizaciones+emergencias (ead87038f, 54c6e86ae, 03c7e6680, ae2590665), cada uno con tests y docs; el merge local de origin/main (8a470bdfe) no forma parte del diff de entrega contra origin/main (F8 ya está en main vía PR #997). Riesgos residuales y advisories informativos registrados en L15; pendientes independientes: postventa/garantías (obs 7533), scheduling.reschedule (obs 7534), hardening de execution_context (R2), advisories UI (body obsoleto en confirmación de reapertura, newRequestId duplicado en AgendaPage, rama request_id_reused muerta en preview) y compatibilidad de challenges pendientes ante cambio de digest en despliegue rolling.

L17: Revisión acotada de integración y estrategia de publicación (22-12-2026), rama odd/asistente-consistencia-f2, sin push/PR/merge. Estado Git verificado: HEAD 275ae9f06, árbol limpio, 31 commits sobre origin/main (9a9917692), 0 behind; merge 8a470bdfe tiene por segundo padre 9a9917692 (F8, PR #997) ya ancestro de origin/main; diff de entrega vs origin/main = 45 archivos, +15333/-346 (app 3448, tests 9611, web 1520, docs 836). (1) Verificación independiente de la integración F2+F8 (gentle-ai-verify, 4 estados: 9a9917692, 2e2ff38ce, 8a470bdfe, 5f98e13ac; base común f6e90c5f1): MET en los 11 criterios (persistencia durable, recuperación por sweep, ausencia de duplicados por competencia, clasificación SMTP, resultados desconocidos, fallback de notificaciones, _send_operation_email + despacho de emergencia, automatizaciones F8, continuidad de handoff, sin llamadas externas bajo locks, contratos/tipos frontend); el merge en notifications.py conserva ambos lados sin hunks perdidos ni debilitados; F8-only files sin cambios por el merge; tests ejecutados: 43 + 16 + 28 + 82 + 25 + 22 + 8 y frontend build exit 0 + 297 vitest. (2) Verificación independiente acotada del delta post-verify (03c7e6680, 86a538c7b, ae2590665, b52764b4d): MET en las 4 preguntas (errores post-commit contenidos; SMTP ambiguo sin reintento ni duplicado; prioridad dentro del gate idempotente sin debilitar autorización; preservación de effects sin exponer información nueva, whitelist retirada pero el payload ya exponía execution_context en el baseline) + 132 tests unit; 2 advisories preexistentes (A1: ConnectionAbortedError/ssl.SSLError/OSError genéricos clasificados definitivos en outcome_is_unknown; A2: operaciones no-emergencia usan el heurístico inline de process_operation). (3) Cobertura RDD pendiente COMPLETADA: candidato acotado de integración en worktree temporal /tmp/f2-rv-integration (base origin/main 9a9917692 + las 7 superficies compartidas de HEAD: emergency.py, cases.py, notifications.py, notify.py, send.py, api.ts, types.ts; 1193 líneas), lineage review-f1d79624003dba9d, tier medium, lentes risk/resilience/reliability (forecast pi_host_relay, 3 model_runs) + refuter (1 run) → correction_required con 2 hallazgos CRITICAL introduced: R3-001 (outcome_is_unknown clasificaba como desconocido cualquier httpx.TransportError y cualquier SMTPServerDisconnected: una falla SMTP durante el saludo/login marcaba la alerta de emergencia permanently_failed y el sweep ya no la recuperaba) y R4-001 (el digest de update_case contenía priority solo si el llamador lo replicaba en request_args; un llamador directo con request_id y nueva prioridad recibía éxito sin aplicar el cambio). Corrección de 30 líneas de diff (presupuesto 200) commiteada en la rama como 275ae9f06: send_email marca outcome_unknown=False en fallas previas al envío del cuerpo (connect/saludo/STARTTLS/LOGIN); outcome_is_unknown honra el marcador booleano y trata ConnectError/ConnectTimeout/PoolTimeout/ProxyError/UnsupportedProtocol como definitivos (SMTPServerDisconnected sin marca sigue ambiguo); update_case deriva priority a base_args antes del spread de request_args (digests HTTP sin cambio). RED 10 fallos/25 pasos → GREEN 133 passed en 4 archivos focalizados, quick exit 0; validador dirigido 1 run → approved con advisory informativo R4-002 (el enqueue fija el WhatsApp del owner en operation.recipient; si estaba vacío al encolar, los reintentos no releen la configuración) → acknowledge-approved, autoridad consumida (authority burned). Conteo final: 10 lineages RDD aprobados y consumidos (9 previos + review-f1d79624003dba9d). (4) Gates finales sobre 275ae9f06: suite completa con derivación oficial de tests/_testdb.py → 6662 passed, 0 failed, 0 skipped, 3 warnings, exit 0, 1187.51s (19:47), log /tmp/f2-full-r3r4.log; quick exit 0 (3232 unit); shape f6e90c5f1 exit 3 (superficies de forma de F8/main); git diff --check exit 0; frontend sin cambios (npm test 1775 passed + build OK sobre el árbol combinado, sin diff web posterior salvo el merge). (5) Comparación de solo lectura con odd/automatizaciones-notificaciones (tip ae2c22da2, 22 commits sobre origin/main 9a9917692, sin tocar): solapamiento real en 4 archivos (notifications.py +428, notify.py 286 líneas cambiadas, api.ts +10, types.ts +88); `git merge-tree` reporta conflicto textual en app/services/notify.py y auto-merge en notifications.py, api.ts y types.ts; incompatibilidad semántica de fondo: la otra iniciativa reemplaza el modelo de alerta única durable por fan-out por destinatario (claves case:{id}:emergency:{canal}:{destinatario}), envía dentro de la sesión de seguridad sin yield_transaction ni sweep, y sustituye notify.owner_whatsapp/owner_email por categorías globales NotificationRecipient; añade migraciones 087/088, app/models.py, app/config.py y serializers (superficies de forma). Estrategia confirmada: entregar F2 primero y que la otra iniciativa integre el nuevo main después. (6) Estrategia de publicación evaluada (sin ejecutar): Estrategia A (PR única, base origin/main, head 275ae9f06, 31 commits, 45 archivos, +15333/-346) recomendada: preserva el árbol verificado y las 10 autoridades RDD, sin estados intermedios ni reescritura; el trabajo del revisor puede seguirse commit a commit (31 commits convencionales con tests y docs en la misma unidad). Estrategia B (4 PRs por unidad funcional) NO es viable con el historial actual sin reescribir: las unidades no son rangos contiguos (panel API 663e76354/dfcad4cfc y web fb52bab0d..dfd52bf69 quedan entre el dominio y sus correcciones; el merge 8a470bdfe está en la posición 25; las correcciones de cada unidad viven después: 59f304988/761dbc7e7 para locks, 86a538c7b+275ae9f06 para priority, b52764b4d para effects, 03c7e6680/ae2590665+275ae9f06 para SMTP; 275ae9f06 cruza dos unidades), y cualquier prefijo intermedio arrastraría defectos ya corregidos (árboles nunca verificados por la suite completa). Variante de prefijos contiguos (5 PRs: 1..8, 9..12, 13..16, 17..24, 25..31): mecánicamente posible pero expone defectos intermedios en main hasta el último PR, deja fuera de cobertura RDD exacta a los árboles intermedios, y el PR que incluye 8a470bdfe mostraría el contenido de F8 (4008 líneas) como diff hasta que el PR anterior se fusione. Riesgos residuales sin cambios: pendientes independientes (postventa/garantías obs 7533, scheduling.reschedule obs 7534, hardening R2 de execution_context), advisories informativos (R4-002, A1, A2, colisión de challenge pendiente por cambio de digest en despliegue rolling, body obsoleto en confirmación de reapertura, newRequestId duplicado en AgendaPage, rama request_id_reused muerta, deliver_all_pending con lock durante I/O sin caller productivo). Veredicto: READY FOR PUBLICATION (a la espera de autorización explícita del owner para push/PR/merge).
