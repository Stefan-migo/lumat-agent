# Meta WhatsApp template contract — automations

The business-initiated templates this system sends through the automation recipe catalog, and the
exact contract each one must match in Meta. Written 2026-09-29 for the first three templates and
extended for the five renderers added in `odd/tasks/automatizaciones-templates.md` (S2/S3).

**Why it exists.** `emergency_alert` was sent without ever going through the template registry, so
S4 (the 24 h reminder) introduced a policy gate: a WhatsApp send that is business-initiated
requires a published `NotificationTemplateVersion` row with `approved = true`
(`app/services/templates.py:38-42`). S5 added two more sends. The code is complete and deployed;
what is missing is the Meta side. This document is that handoff.

**Two independent artefacts must agree.** Meta holds the *real* message text and its placeholders.
The panel holds a *registry row* used only as the policy gate and the operator-facing record. Both
are required for a send to succeed. Getting one right and the other wrong fails at delivery time,
not at publish time.

**Opt-in.** These sends only happen when the matching catalog recipe is installed in the panel; the
code ships the recipes, not an active schedule. At send time the operation's recipe is resolved from
its compiled rule (`AutomationExecution -> AutomationRule -> installation -> recipe`), and the
recipe's `template_event` selects the renderer. Deleting a hardcoded send path in favour of the
recipe is what makes the catalog the single source of truth for these messages.

## Hard constraints (each one breaks the send if violated)

| Constraint | Why |
| --- | --- |
| Language must be exactly **`es`** | `app/services/notify.py:53` — `TEMPLATE_LANGUAGE = "es"` is hardcoded into every `send_template` call. `es_CL` / `es_MX` / `en_US` all fail with a language mismatch. |
| Placeholder count and order must match the code | The body parameters are positional. A template with 2 placeholders receiving 3 parameters fails, and swapping the order silently sends the time where the date belongs. |
| No variable at the very start or end of the body | Meta rejects the template (`Variables can't be at the start or end of the template`): keep fixed text before the first `{{1}}` and after the last placeholder. |
| Category matches Meta | Use the real Meta category recorded in each table below (verified 2026-12-17 against the Graph API): `appointment_reminder_24h`, `appointment_cancellation`, `customer_maintenance` and the retired `appointment_rescheduled` are **MARKETING**; the rest are **UTILITY**. Category is Meta's billing/quality classification, not a send gate in our code. |
| Names must exist verbatim | The panel settings keys hold the Meta names. A rename is a settings change, not a code change — see the table below. |
| Same WABA as `META_PHONE_NUMBER_ID` | A template approved on another number or WABA is invisible to this sender. |

## Definitive matrix (verified against Meta on 2026-12-17)

The Graph API (`GET /{waba}/message_templates`) returned the 11 templates below plus
`hello_world` (`en_US`, a Meta default with no app consumer). All 11 are `APPROVED` and language
`es`. The panel «Plantillas» tab renders this same matrix from the local snapshot.

