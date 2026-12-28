# F3 — Diseño técnico y plan de implementación

**Documento**: `odd/analysis/f3/diseno-tecnico-y-plan-f3.md`
**Fecha**: 2026-12-26
**Estado**: diseño técnico cerrado sobre el mandato del owner (13 decisiones P aprobadas con condiciones). **No autoriza implementación.** No se escribió código, ni tests, ni datos, ni ramas, ni commits.
**Documentos previos preservados intactos**: `odd/analysis/f3/consolidacion-maestra.md` (obs 7605) y `odd/analysis/f3/verificacion-productiva-f3.md` (obs 7610/7611).

---

## A. Resumen ejecutivo

El owner aprobó la dirección de producto de las 13 subdecisiones P-01…P-13 con modificaciones y condiciones. Esta etapa convierte esa aprobación en **diseño técnico reconciliado contra el código real** y en un **plan de 13 unidades** con dependencias, pruebas y criterios de aceptación.

**Base de análisis**: `origin/main = c98985cac` (2026-12-25), extraído a `/tmp/f3-design`. Motivo: es el árbol integrado más nuevo; `HEAD` local (`f6e90c5f1`, 101 commits atrás) tiene además cambios ajenos sin commitear que no se tocan. Los hallazgos de la auditoría siguen vigentes sobre esta base: los archivos de F3 casi no cambiaron entre la base auditada (`a97feb674`) y `origin/main` (solo `emergency.py`, `serializers.py`, `api.ts` y el bloque de automatizaciones/notificaciones).

