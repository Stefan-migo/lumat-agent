# Motor contextual — F1-E1 (catálogo de vigencias, evidencia temporal y resolución conservadora)

Estado: **F1-E1 implementado en modo observación**, feature flag **desactivado por defecto**.
Alcance: S1–S4 de la autorización del owner (2026-12-28). Sin respuestas automáticas
contextuales, sin acciones comerciales, sin cambios en flujos de F2–F5. La ficha ODD vive en
`odd/tasks/automatizaciones-f1-e1.md`.

## 1. Componentes

| Componente | Archivo | Rol |
|---|---|---|
| Catálogo canónico | `app/services/vigencia_catalog.py` | 8 vigencias: id estable, responsabilidad, default, unidad, rango, ancla, tope, comunicaciones afectadas. Única fuente de los defaults. |
| Resolución de configuración | `app/services/vigencias.py` | Estados A–F sobre Settings (`vigencias.<id>`), fail-closed, set/reset atómicos, feature flag. |
| Settings + API admin | `app/services/settings.py`, `app/panel/api/routes/settings.py` | Defaults derivados del catálogo; `GET /settings` incluye `vigencias`; `POST /settings/vigencias` y `/settings/vigencias/reset`; versiones/diff/restore por scope `vigencias.<id>`. |
| Persistencia | `db/migrations/091_contextual_engine_core.sql`, `app/models.py` | `messages.received_at`, `notification_operations.policy_snapshot`, tablas `notification_contexts` y `contextual_resolutions`. |
| Ciclo de contextos | `app/services/contextual_contexts.py` | Snapshot de política en el primer claim, activación por aceptación verificable, expiración half-open por responsabilidad, invalidación persistente. |
| Resolución | `app/services/contextual_resolver.py` | Resolución determinista I2-D10 en modo observación: registro en `contextual_resolutions`, sin mutar entidades de negocio. |
| Integración | `app/services/notifications.py`, `app/webhook/ingest.py` | Hooks de claim/éxito/fallo; persistencia de `received_at`; observación por mensaje en `process_turn`. |

## 2. Vigencias configurables (catálogo canónico)

| Id | Default | Unidad | Rango | Ancla | Tope |
|---|---|---|---|---|---|
| `appointment_reminder` | 2 | hours | 1–24 | `ends_at` | — |
| `appointment_confirmation` | 24 | hours | 1–72 | aceptación | `starts_at` |
| `appointment_cancellation` | 48 | hours | 1–168 | aceptación | — |
| `appointment_review_request` | 7 | days | 1–30 | aceptación | — |
| `customer_maintenance` | 30 | days | 1–90 | aceptación | — |
| `appointment_reconfirmation` | 24 | hours | 1–72 | aceptación | `starts_at` |
| `en_route` | 3 | hours | 1–12 | transición efectiva | — |
| `arrived` | 1 | hours | 1–6 | transición efectiva | — |

- **No configurables (invariantes de código):** anclas, topes absolutos, invalidaciones
  funcionales, admisibilidad de acciones, no-descenso, revalidación de dominio, semántica
  temporal, separación de relojes, independencia de responsabilidades y exclusión del
  protocolo de emergencia. Los rangos son guardrails técnicos del catálogo.
- **Estados de configuración (D7-3/D7-8):** A ausencia → default; B reset → default;
  C personalización válida → valor; D valor inválido/corrupto → fail-closed (nunca se toma
  como default); E definición inexistente → fail-closed; F error de lectura de Settings →
  fail-closed. El administrador sólo puede editar con `require_admin_json`; cada cambio
  queda en `settings.change` + `audit_log`, con versiones/diff/restore por vigencia
  (versión 0 = default del catálogo vigente).
- **Sin duplicación:** `SETTINGS_DEFAULTS` deriva las claves `vigencias.*` del catálogo.

## 3. Evidencia temporal y ciclo de contextos

- **Recepción (`messages.received_at`):** instante de primera recepción verificable en la
  frontera de ingreso de Lumat, escrito por `persist_message`. Es nullable (filas legacy
  desconocidas, nunca rellenadas desde `created_at`). Los duplicados (`ON CONFLICT DO
  NOTHING`), reintentos y recuperación de workers no lo modifican.
