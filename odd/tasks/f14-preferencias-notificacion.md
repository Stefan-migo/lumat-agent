# f14-preferencias-notificacion

Feature: preferencias de notificaciones internas por usuario y por evento, agrupadas visualmente por categoría.
Fuente de specs: aprobación del owner del 4 de diciembre de 2026 (F14 del traspaso `panel-fixes-inmediatos-source.md`).
Worktree: `../lumat-agent-odd-f14-preferencias-notificacion`, rama `odd/f14-preferencias-notificacion`.
Base: `80dfa5474` (incluye F13 en `110058fd2` y F05 con sus migraciones 072/073).

## Specs

S1. «Crear preferencias de notificaciones internas por usuario y evento, agrupadas visualmente por categoría.»

S2. «Ejemplo: dentro de Visitas, permitir controlar independientemente reservas, cancelaciones, reprogramaciones y no presentación.»

S3. «Definir identificadores estables de eventos.»

S4. «Aplicar preferencias en backend, con aislamiento entre usuarios.»

S5. «Conservar el historial existente.»

S6. «Mantener separados los controles de notificaciones internas, push y automatizaciones por correo o WhatsApp.»

S7. «Preservar el comportamiento actual para usuarios que todavía no hayan configurado preferencias.»

## Decisiones de diseño del implementador (dentro de lo aprobado)

D1. Vocabulario estable de eventos, siete identificadores en cuatro categorías: `visits.booked`, `visits.cancelled`, `visits.rescheduled`, `visits.no_show` (Visitas); `emergency.detected` (Emergencias); `cost.threshold_alert` (Costos); `notification.delivery_failed` (Fallos de entrega). Son los cuatro valores de `source` que hoy existen, con los cuatro hechos de visita separados como pide S2.
D2. Dos columnas y una tabla en una migración: `panel_notifications.event` (anulable, para filas previas) y `notification_preferences` (usuario, evento, habilitado, actualizado en, único por usuario y evento). Sin filas previas: la ausencia de preferencia significa habilitado (S7).
D3. La preferencia filtra **sólo** la fila interna del panel. No toca la operación de push, ni las recetas de correo o WhatsApp, ni el registro de auditoría (S6). Deshabilitar un evento no borra notificaciones pasadas (S5).
D4. La aplicación va en backend, donde se crea la notificación del panel, no en el frontend (S4).
D5. API propia del usuario autenticado: leer y escribir sus preferencias. Un operador no puede editar las de otro.

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Migración: columna `event` y tabla `notification_preferences` | S1, S3 | worker | `feat(notifications): …` |
| T2 | Vocabulario estable y escritura del evento en cada productor | S3, S2 | worker | (mismo commit que T1) |
| T3 | Filtro en la creación de la notificación del panel, aislado por usuario | S4, S6, S7 | worker | (mismo commit que T1) |
| T4 | API de lectura y escritura de preferencias del propio usuario | S1, S4 | worker | (mismo commit que T1) |
| T5 | Pruebas backend: aislamiento, defecto habilitado, canales externos intactos, historial intacto | S4-S7 | worker | (mismo commit que T1) |
| T6 | Configuración → Notificaciones: interruptores por evento agrupados por categoría | S1, S2 | worker | `feat(panel): …` |
| T7 | Pruebas frontend de la pantalla y de la persistencia | S1, S2 | worker | (mismo commit que T6) |

## Log

L1. (2026-12-04) Aprobación del owner, verbatim: «F14 — Aprobado: preferencias por evento individual. Crear preferencias de notificaciones internas por usuario y evento, agrupadas visualmente por categoría. Ejemplo: dentro de Visitas, permitir controlar independientemente reservas, cancelaciones, reprogramaciones y no presentación. Definir identificadores estables de eventos. Aplicar preferencias en backend, con aislamiento entre usuarios. Conservar el historial existente. Mantener separados los controles de notificaciones internas, push y automatizaciones por correo o WhatsApp. Preservar el comportamiento actual para usuarios que todavía no hayan configurado preferencias.»

L2. (2026-12-04) Consentimiento explícito de worktree y de la migración: «respecto a F05 y F14, el consentimiento para el worktree y la migracion esta dado».

L3. (2026-12-04) Orden: F14 se implementa **después** de F05. Ambas agregan migraciones sobre `110058fd2`; dos ramas con revisiones paralelas abren dos cabezas en la cadena de Alembic y la segunda en mergear necesita rehacer la migración y el gate completo.