| Meta name | Category | Variables (positional order) | Consumer | Registry event | Renderer |
| --- | --- | --- | --- | --- | --- |
| `appointment_confirmation` | UTILITY | `{{1}}` fecha, `{{2}}` hora | recipe `appointment_confirmation` | `appointment.confirmation` | `_send_appointment_confirmation` |
| `appointment_cancellation` | MARKETING | `{{1}}` fecha, `{{2}}` hora | recipe `appointment_cancellation` (panel cancellations only) | `appointment.cancellation` | `_send_appointment_cancellation` |
| `appointment_no_show` | UTILITY | `{{1}}` nombre, `{{2}}` fecha, `{{3}}` hora | recipe `appointment_no_show` (team) | `appointment.no_show` | `_send_appointment_no_show` |
| `appointment_review_request` | UTILITY | `{{1}}` nombre, `{{2}}` fecha | recipe `appointment_review_request` | `appointment.review_request` | `_send_appointment_review_request` |
| `customer_maintenance` | MARKETING | `{{1}}` nombre | recipe `customer_maintenance` | `customer.maintenance` | `_send_customer_maintenance` |
| `appointment_reminder_24h` | MARKETING | `{{1}}` fecha, `{{2}}` hora | recipe `appointment_reminder` | `appointment.reminder.24h` | `_send_appointment_reminder` |
| `appointment_followup` | UTILITY | `{{1}}` nombre, `{{2}}` fecha, `{{3}}` hora | recipe `appointment_followup` (team) | `appointment.followup.completed` | `_send_appointment_followup` |
| `appointment_followup_no_show` | UTILITY | `{{1}}` nombre, `{{2}}` fecha, `{{3}}` hora | recipe `appointment_followup_no_show` (team) | `appointment.followup.no_show` | `_send_appointment_followup` |
| `en_route` | UTILITY | `{{1}}` nombre, `{{2}}` técnico, `{{3}}` fecha, `{{4}}` hora | `visit_actions` (outside recipes) | — | hardcoded `visit_actions` send |
| `arrived` | UTILITY | `{{1}}` nombre, `{{2}}` técnico, `{{3}}` fecha, `{{4}}` hora | `visit_actions` (outside recipes) | — | hardcoded `visit_actions` send |
| `appointment_rescheduled` | MARKETING | `{{1}}` fecha, `{{2}}` hora | retired recipe (template kept in Meta, no consumer) | — | — |
| `case_new_request` (to create in Meta) | UTILITY | `{{1}}` nombre, `{{2}}` teléfono | recipe `case_new_request` (team) | `case.new_request` | `_send_case_new_request` |
| `emergency_alert` (to create in Meta) | UTILITY | `{{1}}` nombre, `{{2}}` teléfono, `{{3}}` ubicación, `{{4}}` contexto | `notify.send_emergency_notification` (outside recipes) | — | hardcoded emergency send |

The binding catalog lives in `app/services/meta_templates.py` (`META_TEMPLATE_CATALOG`) and is the
code-side source for expected templates, consumers, parameter names and the panel status view.

## Template 1 — `appointment_reminder_24h` (customer-facing)

| Field | Value |
| --- | --- |
| Meta name | `appointment_reminder_24h` |
| Language | `es` |
| Category | Marketing |
| Body parameters | **2**, positional |
| `{{1}}` | visit local date, `dd/mm/YYYY` |
| `{{2}}` | visit local time, `HH:MM` |
| Registry event (panel row) | `appointment.reminder.24h` |
| Settings key | `notify.reminder_template_name` |
| Recipe (panel catalog) | `appointment_reminder` — opt-in; fired by the time-trigger scan `appointment.reminder_due` on booked visits inside the next 24 h |
| Renderer | `app/services/notifications.py` `_send_appointment_reminder`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **customer's** WhatsApp number. The email fallback mirrors this wording
(`app/services/notifications.py:51-52`), which is why the body below reuses it.

Body text (Spanish, as it must be entered in Meta):

```
Te recordamos tu visita de Lumat el {{1}} a las {{2}}.
```

## Template 2 — `appointment_followup` (team-facing, completed)

| Field | Value |
| --- | --- |
| Meta name | `appointment_followup` |
| Language | `es` |
| Category | Utility |
| Body parameters | **3**, positional |
| `{{1}}` | customer name |
| `{{2}}` | visit local date, `dd/mm/YYYY` |
| `{{3}}` | visit local time, `HH:MM` |
| Registry event (panel row) | `appointment.followup.completed` |
| Settings key | `notify.followup_template_name` |
| Recipe (panel catalog) | `appointment_followup` — opt-in; triggers on `appointment.completed`, delivered 24 h later (`delay_seconds = 86400`) |
| Renderer | `app/services/notifications.py` `_send_appointment_followup`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **team's** configured recipients (the installation's `recipient_whatsapps`, resolved
per installation; no global owner fallback), not the customer. The customer name is the first
parameter precisely because the operator has to know who to call back.

Body text:

```
La visita de {{1}} del {{2}} a las {{3}} quedo cerrada como completada. Contacta al cliente para hacer el seguimiento.
```

> Accents are safe in Meta template bodies; they are written without them above only because this
> file is otherwise ASCII. Enter them with accents in Meta.

## Template 3 — `appointment_followup_no_show`

| Field | Value |
| --- | --- |
| Meta name | `appointment_followup_no_show` |
| Language | `es` |
| Category | Utility |
| Body parameters | **3**, positional (same order as template 2) |
| Registry event (panel row) | `appointment.followup.no_show` |
| Settings key | `notify.followup_no_show_template_name` |
| Recipe (panel catalog) | `appointment_followup_no_show` — opt-in; triggers on `appointment.no_show`, delivered 24 h later (`delay_seconds = 86400`) |
| Renderer | `app/services/notifications.py` `_send_appointment_followup`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **team's** configured recipients.