- **Snapshot de política (`notification_operations.policy_snapshot`):** se crea una sola vez
  en el **primer intento de envío (claim)**, en la misma transacción del claim. Guarda
  `schema_version`, `catalog_revision`, `snapshot_at`, `entries` (valor concreto, unidad,
  origen `default`/`custom`, ancla, tope, settings_key) y `unresolved` (fail-closed visible).
  Los reintentos conservan la instantánea; los cambios de configuración/defaults o
  restauraciones **no** la recalculan. Un reintento posterior a un primer claim con el flag
  apagado nunca congela la política retroactivamente (`attempts > 1` sin snapshot ⇒ sin
  snapshot nuevo).
- **Contexto (`notification_contexts`):** uno por responsabilidad del aviso.
  `pending_activation` → (aceptación verificable del proveedor) → `active` con
  `activated_at` y `expires_at`; `expired` si la ventana nace vacía; `invalidated` o
  `cancelled` por dominio/operación. El reloj se ancla a la aceptación o al evento de
  negocio (`ends_at`/transición efectiva); una aceptación tardía no extiende un ancla de
  evento. Ventana half-open: `activación <= recibido < expires_at`. Si falta el ancla de
  evento almacenada, la activación falla cerrada y cancela el contexto con
  `invalidation_reason='anchor_missing'` en lugar de anclarlo a la aceptación.
- **Invalidación persistente:** se evalúa contra el estado actual y contra evidencia
  monotónica de entidad/operación (historial de la visita, auditoría de archivado/reapertura
  de caso, arribo de técnico y transiciones de historial de la visita). La reapertura del
  caso para una encuesta se ancla al instante de servicio completado (último
  `AppointmentHistory` `completed` o, en su defecto, `appointment.created_at`), por lo que
  invalida aunque haya ocurrido antes de crear el contexto. Las vigencias de encuesta y
  cancelación invalidan por las transiciones de historial relevantes desde la creación, y
  las de reserva viva invalidan por historial posterior (p. ej. `rescheduled`/`cancelled`)
  aunque el estado actual parezca válido. Una vez invalidado, el contexto no revive por
  reagendamiento de vuelta, desarchivado, reapertura u otro cambio posterior.
- **Intentos en vuelo o con resultado desconocido:** los contextos pendientes **no** se
  cancelan mientras exista un intento previo en `sending`/`unknown`; permanecen
  `pending_activation` para reconciliación. El estado estructurado del intento decide el
  resultado desconocido (no el texto del error) y no se reenvía a ciegas. La desactivación de
  una automatización cancela operaciones atómicamente (`UPDATE ... RETURNING`) y cancela por
  lotes acotados de ids (una consulta de intentos y una de contextos por lote) los contextos
  pendientes de las operaciones efectivamente canceladas, preservando los de intentos en
  vuelo/desconocidos y evitando el límite de parámetros de la base.
- **Contexto vigente ≠ expectativa activa:** pueden coexistir varios contextos vigentes de
  un mismo cliente; ninguno crea ni consume la ranura de expectativa conversacional de
  I2-D10.

## 4. Resolución contextual (observación)

Se ejecuta por cada mensaje entrante desde `process_turn` (antes del grafo; todos los
mensajes de una ráfaga se evalúan individualmente). Sólo con el flag activo. Registra una
fila idempotente por `message_id` en `contextual_resolutions` y **no** modifica visitas,
casos, conversaciones, mensajes ni operaciones, ni envía respuestas/avisos.

- **Aislamiento:** la lectura del feature flag y la observación corren dentro del mismo
  **SAVEPOINT**. Un error SQL real durante la lectura de configuración o una falla de flush
  de la observación revierte sólo hasta el savepoint y nunca deja la transacción principal
  abortada ni rompe el turno, HUMAN ni el protocolo de emergencia; las escrituras legítimas
  anteriores se preservan. Con el flag apagado el savepoint se libera sin escribir filas
  contextuales. El hook entrega al resolvedor el resultado del flag ya leído dentro del
  savepoint, evitando una segunda lectura que trague excepciones.
- **Admisibilidad temporal por recepción:** se juzga por `received_at` (primera recepción
  verificable), incluso cuando el estado almacenado del contexto es `expired`; el estado
  nunca se revive. En AC-27 con contexto pendiente anclado a evento, un recibo anterior a
  `anchor_at` se rechaza (`context_not_yet_active` / `received_before_anchor`).

