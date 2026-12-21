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

## Tasks

- T0 — S16 · Recuperación de contexto, verificación Git y worktree F1 sobre origin/main 806a06074 · inline · (commit de la ficha)
- T1 — S17, S18 · Diagnóstico del código integrado (panel, asistente, dominio, Automatizaciones, UI) y matriz comparativa de 22 escenarios · explorer
- T2 — S13, S17 · Propuesta de reglas centralizadas, contratos HTTP, UX e impacto en notificaciones · inline
- T3 — S10, S2, S3, S4 · Implementación de reglas de dominio centralizadas de elegibilidad de reintento · pending (requiere aprobación del owner)
- T4 — S2–S10 · Implementación panel + asistente homologados reutilizando las reglas de dominio · pending (requiere aprobación del owner)
- T5 — S11 · Experiencia del operador en ConversationThread y componentes relacionados · pending (requiere aprobación del owner)
- T6 — S14 · Pruebas RED→GREEN→REFACTOR y gates (quick, shape, full en límites, frontend si aplica) · pending
- T7 — S15 · Cierre ODD, verificación independiente y revisión RDD aplicable · pending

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