Body text:

```
La visita de {{1}} del {{2}} a las {{3}} quedo marcada como no asistida. Contacta al cliente para reagendar.
```

## Template 4 — `appointment_confirmation` (customer-facing)

| Field | Value |
| --- | --- |
| Meta name | `appointment_confirmation` |
| Language | `es` |
| Category | Utility |
| Body parameters | **2**, positional |
| `{{1}}` | visit local date, `dd/mm/YYYY` |
| `{{2}}` | visit local time, `HH:MM` |
| Registry event (panel row) | `appointment.confirmation` |
| Settings key | `notify.confirmation_template_name` (default `appointment_confirmation`) |
| Recipe (panel catalog) | `appointment_confirmation` — opt-in; fires on `appointment.booked` when `origin=panel` |
| Renderer | `app/services/notifications.py` `_send_appointment_confirmation`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **customer's** WhatsApp number. Date and hour come from the appointment's
`local_start` (naive local `America/Santiago`).

## Template 5 — `appointment_cancellation` (customer-facing)

| Field | Value |
| --- | --- |
| Meta name | `appointment_cancellation` |
| Language | `es` |
| Category | Marketing |
| Body parameters | **2**, positional (same order as template 4) |
| `{{1}}` | visit local date, `dd/mm/YYYY` |
| `{{2}}` | visit local time, `HH:MM` |
| Registry event (panel row) | `appointment.cancellation` |
| Settings key | `notify.cancellation_template_name` (default `appointment_cancellation`) |
| Recipe (panel catalog) | `appointment_cancellation` — opt-in; fires on `appointment.cancelled` with condition `origin=panel` |
| Renderer | `app/services/notifications.py` `_send_appointment_cancellation`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **customer's** WhatsApp number. The recipe declares `conditions={"origin": "panel"}`:
visits cancelled from the panel (actor is not `assistant`) publish `origin=panel` and deliver this
template; a cancellation requested by the customer through the chatbot publishes `origin=assistant`,
the bot confirms it in-channel, and this recipe does not fire (no duplicate message).

## Template 6 — `appointment_no_show` (team-facing)

| Field | Value |
| --- | --- |
| Meta name | `appointment_no_show` |
| Language | `es` |
| Category | Utility |
| Body parameters | **3**, positional |
| `{{1}}` | customer name |
| `{{2}}` | visit local date, `dd/mm/YYYY` |
| `{{3}}` | visit local time, `HH:MM` |
| Registry event (panel row) | `appointment.no_show` |
| Settings key | `notify.no_show_template_name` (default `appointment_no_show`) |
| Recipe (panel catalog) | `appointment_no_show` — opt-in; fires on `appointment.no_show` |
| Renderer | `app/services/notifications.py` `_send_appointment_no_show`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **team's** configured recipients. The order is name, date, hour — exactly as in the
S1 matrix.

## Template 7 — `appointment_review_request` (customer-facing)

| Field | Value |
| --- | --- |
| Meta name | `appointment_review_request` |
| Language | `es` |
| Category | Utility |
| Body parameters | **2**, positional |
| `{{1}}` | customer name |
| `{{2}}` | visit local date, `dd/mm/YYYY` |
| Registry event (panel row) | `appointment.review_request` |
| Settings key | `notify.review_request_template_name` (default `appointment_review_request`) |
| Recipe (panel catalog) | `appointment_review_request` — opt-in; published by the time-trigger scan `appointment.review_due` (`days_after` after a completed visit) |
| Renderer | `app/services/notifications.py` `_send_appointment_review_request`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **customer's** WhatsApp number. There is **no time** parameter: order is name, date.

## Template 8 — `customer_maintenance` (customer-facing)

| Field | Value |
| --- | --- |
| Meta name | `customer_maintenance` |
| Language | `es` |
| Category | Marketing |
| Body parameters | **1**, positional |
| `{{1}}` | customer name |
| Registry event (panel row) | `customer.maintenance` |
| Settings key | `notify.maintenance_template_name` (default `customer_maintenance`) |
| Recipe (panel catalog) | `customer_maintenance` — opt-in; published by the time-trigger scan `customer.maintenance_due` (`months` after the last completed visit) |
| Renderer | `app/services/notifications.py` `_send_customer_maintenance`, registered in `_TEMPLATE_RENDERERS` |