| Decisión | `reason_code` | Significado |
|---|---|---|
| `context_resolved` | `null` | Referencia explícita verificable a un contexto activo dentro de la ventana (juzgada por `received_at`). |
| `context_resolved_independent_receipt` | `ac27_independent_receipt` | AC-27: contexto pendiente con cita verificable de la pregunta concreta y ventana temporal establecida (ancla de evento; o aceptación conocida en `delivered_at`). |
| `context_expired` | `received_at_at_or_after_expiry` / `expired` | Referencia a contexto fuera de ventana (incluye `received_at == expires_at`) o estado expirado sin ventana; nunca se sustituye por otro contexto vigente. |
| `context_invalidated` | `invalidation_reason` (p. ej. `customer_archived`, `case_reopened`, `appointment_rescheduled`, `notification_not_delivered`, `state_superseded`) | Referencia a contexto invalidado/cancelado (se persiste la invalidación si corresponde). |
| `context_not_yet_active` | `received_before_activation` / `received_before_anchor` | Mensaje recibido antes de la activación o, en contexto pendiente anclado a evento, antes del ancla. |
| `temporal_evidence_insufficient` | `missing_received_at` / `window_missing` / `acceptance_unknown` / `anchor_unknown` | Falta `received_at` o no puede establecerse la ventana (p. ej. aceptación desconocida en AC-27). Fail-closed. |
| `policy_unavailable` | `policy_snapshot_missing` / `invalid_policy_value` | Snapshot/entrada ausente o inválida. Fail-closed. |
| `insufficient_evidence` | `option_without_identity` / `no_verifiable_reference` | Sin referencia verificable (texto genérico, ordinal, polar, botón sin identidad, con o sin contextos candidatos); nunca se asocia por recencia/presencia. |
| `no_context` | `unknown_reference` / `operation_missing` / `operation_without_context` / `reference_other_customer` / `no_context_for_customer` | Referencia desconocida, operación sin contexto, de otro cliente o inexistente sin candidatos. |
| `ambiguous_context` | `multiple_contexts_without_contract` | Varias responsabilidades activas compatibles sin contrato de respuesta; no se elige por recencia. |
| `human_owned` | `conversation_state_human` | Se preserva HUMAN; no hay intervención del bot. |
| `conversation_closed` | `conversation_state_closed` | Se preserva CLOSED; no hay intervención del bot. |

- **Reconciliación acotada de referencia tardía:** si una respuesta inmediata se recibió
  antes de que el `external_id` del intento saliente quedara visible y se registró
  `no_context`/`unknown_reference`, un reintento de observación del mismo mensaje —cuando la
  referencia ya es visible— actualiza esa misma fila en sitio (decisión, `matched_context_id`,
  `details`, `evaluated_at`), sin duplicar filas ni mensajes ni ejecutar acciones
  comerciales. La actualización ocurre sólo cuando la reevaluación evaluó efectivamente la
  cita (conversación BOT y `received_at` presente); si el reintento ocurre en HUMAN/CLOSED
  la fila transitoria permanece intacta para reconciliar más tarde. Cualquier otra decisión
  almacenada es final y no se reevalúa.
- `evidence_type`: `explicit_reference`, `option_selection`. La opción con cita verificable
  se admite como evidencia diferenciada; el botón/opción sin identidad nunca basta (AC-27).
- Garantías preservadas: prioridad de emergencia y flujo conversacional existente intactos;
  con el flag apagado no se crea snapshot, contexto ni resolución y el comportamiento es el
  existente.
- Trazabilidad por resolución: `message_id`, `conversation_id`, `customer_id`,
  `received_at`, `evaluated_at`, `decision`, `reason_code`, `evidence_type`,
  `matched_context_id`, `details` (vigencia, valor/unidad/origen de política, revisión de
  catálogo, settings_key, snapshot_at, expires_at, opción, etc.).

## 5. Feature flag

- Clave Settings: `contextual_engine.enabled` (default `False`; sólo `True` booleano lo activa).
- Cobertura permanente del flag: ausencia/default → `False`, `True` booleano explícito → `True`,
  valores no booleanos (`"true"`, `"1"`, `1`, `"yes"`, objeto o lista) → `False`, y error de
  lectura de Settings → `False` con warning, sin propagar la excepción.