**Hallazgo decisivo de esta etapa (cierra HN-05)**: producción corre `ec136cb49` (release 2026.12.11, PR #995), **103 commits por detrás de `origin/main` y anterior a F1 y F2** (162 archivos difieren). `app/services/idempotency.py` **no existe en el commit desplegado**: se añadió en `a5fe12142` (F1). Por tanto el `after.request = 0` observado en producción **no es un fallo de instrumentación ni de persistencia: es diferencia de versión**. Consecuencia para todo el plan: la evidencia productiva Q-01…Q-15 describe el código **pre-F1/F2**, y el despliegue de F3 llevará además F1, F2, F8 y notificaciones — el riesgo de release deja de ser "solo F3".

**Contradicciones reales entre lo aprobado y el código actual** (detalle en §H, sin cambios silenciosos):
1. **P-04 (conversaciones)**: se aprobó elegibilidad `ADMIN + OPERADOR`; hoy `ASSIGNABLE_ROLES_BY_DOMAIN["conversations"] = {OPERADOR}` (`users.py:139-142`) y producción no tiene ningún operador.
2. **P-04 (técnico sin configuración)**: se rechazó la disponibilidad automática sin horario; hoy `_validate_interval` (`scheduling.py:106-107`) trata **cero filas de disponibilidad como "siempre disponible"** y `open_slots_for_assignment` (`:359-361`) no filtra `active`.
3. **P-01**: los nodos del bot escriben por `set_conversation_state` sin lock, versión ni auditoría, y `closure_gate` emite una transición **`BOT→CLOSED` que no está en `LEGAL_TRANSITIONS`** (`conversations.py:45-49`). La matriz hay que definirla incluyendo esa transición (o prohibirla), y el `closed_at` nunca se limpia al reabrir.
4. **P-02**: `get_or_create_conversation` (`state.py:153-186`) sí busca una conversación abierta, pero **no hay invariante ni índice** que impida dos simultáneas; el handoff (`handoff.py:150-155`) no asigna responsable ni notifica.
5. **P-03**: no existe **ningún** filtro de archivados en `automation.py`, `notifications.py`, `time_triggers.py`, `followup.py`; y `get_or_create_customer` (`customers.py:390-401`) auto-desarchiva en el inbound. Además `reschedule` **no** tiene guard de archivado (sí lo tiene `book`, `scheduling.py:507`).
6. **P-06**: `delete_user` (`users.py:221-265`) nulea 11 columnas de atribución y solo bloquea visitas `BOOKED`; el guard de último admin vive en la ruta (`users.py:253`), no en el dominio; sin locks ordenados.
7. **P-08**: `_store_classification` (`classify_intent.py:230-271`) escribe crudo y **sobrescribe con `None` en cada turno clasificado** — destruye prioridad/estado válidos; es exactamente lo que P-08 prohíbe.
8. **P-10**: el gate de idempotencia existe en `origin/main` pero **no** cubre más que 4 operaciones; `toggle-active` es un flip no idempotente (`users.py:294-297`); `bulk-close` (`appointments.py:158-190`) devuelve strings por ítem y commitea por ítem.
9. **P-11**: **no hay un solo exception handler** en `app/`; conviven `detail` string (mayoría de las 27 rutas), `detail={"code","message"}` en 8 módulos, `{"field","detail"}`, y el 422 por defecto de FastAPI que **eco de `input`**. Cambiar `detail` de string a objeto **no es aditivo**: hay consumidores (frontend `api.ts`, tests, MCP, asistente) que lo leen como string.
10. **P-13**: hay **dos** pines que fijan `en_atencion` (`test_api_cases.py:404` y `:726-738`), no solo uno como decía la consolidación.

**Decisiones de diseño resueltas** (técnicas, sin producto nuevo): estrategia de error **aditiva con canal paralelo `error`**, no reemplazar `detail`; una conversación abierta por cliente garantizada con **lock asesor por cliente** (no hace falta migración); excepción manual de agenda para técnico sin configuración implementada como **parámetro explícito + auditoría** (no requiere columna nueva); matriz de transiciones con `BOT→CLOSED` reconocida para el nodo de cierre y emergencia como **excepción documentada**; autorización por operación separada de elegibilidad del destino; sin migraciones en F3.

**Decisiones complementarias**: el owner resolvió **D-1…D-6** el 2026-12-26 (§L). No quedan preguntas de producto abiertas: lo que permanece son condicionantes de **evidencia/verificación** (B-09, B-14, B-15) y la **estrategia de despliegue** (D-4: release intermedia independiente antes de F3).

**Veredicto**: **F3 — TECHNICAL DESIGN COMPLETE WITH CONDITIONS** (condiciones listadas en §I y §L; ninguna bloquea el inicio de las unidades de la Ola 1).

---

## B. Referencias y estado real del repositorio

| Ref | Valor | Uso |
| --- | --- | --- |
| **Base de análisis** | `origin/main = c98985cac` (2026-12-25 13:52 -0300, merge #1012 `odd/notif-advisories`) | todo el diseño apunta a este árbol; extraído en `/tmp/f3-design` con `git archive` (sin crear worktree ni cambiar de rama) |
| HEAD local (main) | `f6e90c5f1` (2026-12-20, merge #996), **101 commits detrás** de `origin/main`, con cambios ajenos sin commitear (skills, `ClientFicha.tsx`/test, `web/src/types.ts`, `odd/tasks/lumat-mcp.md`, handoffs) | no se toca; no se usa como base |
| Producción desplegada | `ec136cb49` (2026-12-20 12:55, merge #995 `release/2026.12.11`), **103 commits detrás** de `origin/main`, **anterior a F1 (#999), F2 (#998), F8 (#997)** | la evidencia Q-01…Q-15 describe este código; no confundir con `origin/main` |
| Base auditada original | `a97feb674` (merge F1 #999) | auditorías H-01…H-39 y consolidación |
| Diff F3 relevante `a97feb674 → origin/main` | solo `chat/nodes/emergency.py`, `panel/api/serializers.py` (6 líneas), `web/src/api.ts` (10 líneas) y el bloque automatizaciones/notificaciones (`automation.py`, `notifications.py`, `time_triggers.py`, `AutomationRecipesPage`, `Settings`) | los hallazgos de F3 siguen vigentes; hay que revisar el filtro de archivados en el bloque de notificaciones (nuevo, 1 600 líneas) |
| Worktrees | `/home/stefan/repos/lumat-agent-odd-panel-respaldos-f2` (d0ee91427), `/home/stefan/repos/lumat-agent-review-f2-slices` (d31123c66, detached) | ajenos; no se tocan |
| Documentos | `odd/analysis/f3/consolidacion-maestra.md`, `odd/analysis/f3/verificacion-productiva-f3.md` | preservados intactos |
| Engram | 7570/7573/7574/7575 (F3 base), 7578–7600 (auditorías), 7602 (handoff), 7605 (consolidación), 7610/7611 (verificación productiva), **7615** (dirección del owner) | trazabilidad |
| MCP | 21 herramientas read-only (`app/mcp/catalog.py:33-54`, `_definition` exige `read_only` y `tier=="default"`) | se mantiene sin cambios en F3 |

Nota de estado: `origin/main` ya trae F1 (`idempotency.py`, retry) y F2 (dominio de clientes, locks, merge) y F8; **nada de eso está desplegado**. Cualquier afirmación de "producción se comporta así" debe leerse como "producción en `ec136cb49`".

---

## C. Registro definitivo de decisiones del owner

| ID | Tema | Estado | Contenido normativo aprobado |
| --- | --- | --- | --- |
| **P-01** | Transiciones de conversación | **Aprobada** | Mantener estados; **una única puerta de escritura**; matriz explícita; limpiar `closed_at` al reabrir; rechazar `assign` en cerradas salvo reapertura explícita; **auditar todas las transiciones, incluidas las de nodos**; documentar excepciones de emergencia; no crear estados sin necesidad demostrada |
| **P-02** | Continuidad y atención humana | **Aprobada** | Una conversación abierta por cliente **dentro de su ámbito vigente**; handoff **con responsable y notificación**; **advertir** (no impedir) cerrar con casos abiertos; independencia entre ciclo de conversación y ciclo de caso; **comportamiento seguro sin responsable elegible** (no perder ni abandonar la solicitud) |
| **P-03** | Clientes archivados | **Aprobada con condiciones** | Eliminar desarchivados implícitos por operaciones administrativas secundarias; mantener historial; advertir compromisos antes de archivar; excluir archivados de automatizaciones/notificaciones según **catálogo explícito**; **diferenciar administración de recontacto legítimo del cliente por WhatsApp**. **Condición**: antes de retirar el auto-unarchive de F2, analizar el flujo "archivado vuelve a escribir" y presentar recomendación específica (identidad, historial, conversaciones, automatizaciones, auditoría); no asumir política definitiva de reactivación por recontacto |
| **P-04** | Elegibilidad de usuarios y responsables | **Aprobada con modificaciones** | **HN-01 resuelto**: conversaciones = **ADMIN + OPERADOR activos**; casos = ADMIN + OPERADOR + TECNICO activos; **ejecución de visitas técnicas = TECNICO activo**; configuración de disponibilidad = técnicos activos **sujeta a permisos del actor**. La elegibilidad del destinatario **no amplía** los permisos del actor. **Modificación**: técnico activo **sin configuración horaria NO está automáticamente disponible** para reserva automática; no ofrecer horarios automáticos sin configuración suficiente; **excepción manual explícita y autorizada** con condiciones y auditoría; no modificar retroactivamente compromisos existentes; verificar impacto en chatbot, agenda, panel, asistente, automatizaciones y servicios compartidos |
| **P-05** | Advertencias de consecuencias | **Aprobada** | **Mecanismo compartido de consulta de impacto** antes de operaciones administrativas relevantes: casos abiertos, visitas futuras, conversaciones activas y otros compromisos justificados; aplica a desactivación, eliminación, cambio de rol, archivo y equivalentes; **advertir antes de confirmar**; no reasignar ni cancelar automáticamente; **no sustituir restricciones de integridad** por advertencias; irreversibles pueden mantener bloqueo |
| **P-06** | Eliminación y desactivación de usuarios | **Aprobada con condiciones** | Desactivación habitual; eliminación **excepcional**; referencias operativas bloquean si hay dependencias vigentes incompatibles; referencias históricas conservan atribución; auxiliares se eliminan solo cuando corresponda. **Verificar expresamente**: sesiones de panel, accesos MCP, tokens/autorizaciones, **ejecuciones del asistente en curso**, automatizaciones y operaciones pendientes, **revalidación de permisos tras desactivar**. **B-09 se mantiene condicionante** hasta evidencia suficiente. No diseñar borrados indiscriminados ni migraciones implícitas |
| **P-07** | Contrato de montos | **Aprobada** | `NULL` = desconocido/pendiente; `0` = cero explícito; rechazar negativos con error de validación; límites compatibles con la representación numérica del frontend (2^53-1 cuando corresponda); distinguir límite técnico de eventual límite comercial; no inventar montos ni convertir `NULL` en cero; documentar ambigüedad de unidad/precisión |
| **P-08** | Clasificación IA | **Aprobada con condiciones** | Validación **independiente por campo**; conservar válidos; descartar inválidos; **preservar el último valor válido**; **registrar descartes en auditoría**; no inventar equivalencias; **`priority NULL` = ausencia de prioridad definida**; **no** convertir `NULL` en `media`; **definir explícitamente el comportamiento de `service`** fuera de contrato; un campo inválido **no debe destruir información válida** ni invalidar toda la clasificación |
| **P-09** | Temporalidad y agenda | **Aprobada** | Zona operativa única desde el setting vigente (**America/Santiago**); comparaciones en **UTC**; **fuente de tiempo inyectable y comprobable**; permitir reprogramar `BOOKED`, **incluidas vencidas**; no generar modificaciones retrospectivas silenciosas; restricciones comerciales de anticipación **solo en la oferta automática del chatbot**; diferenciar automatización de operaciones manuales autorizadas; contemplar DST y consistencia entre canales; no modificar fechas históricas almacenadas |
| **P-10** | Idempotencia | **Aprobada en su principio, con investigación previa obligatoria** | Proteger operaciones con efectos duplicables; determinar idempotencia por **efecto de negocio**, no por frecuencia observada; `bulk-close` por ítem; **`toggle-active` no idempotente** y preferir semánticas explícitas activar/desactivar cuando sea compatible; reutilizar mecanismos antes de crear. **Investigación previa HN-05**: determinar ausencia de uso / diferencia de flujos / instrumentación / persistencia / versión / otra causa. **Investigar localmente**; si requiere evidencia productiva nueva, documentar exactamente qué falta |
| **P-11** | Contrato de errores | **Aprobada con compatibilidad obligatoria** | Catálogo compartido de códigos; mensajes sanitizados y comprensibles; diferencias entre validación, permisos, conflicto, límites, estado inválido y fallo interno; resultados estructurados en operaciones masivas; interpretación programática por agentes y adaptadores. **Cambiar `detail` de string a objeto NO es automáticamente aditivo ni compatible**; inventariar consumidores y proponer evolución que preserve compatibilidad o identifique explícitamente la ruptura; **no aprobar rupturas implícitas**; B-14 sigue condicionante de observabilidad |
| **P-12** | Alineación del panel | **Aprobada con condiciones** | Extender proyecciones existentes cuando alcance; **ocultar** acciones no autorizadas; **deshabilitar** acciones incompatibles con el estado; **advertir** consecuencias; **no replicar reglas de negocio en el frontend**; validación efectiva en servidor; respetar `web/DESIGN_SYSTEM.md` y skills; **priorizar por gravedad**, no por volumen insuficiente. **B-15 es limitación de evidencia**, no impedimento artificial para resolver inconsistencias demostradas |
| **P-13** | Vocabulario de estados y prioridades | **Aprobada** | **Excepciones legacy vacías**; solo valores oficiales en nuevas escrituras; compatibilidad de lectura histórica; solo normalizaciones sintácticas justificadas (trim, lowercase); **`en_atencion` no es estado válido de escritura**; **NO se aprueba `normal → media`**; no introducir alias semánticos sin evidencia y autorización; identificar todos los consumidores y tests incompatibles; documentar el cambio contractual y su impacto |

### C.1 Decisiones complementarias definitivas del owner (2026-12-26)

| ID | Tema | Estado | Contenido normativo aprobado |
| --- | --- | --- | --- |
| **D-1** | Recontacto de cliente archivado (condición de P-03) | **Aprobada con condiciones** | Mantener al cliente **archivado** ante un nuevo mensaje; preservar identidad e historial; **transferir la atención a un humano**; **notificar al equipo**; **no** crear casos ni visitas automáticamente; reactivación **exclusivamente explícita**. **Condición obligatoria**: las reglas de exclusión de archivados **no deben impedir** la notificación ni la atención del propio recontacto; no duplicar clientes ni perder mensajes |
| **D-2** | Ejecuciones en curso al desactivar usuarios (B-09) | **Aprobada con modificaciones respecto de la opción A** | Impedir nuevas ejecuciones; **revocar sesiones y accesos**; **no entregar resultados sensibles después de una revocación**; **revalidar autorización antes de ejecutar efectos sensibles todavía pendientes**; preservar resultados y auditoría de operaciones ya confirmadas; una autorización inicial **no** es autorización permanente. Sin infraestructura de cancelación distribuida; solución proporcional con mecanismos existentes y atención explícita a concurrencia, límites transaccionales y carreras entre autorización y ejecución. **Una simple comprobación inicial de `actor.active` no es suficiente.** B-09 permanece como condicionante de evidencia y verificación |
| **D-3** | Excepción manual de disponibilidad (P-04) | **Aprobada con restricciones** | Solo **ADMIN u OPERADOR autorizado**; **motivo obligatorio**; **auditoría obligatoria**; **nunca** mediante reservas automáticas del chatbot; **nunca** para técnicos desactivados; **nunca** ignorar solapamientos ni conflictos existentes; no omitir otras restricciones de integridad. La excepción resuelve **exclusivamente** la ausencia de configuración horaria suficiente |
| **D-4** | Estrategia de despliegue | **Aprobada: release intermedia independiente** | Antes de desplegar F3 debe existir una estrategia separada para validar la base que incluye F1, F2 y los demás cambios de la referencia elegida; la release intermedia requiere inventario exacto de cambios, migraciones pendientes, dependencias, compatibilidad, estrategia de reversión y verificación productiva posterior. El desarrollo local de F3 avanza independientemente. **No** autoriza preparar ni ejecutar un despliegue, acceder a producción ni operaciones remotas |
| **D-5** | Compatibilidad de `detail` (P-11) | **Aprobada opción A** | Mantener el contrato existente de `detail` **sin fecha de deprecación**; el canal `error` es **aditivo**; no cambiar silenciosamente tipo, contenido, estructura ni semántica de `detail`; no introducir rupturas contractuales |
| **D-6** | Cancelación de visitas vencidas (P-09) | **Aprobada opción A** | Mantener el **bloqueo de cancelación** de visitas vencidas desde el chatbot; permitir su **reprogramación** según P-09; mantener la gestión de **cancelaciones retrospectivas** bajo intervención humana autorizada; no modificar retrospectivamente estados históricos |

**Detalles pendientes de resolución** (no bloquean y ya no requieren al owner): `service` fuera de contrato (P-08 → §G.4); condiciones y auditoría de la excepción manual de agenda (P-04 → §G.5, ahora con las restricciones de D-3); semántica de `toggle-active` (P-10 → §G.6); estrategia de `detail` (P-11 → §G.2, ahora con D-5). B-09, B-14 y B-15 **siguen** siendo condicionantes de evidencia/verificación: la aprobación de D-2 no los resuelve.

---

## D. Matriz de trazabilidad P / D / H / HN / T / B / Q → unidades

| P | Estado | D originales | Hallazgos H | HN (nuevos) | Técnicas T | Bloqueos B (estado) | Evidencia Q | Unidades |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P-01 | Aprobada | D10 | H-22, H-23, H-24, H-28, H-06 | — | T-01, T-11 | B-12 resuelto | Q-12, Q-14 | U7 |
| P-02 | Aprobada | D10 | H-25, H-26, H-27, H-29 | HN-01 (resuelto por P-04) | T-01, T-11 | B-12 resuelto | Q-12, Q-05 | U7, U8 |
| P-03 | Aprobada con condiciones | D11 | H-30, H-31, H-32, H-13 | — | T-05, T-11 | B-13 resuelto (n=1) | Q-13, Q-12 | U9, U3 |
| P-04 | Aprobada con modificaciones | D4, D5, D6 | H-07, H-08, H-09, H-10, H-11 | HN-01 (cerrado por el owner) | T-01, T-03, T-04, T-13 | B-05, B-06, B-07 resueltos | Q-05, Q-06, Q-07 | U4, U5 |
| P-05 | Aprobada | D4, D5, D6, D11, D12 | H-10, H-13, H-32 | — | T-09 | B-05, B-06, B-08, B-13 resueltos | Q-05, Q-06, Q-08, Q-13 | U3 |
| P-06 | Aprobada con condiciones | D12 | H-12, H-14 | HN-04 (sesiones ~60 d) | T-03, T-11 | B-08 resuelto; **B-09 condicionante** | Q-08, Q-09 | U6 |
| P-07 | Aprobada | D3 | H-04, H-06 | — | T-01, T-12 | B-03 resuelto | Q-03 | U1 |
| P-08 | Aprobada con condiciones | D9, D3 | H-05, H-06 | — | T-11, T-01 | B-04 resuelto (atribución indeterminada) | Q-04, Q-02 | U2 |
| P-09 | Aprobada | D7 | H-15, H-16, H-17 | — | T-01, T-12 | B-10 resuelto | Q-10 | U10 |
| P-10 | Aprobada en principio + investigación previa | D8 | H-18, H-19, H-20, H-21 | HN-05 (resuelto: versión), HN-03 (ruido) | T-02, T-10 | B-11 resuelto | Q-11 | U11 |
| P-11 | Aprobada con compatibilidad obligatoria | D14 | H-36, H-37, H-38 | HN-03 (fuera de F3) | T-07, T-08 | B-14 condicionante | Q-14 | U12 |
| P-12 | Aprobada con condiciones | D13 | H-33, H-34, H-35, H-02, H-08 | HN-02 (uso mínimo) | T-09, T-10, T-13 | B-15 condicionante | Q-15, Q-14 | U13 |
| P-13 | Aprobada | D1, D2 | H-01, H-02, H-03, H-06 | — | T-01, T-06, T-12 | B-01, B-02 resueltos | Q-01, Q-02 | U1, U12, U13 |

Cobertura: los 39 hallazgos H y los 5 HN quedan asignados a una unidad; ninguno queda huérfano. HN-03 (ruido WS) queda **fuera de F3** por decisión de alcance (§I).

---

## E. Diferencias respecto de las recomendaciones originales

1. **P-04 — elegibilidad de conversaciones**: la recomendación original proponía mantener `{operador}`; el owner **amplió a `{ADMIN, OPERADOR}`** y con eso cerró HN-01. Cambia el contrato aprobado del dominio (`ASSIGNABLE_ROLES_BY_DOMAIN["conversations"]`) y la validación de autoasignación: `BOT→HUMAN` deja de ser ilegal para un admin.
2. **P-04 — técnico sin configuración**: la recomendación original era "documentar el statu quo (agendable)" (opción A). El owner **la rechazó en ese punto**: sin configuración suficiente **no** se ofrecen horarios automáticos; existe **excepción manual explícita y autorizada**. Consecuencia: `_validate_interval` (`scheduling.py:106-107`) y `open_slots_for_assignment` cambian de semántica (cero filas ⇒ **no** disponible automáticamente), lo que **es un cambio de comportamiento del chatbot y de la agenda**.
3. **P-06 — eliminación**: la recomendación original admitía "opción A (tres niveles) con desactivación habitual". El owner añadió **verificación expresa** de seis superficies (sesiones, MCP, tokens, ejecuciones en curso, automatizaciones/pendientes, revalidación de permisos) y **condiciona B-09**; no se toca el borrado hasta tener evidencia de B-09 o decidir el chequeo explícito. Eso descarta la opción B ("prohibir siempre") por ahora.
4. **P-10 — base del catálogo**: la recomendación original proponía fijar el catálogo "según exposición real (Q-11)". El owner **prohíbe** fundarlo en la frecuencia observada: **por efecto de negocio**. Añade **semántica explícita activar/desactivar** (no solo flip) y exige **investigación previa de HN-05** antes de extender el mecanismo.
5. **P-11 — evolución del contrato**: la recomendación original decía "aditivo con `detail: {code, message}`". El owner **corrige** que cambiar `detail` de string a objeto **no es aditivo**; exige inventario de consumidores y estrategia que preserve compatibilidad o declare la ruptura. El diseño (§G.2) abandona esa recomendación y adopta **canal paralelo `error`** manteniendo `detail` intacto.
6. **P-08 — `service`**: la recomendación dejaba `service` sin lista blanca y con límite/fallback. El owner exige **definir explícitamente** el comportamiento de `service` fuera de contrato (resuelto en §G.4 como contrato de longitud + no destructivo) y prohíbe explícitamente `NULL→media`.
7. **P-13 — pines**: la recomendación mencionaba un test (`test_api_cases.py:715-738`); hay **dos** (`:404` y `:726-738`). Se actualizan ambos.
8. **P-02 — cierre con casos abiertos**: la recomendación original proponía "advertir (no bloquear)" en el servicio; el owner precisa que la independencia entre ciclos es normativa y que el cierre **no** se bloquea. Se implementa como **advertencia previa por el mecanismo compartido de P-05**, no como validación de dominio.
9. **P-09 — vencidas**: la recomendación alineaba "chatbot = dominio"; el owner solo aprueba **reprogramar** `BOOKED` vencidas. El bloqueo del chatbot a **cancelar** vencidas se mantiene (se consulta en §L si debe levantarse).
10. **P-03 — auto-unarchive**: la recomendación original proponía retirarlo (T-05). El owner **lo condiciona**: primero el análisis del recontacto y una recomendación; no se asume política definitiva. T-05 deja de ser "retirar" y pasa a ser "analizar y proponer".
11. **Orden**: se mantiene la propuesta de 5 olas con dos ajustes justificados (§J): la **consulta de impacto (U3)** sube al comienzo de la Ola 2 porque tres unidades posteriores la consumen; el **catálogo de códigos de error** (no el handler) se define como módulo compartido en la Ola 1 para que las unidades 1–11 no inventen códigos ad hoc, mientras el grueso de P-11 (U12) queda en la Ola 5.

---

## F. Arquitectura objetivo y responsabilidades por capa

Principio rector: **una sola fuente de verdad en servicios de dominio**; los adaptadores traducen, autorizan y presentan, no deciden reglas.

| Capa | Módulos | Qué decide (fuente de verdad) | Qué NO decide |
| --- | --- | --- | --- |
| **Dominio — casos** | `app/services/cases.py` | vocabulario oficial (status/priority), contrato de monto, longitud/validez de `service`, elegibilidad de responsable (llamando a `users`), transición de estado del caso, idempotencia de create/update | quién puede pedirlo (eso es del adaptador), cómo se muestra |
| **Dominio — usuarios** | `app/services/users.py` | `ASSIGNABLE_ROLES_BY_DOMAIN`, `eligible_responsible_user`, `list_assignable_users`, reglas de desactivación/eliminación, invariantes de integridad (último admin, referencias), revalidación | qué rol tiene el actor (viene del adaptador), UI de advertencia |
| **Dominio — agenda** | `app/services/scheduling.py`, `technician_schedule.py` | elegibilidad del técnico (existencia + rol TECNICO + `active`), disponibilidad efectiva (incluida la regla de "sin configuración" y la excepción manual), ventana/anticipación **solo** si el canal es oferta automática, temporalidad válida con `now` inyectado y zona operativa única | zona del navegador, formato de presentación, TTL de oferta (sigue en el nodo de chat) |
| **Dominio — conversaciones** | `app/services/conversations.py` | **única puerta de transición** (`change_state`), matriz `LEGAL_TRANSITIONS` ampliada, `assign` con estado, versión y auditoría, limpieza de `closed_at`, reasignación en handoff, replay por `request_id` | motivo del handoff (lo aporta el nodo), texto de la notificación |
| **Dominio — clientes** | `app/services/customers.py` | catálogo de operaciones permitidas/restringidas en archivados, condiciones de archivo, política de recontacto (cuando el owner la defina), identidad/merge, `allowed_transitions` efectivo | cómo se advierte en la UI |
| **Dominio — impacto compartido** | **nuevo** `app/services/impact.py` (nombre propuesto) | consulta agregada de compromisos por entidad (cliente, usuario, conversación): casos abiertos, visitas futuras, conversaciones activas, compromisos, notificaciones/automatizaciones pendientes | decisión de bloquear o advertir (eso lo dice cada operación) |
| **Dominio — idempotencia** | `app/services/idempotency.py` | clave, lock asesor, digest de argumentos, metadata de éxito, challenges, error `request_id_reused` | qué operación lo invoca (lo decide cada servicio) |
| **Contrato de errores** | **nuevo** `app/errors.py` (catálogo) + handler en `app/main.py` | códigos estables, clase de recuperabilidad, sanitización, mapeo dominio→HTTP | mensajes contextuales de la UI (los arma el frontend) |
| **Adaptador panel (HTTP)** | `app/panel/api/routes/*`, `serializers.py`, `panel/api/deps.py`, `panel/deps.py` | **autorización del actor** (sesión, rol, `active`, `is_locked`), forma de la respuesta, proyecciones (opciones válidas, asignables, transiciones legales, impacto), traducción de errores de dominio | reglas de negocio; hoy las duplica (p. ej. `to_user_dict` sin elegibilidad) y deja de hacerlo |
| **Adaptador asistente (chat/tools)** | `app/chat/nodes/*`, `chat/state.py`, `chat/assistant/tools/registry.py` | autorización por canal, propuestas/precondiciones del asistente, redacción | matriz, validaciones, elegibilidad — hoy `closure_gate`, `handoff`, `emergency` y `_store_classification` escriben fuera del dominio; pasan a llamar al dominio |
| **Adaptador MCP** | `app/mcp/catalog.py`, `adapter.py`, `server.py`, `services/mcp_connections.py` | catálogo cerrado read-only (21), resolución de acceso, revocación | nada nuevo en F3; solo verifica que las operaciones de lectura sigan funcionando con las proyecciones ampliadas |
| **Frontend** | `web/src/api.ts`, páginas, hooks, `toneMaps.ts`, `shared/CaseActions.tsx` | presentación, estados de envío, advertencia visual, deshabilitar/ocultar | validez de la operación (backend) — hoy duplica catálogos y reglas |

Reglas que **permanecen en el adaptador** (no se mueven al dominio, por diseño):
- **Autorización del actor por canal**: panel (sesión + rol + `active` + `is_locked`), chatbot (reglas de `registry.py` sobre propuestas y aprobaciones), MCP (`resolve_access` y rol/`mcp_enabled`). Son capacidades distintas; el dominio recibe ya el `actor` resuelto y solo valida elegibilidad del **destino**.
- **Capacidades propias**: el asistente no escribe visitas (diferencia legítima preservada), MCP es solo lectura, la oferta automática del chatbot tiene lead/ventana/TTL.
- **Presentación**: textos, tonos, ocultar/mostrar, formato de fecha/monto.

Reglas que **se mueven al dominio** (hoy duplicadas o ausentes, por decisión aprobada): catálogo de estados/prioridades y monto usable en escritura; elegibilidad de responsable y técnico; estado válido para asignar conversación; regla de disponibilidad sin configuración; guard de archivado en `reschedule`; filtro de archivados en automatizaciones/notificaciones; `closed_at` en reapertura.

---

## G. Contratos de dominio y compatibilidad

### G.1 Sin migraciones en F3
Ninguna decisión aprobada exige cambio de esquema y la etapa no lo autoriza. Todo lo diseñado se implementa sobre columnas existentes:
- **Una conversación abierta por cliente** → sin índice único nuevo (no hay migración): se garantiza con `pg_advisory_xact_lock` por `customer_id` dentro de la transacción de ingesta, más la consulta existente `get_or_create_conversation` (`chat/state.py:153-186`). Documentado como invariante de aplicación hasta que exista migración aprobada.
- **Excepción manual de agenda** → sin columna nueva: parámetro explícito en la operación + fila de auditoría `appointment.manual_configuration_exception`.
- **Impacto (P-05)** → sin tabla: consultas de lectura agregadas sobre `cases`, `appointments`, `conversations`, `commitments`, `notification_operations`, `domain_events`.
- **`request_id` en auditoría** → sigue en `after` (JSON) como hoy; sin columna.
- **Durable "in progress"** → no se agrega (ninguna decisión lo exige; ver §G.6).
- Candidatos que **sí** exigirían migración y quedan **fuera de alcance** (documentados): `CHECK` en `cases.status/priority/amount`, `Appointment.technician_id` NOT NULL alineado al modelo, unicidad/exclusión en `technician_availability`, índice `archived`/`active_version`, restricción de `request_id` en `audit_log`.

### G.2 Errores (P-11) — estrategia de compatibilidad
Inventario real (código `origin/main`): **27 módulos de ruta**; 3 shapes convivendo:
- **A. `detail` string** — mayoría (`auth.py:84`, `users.py:52`, `clients.py:188`, `cases.py:141`, `projects.py:54`, `chat.py:92`, `kb.py:67`, `settings.py:443`…).
- **B. `detail={"code","message"}`** — `appointments.py:139,141,218,260-332`, `cases.py:203`, `clients.py:278,282,305`, `technician.py:67,72,124`, `notifications.py:393,401`, `calendar_templates.py:69,72`, `notification_recipients.py:56-104`, `conversations.py:963-985`.
- **C. `detail={"field","detail"}`** — `automation_rules.py:33`.
- **D. 422 FastAPI por defecto** (`{"detail":[{type,loc,msg,input,url}]}`) — sin handler; **eco de `input`** (p. ej. `test_api_scheduling.py:669`).
- **≈40 códigos estructurados** distintos en `app/` (25 de ruta + 15 de dominio de retry).
Consumidores: `web/src/api.ts` (`ApiError` lee string u objeto, **no** lista: `api.ts:80` excluye `Array.isArray(detail)` y cae a JSON crudo), el asistente (`registry.py` colapsa a `str(exc)`), MCP (`mcp/server.py:166` arma su propio `{code,message}`) y tests.

**Decisión de diseño (reemplaza la recomendación original de cambiar `detail`)**: evolución **aditiva con canal paralelo**:
1. Se mantiene `detail` **exactamente como hoy** en las respuestas existentes (string u objeto, según ruta). Ningún consumidor actual se rompe.
2. Se agrega un campo nuevo de nivel superior `error`: `{"code": "<estable>",

**Nota de implementación (U0, commit 12a8b0ca5)**: el canal en respuestas **legacy**
(`HTTPException`/`RequestValidationError`) quedó **opt-in por ruta**
(`install_error_handlers(app, envelope_paths=())`, vacío en `create_app`): **103 tests** del suite
afirman la igualdad exacta del cuerpo de error y añadirlo globalmente rompería ese contrato fijado.
`DomainError` (tipo nuevo, sin rutas todavía) lleva el canal siempre. error.message es **siempre** el mensaje por defecto del catálogo (texto estático auditado; nunca texto de ruta, excepción o paráfrasis: una lista negra de palabras no es una frontera, ver b83c8fcc2). Cada unidad migrada agrega sus
rutas y U12 reconcilia los cuerpos fijados. Verificado con comparación antes/después: 6 respuestas
reales idénticas en status, headers y detail. "message": "<sanitizado>", "category": "validation|permission|conflict|limit|state|not_found|internal", "retryable": true|false, "retry_class": "safe|after_input|unknown_outcome"}`. Ausente cuando no hay conflicto que reportar (éxito y errores 401/403 de sesión existentes pueden llevarlo también de forma aditiva).
3. **Catálogo único** en `app/errors.py`: reutiliza los ~40 códigos existentes (no se renombra ninguno) y añade los nuevos necesarios (`invalid_case_status`, `invalid_case_priority`, `invalid_amount`, `ineligible_responsible`, `ineligible_technician`, `technician_not_configured`, `invalid_visit_datetime`, `conversation_closed`, `customer_archived`, `archived_operation_restricted`, `user_delete_blocked`, `request_id_reused`, …).
4. **Handler global** en `app/main.py`: mapea excepciones de dominio → status + `detail` compatible + `error`. Reglas: validación de valor → 422; regla/estado/transición → 409; no encontrado/FK conocida → 404 (o 422 si es referencia de entrada); permiso → 403; interno → 500 sin stack. Donde hoy existe `detail` dict con `code`, el handler **reutiliza el mismo** para no duplicar.
5. **Sanitización**: un `RequestValidationError` propio elimina `input` del 422 (cambio de payload en un campo que la UI no muestra; los tests de 422 deben ajustarse si lo afirmaban); se prohíbe `str(exc)` en respuestas (se enumera y reemplaza por mensaje del catálogo; los `detail=...` con `str(exc)` pasan al mensaje genérico de su código).
6. **Operaciones masivas** (`bulk-close`): resultado estructurado por ítem `{id, ok, outcome, error:{code,message}}` **dentro** del mismo sobre `{"closed","failed","results"}` (aditivo; los strings `error` por ítem se conservan si un consumidor los lee).
7. **Rupturas declaradas**: ninguna en esta estrategia. Quedan explícitamente **no aprobadas**: migrar `detail` string a objeto, renombrar códigos existentes, cambiar status 200-de-bulk a 207/400. **D-5** confirma: `detail` se mantiene **sin fecha de deprecación**, el canal `error` es estrictamente aditivo y no se cambia silenciosamente tipo, contenido, estructura ni semántica de `detail`.

### G.3 Proyecciones del panel (P-12, T-13) — aditivas
Se **extienden** las respuestas existentes; no se crean endpoints nuevos:
- `GET /panel/api/cases` (`cases.py:145-159`): `users` pasa a ser **proyección de asignables** (`{id, username, name, role}` con elegibilidad) en lugar de `{id, username}` de todos; se agregan `statusOptions` y `priorityOptions` (del catálogo de dominio) y `canEditStatus`/`canEditPriority`/`canEditAmount` por acción si el owner quiere ocultar por rol. compatibilidad: consumidores que esperaban `users[].id/username` siguen funcionando (campos extra).
- `GET /panel/api/clients/{id}`: `users` igual; `states` sigue; `allowed_transitions` **filtradas por trabajo abierto** (hoy mapa puro, `serializers.py:70`).
- `GET /panel/api/conversations`: agregar `canAssign`/`canChangeState`/`allowedTransitions` por ítem (matriz del dominio) y `takeable` (derivado de la matriz) para que la UI no ofrezca acciones ilegales.
- `GET /panel/api/technicians`: filtrar por `active` (hoy `users.py:182-190` no lo hace) y ampliar con `role`/`active`; `GET /panel/api/users` mantiene su forma (admin-only).
- Nuevo **`GET /panel/api/impact?entity=customer|user|conversation&id=…`**: consulta compartida de P-05 (solo lectura). Es un endpoint nuevo; el owner aprobó "mecanismo compartido" y el principio de no crear abstracciones innecesarias: se justifica porque 4 pantallas lo consumen. Alternativa sin endpoint: incrustar el impacto en las proyecciones existentes (más payload). Se elige **endpoint** por ser de lectura y opcional; se anota en §L como decisión técnica reversible.
- Frontend: deja de mantener catálogos propios (`shared/CaseActions.tsx:15` 4 estados, `toneMaps.ts`, `ConversationThread.tsx:484` `takeable = state !== "human"`); usa las proyecciones.

### G.4 Contrato de `service` y clasificación (P-08)
`service` es `VARCHAR(100)` libre, sin catálogo aprobado (producción: máx 32, 21 NULL, 0 fuera de límite). **Contrato de dominio propuesto**: `service` es texto opcional, `1..100` caracteres tras `trim`, sin otro vocabulario. Validación de clasificación **por campo e independiente**:
- Para cada campo del resultado del clasificador (`status`, `priority`, `service`): si es válido contra el contrato → se escribe; si es inválido o ausente → **se descarta** y se **preserva el valor previo** (no se escribe `None`); si el caso es nuevo → fallback por campo (`status` = `abierto` si el caso no tiene estado; `priority` = `NULL`; `service` = `NULL`).
- Cada descarte se **audita** (`case.classification_discarded` con campo y motivo; **sin** el valor crudo si pudiera contener texto libre: se registra el campo, la longitud y el motivo, no el contenido).
- Un campo inválido **no invalida** los demás ni el turno.
- `priority NULL` se conserva como "sin prioridad definida"; **nunca** `media`. No hay equivalencias.

### G.5 Elegibilidad, disponibilidad y excepción manual (P-04)
- Catálogo: `ASSIGNABLE_ROLES_BY_DOMAIN = {"conversations": {ADMIN, OPERADOR}, "cases": {ADMIN, OPERADOR, TECNICO}}`; técnico de visita y de configuración de horario = `role TECNICO` + `active` (la configuración de disponibilidad **además** exige permiso de actor, que ya aplica la ruta: `require_admin_json`/`require_tecnico` según corresponda; se verifica en U5).
- La elegibilidad del destino **no** amplía permisos del actor: `validate_assignment` conserva la regla "operador solo a sí mismo" y deja de bloquear a admin (que ahora sí es elegible como destino en conversaciones).
- **Técnico sin configuración**: deja de ser "siempre disponible". `_validate_interval` (`scheduling.py:106-107`) y `open_slots_for_assignment` deben considerar "sin configuración suficiente" = **sin disponibilidad efectiva**; `open_slots_for_assignment` filtra además `active` (`:359-361`).
- **Excepción manual explícita y autorizada** (aprobada por **D-3**): parámetro opcional `allow_unconfigured_technician: bool = False` en `book`/`reschedule` del panel. Restricciones **normativas** de D-3: solo actor **ADMIN u OPERADOR autorizado**; **motivo obligatorio**; **auditoría obligatoria** `appointment.manual_configuration_exception` con actor, técnico, visita y motivo; **nunca** mediante reservas automáticas del chatbot; **nunca** para técnicos desactivados; **nunca** ignorar solapamientos ni conflictos existentes (el chequeo de solape/conflicto y las demás restricciones de integridad se ejecutan igual); la excepción resuelve **exclusivamente** la ausencia de configuración horaria suficiente; **no** modifica visitas existentes (no retroactivo).

### G.6 Idempotencia (P-10)
Mecanismo reutilizado (`idempotency.py`): lock asesor `panel-op:<actor>:<operation>:<request_id>`, `args_digest` canónico, `request_metadata` en `after["request"]` de la auditoría de éxito, `find_success_audit` para replay, `RequestIdReusedError` (409). **No** hay claim durable de "en curso"/"fallo" ni columna; no se agrega (ninguna decisión lo exige).
- Catálogo por **efecto de negocio** (no por frecuencia): operaciones con efecto duplicable = `appointments.reschedule`, `appointments.cancel`, `appointments.close`, `bulk-close` (por ítem, con `request_id` por ítem o por lote), técnico `close`/`en_route`/`arrived`, `technician_schedule.set`, `availability.add`, `cases.archive/unarchive/ack/evaluation`, `users.create/toggle/delete/patch`, `customers.profile/consent/state/archive/unarchive`, `notifications.retry`, `settings.write`. Se implementa **extendiendo el mismo gate**, no creando otro.
- **`toggle-active`**: no idempotente por naturaleza. Se añade `active: bool | null` al cuerpo (si viene, fija el valor; si no, conserva el flip actual) → compatible. Alternativa futura: endpoints `POST /users/{id}/activate|deactivate` (no se crean en F3).
- **`bulk-close`**: resultado por ítem; el lote no es atómico hoy (commit por ítem) y **no se cambia** (evitar cambio transaccional no aprobado); se documenta y se agrega idempotencia por ítem.
- **Frontend**: extender `requestId()` a las operaciones nuevas (hoy en 7: state, send, template, retry, createAppointment, merge, createCase) — mapa en T-10.

### G.7 Temporalidad (P-09)
- Zona operativa única: `settings.get_hours_timezone(session)` (`settings.py:1144`, default `America/Santiago`) usada por el **dominio** de agenda; el `timezone` que envía el panel (`appointments.py:119,135,238,322`) deja de usarse para **decidir** (se conserva como dato de visualización si el contrato lo necesita). `local_start` se deriva con la zona operativa; comparaciones en UTC.
- `now` **inyectable** en `book`, `reschedule`, `cancel`, `close`, `availability` (parámetro opcional `now=None` con default `datetime.now(timezone.utc)`) y comprobable en tests. Rechazar pasado en `book`/`reschedule` (nuevos), permitir reprogramar `BOOKED` vencidas.
- **D-6**: el chatbot mantiene bloqueada la **cancelación** de visitas vencidas (`manage.py:381-390` para cancelar); la **reprogramación** de vencidas sí se permite (P-09). Las cancelaciones retrospectivas quedan bajo intervención humana autorizada (panel); no se modifican estados históricos.
- El chatbot conserva lead (`get_booking_lead_minutes`, 120 por defecto) y ventana de atención (`business_window`/`fits_business_window`) **solo** para la oferta automática; el panel/dominio no las aplica.
- DST: se conserva la validación de zona (`_zone`, `local_interval`) y se añade prueba de cambio de hora.

### G.8 Vocabulario (P-13)
`status` escribible = los 8 canónicos (`CASE_STATUS_VALUES`); **sin** `en_atencion`. `priority` escribible = `{baja, media, alta, urgente}` **o vacío (`NULL`)**; **sin** `normal`. Normalización sintáctica permitida: `trim` + `lowercase`. Lecturas tolerantes (valores históricos como vienen). Superficie de consumidores a revisar: `shared/CaseActions.tsx:15`, `toneMaps.ts:4,31,52,56`, `ClientFicha.tsx:202-205,1331`, `ConversationThread.tsx:273-275`, `ConversationsList.tsx:39-44`, `personas/classify.md`, `prompts.py:101-102`, `serializers.py`, `export.py:119-120`, `registry.py`, y los 2 pines en `tests/functional/test_api_cases.py:404` y `:726-738`.

---

## H. Investigaciones técnicas y evidencia

### H.1 HN-05 — por qué `after.request` no tiene filas en producción (RESUELTO)
**Causa: diferencia de versión.** `ec136cb49` (desplegado) **no contiene** `app/services/idempotency.py` (`git cat-file -e ec136cb49:app/services/idempotency.py` → no existe). El archivo entra en `a5fe12142` "feat(idempotency): add transactional request_id replay and new-cycle challenges", integrado en `origin/main` con F1 (#999). `git rev-list --count ec136cb49..origin/main` = 103, y 162 archivos difieren entre producción y `origin/main`. Descartadas por evidencia: ausencia de uso del mecanismo (no existe el código), problema de instrumentación o de persistencia (el código no está), diferencia entre flujos (irrelevante si no existe). **No requiere evidencia productiva nueva.** El `request_id` que sí aparece en producción (231 filas: `message.*`, `conversation.*`) pertenece al flujo de mensajes/conversación (F1 anterior / previo), no al gate del panel. Acción: extender el gate en `origin/main` es seguro; la verificación empírica del gate solo podrá hacerse tras desplegar F1/F2+F3.

### H.2 Matriz de transiciones y `BOT→CLOSED` (hallazgo nuevo de código)
`LEGAL_TRANSITIONS` (`conversations.py:45-49`): `BOT→{HUMAN}`, `HUMAN→{BOT,CLOSED}`, `CLOSED→{BOT}`. Pero `closure_gate.py:186-202` llama `set_conversation_state(CLOSED, cause="farewell", actor="bot")` → **`BOT→CLOSED` ocurre y no es legal en la matriz**; en producción es la transición de nodo más frecuente (16 eventos `bot->closed: farewell`). Decisión de diseño: la matriz **incluye** `BOT→CLOSED` como legal (cierre por despedida) y se audita; `HUMAN→HUMAN` y `BOT→BOT` siguen rechazadas; `CLOSED→HUMAN` permanece ilegal **salvo** la excepción de emergencia documentada (ver H.3). Se documenta la matriz completa en U7 y se prueba.

### H.3 Emergencia (excepción documentada)
`graph.py:188-196` enruta `strong_hit` directo a `emergency` sin pasar por `ownership_gate`; `emergency.py:68-186` hace `set_conversation_state(HUMAN, cause="emergency_strong_hit", actor="system")` sin lock de conversación ni bump de versión, y audita `conversation.emergency_detected` + `notify_admins`. En producción: 2 eventos. Decisión: la emergencia es una **excepción legal documentada** de la matriz (permite pasar a `HUMAN` desde cualquier estado, incluido `CLOSED`), con lock de conversación, versión y auditoría `conversation.state_changed` (cause `emergency_strong_hit`), manteniendo notificación a admins. No se introduce estado nuevo.

### H.4 `closed_at` y reapertura
`state.py:256` fija `closed_at` al pasar a `CLOSED`; **no hay ningún `closed_at = None` en `app/`**. `CLOSED→BOT` es legal y deja `closed_at` obsoleto (y el re-cierre lo pisa, `tukulpan.py:833-886`). Producción: 67 cerradas, 0 con `closed_at` nulo, 2 con `previous_conversation_id`. Decisión: al reabrir se limpia `closed_at` y se audita la transición; el re-cierre vuelve a fijarlo. Sin migración de datos históricos.

### H.5 Asignación de conversación en `CLOSED`
`validate_assignment` (`conversations.py:75-108`) no mira `state`; `assign` (`:324-358`) y la ruta del panel (`conversations.py:327`) permiten asignar en cualquier estado. Producción: 32 asignadas a admin (que hoy no es elegible). Decisión (P-01): rechazar `assign` en `CLOSED` salvo que sea parte de una reapertura explícita; `BOT` y `HUMAN` siguen admitiendo asignación sujeta a elegibilidad.

### H.6 Auto-unarchive y recontacto (condición de P-03) — análisis y recomendación
Flujo actual: `webhook/ingest.py:697` → `get_or_create_customer` (`customers.py:390-401`) → si el cliente está archivado, `archived_at = None` + auditoría `customer.auto_unarchived` (actor `system`) y reutiliza el cliente; luego `get_or_create_conversation` (`state.py:153-186`) abre/crea conversación. **Producción**: 0 `customer.auto_unarchived`, 1 `customer.archived`, 1 `customer.unarchived=0`, 1 cliente archivado actual sin compromisos, 0 mensajes posteriores a `archived_at`. Es decir: el flujo existe pero **nunca se disparó**.
**Recomendación específica (a confirmar por el owner, §L)**:
- **Identidad**: mantener `get_or_create_customer` encontrando al cliente por teléfono **incluyendo archivados** (no duplicar identidad — D11 lo prohíbe). Sin desarchivar.
- **Historial y conversaciones**: no crear un cliente nuevo; abrir/continuar una conversación `BOT` normal vinculada al cliente archivado con `previous_conversation_id` si corresponde; el historial sigue visible.
- **Operaciones**: el cliente archivado **no** recupera operaciones comerciales/técnicas automáticamente. El mensaje entrante se atiende con un **handoff a `HUMAN`** con motivo `archived_recontact` (responsable + notificación, según P-02) para que un humano decida; no se crea caso ni visita automáticamente; `product/asesor` no debe crear trabajo sobre un archivado (`CustomerArchivedError` sigue vigente).
- **Reactivación**: solo por acción humana explícita (`unarchive_customer` existente) o por una política futura que el owner apruebe. Auditoría: `customer.recontact_on_archived` (evento nuevo de auditoría, sin cambio de esquema) para medir el escenario.
- **Automatizaciones/notificaciones**: se excluyen los archivados según el catálogo de U9 (no se reactiva para que les llegue).
Esta recomendación sustituye la propuesta original "retirar el auto-unarchive sin más" y es la base de U9; **fue confirmada por D-1** (aprobada con condiciones): mantener archivado, handoff a humano con notificación, sin crear caso ni visita, reactivación exclusivamente explícita, con la **condición obligatoria** de que las reglas de exclusión de archivados **no impidan** la notificación ni la atención del propio recontacto, sin duplicar clientes ni perder mensajes.

### H.7 Archivado: catálogo efectivo y filtros ausentes
Guardas existentes (`CustomerArchivedError`, `customers.py:77`; `authorize_closed_customer_work` `:247-277`) alcanzan: crear caso manual (`cases.py:464`), reabrir caso (`cases.py:923`), `book` (`scheduling.py:507`), send/reply (`send.py:180-182`), retry (`conversations.py:1189`), propuestas del asistente (`registry.py:1694,1779,1962,2020`). **Ausentes**: `reschedule` (sin guard de archivado), `set_customer_state`, `recalculate_customer_state`, merge como superviviente/perdedor a nivel servicio, nodos de chat (`handoff`, `closure_gate`, `emergency`), y **todo** filtro en `automation.py`, `notifications.py`, `time_triggers.py`, `followup.py` (0 coincidencias `archived`). Catálogo propuesto en §J (U9).

### H.8 Impacto reutilizable (P-05)
Ya existen: `customers.customer_unresolved_work` (`:450-464`), `customer_has_unresolved_work` (`:466`), `_open_work_fingerprint` (`:781-811`), `_customer_activity_counts` (`:713-724`), `recalculate_customer_state` (`:626-711`), `commitments.record_from_message` (`commitments.py:108-137`) y `followup.detect_pending`. **No** hay helper para "conversaciones abiertas por cliente" ni "compromisos por usuario". Se crea `app/services/impact.py` que compone lo existente y agrega las dos consultas faltantes; `panel/api/routes/impact.py` expone solo lectura.

### H.9 Idempotencia: qué existe para reutilizar
Gate (`idempotency.py`: `acquire_panel_operation_lock:49`, `args_digest:91`, `request_metadata:118`, `find_success_audit:135`, `RequestIdReusedError`) ya aplicado a 4 operaciones con nombres `panel.cases.create`, `panel.cases.update`, `panel.appointments.create`, `panel.customers.merge` (rutas) y defaults `cases.create/update`, `appointments.book`, `customers.merge` (servicios). Claves `request_id` aceptadas hoy por `AppointmentBody`, `CaseUpdateBody`, `ManualCaseBody`, `MergeBody`, `StateCommand`, `AssignmentCommand`, `MessageCommand`, `TemplateMessageCommand`, `RetryCommand` y media. En conversaciones hay **otro** patrón: `_duplicate` (`conversations.py:217-245`) busca en `AuditLog` por `entity_id` + `after.request_id` + `operation`; `_reject` escribe `conversation.*_rejected` con `request_id` (producción: 17). F1 mensajes usa `messages.request_id` con índice único parcial (`models.py:377-380`, migración 010:31-33), `send.deliver_retry_message` (`send.py:589`), auditorías `message.retry_requested`/`message.delivery_*`. Challenges de nuevo ciclo (`panel.new_cycle_confirmation_requested`) en `audit_log` con `after["challenge"]`.
Consecuencia de diseño: **hay dos implementaciones de idempotencia** (gate del panel y `_duplicate` de conversaciones) y F1 usa el índice único de mensajes. No se unifican (D8 "sin sistema universal"); se documenta cuál manda en cada dominio y se reutiliza el gate donde hay `request_id`.

### H.10 Otros hechos de código que el diseño debe respetar
- `active_admin_count` (`users.py:207`) existe pero **solo** la ruta de delete lo usa (`routes/users.py:253`); `toggle_active` no tiene guard de último admin.
- `delete_user` (`users.py:221-265`) bloquea solo `BOOKED` (`UserDeleteBlocked:236`), nulea 11 columnas (`:238-252`) y borra filas propias (incluidas `panel_sessions`/`mcp_connections` por CASCADE).
- `execute_tool` (`chat/assistant/tools/registry.py:4972`) no verifica `actor.active`; MCP sí lo hace por `resolve_access`→`_eligibility_denial` (`mcp_connections.py:93-107`, 315-336) con revocación.
- `panel/deps.py:80-167`: sesión chequea `active` (`:95`), token remember chequea `active or is_locked` (`:126`); `panel/api/deps.py` solo rol (sin `active`/`is_locked` propio; depende de `restore_panel_user`). Sesiones: 92 vigentes en producción, vida ≈60 días.
- `en_atencion`: **dos** pines (`test_api_cases.py:404` y `:726-738`).
- `_validate_interval` (`scheduling.py:106-107`): "cero filas de disponibilidad ⇒ siempre disponible" — hay que invertirlo (P-04).
- `set_conversation_state` (`chat/state.py:229-286`) es la única escritura de estado para nodos y para `change_state`; no tiene lock/versión/auditoría.
- `merge_customers` (`customers.py:946-1186`) prefiere superviviente no archivado (`resolve_customer_merge:726-736`); bloqueo de archivado solo en el asistente.
- `allowed_transitions` (`serializers.py:70`) es lookup puro de `CUSTOMER_STATE_TRANSITIONS` sin filtrar trabajo abierto.
- `bulk-close`: `appointments.py:158-190` itera `scheduling.close` y commitea por ítem; `{"id","ok","outcome","error"}` ya existe en el resultado.
- `OFFER_TTL = 30 min` vive en los nodos (`booking.py:46`, `manage.py:35`); lead en `settings.get_booking_lead_minutes` (default 120, `booking.lead_minutes`).
- MCP: 21 tools, `catalog.py:33-54`, `_definition` exige read-only, `readOnlyHint: True`, `adapter.py:57-101` restringe a `CATALOG_NAMES`, `server.py:439+` tools/call; `mcp/server.py:166` ya devuelve `{code,message}` para errores de herramienta.

---

## I. Condicionantes y riesgos restantes

### I.1 Condicionantes abiertos (no bloquean el inicio de la Ola 1)

| # | Condicionante | Origen | Impacta | Cómo se cierra |
| --- | --- | --- | --- | --- |
| C1 | ~~Política de recontacto de cliente archivado~~ **RESUELTO por D-1** (aprobada con condiciones) | owner | U9 | cerrado: mantener archivado, handoff a humano con notificación, sin caso/visita, reactivación explícita; la exclusión de archivados **no** debe impedir la notificación ni la atención del recontacto; no duplicar clientes ni perder mensajes |
| C2 | **B-09** — sesiones/ejecuciones que sobreviven a la desactivación: sin correlación request↔sesión; n=3 ciclos | Q-09 | U6 | **D-2 aprobada con modificaciones**: revocar sesiones/accesos, impedir nuevas ejecuciones, **revalidar autorización antes de efectos sensibles pendientes** y **no entregar resultados sensibles tras la revocación**; una comprobación inicial de `actor.active` **no** basta. **B-09 sigue condicionante de evidencia y verificación** (la aprobación de D-2 no lo resuelve) |
| C3 | **B-14** — observabilidad | Q-14 | U12 | no bloquea la política; para dimensionar catálogo haría falta ventana >30 d y telemetría de `code` (cambio de infraestructura no autorizado) |
| C4 | **B-15** — analítica de pantallas | Q-15 | U13 | no bloquea (prioridad por gravedad, no por uso) |
| C5 | **Ventana de despliegue**: F3 no puede desplegarse solo en el estado actual; el despliegue incluirá F1, F2, F8, notificaciones (162 archivos) y **cambia la base de evidencia** | B/§B | release | **RESUELTO por D-4**: release intermedia independiente antes de F3 (inventario exacto de cambios, migraciones pendientes, dependencias, compatibilidad, reversión, verificación productiva posterior). D-4 **no** autoriza desplegar, acceder a producción ni operaciones remotas |
| C6 | **Sin migraciones**: todo lo diseñado evita cambio de esquema; los candidatos con migración quedan fuera | owner | todas | fuera de alcance de F3 |
| C7 | **MCP read-only (21 tools)**: no se toca; se verifica continuidad de lectura | owner | U12/U13 | pruebas de no regresión de MCP |

### I.2 Riesgos por dimensión

| Dimensión | Riesgo | Mitigación de diseño |
| --- | --- | --- |
| **Regresión** | 6 pines de tests cambian (2 de `en_atencion`, 1 operador-como-técnico, 1 técnico inexistente→500, 3 auto-unarchive, 1 botón en `CLOSED`); varios consumidores de proyecciones | cada pin se actualiza en el commit de su unidad (T-12); cambios de proyección **aditivos** |
| **Contrato** | `detail` string vs objeto; 422 con `input`; `bulk-close` strings | `error` paralelo y `detail` intacto (§G.2); 422 sin `input` (cambio de payload, no de semántica); `error` por ítem añadido sin quitar strings |
| **Concurrencia** | `turn_lock` in-process (`ingest.py`), no hay unicidad de conversación abierta; conversaciones sin lock en nodos; `delete_user` sin locks ordenados; `get_or_create_customer` sin lock | lock asesor por cliente (ingesta), por operación (idempotencia); `FOR UPDATE` de conversación en la puerta única; orden `Customer→Case→User→Appointment`; `delete_user` con locks ordenados |
| **Autorización** | la elegibilidad del destino no amplía permisos del actor; la ruta de conversaciones hoy permite admin aunque no fuera elegible; `panel/api/deps.py` no revalida `active`/`is_locked` (lo hace `restore_panel_user`) | regla explícita en dominio (elegibilidad) separada del adaptador (permiso); U6 verifica `active`/`is_locked` en el sistema de sesión antes de los cambios de usuarios |
| **Seguridad** | `str(exc)` en ~40 puntos; 422 con `input` (posible eco de contraseña); ruido WS (fuera de F3); `execute_tool` sin `actor.active` | U12 sanea; U6 cierra `execute_tool`; HN-03 se documenta fuera de alcance |
| **Persistencia** | sin migraciones; `closed_at` histórico obsoleto (67 cerradas, 0 nulos, 2 reaperturas); atribución en columnas FK que hoy se nulean | limpieza de `closed_at` solo en reapertura nueva (no retroactiva); P-06 conserva atribución en texto y bloquea borrado con referencias |
| **Consistencia transaccional** | `bulk-close` no atómico (commit por ítem); `publish_event` check-then-insert (H-20); `sending` sin barrido (H-20); `reschedule` sin recálculo (fuera de F3) | no se cambia la atomicidad en F3 (no aprobado); se documenta; `bulk-close` gana idempotencia por ítem sin volverse atómico |
| **Multi-canal** | panel (sesión) / asistente (propuestas) / MCP (read-only) / automatizaciones / chatbot | reglas en dominio, capacidades en adaptador; pruebas de paridad panel↔asistente; automatizaciones filtradas por archivado (U9) |
| **Despliegue** | la evidencia productiva describe `ec136cb49`; tras desplegar F1/F2/F8+F3 cambia el comportamiento base | nota de release: verificar tras desplegar; no usar Q-* como base de comparación post-deploy |
| **Calendario/DST** | `America/Santiago` cambia de hora en septiembre/abril | pruebas de DST con `local_interval` y `now` inyectado (U10) |

### I.3 Fuera de alcance de F3 (explícito)
Locks y recálculo de `scheduling.reschedule` (iniciativa previa «D»); recuperación PENDING/SENDING (obs 7567); hardening de aprobaciones; postventa/garantías; MCP OAuth audience; **HN-03** (ruido WS/polling sin sesión y nivel de log); `appointment.technician_state`; límites de `PATCH /clients`; constraints de BD y cualquier migración (§G.1); rediseño del panel; nuevos estados/permisos/endpoints de negocio; atomicidad de `publish_event`/claims de notificación/worker (H-20) — se documenta, no se toca; refactorizaciones ajenas.

---

## J. Plan de implementación por unidades y dependencias

**14 unidades** en 5 olas. Se mantiene la propuesta del owner con dos ajustes (§E.11): `U0` (catálogo/handler de errores) entra como fundacional al inicio de la Ola 1, y `U3` (impacto compartido) abre la Ola 2.

```
Ola 1  U0 ──> U1 ──> U2
       (base)  vocabulario/montos  clasificación IA
Ola 2  U3 (impacto) ──┬─> U6 (ciclo de vida usuario)
       U4 (casos/conversación) ─┬─> U7
       U5 (técnicos/horarios)
Ola 3  U7 (puerta única) ──> U8 (continuidad) ──> U9 (archivados)
Ola 4  U10 (temporalidad)   U11 (idempotencia)
Ola 5  U12 (errores) ──> U13 (panel)
```

### U0 — Base del contrato de errores programático (P-11, parte 1)
- **Objetivo**: crear el módulo único de códigos y el handler base que agrega el campo `error` sin cambiar `detail` ni status.
- **Decisiones/hallazgos**: P-11 (T-07, T-08 base). H-36 (parte), H-38 (parte).
- **Actual → objetivo**: hoy no hay handler (`app/main.py` solo `SessionMiddleware` y routers) y ~40 códigos dispersos; objetivo: `app/errors.py` con `ErrorCode`, `DomainError` base y `error_from_exception`; handler en `app/main.py` que **añade** `error` y deja `detail` y status intactos.
- **Archivos**: `app/errors.py` (nuevo), `app/main.py`, tests nuevos `tests/unit/test_errors_catalog.py`.
- **Dependencias**: ninguna.
- **Contratos**: aditivo puro (campo nuevo `error`; ningún campo removido).
- **Reutilizar**: los ~40 códigos existentes se transcriben al catálogo sin renombrar; `app/mcp/server.py:166` conserva su forma.
- **Riesgos**: bajo; si un cliente rechazara campos desconocidos (no hay evidencia) sería el único; el handler no debe capturar 401/403 de sesión salvo para añadir `error`.
- **RED/GREEN**: RED: test de que `CaseValidationError` no expone `error`; GREEN: `error.code == "invalid_case_status"`, `detail` sin cambios, status igual.
- **Regresión**: suite de contratos de panel existente (`test_panel_contracts_f2.py` y las de cada ruta) debe pasar sin cambios.
- **Aceptación**: para 5 excepciones de dominio típicas, la respuesta lleva `error` con código, categoría y recuperabilidad, y `detail` + status idénticos al baseline.
- **Reversión**: borrar el módulo y el handler (commit único, sin datos).
- **Complejidad**: baja (~150 líneas + tests).
- **Independiente**: sí. **Aprobación adicional**: no.

### U1 — Vocabulario oficial y contrato de monto en la escritura (P-13, P-07)
- **Objetivo**: aplicar en el dominio los validadores existentes a **toda** escritura de caso; normalización sintáctica; contrato `NULL`/`0`/negativos.
- **Decisiones/hallazgos**: P-13, P-07. H-01, H-02 (parte), H-03, H-04, H-06 (2 pines), H-05 (contrato base). T-01, T-06, T-12. B-01/B-02/B-03 resueltos (Q-01, Q-02, Q-03).
- **Actual → objetivo**: `update_case` (`cases.py:745-1015`) y `set_case_priority` (`:805`) asignan crudo; `set_case_status` (`:280`) asigna crudo; `create_manual_case` (`:430`) valida amount/priority/status/responsible pero **no** `service`; panel acepta `en_atencion`. Objetivo: `validate_case_status/priority/clp_amount/case_amount` invocados en `update_case`, `set_case_priority`, `set_case_status`, `create_manual_case`; `trim`+`lowercase` sintáctico; rechazar `en_atencion`; `service` ≤100 no vacío tras trim si viene; `NULL`/`0`/negativos según P-07.
- **Archivos**: `app/services/cases.py`, `app/chat/nodes/classify_intent.py` (delegando en el validador), `app/panel/api/routes/cases.py` (códigos), tests: `tests/unit/test_cases_vocabulary.py` (nuevo), `tests/functional/test_api_cases.py` (2 pines), `tests/integration/test_assistant_cases_writes_db.py`, `tests/unit/test_assistant_cases_writes.py`.
- **Dependencias**: U0.
- **Contratos**: panel y asistente rechazan ahora valores que antes aceptaban (422 `invalid_case_status|invalid_case_priority|invalid_amount|invalid_service`). Ruptura declarada: aceptar `en_atencion` (los 2 pines) y montos decimales/negativos. Nada más.
- **Reutilizar**: validadores existentes (`cases.py:56-88`), `CaseValidationError`, el handler de U0.
- **Riesgos**: tests que envíen valores laxos en otras suites; el resolvedor de `service` en casos con `service` NULL (no debe convertirse en `""`); `export`/`serializers` leen valores históricos (lectura tolerante, no se valida en lectura).
- **RED/GREEN**: RED por campo: `update_case(status="en_atencion")` hoy no lanza → tras el cambio lanza `CaseValidationError`; `amount=1500.5` y `-1` rechazados; `amount=None` aceptado; `priority="MEDIA "` normaliza a `media`; `service=""` rechazado.
- **Aclaración del owner (L6, 2026-12-26) — normalización de `priority`**: la normalización sintáctica
  (`trim` + `lowercase`) ocurre **antes** de la validación de vocabulario. Por eso `"Normal"` →
  `"normal"` y **se rechaza** (no pertenece al vocabulario oficial); `" MEDIA "` → `"media"` y se acepta.
  No hay conversión `normal → media`, ni excepción legacy, ni alias semánticos. Vale igual para
  `update_case`, `set_case_priority` y `create_manual_case`.
- **Regresión**: `tests/functional/test_api_cases.py` completo (actualizando los 2 pines), `tests/unit/test_assistant_cases_writes.py`, `tests/integration/test_assistant_cases_writes_db.py`, `bash scripts/test.sh quick`.
- **Aceptación**: ninguna escritura persiste `status` fuera de los 8 canónicos ni `priority` fuera de 4+NULL; `amount` nunca decimal/negativo; `service` nunca >100; valores históricos se siguen leyendo igual; los 2 pines actualizados con 422.
- **Reversión**: commit único reversible (solo validación; sin datos tocados).
- **Complejidad**: media (~250–350 líneas + tests).
- **Independiente**: sí (solo depende de U0). **Aprobación adicional**: no (P-13/P-07 aprobadas).

### U2 — Clasificación IA campo a campo (P-08)
- **Objetivo**: validar la salida del clasificador por campo, preservar el último valor válido, auditar descartes.
- **Decisiones/hallazgos**: P-08. H-05, H-06. T-11. B-04 (resuelto; atribución indeterminada).
- **Actual → objetivo**: `_store_classification` (`classify_intent.py:230-271`) escribe `service/priority/status` crudos y **sobrescribe con `None`** en cada turno clasificado; objetivo: por campo, valida contra U1; descarta inválidos **sin escribir `None`**; conserva valores previos; fallback solo en caso nuevo (`status=abierto`, `priority=NULL`, `service=NULL`); audita cada descarte `case.classification_discarded` (campo, motivo, largo; sin contenido); los prompts (`personas/classify.md`, `prompts.py:101-102`) se alinean al catálogo completo (8 estados, 4 prioridades) para reducir descartes; `priority NULL` nunca se convierte en `media`.
- **Archivos**: `app/chat/nodes/classify_intent.py`, `agent/personas/classify.md`, `app/services/prompts.py`, tests `tests/unit/test_classification_validation.py` (nuevo), `tests/integration/test_assistant_cases_writes_db.py`.
- **Dependencias**: U1.
- **Contratos**: el asistente puede clasificar menos campos cuando el LLM devuelve inválidos; auditoría nueva (acción `case.classification_discarded`).
- **Reutilizar**: validadores de U1; `record_audit`; `get_or_create_case`.
- **Riesgos**: cambio de comportamiento en la conversación (deja de limpiar prioridad/estado → los casos conservarán valor previo; es el objetivo aprobado); no romper `_parse_classification` (`:188`).
- **RED/GREEN**: RED: caso con `priority="alta"` + clasificación `{priority: None}` hoy queda NULL → tras el cambio conserva `alta` y audita `case.classification_discarded`; `status="en_atencion"` del LLM se descarta y el caso nuevo queda `abierto`; `service` de 150 chars se descarta y conserva el previo.
- **Regresión**: `tests/integration/test_assistant_cases_writes_db.py`, `tests/integration/test_chat_booking.py` cut si aplica, `tests/unit/test_*classif*` (existentes), `quick`.
- **Aceptación**: ningún valor inválido del LLM llega a la base; un campo inválido no borra los otros; el descarte queda auditado; `priority NULL` se conserva como ausencia.
- **Decisiones de U2 (2026-12-28, L7)**:
  - **`closed` vs `cerrado`**: ambos siguen canónicos y equivalentes para el conjunto de cierre
    (`CLOSING_CASE_STATUSES`, `recalculate_customer_state`, `update_case`, guardas del asistente);
    ningún escritor emite `closed` salvo un test; `cerrado` es el valor dominante en datos y UI.
    U2 **no los unifica ni elimina ninguno**: queda como decisión de producto pendiente.
  - **Capacidad del clasificador**: sólo puede escribir estados **no-cierre**
    (`NON_CLOSING_CASE_STATUSES = {abierto, pendiente, en_evaluacion, escalado}`). Un estado de cierre
    canónico se descarta con motivo `not_allowed` (cerrar un caso es transición de negocio, no
    clasificación). Esto esquiva la ambigüedad `closed`/`cerrado` en escritura sin tocar el catálogo.
  - **Política por campo**: `ausente` = no escribe, no audita; `NULL` = preserva el valor previo y
    audita `null` sólo si había valor (NULL sobre NULL no audita); `vacío` = descarta `empty`;
    `inválido` = `not_canonical` / `too_long` / `not_allowed` / `invalid_type`; `válido` = escribe el
    valor normalizado por el validador de U1. Fallback legítimo: si el caso queda sin estado
    (`status is None`), se fija `abierto`; `priority`/`service` quedan `NULL`.
  - **Auditoría**: `case.classification_discarded` (`entity="case"`, `actor="system"`) con
    `after={"field", "reason", "length"}`; nunca el valor crudo ni texto del LLM.
  - **Prompts**: `agent/personas/classify.md` + `FALLBACKS` declaran `priority (baja|media|alta|urgente)`
    y `status (abierto|pendiente|en_evaluacion|escalado)` (byte-idénticos, pin de contrato).
- **Reversión**: commit único; sin datos migrados.
- **Complejidad**: media-baja (~200 líneas + tests).
- **Independiente**: sí, tras U1. **Aprobación adicional**: no (el comportamiento de `service` está definido en §G.4).

### U3 — Modelo de impacto compartido (P-05)
- **Objetivo**: consulta agregada de compromisos por entidad, reutilizable por 4 flujos.
- **Decisiones/hallazgos**: P-05. H-13, H-10 (parte), H-32 (parte). T-09 (base). B-05/B-06/B-08/B-13 resueltos.
- **Actual → objetivo**: hoy no existe consulta compartida (solo `customer_unresolved_work` y `_open_work_fingerprint` en `customers.py:450,781`); objetivo: `app/services/impact.py` con `impact_for_customer`, `impact_for_user`, `impact_for_conversation` → `{open_cases, future_visits, active_conversations, pending_commitments, pending_notifications, pending_automations}`; ruta de solo lectura `GET /panel/api/impact` (o incrustado en proyecciones si el owner lo prefiere, §L).
- **Archivos**: `app/services/impact.py` (nuevo), `app/panel/api/routes/impact.py` (nuevo), `app/panel/api/__init__.py`, tests `tests/unit/test_impact.py`, `tests/functional/test_api_impact.py`.
- **Dependencias**: U0.
- **Contratos**: endpoint de lectura nuevo (aditivo).
- **Reutilizar**: `customer_unresolved_work`, `customer_has_unresolved_work`, `_open_work_fingerprint`, `recalculate_customer_state` facts, `commitments`, `notification_operations`, `domain_events`, `appointments` (BOOKED y `starts_at>=now()`), `conversations` (`state<>'closed'`), casos abiertos con `case_is_open_expr` (`cases.py:271`).
- **Riesgos**: definiciones de "compromiso" deben ser una sola en el dominio; no filtrar por `simulated` sin decidir (los datos de prueba existen); rendimiento trivial (10 clientes).
- **RED/GREEN**: RED: ruta inexistente; GREEN: para un cliente con caso abierto y visita futura devuelve ambos conteos; para un usuario devuelve casos/visitas/conversaciones; para una conversación devuelve caso abierto/vísita futura.
- **Regresión**: ninguna existente; `quick`.
- **Aceptación**: una única llamada responde las 4 cifras por entidad; los tests fijan que los conjuntos coinciden con los predicados de dominio (caso abierto = `status is null or not in closing`).
- **Reversión**: borrar módulo y ruta.
- **Complejidad**: baja (~200 líneas).
- **Independiente**: sí. **Aprobación adicional**: no.

### U4 — Elegibilidad y locks en casos y conversaciones (P-04, parte 1)
- **Objetivo**: aplicar `eligible_responsible_user` en la escritura de casos; cambiar el catálogo de conversaciones a `{ADMIN, OPERADOR}`; exponer asignables.
- **Decisiones/hallazgos**: P-04 (modificado). H-07, H-08, H-23 (parte). T-01, T-13. B-05 resuelto (Q-05).
- **Actual → objetivo**: `ASSIGNABLE_ROLES_BY_DOMAIN["conversations"]={OPERADOR}` (`users.py:139-142`) → `{ADMIN, OPERADOR}`; `validate_case_responsible` existe (`cases.py:91`) pero `update_case` (`:955`) asigna crudo y `create_manual_case` toma lock con `current_case_responsible` (`:219`) parcial; `/cases` y `/clients` devuelven todos los usuarios (`routes/cases.py:151-158`, `routes/clients.py:393-397`, `serializers.py:237-239`); `validate_assignment` (`conversations.py:75-108`) conserva "operador solo a sí mismo" y bloquea admin como destino (deja de bloquearlo al ser elegible). Objetivo: `extended` `update_case` valida responsable con `validate_case_responsible` + lock `User`; `create_manual_case` reutiliza lock; proyección `users` de `/cases` y `/clients` = `list_assignable_users` (activos, rol del dominio) con `{id, username, name, role}`; `conversations` acepta admin como destino.
- **Archivos**: `app/services/users.py`, `app/services/cases.py`, `app/services/conversations.py`, `app/panel/api/routes/{cases,clients,conversations}.py`, `app/panel/api/serializers.py`, tests `tests/unit/test_eligibility_domains.py` (nuevo), `tests/functional/test_api_cases.py`, `tests/functional/test_api_conversations.py`, `tests/functional/test_api_clients.py`.
- **Dependencias**: U0, U1.
- **Contratos**: rechazos nuevos 422 `ineligible_responsible`; proyección `users` amplía campos (aditivo) y filtra a elegibles (cambio de conjunto de datos: el frontend deja de listar inactivos); conversaciones admiten admin.
- **Reutilizar**: `ASSIGNABLE_ROLES_BY_DOMAIN`, `eligible_responsible_user`, `list_assignable_users`, `validate_case_responsible`, `current_case_responsible`, `validate_assignment`.
- **Riesgos**: `to_user_dict` usado por varias pantallas (usuarios/agenda) — no cambiar su forma, crear una proyección distinta `to_assignable_user_dict`; alguna UI que cuente `users` podría mostrar menos; tests que crean `tecnico` para conversaciones.
- **RED/GREEN**: RED: asignar `responsible_id` de un admin inactivo por `/panel/api/cases/{id}/update` hoy da 200 → tras el cambio 422 `ineligible_responsible`; `/clients/{id}` hoy incluye todos los usuarios → devuelve solo elegibles; `assign` de una conversación a un admin hoy 403 → 200.
- **Regresión**: suites de usuarios/casos/clientes/conversaciones; `test_panel_contracts_f2.py`; `quick`.
- **Aceptación**: ningún responsable no elegible se persiste; el conjunto de asignables es exactamente el de `list_assignable_users(domain=...)`; el operador no puede asignar conversaciones a terceros; el admin sí.
- **Reversión**: commit único; sin migración.
- **Complejidad**: media (~300 líneas + tests).
- **Independiente**: sí, tras U0/U1. **Aprobación adicional**: no.

### U5 — Elegibilidad de técnicos, horarios y regla de configuración (P-04, parte 2)
- **Objetivo**: validar técnico en `book`/`reschedule` y en `schedule`/`availability`; invertir la regla "cero filas = siempre disponible"; exception manual.
- **Decisiones/hallazgos**: P-04 (modificación del owner). H-09, H-10, H-11. T-01, T-03, T-04. B-05/B-06/B-07 resueltos (Q-05..Q-07).
- **Actual → objetivo**: `book`/`reschedule` (`scheduling.py:416,646`) no validan técnico; `open_slots_for_assignment` (`:359-361`) filtra rol pero no `active`; `_validate_interval` (`:106-107`) trata cero filas como siempre disponible; `GET/PUT /technicians/{id}/schedule` y `GET /availability/{id}` no validan identidad (`routes/appointments.py:193-222`); `/technicians` no filtra `active` (`routes/users.py:182-190`). Objetivo: `validate_technician` en dominio (existencia + rol TECNICO + `active`, lock `User`); `open_slots` filtra `active`; sin configuración ⇒ **no** disponible para oferta automática; `book`/`reschedule` con `allow_unconfigured_technician=False` y excepción manual (rol ADMIN/OPERADOR + motivo + auditoría `appointment.manual_configuration_exception`); horarios/availability validan identidad+rol+active (404/422); `/technicians` devuelve solo activos.
- **Archivos**: `app/services/scheduling.py`, `app/services/technician_schedule.py`, `app/panel/api/routes/{appointments,users}.py`, `app/chat/nodes/booking.py`, `app/services/users.py`, tests `tests/unit/test_technician_eligibility.py` (nuevo), `tests/functional/test_api_scheduling.py` (pin operador-como-técnico), `tests/integration/test_scheduling.py` (pin IntegrityError), `tests/integration/test_technician_schedule.py`.
- **Dependencias**: U0, U4 (helpers de elegibilidad y actor).
- **Contratos**: rechazos nuevos 422 `ineligible_technician` / `technician_not_configured` / `technician_not_found`; `/technicians` cambia su conjunto (aditivo-filtrado, debe coordinarse con U13); la regla de disponibilidad cambia el comportamiento del chatbot (no ofrecer técnicos sin configuración).
- **Reutilizar**: `eligible_responsible_user(domain="technicians")` (nuevo dominio en el mapa), `_validate_slot/_validate_interval`, `technician_schedule._validate`, `get_hours_timezone`, `business_window`.
- **Riesgos**: **cambio de comportamiento del chatbot**: si ambos técnicos tienen configuración (Q-07: 2/2 activos con horario y disponibilidad), el impacto observado es nulo, pero el diseño debe cubrir el caso de técnico nuevo sin horario; no romper `test_chat_booking.py`; `validate_technician` debe seguir vivo para visitas históricas con técnico inactivo (lectura/cierre).
- **RED/GREEN**: RED: `book(technician_id=operador_activo)` hoy 200 → 422; `book` con técnico sin filas de disponibilidad hoy se acepta → 422 `technician_not_configured`; `PUT /technicians/{inexistente}/schedule` hoy FK 500 → 404; `GET /availability/{inexistente}` hoy `true` → 404.
- **Regresión**: `tests/functional/test_api_scheduling.py`, `tests/functional/test_api_technician.py`, `tests/integration/test_scheduling.py`, `test_technician_schedule.py`, `test_chat_booking.py`; `quick`.
- **Aceptación**: ninguna visita nueva se asigna a usuario no elegible ni a técnico sin configuración sin excepción auditada (D-3); la oferta del chatbot no incluye inactivos ni sin configuración; la excepción nunca aplica a técnicos desactivados ni omite solapamientos/conflictos ni otras restricciones de integridad; las visitas históricas siguen legibles y cerrables.
- **Reversión**: feature de código sin datos; revertir el commit devuelve la semántica anterior; la auditoría de excepciones queda inerte.
- **Complejidad**: alta (~400–500 líneas + tests).
- **Independiente**: sí, tras U4. **Aprobación adicional**: no — restricciones fijadas por **D-3** (ADMIN/OPERADOR autorizado, motivo obligatorio, auditoría obligatoria, nunca chatbot, nunca técnico desactivado, nunca ignorar solapamientos ni otras restricciones de integridad, solo resuelve ausencia de configuración).

### U6 — Ciclo de vida del usuario: desactivación y eliminación (P-06)
- **Objetivo**: eliminar solo usuarios sin referencias; conservar atribución; verificar las seis superficies; cerrar `execute_tool`; locks ordenados.
- **Decisiones/hallazgos**: P-06. H-12, H-14, HN-04. T-03 (parte), T-11. B-08 resuelto; **B-09 condicionante** (Q-08, Q-09).
- **Actual → objetivo**: `delete_user` (`users.py:221-265`) bloquea solo `BOOKED`, nulea 11 columnas, borra filas propias; último admin solo en la ruta (`routes/users.py:253`); `execute_tool` (`registry.py:4972`) no mira `actor.active`; sesiones de ~60 días (92 vivas) sin revocación proactiva. Objetivo: `delete_user` bloquea si hay referencias **operativas** (`cases`, `appointments`, `conversations` no cerradas, `notification_operations` pendientes, `messages.author_id`), conserva atribución histórica (columnas FK/texto no nulas) y **elimina solo auxiliares** (sesiones, `mcp_*`, `notification_preferences`, `push_subscriptions`); `UserDeleteBlocked` lleva el listado de referencias; última administración protegida en dominio para delete y deactivate; locks ordenados; `set_user_active(active: bool|None)` explícito (P-10) con auditoría; `execute_tool` verifica `actor.active`; al desactivar se revocan sesiones del usuario y se revalidan conexiones MCP (ya lo hace `resolve_access` en el siguiente request: `mcp_connections.py:93-107`); las ejecuciones en curso: **D-2** — impedir nuevas ejecuciones, revocar sesiones y accesos, **revalidar autorización antes de ejecutar efectos sensibles pendientes** y **no entregar resultados sensibles después de la revocación**; preservar resultados y auditoría de lo ya confirmado; sin infraestructura de cancelación distribuida; **una comprobación inicial de `actor.active` no basta** (chequeo en el punto de efecto/entrega + transacción/límite de efecto); B-09 sigue condicionante de evidencia/verificación (concurrencia, límites transaccionales, carreras autorización↔ejecución).
- **Archivos**: `app/services/users.py`, `app/panel/api/routes/users.py`, `app/chat/assistant/tools/registry.py`, `app/services/mcp_connections.py` (verificación), `app/panel/deps.py`/`panel/api/deps.py` (revalidar), tests `tests/unit/test_user_lifecycle.py` (nuevo), `tests/integration/test_user_deletion.py` (pines), `tests/functional/test_api_users.py`, `tests/integration/test_mcp_*.py`.
- **Dependencias**: U0, U3 (impacto para advertencia).
- **Contratos**: `DELETE /panel/api/users/{id}` pasa a 409 con listado de referencias en casos hoy permitidos; la **atribución de un usuario eliminado ya no se nulea** — los tests `test_user_deletion.py:31-56` cambian; `PATCH /panel/api/users/{id}` gana `active` explícito.
- **Reutilizar**: `UserDeleteBlocked`, `active_admin_count`, `lock_customer`/locks por orden, `record_audit`, `resolve_access` (MCP).
- **Riesgos**: alto (seguridad y contenido). Cualquier error en el chequeo de refs deja borrar con atribución; el orden de locks debe documentarse para no introducir deadlocks con casos/visitas; el token remember/sesión revocado puede expulsar al usuario (esperado).
- **RED/GREEN**: RED: `DELETE` de un usuario con 1 caso abierto hoy nulea `responsible_id` y devuelve 200 → tras el cambio 409 `user_delete_blocked` con el listado y `cases.responsible_id` intacto; usuario sin referencias → 200 con auxiliares borrados; `execute_tool` con actor inactivo hoy ejecuta → rechaza; `PATCH {active:false}` revoca sesiones.
- **Regresión**: `tests/integration/test_user_deletion.py`, `tests/functional/test_api_users.py`, `tests/unit/test_mcp_*.py`, `tests/integration/test_mcp_*`, suite de sesiones (`test_panel_*`), `quick`.
- **Aceptación**: ningún borrado deja atribución nula; ningún rol inactivo puede operar por ningún canal; sesiones de un desactivado no sobreviven; el último admin no se puede desactivar/eliminar.
- **Reversión**: el cambio de comportamiento de borrado no toca datos ya borrados; revertir el commit devuelve el comportamiento previo; las auditorías nuevas quedan.
- **Complejidad**: alta (~400–500 líneas + tests).
- **Independiente**: sí, tras U0/U3. **Aprobación adicional**: no — **D-2** fijó la política: impedir nuevas ejecuciones, revocar sesiones y accesos, no entregar resultados sensibles após revocación, revalidar autorización antes de efectos sensibles aún pendientes, preservar resultados y auditoría de lo ya confirmado; sin infraestructura de cancelación distribuida; **B-09 sigue condicionante de evidencia/verificación** y la verificación debe atender concurrencia, límites transaccionales y carreras entre autorización y ejecución.

### U7 — Puerta única de transiciones de conversación (P-01)
- **Objetivo**: una sola puerta de escritura de estado, con matriz, lock, versión, auditoría y limpieza de `closed_at`; nodos y panel pasan por ella.
- **Decisiones/hallazgos**: P-01. H-22, H-23, H-24, H-28, H-06. T-01, T-11. B-12 resuelto (Q-12).
- **Actual → objetivo**: `LEGAL_TRANSITIONS` (`conversations.py:45-49`) no admite `BOT→CLOSED` que `closure_gate.py:186-202` sí emite; `set_conversation_state` (`state.py:229-286`) no tiene lock, versión ni auditoría; `change_state` (`conversations.py:290`) sí pero solo panel; `closed_at` no se limpia; `assign` no mira estado; `emergency` fuerza `HUMAN` sin lock. Objetivo: matriz explícita en dominio: `BOT→{HUMAN, CLOSED}`, `HUMAN→{BOT, CLOSED}`, `CLOSED→{BOT}`, más la excepción documentada de emergencia (cualquier estado → `HUMAN` con `cause=emergency_strong_hit`); **toda** transición (panel, nodos, emergencia) pasa por `change_state` o por `apply_transition` con lock de conversación, `version += 1`, `record_audit` (`conversation.state_changed` con `cause`, `actor`, `from`, `to`), `closed_at` set/clear coherente; `assign` rechaza en `CLOSED` salvo reapertura explícita; `set_conversation_state` queda privado.
- **Archivos**: `app/services/conversations.py`, `app/chat/state.py`, `app/chat/nodes/{closure_gate,handoff,emergency}.py`, `app/panel/api/routes/conversations.py`, tests `tests/unit/test_conversation_matrix.py` (nuevo), `tests/integration/test_conversations_state.py` (nuevo/existente), `tests/functional/test_api_conversations.py`, `tests/integration/test_handoff.py`, `test_out_of_hours_and_farewell.py`, `test_f6_continuity.py`, `tests/integration/test_chat_booking.py` cut si aplica.
- **Dependencias**: U0, U4.
- **Contratos**: la matriz admite `BOT→CLOSED` (hoy el nodo lo hace sin permiso); panel: `409 conversation_closed` al asignar cerradas; auditoría nueva de transiciones de nodo (más filas `conversation.state_changed`); `version` se incrementa en nodos (los `expected_version` del panel se vuelven confiables).
- **Reutilizar**: `assert_legal_transition`, `_lock_conversation`, `_duplicate`, `record_audit`, `Conversation.version`.
- **Riesgos**: alto — tocar el camino de todos los mensajes; una transición de nodo mal encuadrada puede romper el flujo de cierre por despedida; `expected_version` de panel podría fallar si la UI no refresca (mitigación: la UI ya maneja 409 de versión); `emergency` no debe quedar bloqueada por lock si coincide con panel.
- **RED/GREEN**: RED: `closure_gate` cierra hoy sin fila `conversation.state_changed` → tras el cambio hay fila con `cause=bot→closed: farewell`; reabrir hoy deja `closed_at` no nulo → tras el cambio nulo; `assign` en `CLOSED` hoy 200 → 409 `conversation_closed`; doble transición concurrente no se pierde (test con `threading.Event`).
- **Regresión**: suites de conversaciones/handoff/booking/f6/continuity, `tests/functional/test_panel_contracts_f2.py`, `test_api_conversations.py`, `quick`.
- **Aceptación**: no existe camino de escritura de estado fuera de la puerta (verificable por grep y por test que inspecciona `state_change` vs auditoría); toda transición deja auditoría y versión; `closed_at` es consistente en todo estado.
- **Reversión**: revertir el commit restaura `set_conversation_state` público; no hay datos cambiados salvo auditoría nueva.
- **Complejidad**: alta (~450–550 líneas + tests).
- **Independiente**: no — debe ir antes de U8 y U9. **Aprobación adicional**: no.

### U8 — Continuidad de conversación y atención humana (P-02)
- **Objetivo**: una conversación abierta por cliente; handoff con responsable y notificación; advertencia de cierre con casos abiertos; comportamiento seguro sin responsable elegible.
- **Decisiones/hallazgos**: P-02. H-25, H-26, H-27, H-29. T-01, T-11. B-12 resuelto.
- **Actual → objetivo**: `get_or_create_conversation` (`state.py:153-186`) busca abierta pero sin invariante; concurrencia posible (solo `_turn_lock` in-process); `handoff.py:138-186` crea caso + `set_conversation_state(HUMAN)` + auditoría, **sin responsable ni notificación**; cerrar no mira casos abiertos; `force_new` automático en `classify_intent.py:243-250`. Objetivo: lock asesor por `customer_id` en `_get_or_create_customer_and_conversation` (`ingest.py:697`) para garantizar una sola abierta; `handoff` llama al dominio: transición `HUMAN` + **responsable** (si hay actor humano → él; si es regla → resolver el responsable elegible más reciente/administrador según regla explícita) + **notificación** (reutilizar `notify_admins`/`send_emergency_notification` de `emergency.py`) y, si no hay ningún elegible, dejar `HUMAN` con `responsible_id NULL` + notificación a administradores + auditoría `conversation.human_unassigned` (no se pierde la solicitud); cierre con casos abiertos: la UI consulta impacto (U3) y pide confirmación; el dominio **no** bloquea, pero registra el conteo en la auditoría; mantener la independencia de ciclos (no tocar casos al cerrar).
- **Archivos**: `app/services/conversations.py`, `app/chat/nodes/handoff.py`, `app/chat/state.py`, `app/webhook/ingest.py`, `app/panel/api/routes/conversations.py`, `app/services/notify.py` (reutilizar), tests `tests/integration/test_handoff.py`, `tests/integration/test_webhook_ingest.py`, `tests/unit/test_conversation_matrix.py`, `tests/functional/test_api_conversations.py`.
- **Dependencias**: U7, U3, U4.
- **Contratos**: `conversation.handoff` audit pasa a llevar `responsible_id` y `notified`; nueva advertencia en panel (impacto antes de cerrar); `human_unassigned` audit nuevo.
- **Reutilizar**: `notify_admins` (`emergency.py`), `eligible_responsible_user(domain="conversations")`, `list_assignable_users`, lock asesor de `idempotency.request_lock_key` (reutilizar la construcción de clave con alcance por cliente).
- **Riesgos**: notificar de más (ruido) si se hace en cada handoff; elegir responsable sin decisión de producto (la regla propuesta debe ser determinista: primero administrador activo de menor `id`, si no hay, dejar sin responsable y notificar); no romper `test_handoff.py`.
- **RED/GREEN**: RED: handoff hoy deja `responsible_id NULL` y no notifica → tras el cambio asigna y notifica; ingesta concurrente de dos mensajes del mismo cliente crea dos conversaciones abiertas → tras el lock, una; cerrar con caso abierto pide confirmación (UI) y audita el conteo, no bloquea.
- **Regresión**: `tests/integration/test_handoff.py`, `test_webhook_ingest.py`, `test_out_of_hours_and_farewell.py`, `test_f6_continuity.py`, `tests/functional/test_api_conversations.py`, `quick`.
- **Aceptación**: todo `HUMAN` tiene responsable o notificación a administradores; una sola conversación no cerrada por cliente; cerrar con caso abierto no devuelve error y la UI advierte.
- **Reversión**: revertir el commit restaura handoff mudo; sin datos migrados.
- **Complejidad**: media-alta (~350–450 líneas).
- **Independiente**: tras U7/U3/U4. **Aprobación adicional**: no.

### U9 — Política de clientes archivados (P-03)
- **Objetivo**: catálogo explícito de operaciones restringidas/permitidas, filtros en automatizaciones y notificaciones, advertencia de archivo y política de recontacto (a confirmar).
- **Decisiones/hallazgos**: P-03 (con condición). H-30, H-31, H-32, H-13. T-05, T-11. B-13 resuelto (Q-13).
- **Actual → objetivo**: `get_or_create_customer` auto-desarchiva (`customers.py:390-401`); `reschedule` sin guard de archivado; sin filtros en `automation.py`, `notifications.py`, `time_triggers.py`, `followup.py`; `allowed_transitions` sin filtrar trabajo abierto (`serializers.py:70`); `archive_customer` sin advertencia de API. Objetivo: **catálogo explícito** en `customers.py` (`ARCHIVED_BLOCKED_OPERATIONS`, `ARCHIVED_ALLOWED_OPERATIONS`): bloqueadas = crear caso, reabrir, `book`, `reschedule`, `send_operator_message/reply/template`, retry, merge como superviviente, automatizaciones/notificaciones comerciales; permitidas = lectura, historial, notas/equipos/consentimiento/memoria, `set_customer_state` administrativo (a decidir), estado de conversación (sujeto a U7), `unarchive` explícito; `archive_customer` expone impacto (U3) en la respuesta/confirmación; `allowed_transitions` filtradas por trabajo abierto; filtro de archivados en automatizaciones/notificaciones/time_triggers/followups; **recontacto**: según §H.6 (`get_or_create_customer` no desarchiva; mensaje entrante → handoff `archived_recontact` con notificación; auditoría `customer.recontact_on_archived`), a confirmar por el owner.
- **Archivos**: `app/services/customers.py`, `app/services/scheduling.py`, `app/services/automation.py`, `app/services/notifications.py`, `app/services/time_triggers.py`, `app/services/followup.py`, `app/panel/api/serializers.py`, `app/panel/api/routes/clients.py`, `app/chat/nodes/handoff.py`, tests `tests/unit/test_archived_operations.py` (nuevo), `tests/integration/test_customers.py` (pin auto-unarchive), `test_automatic_flows_f2.py` (pin), `test_customer_consistency_f2.py` (pin), `tests/functional/test_api_clients.py`.
- **Dependencias**: U3, U7, U8 (handoff), U5 (reschedule guard).
- **Contratos**: los 3 pines de auto-unarchive cambian; `reschedule` gana 409 `customer_archived`; `allowed_transitions` puede devolver menos transiciones; automatizaciones dejan de llegar a archivados.
- **Reutilizar**: `CustomerArchivedError`, `authorize_closed_customer_work`, `customer_unresolved_work`, `merge_customers` guardas, `notify_admins`.
- **Riesgos**: si el owner confirma una política de recontacto distinta, cambia el comportamiento del webhook (mensajes de clientes archivados); el filtro de notificaciones puede silenciar avisos legítimos si el catálogo no los incluye; el pin de F2 es contrato explícito aprobado (T-05).
- **RED/GREEN**: RED: mensaje entrante de cliente archivado hoy lo desarchiva → tras el cambio sigue archivado, se abre handoff `archived_recontact` y se audita; `reschedule` sobre archivado hoy 200 → 409; automatización con destino archivado hoy se evalúa → se omite y audita.
- **Regresión**: `tests/integration/test_customers.py`, `test_automatic_flows_f2.py`, `test_customer_consistency_f2.py`, `test_automatic_flow*.py`, `test_f6_continuity.py`, `tests/functional/test_api_clients.py`, `quick`.
- **Aceptación**: ninguna operación comercial/técnica sobre archivado pasa sin bloqueo o excepción explícita; ninguna automatización/notificación comercial alcanza un archivado; el archivo advierte compromisos; el recontacto sigue el flujo aprobado.
- **Reversión**: revertir el commit restaura el auto-unarchive; los filtros de automatización son código reversible; las auditorías nuevas quedan como datos.
- **Complejidad**: alta (~450–600 líneas).
- **Independiente**: no (depende de U7/U8/U3/U5). **Aprobación adicional**: no — **D-1** aprobada con condiciones: cumplir la condición obligatoria (las exclusiones de archivados no impiden la notificación ni la atención del recontacto; no duplicar clientes ni perder mensajes).

### U10 — Temporalidad de la agenda (P-09)
- **Objetivo**: zona operativa única, `now` inyectable, reprogramación de vencidas, coherencia entre canales.
- **Decisiones/hallazgos**: P-09. H-15, H-16, H-17, H-06 (pin de fechas pasadas). T-01, T-12. B-10 resuelto (Q-10).
- **Actual → objetivo**: `book`/`reschedule` usan `timezone_name` del llamador (`scheduling.py:416,646`; panel `appointments.py:119,135,238,322`) y no validan pasado; el chatbot bloquea reprogramar/cancelar `starts_at <= now` (`manage.py:381-390,425-431`); 8/31 visitas de producción en zona ≠ `America/Santiago`. Objetivo: `now` opcional en las funciones de agenda (default UTC), `local_start` derivado con `get_hours_timezone`, rechazo de pasado en `book`/`reschedule` (`422 invalid_visit_datetime`), permitir reprogramar `BOOKED` vencidas en dominio y alinear el chatbot (solo reprogramar), mantener el bloqueo de cancelación vencida en el chatbot (pendiente de confirmación §L), mantener lead/ventana solo en la oferta del chatbot, pruebas de DST.
- **Archivos**: `app/services/scheduling.py`, `app/panel/api/routes/appointments.py`, `app/chat/nodes/{booking,manage}.py`, `app/webhook/ingest.py` (no), tests `tests/unit/test_scheduling_unit.py`, `tests/unit/test_schedule_time.py`, `tests/integration/test_chat_manage.py`, `tests/functional/test_api_scheduling.py` (pin de fechas fijas en el pasado), `tests/unit/test_temporal_contract.py` (nuevo).
- **Dependencias**: U0, U5.
- **Contratos**: `422 invalid_visit_datetime` nuevo; las visitas pasadas de pruebas existentes deben construirse con `now` inyectado (los pines de `test_api_scheduling.py` cambian).
- **Reutilizar**: `get_hours_timezone`, `_zone`, `local_interval`, `business_window`, `fits_business_window`, `get_booking_lead_minutes`.
- **Riesgos**: los tests que agendan fechas fijas en el pasado (varios) fallarán por diseño; no romper DST (`local_interval`); no convertir `NULL` de zona; no tocar fechas históricas almacenadas.
- **RED/GREEN**: RED: `book(starts_at=ayer)` hoy 200 → 422; `reschedule` de una `BOOKED` vencida hoy bloqueado en chat y permitido en panel → permitido en ambos; `starts_at` en `America/Buenos_Aires` con `hours.timezone=America/Santiago` produce el `local_start` de la zona operativa.
- **Regresión**: `tests/functional/test_api_scheduling.py`, `tests/integration/test_scheduling.py`, `tests/unit/test_scheduling_unit.py`, `test_schedule_time.py`, `test_chat_manage.py`, `test_chat_booking.py`, `quick`.
- **Aceptación**: toda comparación temporal usa `now` inyectado y UTC; ningún nuevo agendamiento al pasado; reprogramación de vencidas permitida; `local_start` coherente con la zona operativa; 0 desajustes en pruebas.
- **Reversión**: revertir el commit devuelve la validación anterior; fechas históricas no se modifican.
- **Complejidad**: media (~300–400 líneas + tests).
- **Independiente**: sí, tras U0/U5. **Aprobación adicional**: no — **D-6** aprobada (se mantiene el bloqueo de cancelar vencidas en el chatbot; reprogramación permitida; cancelaciones retrospectivas bajo intervención humana autorizada; sin cambios retroactivos de estados históricos).

### U11 — Idempotencia extendida (P-10)
- **Objetivo**: extender el gate existente por efecto de negocio; `toggle` explícito; `bulk-close` por ítem; `request_id` en frontend.
- **Decisiones/hallazgos**: P-10. H-18, H-19, H-20 (documentado), H-21, HN-05. T-02, T-10. B-11 resuelto (Q-11).
- **Actual → objetivo**: gate en 4 operaciones (`cases.create/update`, `appointments.book`, `customers.merge`); `_duplicate` en conversaciones; `toggle-active` flip; `bulk-close` strings; `requestId()` en 7 acciones del frontend. Objetivo: aplicar el gate a `appointments.reschedule/cancel/close`, `bulk-close` (por ítem), técnico `close/en_route/arrived`, `technician_schedule.set`, `availability.add`, `cases.archive/unarchive/ack/evaluation`, `users.create/delete/patch(/toggle con active)`, `customers.profile/consent/state/archive/unarchive`, `notifications.retry`, `settings.write` (según contrato HTTP: solo donde hay cuerpo o header); `toggle-active` acepta `active: bool` explícito (aditivo; `None` = flip actual); `bulk-close` agrega `error.code` por ítem; `requestId()` extendido a las nuevas operaciones; sin claim durable ni columna nueva.
- **Archivos**: `app/services/{idempotency,scheduling,cases,customers,users}.py`, `app/panel/api/routes/*.py` (schemas `request_id`), `web/src/api.ts`, tests `tests/unit/test_idempotency_catalog.py` (nuevo), `tests/integration/test_idempotency_replay.py` (nuevo/existente), `tests/functional/test_api_*` de cada ruta tocada, `tests/functional/test_panel_retry_f1.py` (no cambiar).
- **Dependencias**: U0, U7 (reutiliza la puerta para `assign`/`state` y el patrón de `_duplicate`), U1 (validadores).
- **Contratos**: `request_id` opcional en cuerpos nuevos (aditivo); `toggle` admite `active` (aditivo); replay 409 `request_id_reused` en operaciones nuevas.
- **Reutilizar**: `acquire_panel_operation_lock`, `args_digest`, `request_metadata`, `find_success_audit`, `RequestIdReusedError`, `_duplicate` (conversaciones), índice único de `messages.request_id`.
- **Riesgos**: cada operación nueva debe aceptar `request_id` sin romper a los llamadores actuales; el replay devuelve la entidad actual (no la respuesta original) y `args_digest` debe excluir correctamente campos volátiles; no tocar `test_panel_retry_f1.py` ni `test_retry_flow_f1.py` (contrato F1).
- **RED/GREEN**: RED: doble `POST /panel/api/appointments/{id}/cancel` con mismo `request_id` hoy crea dos auditorías/efectos → tras el cambio, replay 409/200 idempotente; `toggle` con `active=false` dos veces deja `false` (no flip); `bulk-close` devuelve `error.code` por ítem.
- **Regresión**: todas las suites de las rutas tocadas + F1 retry suites + `quick`.
- **Aceptación**: cada operación del catálogo acepta y respeta `request_id`; ningún efecto duplicado en reintentos; F1 intacto.
- **Reversión**: cada operación se puede revertir por separado (mismo commit por grupo); sin esquema.
- **Complejidad**: alta (~500–650 líneas repartidas).
- **Independiente**: se puede dividir por operación en commits dentro de la unidad. **Aprobación adicional**: no (HN-05 resuelto).

### U12 — Endurecimiento del contrato de errores (P-11, parte 2)
- **Objetivo**: sanitizar, retirar `str(exc)`, 422 sin `input`, resultados estructurados en masivas y parseo en frontend.
- **Decisiones/hallazgos**: P-11. H-36, H-37, H-38, HN-03 (fuera de F3). T-07, T-08. B-14 condicionante (Q-14).
- **Actual → objetivo**: ~40 puntos con `str(exc)` en respuestas; 422 con `input`; sin `error` en bulk; `api.ts` no parsea lista 422 ni 429; el asistente colapsa códigos (`registry.py`). Objetivo: handler de `RequestValidationError` que quita `input`; todas las respuestas de error con `error` (vía U0) y sin `str(exc)` (mensaje del catálogo); `bulk-close` con `error` por ítem; `api.ts` parsea 422 lista → mensaje legible, 429 → mensaje de límite, y expone `error.code`; `registry.py` propaga `code`/`retryable` en el resultado de herramienta sin romper su forma actual (agregar campo).
- **Archivos**: `app/main.py`, `app/errors.py`, `app/panel/api/routes/*.py` (≈40 puntos), `app/chat/assistant/tools/registry.py`, `web/src/api.ts`, tests `tests/unit/test_error_sanitization.py` (nuevo), `tests/functional/test_api_error_contract.py` (nuevo), `web/src/api.test.ts` (nuevo o existente), `tests/functional/test_api_scheduling.py:669` (422).
- **Dependencias**: U0; conviene después de U1–U11 para no re-tocar rutas.
- **Contratos**: 422 cambia de forma (sin `input`); los `detail` string **se conservan** (no cambia a objeto); nuevo campo `error`; `bulk-close` agrega campos.
- **Reutilizar**: catálogo de U0, `apiErrorMessage`/`ApiError` del frontend.
- **Riesgos**: tests que afirman `detail` concreto o `input` en 422; mensajes que hoy son específicos y pasan a genéricos (mejorar con el catálogo); no romper MCP (tiene su forma propia, `mcp/server.py:166`).
- **RED/GREEN**: RED: forzar un 422 y ver `input` en la respuesta → desaparece; forzar `ValueError("boom")` en una ruta y ver `str(exc)` → reemplazado; `api.ts` con lista 422 muestra JSON crudo → mensaje legible; `bulk-close` con ítem fallido no trae `error.code` → lo trae.
- **Regresión**: todas las suites de contrato (`test_panel_contracts_f2.py`, `tests/functional/*`), MCP, `quick`, `bash scripts/test.sh shape` si toca `app/main.py` (es shape surface: `app/config.py`/`models`/`serializers`/conftest — `main.py` no; ver `scripts/test.sh`).
- **Aceptación**: ningún `str(exc)` ni `input` en respuestas; todo error lleva `error.code`; frontend interpreta 422 lista y 429; MCP y F1 sin cambios.
- **Reversión**: revertir el commit restaura `str(exc)`/`input`; sin datos.
- **Complejidad**: media-alta (~350–450 líneas).
- **Independiente**: sí tras U0. **Aprobación adicional**: no — **D-5** aprobada: `detail` se mantiene **sin fecha de deprecación**; el canal `error` es estrictamente aditivo.

### U13 — Alineación del panel (P-12)
- **Objetivo**: UI que representa capacidades, restricciones y consecuencias; usa proyecciones del backend.
- **Decisiones/hallazgos**: P-12. H-33, H-34, H-35, H-02, H-08, HN-02. T-09, T-10, T-13. B-15 (limitación).
- **Actual → objetivo**: `shared/CaseActions.tsx:15` con 4 de 8 estados, `toneMaps.ts` alias, `ClientFicha.tsx` reenvía `status`/`responsible` (`saveCaseEdit`), `AppointmentDetail.tsx:250` usa `fetchUsers` admin-only, `ConversationThread.tsx:484` `takeable = state !== "human"` (botón en cerradas, pin `ConversationThread.test.tsx:407-413`), menú de visitas terminales con acciones 409, `api.ts` sin 422/429, sin guardia de envío en curso, sin invalidación tras mutar. Objetivo: consumir `statusOptions`/`priorityOptions`/`users` asignables/`allowedTransitions`/`canEdit*` de las proyecciones (U1/U4/U5/U7/U8); edición parcial real; `fetchTechnicians`; ocultar/deshabilitar según proyección con explicación; advertir consecuencias con U3 antes de confirmar (archivar, desactivar, eliminar, cerrar con caso abierto, cambiar estado); guardias de envío en curso; refetch/invalidación; 422/429 legibles; respetar `web/DESIGN_SYSTEM.md`.
- **Archivos**: `web/src/api.ts`, `web/src/components/pages/{ClientFicha,ClientesList,AgendaPage,AppointmentDetail,ConversationThread,UserFicha,UserManagement,Settings}.tsx`, `web/src/components/shared/CaseActions.tsx`, `web/src/components/tones/toneMaps.ts`, tests Web (Vitest/Storybook/Playwright) por página.
- **Dependencias**: U12, U3, U1, U4, U5, U7, U8, U9.
- **Contratos**: solo consumo de proyecciones (las ampliaciones son de U1/U4/U5/U7/U8); actualizar Web tests que fijan el botón en `CLOSED` (pin `ConversationThread.test.tsx:407-413`).
- **Reutilizar**: `ApiError`, `useAsyncData`, `apiErrorMessage`, primitivas y tokens de `web/DESIGN_SYSTEM.md`.
- **Riesgos**: romper snapshots/stories; el gate `npm run build` (tsc -b) es obligatorio junto con `npm test`; no replicar reglas (p. ej. no validar monto en el frontend: se usa el `number`/`int` del contrato y el servidor decide).
- **RED/GREEN**: RED específicos: en `CLOSED` hoy aparece «Tomar conversación» → desaparece; guardar un caso sin cambiar estado hoy reenvía `status` → solo envía campos modificados; un 422 lista muestra JSON crudo → mensaje legible; el menú de terminales no ofrece reprogramar/cancelar/cerrar.
- **Regresión**: `npm ci` → `npm run build` → `npm test`; Playwright existente; suites Vitest de cada página.
- **Aceptación**: ninguna acción ofrecida en UI que el backend rechace de forma determinista; advertencias visibles antes de confirmar; errores 422/429 legibles; build + tests verdes.
- **Reversión**: cambios de UI reversibles por commit; no hay API nueva que revertir.
- **Complejidad**: alta (~500–700 líneas entre TS/CSS/tests).
- **Independiente**: no, es la última. **Aprobación adicional**: no (B-15 es limitación, no impedimento).

### J.1 Resumen de unidades, complejidad y dependencias

| U | Tema | P | Complejidad | Depende de | Independiente | Aprobación extra |
| --- | --- | --- | --- | --- | --- | --- |
| U0 | Base de errores | P-11a | baja | — | sí | no |
| U1 | Vocabulario y monto | P-13, P-07 | media | U0 | sí | no |
| U2 | Clasificación IA | P-08 | media-baja | U1 | sí | no |
| U3 | Impacto compartido | P-05 | baja | U0 | sí | no |
| U4 | Elegibilidad casos/conversación | P-04a | media | U0, U1 | sí | no |
| U5 | Técnicos, horarios, configuración | P-04b | alta | U0, U4 | sí | no (D-3) |
| U6 | Ciclo de vida del usuario | P-06 | alta | U0, U3 | sí | no (D-2; B-09 sigue condicionante) |
| U7 | Puerta única de transiciones | P-01 | alta | U0, U4 | no | no |
| U8 | Continuidad y atención humana | P-02 | media-alta | U7, U3, U4 | no | no |
| U9 | Clientes archivados | P-03 | alta | U3, U7, U8, U5 | no | no (D-1 con condiciones) |
| U10 | Temporalidad | P-09 | media | U0, U5 | sí | no (D-6) |
| U11 | Idempotencia extendida | P-10 | alta | U0, U7, U1 | sí (por operación) | no |
| U12 | Endurecimiento de errores | P-11b | media-alta | U0, tras U1–U11 | sí | no (D-5) |
| U13 | Alineación del panel | P-12 | alta | U12, U3, U1, U4, U5, U7, U8, U9 | no | no |

**Orden recomendado**: `U0 → U1 → U2` (Ola 1) · `U3 → U4 → U5 → U6` (Ola 2) · `U7 → U8 → U9` (Ola 3) · `U10 ∥ U11` (Ola 4) · `U12 → U13` (Ola 5). Todas las unidades quedan sin preguntas de producto pendientes (D-1…D-6 resueltas); `U6` mantiene B-09 como condicionante de evidencia/verificación y `U9` debe respetar la condición obligatoria de D-1.

---

## K. Estrategia de pruebas y verificación

Tiers vigentes del proyecto (`AGENTS.md` / `scripts/test.sh`): **T0 gate** (`--collect-only`, ~7 s), **T1 unit** (~14 s), **T0+T1 `quick`** (~19 s por iteración), **T2 `db`** por archivo contra Postgres (pgvector), **T3 `full`** (~7 min) en los cuatro límites (cierre de feature, pre-PR, merge de `origin/main`, `scripts/test.sh shape` en 3). **Nunca** bajar el techo (`pytest-timeout` 120 s, `timeout_method=thread`). Frontend: `npm ci` → `npm run build` (`tsc -b`) → `npm test`; un Vitest verde no prueba el type-check.

Por unidad:
- **RED/GREEN de dominio** en T1/T2: un test por regla nueva del dominio (vocabulario, monto, elegibilidad, matriz, `closed_at`, archivado, zona, idempotencia), cada uno describiendo el efecto observable (status HTTP, `detail`/`error`, estado persistido, ausencia de cambio en rechazo).
- **Paridad panel ↔ asistente**: para cada regla con dos canales, un test que verifica que ambos reciben el mismo veredicto (y que la diferencia legítima del asistente —no escribir visitas— se mantiene).
- **Pines de compatibilidad** (T-12): cada pin se cambia en el commit de su unidad (lista en §H.10 y §D). Ningún pin se cambia "para que pase" sin que la decisión que lo motiva esté en el mismo commit.
- **Regresión obligatoria por unidad**: `bash scripts/test.sh quick` + el archivo T2 de la suite tocada (`tests/functional/test_api_*.py`, `tests/integration/test_*`); F1 (`test_panel_retry_f1.py`, `test_retry_flow_f1.py`, `test_send_delivery_f1.py`) y F2 (`test_customer_consistency_f2.py`, `test_panel_contracts_f2.py`) no se debilitan.
- **Contrato de errores (U12)**: test paramétrico que recorre las rutas y afirma que toda respuesta de error lleva `error.code` y no contiene `str(exc)` ni `input`; snapshot de "detail sin cambios" para las rutas que hoy devuelven string.
- **Concurrencia** (U4/U5/U6/U7/U8): pruebas con `threading.Event` para desactivación vs asignación, doble transición de conversación, ingesta concurrente del mismo cliente. Para U6 (D-2): revocación con una ejecución en curso (no debe entregar resultado sensible ni ejecutar efectos sensibles pendientes), revalidación antes del efecto sensible, y preservación de auditoría de lo ya confirmado.
- **Temporalidad (U10)**: `now` inyectado; prueba de DST con `America/Santiago` (primavera/otoño) y comparación UTC.
- **MCP (no regresión)**: catálogo sigue con 21 herramientas read-only (`catalog.py`), `tools/call` de una herramienta de lectura sigue respondiendo 200 y la revocación por `active`/`mcp_enabled` sigue funcionando.
- **Frontend (U13)**: Vitest por página + Storybook + Playwright existente; gate completo `npm ci`/`build`/`test`.
- **Cierre de feature / pre-PR**: `bash scripts/test.sh full` (y `shape` si toca modelo/config/serializers/conftest), una sola suite por worktree.
- **Sin acceso a producción**: ninguna prueba la toca; la verificación empírica post-despliegue queda fuera (y recordar que el despliegue cambia la línea base a F1/F2/F8+F3, C5).
- **Criterio de aceptación transversal**: cada `S#`/regla del documento ODD (a crear al aprobarse la implementación) debe tener al menos un test que falle si se revierte la regla; un test que solo exista sin fallar ante la reversión no acredita.

---

### K.1 Estrategia de despliegue (D-4)

El despliegue de F3 **no** ocurre aislado: la referencia base incluye F1, F2, F8, notificaciones y los demás cambios incorporados (162 archivos, 103 commits por delante de lo desplegado). D-4 exige, antes de desplegar F3, una release intermedia independiente con: inventario exacto de cambios; migraciones pendientes; dependencias; compatibilidad; estrategia de reversión; verificación productiva posterior. Esta etapa **no** autoriza preparar ni ejecutar ningún despliegue, ni acceso a producción, ni operaciones remotas; la estrategia queda documentada como requisito de proceso. El desarrollo local de F3 avanza con independencia de la secuencia de release.

## L. Decisiones complementarias — resueltas

Las seis preguntas que volvían al owner fueron resueltas el **2026-12-26**.

| ID | Decisión | Resolución del owner | Efecto en el diseño | Unidad |
| --- | --- | --- | --- | --- |
| **D-1** | Recontacto de cliente archivado | Aprobada **con condiciones**: mantener archivado, preservar identidad e historial, transferir la atención a un humano, notificar al equipo, no crear casos ni visitas, reactivación solo explícita. **Condición obligatoria**: las reglas de exclusión de archivados no deben impedir la notificación ni la atención del propio recontacto; no duplicar clientes ni perder mensajes | §H.6 aprobado; U9 debe cumplir la condición obligatoria | U9 |
| **D-2** | Ejecuciones en curso al desactivar | Aprobada **con modificaciones** respecto de la opción A: impedir nuevas ejecuciones, revocar sesiones y accesos, no entregar resultados sensibles tras la revocación, revalidar autorización antes de efectos sensibles aún pendientes, preservar resultados y auditoría de lo confirmado; sin cancelación distribuida; una comprobación inicial de actor.active no basta | U6 amplía alcance (revalidación en el punto de efecto/entrega + carreras autorización↔ejecución); **B-09 sigue condicionante de evidencia y verificación** | U6 |
| **D-3** | Excepción manual de disponibilidad | Aprobada **con restricciones**: solo ADMIN u OPERADOR autorizado, motivo obligatorio, auditoría obligatoria, nunca chatbot, nunca técnico desactivado, nunca ignorar solapamientos ni conflictos, sin omitir otras restricciones de integridad; resuelve solo la ausencia de configuración horaria | §G.5 fijado; sin margen de interpretación en U5 | U5 |
| **D-4** | Estrategia de despliegue | Aprobada **release intermedia independiente**: antes de F3 debe existir estrategia separada para validar la base (F1, F2 y demás cambios) con inventario exacto de cambios, migraciones pendientes, dependencias, compatibilidad, reversión y verificación productiva posterior; el desarrollo local avanza independiente; **no autoriza** desplegar, acceder a producción ni operaciones remotas | §I C5 cerrado; requisito de proceso (K.1) | release (fuera de F3) |
| **D-5** | Compatibilidad de detail | Aprobada **opción A**: mantener el contrato de detail sin fecha de deprecación; canal error estrictamente aditivo; no cambiar silenciosamente tipo, contenido, estructura ni semántica | §G.2 confirmado | U0, U12 |
| **D-6** | Cancelación de visitas vencidas | Aprobada **opción A**: mantener el bloqueo de cancelación de vencidas en el chatbot, permitir reprogramación (P-09), cancelación retrospectiva solo bajo intervención humana autorizada, sin cambios retroactivos de estados históricos | §G.7 confirmado | U10 |

### L.1 Estado de las decisiones de producto

**Ninguna pregunta de producto queda abierta.** P-01…P-13 aprobadas (§C) y D-1…D-6 resueltas. Lo que permanece son **condicionantes de evidencia o verificación** y una condición de proceso:

- **B-09** — evidencia de ejecuciones que sobreviven a la desactivación y verificación de D-2 (concurrencia, límites transaccionales, carreras). La aprobación de D-2 **no** resuelve B-09.
- **B-14** — observabilidad: ventana de logs y telemetría de code (no autorizado cambiar infraestructura).
- **B-15** — analítica de pantallas (limitación de evidencia, no impedimento).
- **D-4** — la release intermedia independiente debe prepararse y validarse antes de desplegar F3 (no autorizada).

## M. Veredicto de preparación para la implementación

**F3 — TECHNICAL DESIGN COMPLETE WITH CONDITIONS**

- **Diseño cerrado** sobre `origin/main` (`c98985cac`): 13 decisiones P reconciliadas con D#/H#/HN#/T#/B#/Q#, contradicciones documentadas, mecanismos a reutilizar identificados, arquitectura y responsabilidades por capa definidas, estrategia de compatibilidad contractual (canal `error` paralelo, proyecciones aditivas, sin migraciones), 14 unidades con pruebas, criterios de aceptación y reversión.
- **Investigación previa de P-10 resuelta localmente**: HN-05 = diferencia de versión (`ec136cb49` no contiene `idempotency.py`); no requiere evidencia productiva nueva.
- **Decisiones complementarias D-1…D-6 resueltas** (§L): C1 y C5 cerrados. **Condicionantes técnicos o de evidencia vigentes**: B-09 (evidencia y verificación de D-2 en U6), B-14 (observabilidad), B-15 (analítica de pantallas); C6 (sin migraciones) y C7 (MCP read-only) son límites de alcance; D-4 (release intermedia independiente) es requisito de proceso antes de desplegar. La aprobación de D-2 no marca B-09 como resuelto.
- **Unidades**: **14** (`U0`–`U13`) en 5 olas; orden recomendado U0 → U1 → U2 → U3 → U4 → U5 → U6 → U7 → U8 → U9 → U10 ∥ U11 → U12 → U13.
- **Riesgos principales**: cambio de semántica de disponibilidad de técnicos (chatbot/agenda), matriz `BOT→CLOSED`, atribución de usuarios al borrar, contrato de errores (`detail`/422/`bulk-close`), concurrencia de ingesta y locks de borrado, y la línea base de despliegue (F3 no se despliega solo).
- **Sin implementación en esta etapa de diseño**: no se escribió código, ni tests, ni datos, ni ramas, ni commits; no se accedió a producción ni a SSH; la consolidación maestra y la verificación productiva quedan intactas.

**Detenerse aquí. No comenzar la implementación sin autorización explícita del owner.**