Recipient: the **customer's** WhatsApp number. Only the customer name is sent.

## Template 9 — `case_new_request` (team-facing) — pending creation in Meta by the owner

| Field | Value |
| --- | --- |
| Meta name | `case_new_request` |
| Language | `es` |
| Category | Utility |
| Header | `Nueva solicitud de cliente` |
| Body parameters | **2**, positional |
| `{{1}}` | customer name |
| `{{2}}` | customer phone, `E.164` |
| Registry event (panel row) | `case.new_request` |
| Settings key | `notify.case_new_request_template_name` (default `case_new_request`) |
| Recipe (panel catalog) | `case_new_request` — opt-in; fires on `case.created`, team recipient |
| Renderer | `app/services/notifications.py` `_send_case_new_request`, registered in `_TEMPLATE_RENDERERS` under `case.new_request` |

Recipient: the **team's** configured recipients. Until the owner creates and Meta approves this
template, the send fails closed: `_require_approved_whatsapp_template` raises `TemplatePolicyError`
while the registry row is missing or unapproved, and there is no free-form fallback.

Body text (Spanish, as it must be entered in Meta):

```
Nueva solicitud de {{1}} ({{2}}) en Lumat. Revisala en el panel.
```

The body starts and ends with fixed text (Meta rejects variables at the start or end of the template).

## Template 10 — `emergency_alert` (owner/technician, outside the recipe catalog) — pending creation in Meta by the owner

| Field | Value |
| --- | --- |
| Meta name | `emergency_alert` (constant `EMERGENCY_TEMPLATE_NAME`) |
| Language | `es` |
| Category | Utility |
| Header | `Emergencia Lumat` |
| Body parameters | **4**, positional |
| `{{1}}` | customer name (fallback `sin nombre` when the ficha has no name) |
| `{{2}}` | customer phone, `E.164` |
| `{{3}}` | location from captured data, or `sin ubicación` |
| `{{4}}` | detected emergency context |
| Registry event (panel row) | — (sent directly by `notify.send_emergency_notification`, no registry gate today) |
| Settings key | — (constant `EMERGENCY_TEMPLATE_NAME`; recipients come from the global `emergencies` category, or an explicitly configured non-default legacy `notify.owner_whatsapp` / `notify.owner_email`) |
| Consumer | `app/services/notify.py` `send_emergency_notification` — emergency flow, outside the recipes; queues one independent operation per configured channel and recipient |
| Renderer | — (explicit 4 positional params `[name, phone, location, context]`, rendered by `notifications._send_emergency_whatsapp`) |

Recipients: the global `emergencies` category configured in the panel (Configuración → Integraciones →
Notificaciones), with WhatsApp and email configured independently. During the transition, an explicitly
configured, valid, non-default legacy `notify.owner_whatsapp` / `notify.owner_email` is also accepted.
`emergencias@lumat.cl` does not exist and is **never** an implicit or backup destination (S19). The
emergency flow still skips the local registry gate and queues one independent operation per channel and
recipient behind the response path; it does not invent an email fallback when only WhatsApp is
configured. Until the owner creates the template in Meta, the WhatsApp send fails at Meta while any
configured email recipients still receive their own operation; the panel status shows the template as
an expected missing template.

Body text (Spanish, four lines as they must be entered in Meta):

```
Emergencia detectada por el asistente Lumat.
Cliente: {{1}} ({{2}})
Ubicación: {{3}}
Contexto: {{4}}. Revisa el caso en el panel.
```

The body starts with fixed text and ends with the fixed sentence after `{{4}}` (Meta rejects
variables at the start or end of the template). If Meta rejects the line breaks, submit it as one
paragraph keeping the same fixed prefix and suffix.

## After Meta approves: publish the registry rows

The panel «Plantillas» tab can register an APPROVED Meta template locally in one click
(`POST /panel/api/meta-templates/{name}/register-local`), deriving `content` (with `{param}` names
from the binding catalog) and `required_variables`, and publishing it with `approved: true`. The
raw route below remains valid for manual/automation use.

`POST /panel/api/templates` (operator-authenticated; `app/panel/api/routes/calendar_templates.py:43`).
The registry row's `content` uses **our** `{name}` syntax and is **not** the WhatsApp text — the real
text lives only in Meta. The row exists as the policy gate and the panel record.