- Sin interfaz de panel en E1 (la superficie administrativa es D8): la activación es una
  acción operativa controlada con el mecanismo auditado de Settings
  (`settings.change`/`audit_log`).
- Con el flag apagado: sin snapshots, sin contextos nuevos, sin observación, sin cambios de
  comportamiento. Las filas ya creadas permanecen históricas.
- El defecto independiente de ack de emergencias (obs Engram 7659) queda **fuera** de esta
  entrega y no se vio afectado.

## 6. Runbook operativo

### Apagar (siempre primero ante incidente)
1. Poner `contextual_engine.enabled = false` por el mecanismo auditado de Settings.
2. Verificar que no se crean filas nuevas en `contextual_resolutions` ni contextos nuevos.
   El flujo conversacional queda igual al existente. Las tablas nuevas pueden permanecer
   (aditivas).

### Encender (sólo tras el checklist de la sección 7)
1. Validar la configuración: `GET /panel/api/settings` como admin muestra las 8 vigencias
   con `status` `default`/`custom` (ninguna `invalid`/`unavailable`).
2. Activar `contextual_engine.enabled = true` (acción auditada).
3. Observar durante la ventana acordada:
   ```sql
   -- Decisiones por día (últimas 48 h)
   SELECT decision, reason_code, count(*)
   FROM contextual_resolutions
   WHERE created_at >= now() - interval '48 hours'
   GROUP BY 1, 2 ORDER BY count(*) DESC;

   -- Lotes no resueltos por configuración/tiempo
   SELECT decision, count(*) FROM contextual_resolutions
   WHERE decision IN ('policy_unavailable','temporal_evidence_insufficient')
     AND created_at >= now() - interval '24 hours' GROUP BY 1;

   -- Contextos por estado
   SELECT state, count(*) FROM notification_contexts GROUP BY 1;

   -- Fallos de snapshot (unresolved) en operaciones
   SELECT id, policy_snapshot->'unresolved'
   FROM notification_operations
   WHERE policy_snapshot ? 'unresolved'
     AND policy_snapshot->'unresolved' <> '[]'::jsonb;
   ```
4. Los logs `contextual policy unresolved ...` y `contextual resolution fail-closed ...`
   indican fallos cerrados operativos (configuración inválida/ausente o evidencia temporal
   insuficiente) que deben revisarse.

### Rollback
- Funcional: apagar el flag (inmediato, sin migración).
- Estructural (opcional, aditivo): aplicar el rollback documentado al final de
  `db/migrations/091_contextual_engine_core.sql` (drop de tablas/columnas nuevas). No hay
  datos existentes modificados ni backfills.
- Revertir código es seguro: las columnas nuevas son nullable y las tablas nuevas quedan
  inertes con el flag apagado.

## 7. Checklist de habilitación en producción (pendiente, fuera de F1-E1)

- [ ] H-30 resuelto (bloqueo de `get_or_create_customer` que auto-desarchiva).
- [ ] H-31 evaluado/encauzado para las notificaciones incluidas (filtro de archivados).
- [ ] Verificación WhatsApp/Meta (D5.8) y evidencia real de aceptación del proveedor en
      operación (wamid/estado) validada en el entorno productivo.
- [ ] Migración 091 aplicada con backup y plan de rollback verificado.
- [ ] Configuración `vigencias.*` validada sin estados `invalid`/`unavailable`.
- [ ] Feature flag confirmado en `false` en el despliegue; activación gradual controlada.
- [ ] Observabilidad revisada (consultas del runbook y alertas de fail-closed).
- [ ] Runbook y responsables operativos acordados.
- [ ] Fases posteriores (no necesarias para E1): D2 encuestas, D3/D5 equipos, D4 frecuencia,
      D8 superficies, diseños F2/F3/F4/F5 y resolución del defecto 7659.

## 8. Matriz de aceptación AC-F1 (evidencia)