L4. (2026-12-04) Estado medido: `panel_notifications` (`app/models.py:1008-1020`) no tiene columna de categoría ni de evento; el único discriminador es `source`, con exactamente cuatro valores en uso — `appointment`, `emergencia`, `cost_alert`, `notification_failure` — producidos en `app/services/scheduling.py:438,454,480,523`, `app/chat/nodes/emergency.py:117`, `app/services/costs.py:299` y `app/services/notifications.py:338`. No existe tabla ni columna de preferencias por usuario. La API (`app/panel/api/routes/notifications.py:47-48`) sólo acepta los filtros `unread`, `status` y `source`. Los canales externos van por un camino separado (`automation.py`, recordatorios y `visit_actions.py`).

L5. (2026-12-04) La rama se movió a `80dfa5474` con `git merge --ff-only origin/main` una vez mergeado F05 (PR #928), para partir de una cadena de migraciones actualizada: su migración nueva se encadena después de `073_equipment_mention_uniqueness`. Entornos del worktree listos (`uv sync`, `npm ci`); falta el contenedor de prueba, que levanta el owner.

L6. (2026-12-04) Lección de F05 aplicada acá: el estado de una fila nueva no se resuelve con un default silencioso en la base. En F14 la ausencia de fila en `notification_preferences` **es** el significado «habilitado» (S7), así que no se siembran preferencias por usuario y no hay default que pueda cambiar el comportamiento de alguien que nunca configuró nada.

L7. (2026-12-04) El worker se detuvo dos veces sin tocar código porque la lista de superficies que le di estaba incompleta: faltaba `web/DESIGN_SYSTEM.md` (la enmienda de Configuración es obligatoria en el mismo cambio) y después `web/src/components/pages/Settings.css`. Hizo lo correcto en ambos casos: parar y reportar la ruta exacta. La lista se amplió además con `app/panel/api/deps.py` y un archivo de pruebas propio (`tests/functional/test_api_notification_preferences.py`).

L8. (2026-12-04) La suite completa encontró ocho fallos que los archivos enfocados no veían, todos por la firma nueva: `notify_admins()` y `create_panel_notification()` pasaron a exigir `event`, y tres archivos de integración los llamaban sin él (`test_notifications_audience.py`, `test_notifications_destination.py`, `test_h4_notifications.py`). Se corrigieron los seis puntos de llamada nombrando el evento que cada escenario realmente es: `visits.booked`, `visits.rescheduled`, `emergency.detected`, `cost.threshold_alert`, `notification.delivery_failed`. Ninguna prueba se debilitó: la firma sigue exigiendo el evento, que es lo que impide que un aviso nuevo quede sin clasificar.

L9. (2026-12-04) Evidencia de cierre de código.
- RED del worker: 4 fallos en `test_api_notification_preferences.py` con los endpoints en 404 antes de implementarlos.
- Verde backend: `bash scripts/test.sh db` sobre los cinco archivos de notificaciones y migraciones → 58 pruebas.
- Verde frontend: `npx vitest run src/components/pages/Settings.test.tsx` → 71 pruebas; `npm run build` (`tsc -b`) verde.
- Verde suite completa: `bash scripts/test.sh full` → exit 0, obligatorio porque `app/models.py` es superficie de forma y la migración 074 entra en la cadena.

L10. (2026-12-04) Validación visual en el panel real, con base aislada `f14_visual`, migraciones hasta 074, semilla de demo y sesión de admin. Medido en 320, 390 y 1280: documento, sección, las cuatro listas por categoría y las siete filas dan `scrollWidth == clientWidth` en todos los anchos; cero desbordamiento. Siete interruptores en cuatro categorías en los tres anchos, con Operabilidad real contra la API: cada `PUT /panel/api/notifications/preferences/<evento>` devolvió 200, el estado se invirtió y se restauró; `visits.booked` en `false` sobrevivió a una recarga y se leyó de vuelta desde `GET`. Ruta de error probada con stub de red sólo en el PUT: el interruptor revierte, aparece `role="alert"` con el detalle del servidor y no queda un éxito silencioso. La aclaración de que sólo afecta avisos internos se ve completa en los tres anchos. Capturas de viewport en `/tmp/f14-visual/`.
- No verificado acá: el indicador transitorio `Guardando…` (no se cronometró), y las reglas de backend S3/S4/S5/S7, que ya cubren las pruebas de servicio y no se repitieron en navegador.
- Observación previa al cambio, no causada por F14: a 320 y 390, con la sección justo bajo el encabezado fijo, la séptima fila queda detrás de la barra inferior; al desplazar unos 70 px queda operable. Es el mismo comportamiento del shell que afecta a otras páginas y no se toca en esta unidad.
