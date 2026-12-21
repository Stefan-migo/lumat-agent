# Acta E2E local — Automatizaciones F0–F6

- **Fecha**: 2026-12-18
- **Base**: `f80480297` (tip de `odd/automatizaciones-f6`; árbol idéntico a `40542b616`, merge de la PR #989; worktree `../lumat-agent-odd-automatizaciones-f7`, rama `odd/automatizaciones-f7`)
- **Test durable**: `tests/integration/test_acceptance_automatizaciones_e2e.py`
- **Alcance**: S2 de `odd/tasks/automatizaciones-f7.md` (flujo real local con salidas externas mockeadas; sin envíos reales y sin tocar producción).

## Entorno

- PostgreSQL de test, base aislada `lumat_automatizaciones_f7`.
- Entorno cargado con:

```bash
eval "$(PYTHON=/home/stefan/repos/lumat-agent/.venv/bin/python /home/stefan/repos/lumat-agent/infra/test-db.sh env)"
export DATABASE_URL="${DATABASE_URL%/*}/lumat_automatizaciones_f7" TEST_ADMIN_DB_URL="${TEST_ADMIN_DB_URL%/*}/lumat_automatizaciones_f7" FASTEMBED_CACHE_PATH=/home/stefan/.cache/lumat-fastembed
```

- Proveedores externos mockeados (cero llamadas reales):
  - **DeepSeek**: fixture `mock_openai_chat` (respx sobre `https://api.deepseek.com`).
  - **Embeddings**: fixture autouse `fake_embedder` (sin descarga de modelo).
  - **Meta Graph**: fixture `mock_meta_send` (respx sobre `https://graph.facebook.com`) con handler propio que registra cada request y devuelve `wamid.e2e.<tipo>.<n>` distinto; el `GET` de sync de plantillas también se mockea con respx.
  - **SMTP**: no aplica al flujo ejercitado (WhatsApp texto/plantilla); no se invoca ningún envío de correo real.
- Sin `sleep`: el envejecimiento de mensajes se hace fijando `created_at` en la base (25 h atrás).

## Graph Check (solo lectura, en el worktree)

Consultas `graphify query` / `graphify path` ejecutadas antes de editar:

- `graphify query "automation notification pipeline webhook worker sweep"` — nodos/aristas consultados: `worker.py`, `sweep.py`, `app/webhook/ingest.py`, `app/services/notifications.py`, `evaluate_event()`, `evaluate_time_triggers()`, `run_conversation()`, `get_or_create_customer()`, `get_or_create_conversation()`, `post_message()`, `DomainEvent`, `NotificationOperation`, `Conversation`, `Message`.
- `graphify query "sweep_due_operations process_operation notification_operation NotificationAttempt"` — `sweep_due_operations()`, `process_operation()`, `NotificationOperation`, `NotificationAttempt`, `record_audit()`, `session_scope()`, `notify.py`, `services/notifications.py`.
- `graphify query "automation_installations install recipe case_new_request meta_templates register_local_template"` — `install()`, `automation_installations.py`, `recipes.py`, `get_recipe()`, `automation_recipes.py` (rutas de panel), `AutomationInstallation`, `AutomationRule`, `AutomationExecution`, `record_audit()`.
- `graphify query "run_conversation _reset_inactive_flow inactivity_reset send_operator_template reply_window"` — `run_conversation()`, `Conversation`, `Customer`, `Message`, `chat/graph.py`, `ingest.py`, `.from_db()`, `test_api_conversations.py`.
- `graphify path "run_cycle()" "evaluate_event()"` → 2 hops: `run_cycle() --calls--> handle_event() --calls--> evaluate_event()`.
- `graphify path "sweep_due_operations()" "process_operation()"` → 1 hop directo.
- Intentos por ruta de archivo (`automation_recipes.py`→`notifications.py`, `sweep.py`→`notifications.py`) no dieron camino dirigido por ambigüedad del matcher de archivo; la relación se verificó por las consultas de símbolos anteriores.

## Pasos cubiertos y asserts observados

### Test 1 — `test_automation_delivery_e2e_f0_to_f5` (F0–F5)

1. **Panel admin (F1/F2/F5)** — `make_user` + `POST /panel/api/login` admin (`200`).
   - `POST /panel/api/automation-installations` con `case_new_request`, `channel=whatsapp`, `recipient_whatsapps=["+56911111111"]` → `201`, instalación inicialmente `enabled=false`.
   - `POST /panel/api/automation-installations/{id}/enable` → `200`, `enabled=true`.
2. **Plantilla Meta mockeada (F3)** — `GET` de `meta_templates.templates_url("waba-e2e")` mockeado con `case_new_request APPROVED` (cuerpo `Solicitud {{1}} {{2}}`), `get_settings` de `meta_templates` apunta a `waba-e2e`/`token-e2e`.
   - `POST /panel/api/meta-templates/sync` → `200`, entrada `case_new_request` con `missing=false` y `status=APPROVED`; audit `meta_templates.synced` persistido.
   - `POST /panel/api/meta-templates/case_new_request/register-local` → `200`, `event=case.new_request`, `approved=true`, `content="Solicitud {nombre} {telefono}"`, `required_variables=["nombre","telefono"]`; fila `NotificationTemplateVersion` aprobada en DB.
3. **Disparo real (F2)** — webhook WhatsApp firmado `post_message(..., "hola, tengo un calefont que no calienta", sender="56977770001")` → `200`; crea `Customer(+56977770001)`, conversación y `DomainEvent case.created`.
4. **Worker real (F0/F2)** — `app.ops.worker.run_cycle(owner="e2e-f7")` procesa ≥1 evento; `DomainEvent case.created` queda `completed` y se persiste **una** `NotificationOperation` `pending`, `recipient="+56911111111"`, `channel="whatsapp"`, `source_entity="case"`, `source_id` del caso, `content` de la receta `case_new_request`.
5. **Sweep real con Meta mockeado (F0/F2)** — `app.ops.sweep.run(limit=10)` devuelve `1`.
   - Operación: `status="sent"`, `attempts=1`, `delivered_at` no nulo, `error=None`.
   - Intento: `status="sent"`, `external_id == wamid` devuelto por el mock (`meta_calls[-1].wamid`).
   - Audit `notification.operation_sent` con `entity_id` de la operación.
   - Request Meta observado: `type="template"`, `to="+56911111111"`, `template.name="case_new_request"`, parámetros `["<nombre>", "+56977770001"]` (el nombre resultó `null` porque el cliente creado por webhook no tenía nombre capturado; ver «Observaciones»).
6. **Callback de estado firmado (F4)** — `POST /webhook/whatsapp` con `statuses=[{id: wamid, status: "delivered", timestamp: "1723000060"}]` y `X-Hub-Signature-256` válido → `200`.
   - `NotificationAttempt.provider_status="delivered"`, `provider_status_at` = epoch `1723000060` UTC.
   - `NotificationOperation.provider_status="delivered"`, `provider_error=None`, `provider_status_at` igual; `operation.status` sigue `"sent"` y `attempt.status` sigue `"sent"`.
   - Audit `notification.provider_status` con `entity_id` de la operación y `after` incluyendo `status="delivered"`, `attempt_id`, `wamid`.
7. **Panel `GET /panel/api/notification-operations` (F5)** — `200`; la fila de la operación expone `status="sent"`, `attempts=1`, `provider_status="delivered"`, `provider_error=None`, `provider_status_at`, `source_entity="case"`, `source_id` del caso, y `attempts_log` con 1 intento (`attempt_number=1`, `status="sent"`, `external_id=wamid`, `provider_status="delivered"`).
8. **Envío de prueba admin mockeado (F5)** — `POST /panel/api/notification-operations/test` (`channel=whatsapp`, `recipient="+56 9 5555 0000"`, `message=" Prueba E2E "`) → `200`, `ok=true`.
   - Operación devuelta: `source_entity="test"`, `channel="whatsapp"`, `recipient="+56955550000"`, `content="Prueba E2E"`, `status="sent"`, `attempts=1`, `attempts_log[0].status="sent"`, `attempts_log[0].external_id` = wamid del mock.
   - Request Meta observado `type="text"`, `to="+56955550000"`, `text.body="Prueba E2E"`.
   - Auditorías `notification.test_send_requested` y `notification.operation_sent` persistidas para la operación.

### Test 2 — `test_operator_and_chat_continuity_e2e_f6` (F6a/F6b)

1. **F6a — conversación `human` fuera de ventana** — webhook firmado crea cliente/conversación; `POST /panel/api/conversations/{id}/state` (`state=human`, `expected_version=0`) → `200`, `state="human"`, `responsible_id` del operador. Se envejece el último inbound a 25 h atrás y `GET /panel/api/conversations/{id}` confirma `reply_window_open=false`.
2. **F6a — plantilla aprobada del operador** — `templates.publish` publica `appointment.confirmation` aprobada; `GET /panel/api/conversations/{id}/templates` la lista. `POST /panel/api/conversations/{id}/messages/template` → `200`, `ok=true`, texto renderizado `"Hola, tu visita es el 28/12/2026 a las 10:00."`, `delivery_status="sent"`.
   - Fila `Message` outbound con `wamid` = `wamid` del request Meta mockeado (`type=template`, `template.name=appointment_confirmation`, params `["28/12/2026","10:00"]`), `author_id` del operador, `request_id="e2e-f6a-template-1"`.
   - Auditorías `message.send_requested` y `message.delivery_sent` (actor `e2e-oper`, `after.wamid` y `after.cause="template"`).
   - La ventana sigue cerrada tras la plantilla (`reply_window_open=false`) y el estado sigue `human`.
3. **F6a — inbound reabre ventana y texto libre** — webhook firmado posterior `post_message(..., "gracias, confirmo")` → `200`; `GET /panel/api/conversations/{id}` devuelve `reply_window_open=true`. `POST /panel/api/conversations/{id}/messages` (`text="Perfecto, te esperamos."`) → `200`, `delivery_status="sent"`, `Message` con `wamid` del mock (`type=text`, `to="+56911110001"`, `text="Perfecto, te esperamos."`) y audit `message.delivery_sent` persistido.
4. **F6b — inactividad ≥24 h reinicia flujo del bot** — conversación `bot` con `captured_data` (nombre, falla, equipo, comuna, `_skipped`, `_pending`), `turn_count=3`, `Customer.name="Ana Pérez"`, mensajes históricos y `Memory` de cliente; se envejece la actividad previa a 25 h y llega un webhook firmado nuevo.
   - `ConversationEvent event="inactivity_reset"` con causa conteniendo `"inactivity"`.
   - `turn_count=1` (reset + primer turno respondido), `captured_data` conserva los datos y elimina `_pending`.
   - `Customer` conserva nombre y teléfono; todos los `Message.id` históricos siguen presentes; `Memory` de cliente se conserva; se persiste respuesta outbound posterior al inbound nuevo (envío Meta mockeado).
5. **F6b/S4 — hilo cerrado crea conversación vinculada** — conversación `closed` con resumen e historial; webhook firmado nuevo abre una conversación nueva `bot` con `previous_conversation_id` = id cerrado; la fila cerrada mantiene `state="closed"`, `summary` y el mensaje histórico intactos.

## Ejecución y salida real

Comando pedido (gate, solo este archivo):

```bash
.venv/bin/python -m pytest tests/integration/test_acceptance_automatizaciones_e2e.py -q
```

Salida real (exit code `0`):

```text
..                                                                       [100%]
```

El proyecto ya define `addopts = "-q"` en `pyproject.toml`, por lo que el `-q` adicional suprime el resumen. Para capturar conteo/duración/warnings se ejecutó además, sobre el mismo archivo:

```bash
.venv/bin/python -m pytest tests/integration/test_acceptance_automatizaciones_e2e.py -o addopts= -q
```

Salida real (exit code `0`, 0 warnings):

```text
..                                                                       [100%]
2 passed in 21.42s
```

## Límites y observaciones

- **Todo proveedor externo está mockeado**: DeepSeek (`mock_openai_chat`), embeddings (`fake_embedder`) y Meta Graph (`mock_meta_send`/respx con wamids sintéticos `wamid.e2e.*`). No hubo ningún envío real a Meta, DeepSeek ni SMTP. Esto valida cableado, persistencia, estados, callbacks y panel en local; **no** valida la API real de Meta ni la entrega real al teléfono.
- **SMTP/email**: el flujo E2E de este archivo recorre WhatsApp; el canal email y SMTP no se ejercitan aquí (cubiertos por suites específicas con mock de SMTP).
- **F0 (observabilidad)**: el E2E ejecuta los entrypoints reales `worker.run_cycle` y `sweep.run`; los heartbeats/alertas de `main()` y crons se cubren en `tests/integration/test_ops_health.py` y no se repiten aquí.
- **F5 frontend**: se valida la API admin de operaciones y envío de prueba; la UI de la tab `Envíos` no se navega en este test Python (cubierta por la suite frontend).
- **Observación de datos**: al crear el cliente por webhook sin nombre capturado, el envío de plantilla `case_new_request` mandó como primer parámetro `null` (nombre del cliente) en el body Meta mockeado. El test afirma el payload real observado; **resuelto en el follow-up previo al pase**: los renderers de plantilla usan el fallback `sin nombre` (`app/services/notify.py::customer_display_name`) y el test afirma `["sin nombre", "+56977770001"]`.
- `tests/integration/README.md` no existe en el worktree, por lo que no se modificó trazabilidad alguna allí.

## Actualización F8 (2026-12-20)

- **Base y worktree**: F8 `odd/automatizaciones-f8` en `../lumat-agent-odd-automatizaciones-f8`, desde `origin/main` `9ce529de9`; el acta anterior se conserva como evidencia histórica de la corrida F7 sobre `f80480297`.
- **Allowlist de envío de prueba (F2 S19, F8 T1/T2)**: el test E2E ahora configura `PUT /panel/api/notification-operations/authorized-recipients` (admin) con el destinatario `+56 9 5555 0000` normalizado a `+56955550000` antes de `POST /panel/api/notification-operations/test`; sin allowlist el endpoint bloquea con 422 por diseño. La UI del panel ofrece desplegable filtrado por canal y gestión admin de la lista (`web/DESIGN_SYSTEM.md` y `docs/ops.md` §2.8.7 actualizados).
- **Observación histórica del `null`**: se conserva el registro original de la corrida F7; el fallback `customer_display_name` → `"sin nombre"` ya fue resuelto por #992 (`238eea58f`) y el test E2E afirma `["sin nombre", "+56977770001"]`. El compose actual reenvía `META_WABA_ID` y `META_TEMPLATES_ACCESS_TOKEN` opcionales (`infra/docker-compose.yml:99-105`), por lo que el hueco anotado en §2.8.10 quedó cerrado.
- **Re-ejecución F8 (2026-12-20)**: `DATABASE_URL=... TEST_ADMIN_DB_URL=... FASTEMBED_CACHE_PATH=... .venv/bin/python -m pytest tests/integration/test_acceptance_automatizaciones_e2e.py -o addopts='' -q` → `2 passed in 32.97s` (exit 0), con todos los proveedores externos mockeados y sin envíos reales; los probes F7 + E2E habían dado `6 passed` en la verificación previa. **Re-ejecución post-merge `900a6d150` / fix R2 `77bd5f213`**: `pytest tests/integration/test_acceptance_automatizaciones_e2e.py tests/functional/test_f7_verifier_probes.py -o addopts='' -q` → `6 passed in 34.58s` (2 E2E + 4 probes), exit 0. La corrida completa final y la verificación independiente se registran en `odd/tasks/automatizaciones-f8.md` L5–L7.
- **Re-ejecución F8 con advisories R2-001/R2-002/R3-001 resueltos (2026-12-20)**: `pytest tests/integration/test_acceptance_automatizaciones_e2e.py tests/functional/test_f7_verifier_probes.py -o addopts='' -q` → `6 passed in 33.60s` (2 E2E + 4 probes F7, proveedores externos mockeados, sin envíos reales), exit 0; sin cambios en el flujo E2E.
- **Re-ejecución continuación F8 (2026-12-20, tras F2.1/F2.3/docs)**: `pytest tests/integration/test_acceptance_automatizaciones_e2e.py tests/functional/test_f7_verifier_probes.py -o addopts='' -q` → `6 passed in 34.72s` (2 E2E + 4 probes F7, proveedores externos mockeados, sin envíos reales), exit 0; sin cambios en el flujo E2E.