| Criterio | Evidencia (pruebas) |
|---|---|
| AC-F1-01 Configuración y fail-closed | `tests/unit/test_vigencia_catalog.py`; `tests/integration/test_vigencias_service.py` (incluye `test_contextual_engine_flag_default_and_absent_are_false`, `test_contextual_engine_flag_explicit_boolean_true_enables`, `test_contextual_engine_flag_non_boolean_values_never_enable`, `test_contextual_engine_flag_read_failure_returns_false_and_warns`); `tests/functional/test_api_vigencias.py` |
| AC-F1-02 Snapshot en primer intento | `tests/integration/test_contextual_contexts.py::test_first_claim_freezes_snapshot_and_activates_on_acceptance`, `::test_retry_preserves_snapshot_and_config_change_is_not_retroactive`, `::test_config_change_during_in_flight_delivery_does_not_alter_frozen_policy`, `::test_retry_after_flag_enabled_does_not_create_retrospective_snapshot`; `tests/integration/test_migrations.py::test_migration_091_contextual_engine_core_contract`, `::test_migration_091_is_additive_over_v90` |
| AC-F1-03 Activación por aceptación | `::test_first_claim_freezes_snapshot_and_activates_on_acceptance`, `::test_late_acceptance_does_not_extend_event_anchored_expiry`, `::test_reconciled_verified_acceptance_activates_valid_and_invalidates_functional`, `::test_definitive_failed_attempt_wins_over_unknown_outcome_error_text` |
| AC-F1-04 Expiración half-open y tope | `::test_acceptance_anchored_expiry_and_half_open_boundaries`, `::test_confirmation_expiry_is_capped_by_starts_at` |
| AC-F1-05 No retroactividad / desactivación | `::test_retry_preserves_snapshot_and_config_change_is_not_retroactive`, `::test_deactivation_cancels_pending_contexts_and_preserves_active_ones`, `::test_unresolved_unknown_attempt_keeps_pending_context_regardless_of_error_text`, `::test_in_flight_sending_attempt_keeps_pending_context`, `::test_cancel_pending_is_atomic_under_concurrent_claim_race` |
| AC-F1-06 Recepción estable | `::test_inbound_receipt_instant_is_stored_and_duplicates_keep_the_original`; `tests/integration/test_contextual_resolver.py::test_receipt_within_window_is_admissible_even_when_processed_later`, `::test_received_before_activation_is_not_admitted_and_missing_receipt_is_fail_closed`, `::test_pending_event_anchored_context_rejects_receipt_before_anchor`, `::test_pending_event_anchored_context_rejects_receipt_at_or_after_expiry`, `::test_expired_state_context_uses_receipt_instant_without_revival`, `::test_expired_state_context_without_window_is_fail_closed` |
| AC-F1-07 Resolución I2-D10 / AC-27 | `tests/integration/test_contextual_resolver.py`: `test_explicit_quote_resolves_active_context_without_business_mutation`, `test_expired_reference_is_not_resolved_and_does_not_descend_to_other_context`, `test_expired_reference_never_substitutes_a_different_active_context`, `test_generic_text_ordinal_polar_and_button_without_identity_are_insufficient`, `test_unknown_reference_does_not_descend_to_active_context`, `test_option_selection_with_verifiable_quote_is_differentiated_and_resolved`, `test_ac27_independent_receipt_for_pending_event_anchored_context`, `test_pending_event_anchored_context_rejects_receipt_before_anchor`, `test_pending_event_anchored_context_rejects_receipt_at_or_after_expiry`, `test_ac27_pending_acceptance_anchored_context_without_acceptance_is_temporally_insufficient`, `test_multiple_active_contexts_with_reference_are_not_disambiguated_by_recency` |
| AC-F1-08 Conservadurismo E1 / HUMAN / flag | `::test_explicit_quote_resolves_active_context_without_business_mutation`, `::test_human_owned_conversation_logs_without_intervention`, `::test_process_turn_hook_flag_off_is_noop_and_flag_on_logs_each_burst_message`, `::test_process_turn_isolates_observer_flush_failure_and_commits`, `::test_process_turn_observer_failure_rolls_back_context_invalidation`, `::test_process_turn_observer_failure_preserves_earlier_outer_writes`, `::test_process_turn_observer_failure_isolated_in_human_conversation`, `::test_process_turn_observer_failure_isolated_on_human_strong_emergency`, `::test_human_conversation_strong_emergency_still_runs_conversation`, `::test_case_sourced_operation_creates_no_context_or_resolution`, `::test_process_turn_isolates_real_sql_error_reading_feature_flag`, `::test_process_turn_invalid_flag_config_is_fail_closed`; `tests/integration/test_contextual_contexts.py::test_flag_off_default_keeps_delivery_unchanged_and_writes_no_context` |
| AC-F1-09 Invalidación persistente | `tests/integration/test_contextual_contexts.py`: `test_persistent_invalidation_on_reschedule_even_if_schedule_returns`, `test_persistent_invalidation_on_archive_even_after_unarchive`, `test_arrived_invalidates_en_route_immediately_and_persistently`, `test_reopened_case_invalidates_review_context`, `test_review_context_detects_case_reopen_before_creation_anchored_to_completed_history`, `test_review_context_detects_case_reopen_before_creation_anchored_to_appointment`, `test_review_context_invalidates_on_appointment_history_after_creation`, `test_cancellation_context_invalidates_on_history_since_creation`, `test_cancellation_context_invalidates_on_cancel_reschedule_cancel_sequence`, `test_live_booking_context_invalidates_on_history_even_when_current_status_is_valid`, `test_permanent_failure_cancels_pending_context_but_unknown_outcome_does_not`; resolver `test_persistent_invalidation_is_applied_during_resolution` |
| AC-F1-10 Independencia de relojes | `tests/integration/test_contextual_contexts.py::test_contextual_expiry_is_independent_from_other_clocks_and_settings` |
| AC-F1-11 Trazabilidad e idempotencia | `tests/integration/test_contextual_resolver.py::test_explicit_quote_resolves_active_context_without_business_mutation`, `::test_observation_is_idempotent_per_message`, `::test_unknown_reference_is_reconciled_when_attempt_becomes_visible` |
| AC-F1-12 Matriz determinista sin plantillas nuevas | Conjunto anterior: pruebas deterministas con proveedor simulado; ninguna requiere botones/plantillas nuevas. |