```http
POST /panel/api/templates
Content-Type: application/json

{"event": "appointment.reminder.24h", "channel": "whatsapp", "locale": "es",
 "content": "Te recordamos tu visita de Lumat el {date} a las {time}.",
 "required_variables": ["date", "time"], "approved": true, "smtp_allowed": true}
```

```http
POST /panel/api/templates
Content-Type: application/json

{"event": "appointment.followup.completed", "channel": "whatsapp", "locale": "es",
 "content": "La visita de {customer_name} del {date} a las {time} quedo cerrada como completada.",
 "required_variables": ["customer_name", "date", "time"], "approved": true, "smtp_allowed": true}
```

```http
POST /panel/api/templates
Content-Type: application/json

{"event": "appointment.followup.no_show", "channel": "whatsapp", "locale": "es",
 "content": "La visita de {customer_name} del {date} a las {time} quedo marcada como no asistida.",
 "required_variables": ["customer_name", "date", "time"], "approved": true, "smtp_allowed": true}
```

**Do not publish these with `approved: true` before Meta approves the templates.** That flag mirrors
Meta's real approval; publishing it early makes the code attempt sends Meta will reject, turning a
clear "not configured yet" into a confusing delivery failure.

## Settings keys (only needed if a template is created under a different name)

| Key | Default |
| --- | --- |
| `notify.reminder_template_name` | `appointment_reminder_24h` |
| `notify.followup_template_name` | `appointment_followup` |
| `notify.followup_no_show_template_name` | `appointment_followup_no_show` |
| `notify.confirmation_template_name` | `appointment_confirmation` |
| `notify.cancellation_template_name` | `appointment_cancellation` |
| `notify.no_show_template_name` | `appointment_no_show` |
| `notify.review_request_template_name` | `appointment_review_request` |
| `notify.maintenance_template_name` | `customer_maintenance` |
| `notify.case_new_request_template_name` | `case_new_request` |

## Template status in the panel (read-only Graph API sync)

Meta metadata is stored locally in the `meta_templates` snapshot table (migration
`084_meta_templates.sql`): name, language, category, status, Meta id, `rejected_reason`, header,
body, `variable_count` and `last_synced_at`. It is a re-constructible cache: a sync upserts what the
Graph API returns and deletes rows absent from Meta; `NotificationTemplateVersion` remains the
separate local policy registry.

Configuration is env-only (`app/config.py`): `META_WABA_ID` and `META_TEMPLATES_ACCESS_TOKEN`
(read-only system-user token with `whatsapp_business_management`; never committed, never pasted in
chat). `infra/docker-compose.yml` forwards both names to the `api` service as optional, so a value
only in `infra/.env` reaches the container. Without them the panel shows a clear 503 detail
instead of failing silently.

Admin endpoints (`require_admin_json`):

- `GET /panel/api/meta-templates` — merged view: every expected binding (missing ones flagged), any
extra Meta templates (e.g. `hello_world`), variables, consumer, renderer and local registry status.
- `POST /panel/api/meta-templates/sync` — read-only `GET /{waba}/message_templates`, refreshes the
snapshot, audits `meta_templates.synced`; 503 with a clear message on missing credentials or Meta
failure (token never included).
- `POST /panel/api/meta-templates/{name}/register-local` — publishes the local
`NotificationTemplateVersion` row only when the snapshot status is `APPROVED`; idempotent when an
approved row already exists.

The Automatizaciones page has a «Plantillas» tab for this view (no `curl` or SQL needed), with
«Actualizar estado» and per-row «Registrar local» actions.

## Verification once everything is in place

The dispatch path only fails visibly in the operation's audit trail, so verify it end to end rather
than assuming: close one visit as `completed` in the panel, confirm the follow-up operation exists
and is due 24 h later, then either wait for the five-minute sweep cron or read
`/home/deploy/lumat-sweep.log` on the VPS. A send that reaches Meta marks the operation `sent`; a
failure leaves it retryable with backoff and, once attempts are exhausted, marks it
`permanently_failed` with the standard `notification.exhausted` audit entry and admin panel notice.

A missing or unapproved registry row, or a missing renderer, raises `TemplatePolicyError` with no
free-form WhatsApp fallback. Follow-up sends have no email fallback: there is no
`notification.followup_email_fallback` audit action and no redirect to an owner/team address. The
only template path with an email fallback is the 24 h reminder (`notification.reminder_email_fallback`).