Regresiones añadidas en la corrección nativa, agrupadas por slice:

- **S2 — persistencia/ciclo (`tests/integration/test_contextual_contexts.py`):**
  `test_review_context_detects_case_reopen_before_creation_anchored_to_completed_history`,
  `test_review_context_detects_case_reopen_before_creation_anchored_to_appointment`,
  `test_review_context_invalidates_on_appointment_history_after_creation`,
  `test_cancellation_context_invalidates_on_history_since_creation`,
  `test_cancellation_context_invalidates_on_cancel_reschedule_cancel_sequence`,
  `test_live_booking_context_invalidates_on_history_even_when_current_status_is_valid`,
  `test_unresolved_unknown_attempt_keeps_pending_context_regardless_of_error_text`,
  `test_in_flight_sending_attempt_keeps_pending_context`,
  `test_definitive_failed_attempt_wins_over_unknown_outcome_error_text`,
  `test_reconciled_verified_acceptance_activates_valid_and_invalidates_functional`,
  `test_cancel_pending_is_atomic_under_concurrent_claim_race`,
  `test_retry_after_flag_enabled_does_not_create_retrospective_snapshot`.
- **S3 — resolución/observación (`tests/integration/test_contextual_resolver.py`):**
  `test_pending_event_anchored_context_rejects_receipt_before_anchor`,
  `test_pending_event_anchored_context_rejects_receipt_at_or_after_expiry`,
  `test_expired_state_context_uses_receipt_instant_without_revival`,
  `test_expired_state_context_without_window_is_fail_closed`,
  `test_process_turn_isolates_observer_flush_failure_and_commits`,
  `test_process_turn_observer_failure_rolls_back_context_invalidation`,
  `test_process_turn_observer_failure_preserves_earlier_outer_writes`,
  `test_process_turn_observer_failure_isolated_in_human_conversation`,
  `test_process_turn_observer_failure_isolated_on_human_strong_emergency`,
  `test_human_conversation_strong_emergency_still_runs_conversation`,
  `test_case_sourced_operation_creates_no_context_or_resolution`.
- **S4 — verificación/cobertura:** `tests/integration/test_migrations.py::test_migration_091_contextual_engine_core_contract`,
  `::test_migration_091_is_additive_over_v90`; cobertura permanente del flag en
  `tests/integration/test_vigencias_service.py` (default/ausente, `True` booleano, valores no
  booleanos y error de lectura con warning).

## 9. Exclusiones de esta entrega

- Sin respuestas automáticas ni acciones comerciales contextuales (modo observación).
- Sin funcionalidades F2–F5 ni decisiones generales D2/D3/D4/D5/D8.
- Sin tocar el protocolo de emergencias ni el defecto independiente 7659.
- Sin UI administrativa (D8); API de settings y runbook cubren la operación.
