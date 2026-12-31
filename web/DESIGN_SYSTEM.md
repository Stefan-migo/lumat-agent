# Lumat Panel Design System

Status: definitive product direction; implementation evolves through scoped SDD changes.

This document defines how Lumat should look, read, and behave across the current FastAPI/Jinja panel and the React/Storybook panel. It is grounded in the real product, the supplied Lumat logo, the shipped token system, and the admin/operator workflows already represented in code.

## Quick implementation path

1. Start from the relevant OpenSpec behavior and the current page/story contract.
2. Reuse `tokens.css` and existing primitives; add only approved semantic or brand tokens with a real consumer.
3. Design the complete operational state model, including permissions and recovery.
4. Implement user-facing copy in neutral Chilean Spanish.
5. Verify the rendered result in Storybook at representative widths, with keyboard input, zoom/reflow, and relevant failure states.

## Direction at a glance

| Topic | Decision |
|---|---|
| Design mode | Calm service control room; operational workspace plus dense dashboard patterns |
| Grammar scope | Agent-app appearance across the whole panel; control-room physiology inside dense content primitives (tables, KPIs, badges) |
| Primary authority | Deep forest chrome; `--primary-*` remains the existing action/brand scale |
| Brand expression | Cyan for information, lime for recognition/selection, graphite for grounding |
| Typography | Inter UI font, composed through additive `--font-ui` |
| Shape | Flat cards with fill and hairline separation, approximately 10px card and 14px dialog radii, and the existing 4px spacing scale |
| Theme | Light system with dark shell chrome; no dark mode |
| Language | Neutral Chilean Spanish in the UI; English in code and technical artifacts |
| Verification | WCAG 2.2 AA, complete states, Storybook, responsive and keyboard checks |

## Authority and ownership

Use this order when sources disagree:

1. OpenSpec requirements define product behavior and acceptance scenarios.
2. `web/src/tokens/tokens.css` is the executable source of token values.
3. This document defines visual direction, semantic roles, component behavior, and migration rules.
4. Storybook demonstrates approved components, pages, variants, and states.
5. The Jinja panel remains a production reference until each route is migrated.

Do not duplicate token values in component or story code. Proposed tokens in this document become executable only when added to `tokens.css` through an approved SDD change.

## Rule classes and authority

This system distinguishes three classes of rules. They do not carry identical
normative force:

- **Restrictive — product scope and capability.** These rules belong to the
  product change that introduces a surface, not to this design system. Product
  proposals own decisions such as whether a route is read-only, which actions a
  workflow exposes, and whether dark mode is in that change.
- **Security — harm prevention.** WCAG 2.2 AA contrast pairs, keyboard and
  focus operation, role permissions, login existence safety, destructive
  confirmation, and colour-never-alone remain non-negotiable.
- **Basic — identity, consistency, and governance.** The token source, semantic
  roles, typography, spacing and shape vocabulary, primitive contracts,
  localization, and Storybook verification define the shared product identity.

Product changes may add scope and capability constraints in their own OpenSpec
requirements. This document governs the visual and interaction foundation, not
those temporary product decisions.

## Product context

Lumat is an AI-assisted service operation for a Chilean plumbing and heating company. The panel is not a generic AI dashboard and not a marketing surface. It helps a small operational team:

- monitor WhatsApp demand;
- identify emergencies and conversations requiring human attention;
- inspect customer history and service cases;
- take over and respond within Meta's 24-hour window;
- maintain the agent knowledge base;
- control scope, emergency rules, tone, and spend limits.

### Users

| Role | Primary jobs | Access character |
|---|---|---|
| `operador` | Monitor customers, conversations, and cases; acknowledge or update operational work | Task-focused, bounded |
| `admin` | All operator work plus knowledge-base and global-settings management | Broader, higher risk |

Role restrictions must be visible through available navigation and actions. Do not render a disabled admin control to operators when the action is categorically unavailable; omit it and preserve a predictable layout.

## Design direction

### Visual thesis

The final panel direction uses a sage canvas and light sage surfaces with deep
forest shell chrome. Keep the established `--primary-*` action/brand scale
unchanged; use the named chrome, lime, teal, and text roles for their distinct
semantic jobs. Resolved surfaces must never be pure white. Cards are flat,
separated by fill and a decorative hairline rather than material shadow.

Read surfaces (assistant, detail, forms, login, empty/error states, and dialogs)
use ChatGPT's rhythm. Scan surfaces (tables, KPI rows, and queues) use the same
typography, radii, neutrality, flat depth, and quiet hover language without
extra vertical air. Density comes from hierarchy, not padding.

### Interaction thesis

Every core flow follows the same sequence:

1. Scan the current state.
2. Identify the exception or next action.
3. Drill into the relevant customer, conversation, case, document, or setting.
4. Act with explicit labels and visible constraints.
5. Confirm success or provide a recoverable failure path.

Motion and decoration never compete with this sequence.

### Grammar scope — two axes

The agent-app appearance applies to the whole panel; dense content keeps
control-room physiology. Both axes are binding, and neither may be traded for the
other.

- **Appearance axis — every surface.** Shell chrome, page regions, visual
  hierarchy, disclosure, status presentation, and interaction affordances follow
  one grammar across the panel. A dense page must read as the same product as the
  assistant, not as a separate legacy tool. No surface is left on browser-default
  control styling.
- **Physiology axis — dense content.** `DataTable`, KPI, `Badge`, filter, and
  state primitives remain the data-presentation layer for operational pages.
  Conversation-specific components — bubbles, composer shell, thread rail,
  inspector — are never imposed on dense pages.

This restates the direction decided on 2026-09-04 ("appearance of agent app,
physiology of control room") and corrects a drift introduced by the
`panel-ai-agent-grammar` delta, which had restricted the appearance axis to
conversation surfaces. The governing requirement is `DS-GRAMMAR-1`.

### Interaction policy

Use native mechanics by default:

- Native Popover API for popovers and tooltips; CSS anchor positioning enhances placement when supported.
- Native input + listbox semantics for comboboxes.

Radix is approved for `@radix-ui/react-dropdown-menu`, Dialog, Popover, Tabs,
Tooltip, and Select where it supplies behaviour and ARIA only. Radix is
headless and provides no visual styling; tokenized primitives keep the visual
contract. Keep platform-first mechanics where the platform still owns the
behaviour: native Popover API, CSS anchor positioning, native `<dialog>` where
used, and native input plus listbox semantics for comboboxes.

The dependency rule remains: add no dependency unless the approved requirement
cannot be met with the existing stack or platform.

The browser target is Safari 26+, Chrome 125+, and Firefox 147+ on current operating systems, including iPhone 12+ hardware running current iOS. An iPhone 12 on iOS 18 is below target and does not provide anchor positioning. The Popover API alone remains usable on Safari 17+.

Anchor positioning is progressive enhancement, guarded by `@supports (anchor-name: --popover-trigger)`. Without support, popover and tooltip content stays explicitly positioned with `position: absolute` inside the trigger’s containing block (`.popover` or `.tooltip`). This fallback retains native Popover API dismissal and focus behavior; it is not a silent polyfill.

### Product principles

1. **Operational clarity over spectacle.** Dense tables, status, and actions must remain easy to scan.
2. **Exceptions before decoration.** Emergencies, human handoffs, closed reply windows, and cost limits receive the strongest hierarchy.
3. **Brand through roles, not saturation.** Forest, cyan, lime, and graphite have defined jobs; they do not flood every surface.
4. **One vocabulary.** The interface is Spanish for the Chilean operation; implementation identifiers remain English.
5. **Complete states are part of the design.** Loading, empty, stale, disabled, error, success, and permission states are first-class.
6. **Existing system first.** Reuse shipped tokens and primitives before creating anything new.

## Brand translation

The supplied logo contains five stable visual primitives. Values were extracted from the raster and should be confirmed against a future vector master before brand production work.

| Primitive | Raster reference | Intended role |
|---|---:|---|
| Lime | `#ABC333` | Recognition, selected rails, controlled highlights, one chart series |
| Cyan | `#3D93AF` | Information, secondary data series, diagrams, non-text graphical accents |
| Aqua | `#8BCCD5` | Soft informational surfaces and supporting geometry |
| Forest | `#576F31` | Secondary brand expression and editorial brand moments |
| Graphite | `#656665` | Wordmark neutral and supporting brand material |

The vertical, faceted logo mark suggests infrastructure, water, heating equipment, built environments, and reliable upward movement. Translate that geometry through aligned columns, compact leading-edge rails, clear dividers, and restrained radii. Do not turn it into generic “AI growth” decoration.

### Logo use

- Use the full lockup on login and other explicit brand-entry surfaces.
- Use a compact mark or small lockup in the application shell.
- Keep clear space of at least one mark-facet width around the lockup.
- Never recolor individual facets with semantic status colors.
- Use the committed `web/public/brand/lumat-logo.png` horizontal lockup and
  `web/public/brand/lumat-mark.png` compact mark as-is. This change does not
  produce or require a replacement asset.
- Avoid robots, glowing brains, circuit-board backgrounds, and stock “AI” imagery.

## Color system

### Final canonical panel roles

| Role family | Token values |
|---|---|
| Chrome | `--chrome-950: #012f1d`, `--chrome-900: #073d2b`, `--chrome-active: #012214` |
| Surfaces | `--bg: #dbe1d6`, `--header-bg: #dee4db`, `--surface: #e8ebe4`, `--border: #d5dad1` |
| Lime | `--lime-500: #c6d529`, `--lime-600: #d3e41d`, `--lime-700: #a2c312` |
| Teal | `--teal-500: #52babb`, `--teal-400: #6adbdf` |
| Text | `--text: #111a2e`, `--text-muted: #5a6469`, `--text-on-dark: #e9f0e9`, `--text-on-dark-2: #88a599` |
| Warning | `--warning: #8f5406` |

`--corp-*` remains an indirection layer to canonical roles, never duplicate
raw values. `--primary-50..900` keeps its existing values and action/brand
semantics. Canonical, aliased, and derived surfaces (including retained
`color-mix()` values) resolve away from pure white; unsupported surface
expressions fail the token guard closed.

Measured WCAG 2.x sRGB pairs: `--text` on `--bg`/`--surface`/`--header-bg` is
13.01:1 / 14.40:1 / 13.40:1; `--text-muted` is 4.55:1 / 5.04:1 / 4.69:1;
`--text-on-dark` on `--chrome-950`/`--chrome-900`/`--chrome-active` is
12.70:1 / 10.58:1 / 14.60:1; `--text-on-dark-2` is 5.53:1 / 4.61:1 / 6.36:1;
`--warning` on `--bg`/`--surface`/`--warning-bg` is 4.58:1 / 5.07:1 / 5.48:1.
`--teal-500` and `--teal-400` on `--chrome-950` are 6.38:1 and 8.99:1 as
labels; `--lime-500` there is 9.08:1 as a non-text active bar. Token
measurements do not certify unmeasured rendered component combinations.

Decorative dispositions: per the 2026-10-09 product decision, control
boundaries now use `--border`; `--border-strong` is retained only for decorative
emphasis such as disabled fills and status dots. The accepted trade-off is that
`--border` is 1.18:1 on `--surface`, below the 3:1 non-text guidance for control
boundaries. `--lime-700` is a decorative title accent rule; semantic status
badge borders are decorative reinforcement, never the only status channel.

### Shipped operational foundation

The primary scale and semantic status pairs in `tokens.css` remain the baseline. In particular:

| Role | Token | Current value | Rule |
|---|---|---:|---|
| Primary action / deep navigation | `--primary-800` | `#143C2C` | White text; measured 12.26:1 |
| Primary hover / accessible link | `--primary-700` | `#256F51` | Use for normal-size links on light surfaces; measured 6.05:1 |
| Canvas | `--bg` | `#dbe1d6` | Default page background |
| Surface | `--surface` | `#e8ebe4` | Cards, tables, controls, dialogs; never pure white |
| Text | `--text` | `#111a2e` | Default readable text |
| Muted text | `--text-muted` | `#5a6469` | Supporting text, measured ≥4.5:1 on canvas/header/surface |
| Success | `--success` | `#1B5E20` | Confirmed success or healthy completion |
| Warning | `--warning` | `#8f5406` | Attention, handoff, approaching limits; measured on named light surfaces |
| Danger | `--danger` | `#B71C1C` | Emergency, destructive action, fatal failure |

Measure normal-size links against their actual light surface; do not infer compliance from the `--primary-*` name or palette membership.

### Brand token additions

Add these primitives to `tokens.css` only when the first approved consumer lands:

```css
--brand-lime: #abc333;
--brand-cyan: #3d93af;
--brand-aqua: #8bccd5;
--brand-forest: #576f31;
--brand-graphite: #656665;
--info: #14788f;
```

Their semantic use is constrained:

- `--brand-lime` is not body text, a focus indicator, or a white-text button background. It measures 1.98:1 on white.
- Lime may use `--text` or `--primary-800` on top; those combinations measure 7.93:1 and 6.18:1 respectively.
- `--brand-cyan` is suitable for large text and non-text UI graphics on white, but not normal-size body text.
- `--info` is the accessible cyan-derived text role on white, measured at 5.11:1.
- `--brand-aqua` is a background or graphical color. `--text` on aqua measures 8.76:1.
- Brand colors never replace danger, warning, or success semantics.

### Color hierarchy

Use color in this order:

1. Neutral structure and readable text.
2. Deep forest for the primary action and persistent navigation authority.
3. Semantic colors for state and risk.
4. Cyan for information, links only when accessible, and data differentiation.
5. Lime for recognition, selection, or one high-value accent.

Never communicate status, selection, or urgency through color alone. Pair color with a label and, for critical states, an icon or explicit instruction.

### Themes

Light theme is the current production theme. Any additional theme is a product
change that must cover every primitive, page state, chart, focus treatment, and
visual-regression surface; it is not silently inferred from this document.

## Typography

Use Inter through the additive `--font-ui` token for the UI. The pre-existing
`--font-sans: system-ui, sans-serif` declaration remains byte-identical under
`DS-TKN-2`; `--font-ui` composes Inter with that existing fallback stack.

| Role | Token | Weight | Use |
|---|---|---:|---|
| Page title | `--text-xl` or `--text-2xl` | `--weight-bold` | One per page |
| Section title | `--text-lg` | `--weight-semibold` | Card and region headings |
| Body / table | `--text-md` | `--weight-regular` | Default operational content |
| Control label | `--text-sm` | `--weight-semibold` | Inputs, filters, local actions |
| Metadata | `--text-xs` or `--text-sm` | regular/medium | Dates, counts, freshness, IDs |
| KPI value | `--text-2xl` | `--weight-bold` | Verified metrics only |

Rules:

- Use sentence case in Spanish.
- Use tabular numerals for money, percentages, timestamps, IDs, and comparable metrics.
- Keep long operational text left-aligned.
- Do not use all caps except very short machine/status labels where spacing and readability have been tested.
- Preserve 200% text zoom without clipping or lost actions.
- `clamp()` is allowed only in the display scale (`--text-xl`, `--text-2xl`,
  `--text-3xl`); body sizes remain static rem values.

## Spacing, shape, and elevation

The shipped 4px spacing scale is canonical. Prefer `--space-2`, `--space-3`, and `--space-4` for control, row, and region rhythm.

- Controls and compact indicators use `--radius-sm` (6px) unless the surface
  calls for the ChatGPT-style pill (`--radius-pill`).
- Keep the existing `--radius-*` taxonomy. `--radius-lg` is tuned to 10px for
  cards; `--radius-xl` is tuned to 14px for dialogs. `tokens.ts` remains the
  spacing/radius/z-index mirror subset.
- Cards use their light fill plus a hairline for separation and have no material
  shadow. The container hairline is decorative, not a required control boundary.
- Keep `--shadow-1..3` available; reserve `--shadow-3` for overlay, drawer, and
  dialog affordance, not cards.
- Prefer regions and dividers over nested cards. Nesting is allowed only when
  it expresses real hierarchy (container → item).

## Application shell and information architecture

### Navigation

Use the shipped order and vocabulary:

1. `Panel unificado`
2. `Asistente Lumat` — admin only
3. `Conversaciones`
4. `Clientes`
5. `Agenda`
6. `Base de Conocimientos` — admin only
7. `Automatizaciones` — admin only
8. `Configuración` — admin only
9. `Usuarios` — admin only

Customer ficha, conversation thread, and human inbox thread are drill-down views, not top-level destinations.

`Proyectos` and `Sesiones de planificación` are drill-down views inside the `Asistente Lumat` section, not sidebar destinations. `Casos`, `Notificaciones`, `Notificaciones push`, and `Dashboard avanzado` are compatibility or legacy routes that still resolve, but must not be navigation items. `/panel/app/cases` remains a compatibility deep link.

### Shell contract

- Desktop uses an expanded/collapsed forest sidebar with in-sidebar search,
  grouped existing navigation, and a user footer; the top header provides back,
  breadcrumb, notifications, avatar/account, and chevron controls.
- Tablet uses an icon rail and overlay drawer. Mobile uses a dark header, five
  bottom tabs (Panel, Conversaciones, Asistente, Agenda, Clientes), and a drawer
  for other authorized destinations.
- Derive destinations and role filtering from existing navigation authority;
  do not invent routes. Keep active states readable and set
  `aria-current="page"`.
- Dark shell chrome is not dark mode. The main region retains page title,
  context/freshness, and local actions.

### Responsive behavior

Use the existing reference breakpoints:

| Width | Target behavior |
|---|---|
| `< 640px` | Dark header, five bottom tabs, modal navigation drawer, single-column content |
| `640–1023px` | Tablet icon rail and modal drawer; content columns follow available width |
| `1024–1279px` | Desktop sidebar and header; collapse supported |
| `>= 1280px` | Expanded desktop sidebar by default; collapse supported |

Breakpoints respond to content, not device names. Never hide emergency, handoff, send, acknowledge, save, or retry actions to produce a cleaner screenshot.

## Page architecture

### Automatizaciones

- Keep catalog configuration separate from installed automation management.
- The installed row exposes an enable/disable switch action and a separate confirmed `Quitar` action; the switch must never invoke removal.
- Before either disable or removal, show the server impact preview: operations still waiting to send and sends already in flight. The confirmation and post-commit feedback show actual cancellation and in-flight counts; explain that in-flight sends may complete.
- `Quitar` logically removes the installation and preserves execution history and attribution. Say this explicitly and note that the recipe can be installed again.
- Configuration editing remains separate from enable/disable and removal.
- For team-targeted recipes (`recipient_target="admin"`), the configuration dialog offers only the channels the catalog reports as available for that recipe (`channel_allowed`, S23) as independent checkboxes (`WhatsApp` / `Correo electrónico`), never allowing the last enabled channel to be disabled. Each enabled channel renders its own recipient editor (`recipient_whatsapps` / `recipient_emails`), and both lists are submitted together when both channels are enabled. One enabled channel uses single modality; two offer `Modalidad de envío` (`Enviar por todos los canales habilitados` or `Utilizar canal secundario como respaldo`).
- Fallback modality adds `Canal principal` (the other enabled channel is the backup channel), labels the primary editor as main recipients and the other as the backup list (`Lista de respaldo`), and adds the explicit `Alternativas por persona` primary → alternate editor. The global-category inheritance choice from T5 stays available alongside channels; when inheriting, recipient lists are hidden and the resolved category recipients or a per-channel empty warning are shown.
- Customer-targeted recipes keep the legacy single WhatsApp channel and never render channel toggles or internal recipient lists. Only confirmation, cancellation and visit-reminder recipes (`email_backup_allowed`) offer `Correo electrónico como respaldo`, which sends only the customer's registered email if WhatsApp fails and never in parallel; evaluation, maintenance and technician notices show no email option.
- Each installed row, and the catalog row while it is installed, states `Va a` with the configured modality, its per-channel destinations as chips (distinguishing `Principal` / `Respaldo` in fallback), or `el cliente` for the dynamic customer recipient. Inherited categories name `Categoría global: <label>` and warn `Sin destinatarios en esta categoría` per empty channel instead of silently falling back.
- Activation stays disabled with the inline reason `Agrega al menos un destinatario para poder activar esta automatización.` when a team-targeted installation has no valid recipients for any enabled channel. A backend 409 on activation is surfaced with the same guidance. An incomplete legacy installation remains editable to add recipients and then activate.
- The installed row carries `Vista previa`, which opens a read-only dialog backed by `GET /panel/api/automation-installations/{id}/preview`: per-channel `Destinos por canal` with role badges, resolved recipients and warning states for empty own or inherited categories, the enqueue/skip summary, and `Envíos previstos` per channel or an explicit empty state. Failure stays inline with `Reintentar`; 403 shows the permission message.
- The third tab, `Plantillas`, is the admin-only Meta WhatsApp template state surface: expected catalog templates plus extra Meta templates, with Meta name (mono), category (`Utility` / `Marketing`), language, Meta status (`APPROVED` / `PENDING` / `REJECTED` or `No existe en Meta`), ordered variable chips (`{{1}} fecha`), recipe/consumer (`visit_actions`, `emergency`, `retired` or the recipe display name), local registry status (`Registrada` / `Sin registro local`), and last sync timestamp. Snapshot reads are read-only; this surface never creates, edits or deletes Meta templates.
- The `Plantillas` header action `Actualizar estado` triggers the read-only sync, stays disabled with `Actualizando…` while in flight, and surfaces the backend detail verbatim (for example missing Meta credentials) on failure. Before the first sync, the tab shows an empty state whose call to action updates the state; missing expected templates and snapshots older than 24 hours carry warning highlights.
- `Registrar local` appears only on an `APPROVED` template with a local binding and no approved local registry row; success reports `Registrada` and hides the action, while failures stay inline beside the row action. Loading, error with `Reintentar`, and a clear permission message (403) replace the table without broken controls. Narrow widths preserve the same fields as tokenized cards instead of dropping columns.
- The fourth tab, `Envíos`, is the admin-only notification delivery surface: the last 50 `NotificationOperation` rows from `GET /panel/api/notification-operations`, with date (`created_at` in es-CL), recipient, channel (`WhatsApp` / `Email` / `Push` / `Panel`), origin (`test` → `Prueba`; other `source_entity` shown as-is), translated own state (`Pendiente` / `Enviando` / `Enviada` / `Reintentable` / `Fallida` / `Fallida definitivamente` / `Cancelada`) with the operation error beside it, group membership (`Evento #<id>`) with a grouped partial-delivery badge (`Entrega parcial (x/y enviados)`, `Con fallos`, `Entrega completa`, `En curso`) and failure detail when operations share an event, translated provider state (`Enviado` / `Entregado` / `Leído` / `Fallido`, `—` when absent) with `provider_error` as honest detail, and attempts (`attempts`/`max_attempts`) with a `Ver intentos` dialog showing the ordered attempt log. The tab is admin-only through the existing 403 → denied pattern: a clear permission message replaces the table and controls.
- The `Envíos` header carries `Destinatarios autorizados` with the current count, opening an admin dialog backed by `GET`/`PUT /panel/api/notification-operations/authorized-recipients`: multiple WhatsApp numbers and emails each with an identifying `Nombre`, `Canal` (`WhatsApp` / `Email`) and normalized recipient, with `Agregar destinatario`, per-row `Quitar destinatario` and `Guardar cambios`; backend validation errors stay inline, and loading, empty, retryable error and 403 permission states are explicit. Saving refreshes the send recipient options immediately. An empty saved list shows the blocking warning `Los envíos de prueba están bloqueados` with a `Configurar destinatarios autorizados` action in the tab.
- `Reintentar` appears only on rows whose backend `action` is `retry` (never derived from `status`, which the route refuses for `permanently_failed` with 409 `notification_not_retryable`), disables while the retry is in flight, refreshes the history when it finishes, and surfaces the backend detail verbatim on failure; `Actualizar` reloads the history while keeping the current rows visible instead of replacing them with a loading skeleton.
- `Enviar prueba` opens the existing dialog to send a controlled test per channel only to an authorized recipient, always separate from the installation recipient configuration: channel selector (`WhatsApp` / `Email`), a `Destinatario` dropdown filtered by the selected channel with no free-text recipient input (each option shows the identifying name and normalized recipient), and a free-text message capped at 1000 characters with a counter and validation. The authorized-recipients list is never populated from or written by installation channel recipients. The dialog has explicit loading, retryable error, 403 denied, empty-list blocking notice with a `Configurar destinatarios autorizados` action, and channel-filtered-empty states. The submit stays disabled while in flight, without an authorized recipient, or while the message is empty; on success the dialog closes, the history refreshes so the new operation appears, `sent` reports a sent toast, and `retryable`/`permanently_failed` reports the operation's real error. Backend errors stay inline in the dialog with the detail as-is, and a 403 moves the tab to `denied`. Empty history shows an empty state whose call to action opens the test-send dialog. Narrow widths preserve the same fields as tokenized cards instead of dropping columns.

### Usuarios

The user ficha groups identity, contact data, account security, MCP access, and account actions.
Its `Acceso MCP` block carries the per-user eligibility control and, under it, that user's
connections.

- Only `admin` and `operador` can hold an MCP connection, so for a `tecnico` the control is
  omitted and the copy names the rule, instead of rendering an action the server must refuse.
- The block shows the server's verdict, not the flag alone: `Acceso habilitado` /
  `Acceso deshabilitado` / `No disponible`. `No disponible` is the third state — the refusal is a
  rule or the account is deactivated, so no control is rendered — and it is driven by
  `eligible` plus `denial_reason` from the API, never by comparing the role name in the UI.
- The block explains that enabling the flag does not connect anything: the user still authorizes
  each client inside OAuth.
- The connections table lists client, project (`General` when the connection has no project),
  creation, last use, and a text state (`Activa` / `Revocada`). No token, hash or credential is
  ever a column, a field, or a tooltip.
- Revoking is destructive and confirmed. The dialog names the client and the affected user, and
  says the access ends immediately and that the connection is not reactivated: connecting again
  requires a new authorization and creates a new connection.
- Provide loading, error, empty (`Sin conexiones MCP`) and permission states. The block sits in
  the ficha's detail column with the other cards; it is not a second page.

### Perfil

`Mi perfil` is the only profile surface an `operador` can reach, so it is where a user sees and
revokes their own MCP connections (S10).

- `Conexiones MCP` lists only the caller's own connections, with the same columns, the same text
  states, and the same confirmed revoke action as the admin block.
- It never shows another user's connection and never offers the eligibility control, which belongs
  to `Usuarios`.
- With MCP access disabled for the caller, the block says so and that an administrator must enable
  it, while any revoked connections stay listed as history. When the refusal is not the admin's
  decision — the caller is a `tecnico`, or the account is deactivated — the copy names that
  instead: sending someone to ask for a flag that cannot help is a dead end (S13).
- Provide loading, error, empty (`Sin conexiones MCP`) and permission states.

### Asistente Lumat — chat

The left pane is navigation; project actions live in menus.

- The pane keeps three top-level blocks: `Nueva conversación`, conversation history, and the `Proyectos` section. Projects and threads are navigation nodes, not toolbars.
- The `Proyectos` section header carries its own menu (`Nuevo proyecto`, `Administrar proyectos`) and a compact search trigger. Each project row carries its own expand affordance, the project name, a project-scoped new-conversation action, and that project's own overflow menu (`Renombrar`, `Contexto y archivos`, `Eliminar proyecto`). Section actions and per-project actions are different menus; never merge them.
- `Contexto y archivos` opens the existing project context view (`?context=<slug>`). It is navigation: it never moves files, copies content, or starts a transfer. Moving project files belongs to the project-administration transfer flow, not to this pane.
- Search starts as an icon-only trigger with an accessible name, focuses the field it reveals, clears an existing query with `Escape`, and folds the field away with a second `Escape`, returning focus to the trigger. `Escape` never hides an active filter, and leaving the field never clears it.
- Under an expanded project, `Historial de hilos` is a disclosure row (`aria-expanded`, `aria-controls`, leading chevron) that reveals that project's threads without opening them. Its compact search filters only that project's threads and keeps its query while the node is collapsed.
- With a fine pointer, a project row's two trailing actions appear on hover, on keyboard focus anywhere in the row, and while that project's menu is open, and their space stays reserved. Coarse-pointer devices show them always. They are never nested inside the row's expand button.
- Open threads live in one tab bar above the thread surface, on both surfaces (`Pestañas abiertas`). A tab is one thread: its identity is the thread id, so two threads of the same project are two tabs, and each tab carries its own project context. Opening another thread — from a project row's new-conversation control, the section header's `Nueva conversación`, the history, or the tab bar's `+` — adds its tab without dropping the open ones. Context and history tabs remain classic-only navigation.
- Selecting a tab and closing a tab are two always-present buttons per tab, never a hover-only affordance and never hidden at phone widths (the row scrolls sideways instead); focus has a visible ring and coarse pointers get the larger target. Closing only detaches the view: the run keeps going on the server and is still reachable from the history and from the shell's run notice, so a closed tab never orphans a run and never cancels it.
- Switching tabs never carries one thread's state into another: the composer draft per tab, the tab's own project in the URL, and the per-thread view stay with their thread. A running thread is reattached from the persisted run when its tab is selected again instead of being shown as idle, and one mounted surface stays in the page, so a switch costs one thread read plus one SSE reconnect and the un-persisted UI state (selected attachments, dragged references, scroll position) starts over for that tab.
- The approval card names each argument as its own field. Multi-line values render through the shared markdown renderer; objects and arrays render as labeled, pretty-printed data blocks; a long value clamps with a visible hidden-character count and a disclosure for the full value. Approve, reject and project-decision controls keep their existing behaviour.

- The person who owns the pending plan approves or rejects it; the plan waits for that explicit action before execution.
- The composer offers dictation beside its controls. The microphone records, the recording is transcribed by the same local model the customer voice notes already use, and the returned text is **appended to the composer as editable draft text**: dictation never sends the message and never replaces an existing draft. While recording it shows an elapsed timer with `Cancelar` and `Detener y transcribir`; while transcribing the microphone is busy and disabled; a failure is one visible sentence naming the cause (recording too long, audio that could not be transcribed, a thread that no longer exists), never an `alert()`. A browser without `MediaRecorder`, or without a supported audio mime type, disables the microphone and carries its reason as the control's title, and no audio is kept client-side after the request.
- A project write requires an explicit project decision as part of approval: the first gate is informed consent to create or reuse a project, and a detected purpose conflict is shown as a second gate for the owner to resolve.
- Keep the project choice limited to the options and candidates returned with the pending approval. Never infer consent or choose a project on the owner's behalf.

#### Asistente Lumat · modo simple

Every role opens the assistant in the simple mode, and `?modo=clasico` restores the classic view
for anyone while `?modo=simple` previews the simple one. The mode is presentation only: it never
changes the tools a thread resolves, it writes no project or assistant state, and an unknown value
falls back to the simple default.

- Keep the conversation and the thread list, and drop every concept the operator does not administer:
  no context or history tabs, no skills panel, no project configuration, and no tool-selection
  control. The words `skill` and `política` do not reach the surface, including its dialogs,
  titles and empty states; `contexto` appears only in the project row menu's existing
  `Contexto y archivos` navigation entry. `proyecto` is part of this surface's vocabulary now:
  projects are organizational, not agent configuration.
- The operator keeps several threads open in the same tab bar the classic view uses: it sits above
  the conversation, lists the open thread tabs only (context and history tabs stay classic), and its
  `+` starts another conversation in the selected project. `Iniciar conversación en <project>` on a
  project row and the rail header's `Nueva conversación` both add a tab without dropping the open
  ones. Each tab carries its own composer draft and its own project; closing a tab selects the
  neighbour (or the empty state when it was the last one) and leaves any run running on the server,
  reachable from the history. Tab select and tab close are ordinary buttons reachable by keyboard
  and touch and are never hidden on the phone drawer widths.
- The pane is one navigation block with three sections, in this order: `Hilos`, `Proyectos`, and the
  selected project's worktree, followed by the `Memoria` link. Each section names itself with its own
  `h3`; the pane is the same drawer the classic rail is, so on the drawer widths it carries a close
  control in its own title row, reusing the shared pane-toggle, and the scrim and `Escape` close it as
  well. A drawer that can only be dismissed by tapping an invisible scrim is not an acceptable mobile
  variant.
- `Proyectos` lists the owner's General folder first and then the projects they created. The section
  header carries the visible `Nuevo proyecto` action, and its dialog asks only for the name, because a
  project is a name and a folder; the slug is derived and the registry's purpose field takes that name.
  Any role may create a project. Each project row also carries a project-scoped new-conversation control
  and its own overflow menu (`Renombrar`, `Contexto y archivos`, `Eliminar proyecto`; deletion keeps the
  existing impact-and-type-the-name confirmation). Both row controls stay reachable by keyboard and
  touch, matching the classic rail's visibility rule. The word «General» here is the owner's own folder,
  not the inherited business-shared space.
- Selecting a project is one decision with three effects: the thread list shows that project's threads,
  a new conversation is born in it, and the worktree shows its folders and files. Opening a thread
  selects its project in the rail, so the three sections never describe different projects. The list
  asks the server for that project only and still drops any thread that answers with another one.
- The worktree is the file tree alone (`ProjectResourcesPanel` in its `files` variant): folders, upload,
  remove a file, expand a folder. Thread attachments never appear there; the files of a thread stay in
  the thread. A space with no folder — the inherited `default` memory — shows a `Sin carpeta` empty
  state instead of promising a worktree.
- The worktree belongs to the selected project and is keyed by it, so a slow answer for another project
  never paints its files under this one. It is the same guarantee the thread list carries with the
  project it belongs to.
- A selected project that is archived (`status: "archived"`) keeps a **read-only** worktree instead of
  disappearing from it: folders and files still list, open and download the owner's own content, while
  upload, replace, a new folder and any delete are hidden rather than disabled, and one line of copy
  plus a `Solo lectura` badge names the state so it does not read as broken. Opening a thread of an
  archived project selects that project this way; it never reactivates it, and the projects block keeps
  listing active projects only.
- While that archived project is selected, `Nueva conversación` is not offered as an action that would
  fail: the same control stays in the rail header, disabled, and one line of copy with an `Archivado`
  badge beside it names the state and says that conversations cannot be created there while its
  conversations and files remain readable. The action returns to normal as soon as an active project —
  General included — is the selection.
- The `Memoria` link opens one `Card` titled `Memoria` with two labelled groups, `Sobre ti` and
  `Memorias del proyecto · <name>`, so a fact about the person and a fact about the selected project
  never read as the same thing. It follows the rail's selected project, and a committed memory change
  arrives on the existing `sidebar` refresh envelope (`kind: "memories"`, with the project slug or no
  slug for the person's axis), so the section updates in place without a page reload. The active
  project's group distinguishes its rows at the API boundary (`axis: "project"` plus `proyecto`); the
  person's group keeps the existing user-axis row shape. Reuse the shared `Card`, `EmptyState`,
  `StateMessage`, `Badge` and `Button` primitives and the existing spacing, border and text tokens — no
  new palette, no per-row color channel.
- The memory groups carry honest empty states instead of looking broken: `Sin proyecto activo` with
  `Selecciona un proyecto para ver sus memorias.` when there is no selection, and
  `Sin memorias del proyecto todavía` when the selected project has none. The person's group keeps
  `Sin memorias todavía`. A load failure is a `StateMessage` with a `Reintentar` action; deletion keeps
  its confirmation-free row action and only ever removes rows the caller owns.
- No project keeps an archive, merge or configure affordance in this mode: those live in the classic
  administration page and are not reachable from the rail. Rename and delete live in the row's overflow
  menu through the existing project clients and confirmation, and `Contexto y archivos` keeps its
  existing navigation destination.
- A thread that stores its own tool selection (`inherited === false`) is not run here: show one notice
  line and a link to the classic view, and leave no actionable control of that thread — no approval
  card, no artifact download, no retry, no send or stop. That thread is inspected in the classic view,
  where its inherited ceiling is displayed read-only; no surface writes a project or thread tool policy,
  so the ceiling can neither be lowered nor raised from the panel.
- Keep the work inside a thread: messages, composer, plan approval while the thread inherits its tools,
  and artifact download. Starting a conversation takes one action in the selected project or directly
  in a project row, never a project step of its own.
- The mode is reversible and removes nothing: the classic view keeps resolving projects and the agent's
  skills exactly as it does today, and shows a thread's inherited tool policy as a read-only line.

### Page header

Every page — top-level section, drill-down view, and compatibility route — renders one shared header through `PageFrame`/`PageHeader`. Do not restyle a header per page or add an opt-in class for it.

- One page title per page, using the page-title role from **Typography**.
- The header carries the leading lime rail (`--brand-lime`) as part of the shared rule.
- Every page has a subtitle, rendered as plain text. Never wrap the subtitle in a badge, pill, or tinted chip.
- The subtitle is always present. It must not disappear while loading, or on denied, error, or empty states; when no data-derived copy exists, use a stable descriptor of the section's job.
- Data-derived copy (counts, statuses, freshness) may appear in the subtitle as plain text, but its absence must never remove the subtitle.

### Panel

The dashboard answers four current questions:

- How many contacts entered the operation?
- How many required human derivation?
- How many requested a visit?
- What service motives are driving demand?

Required content:

- `Contactos`, `Derivados`, and `Solicitudes de visita` KPI cards;
- explicit time window and start date;
- `Motivos` table or equivalent ranked breakdown;
- clear empty, loading, stale, partial-error, and fatal-error states.

- The `Urgentes` card shows the real pending-emergency total (`urgent_cases_total`, falling back to the visible row count when the field is absent), keeps at most three rows, and its footer link opens the Emergencias queue (`conversationTab: 'emergency'`). Each row keeps its own conversation or client destination.

Do not add autonomous-resolution, response-time, satisfaction, or revenue metrics until the backend defines and verifies their formulas.

### Clientes

- Search, result count, export, and customer table are the primary list tools.
- On desktop, keep the customer name as the drill-down link and the phone in its separate column; keep creation date in the table. On mobile, the avatar, name, phone, and trailing chevron form one broad ficha-opening link so same-name clients remain distinguishable. The checkbox and row-action menu stay independent of that link.
- Mobile cards keep state and consent in a secondary summary below the identity and leave creation date to the desktop table; show an `Archivado` badge only when the customer is archived.
- Keep the status tabs and grouped secondary consent/archive filters. Make active filters visible and keep recovery scoped to the filter that caused an empty result. Clearing search must not silently clear the other filters.
- `Seleccionar esta página` means the visible current page only. Count, confirmation, and archive/restore targets must agree exactly; reset bulk selection when its search, filters, or page changes and never restore it when returning from a ficha. Keep the visible result range accurate, for example `11–20 de 34`.
- The ficha groups identity, consent, state control, notes, and history.
- On desktop the ficha is two independent columns, never cards pinned to shared grid rows: the wide column (`1.7fr`) holds `Caso activo`, `Memoria del cliente`, `Notas` and `Próximas visitas`; the narrow one (`1fr`) holds `Datos del cliente`, `Equipos` and `Historial del cliente`. A column that ends early leaves empty space below itself, never a band between two of its own cards.
- `Caso activo` states its own identity in an eyebrow (`CASO ACTIVO` plus a status dot) with `#<id>` and a single overflow menu, then the service or motive as a sentence-case title, the state and priority chips, and one sentence of narrative. `Responsable` and `Monto del servicio` sit side by side under it as controls, not as read-only facts, followed by `Editar caso`.
- `Datos del cliente` is the only surface that shows phone, email, address, client state and consent, and it carries one `Editar` with a pencil in its own header rather than one control per row. Each contact value is copyable. Client state and consent edit in place: a select for the state and a two-state control for consent, with a confirmation only for the transitions that block.
- Single case fields edit in position, never behind an `Editar` step and never in a dialog: `Responsable` is a dropdown with the assignee's avatar and a chevron, `Monto del servicio` is a CLP field that saves on Enter or blur and cancels on Escape, and `Prioridad` is a chip-dropdown. Dialogs are reserved for merge, archive and scheduling.
- Each entity owns one labelled scale instead of three unlabelled ones: `Estado del caso`, `Estado del cliente` and `Verificación del equipo`, all rendered through the same badge presentation with the same tone mapping.
- `Memoria del cliente` shows one line per memory: an eyebrow naming the source, the text rendered as markdown through `shared/Markdown.tsx` — never printed with raw markers — and a state chip. The full memo lives behind `Ver todo`.
- The case card never repeats the client identity. Data captured in the conversation surfaces as the difference against the ficha — only the values that differ from it, plus the fields with no ficha counterpart (equipment and problem) — each naming the conversation it was captured in, behind one collapsed disclosure, with an `Actualizar ficha` action that writes exactly the differing fields.
- The ficha's visit and conversation histories paginate on the server and stay recent-first. Keep the visible range and the pager at every width: this page overrides the shared footer that otherwise hides both below 40rem, because a history nobody can page is not a mobile variant.
- The ficha fits a 320px viewport. Pin this page's content grid to `minmax(0, 1fr)`: the shared `.page-frame__content` declares no column, so its implicit `auto` track otherwise grows to the widest card's min-content and cuts every card at the edge. Let the identity row wrap instead of pushing its actions out, and wrap the four section tabs onto a second line rather than scrolling the last section out of reach. Fix the page's own track; never hide the excess on the shared container.
- Destructive or blocking customer-state changes require clear consequences and recovery guidance.

### Agenda

- The operator agenda pairs a visit calendar with a chronological register of scheduled visits.
- The calendar offers a month view and a week view over the request timezone. Navigating periods moves the register window; selecting a day filters the register to that day. An unselected window shows `Hoy` and `Próximas` when it contains today, and a single `Visitas del período` otherwise; a selected day shows a single dated section.
- Expose day density without relying on colour alone: each day carries its visit count as text or a labelled indicator, and days outside the visible month or week are empty cells, never agenda days.
- Show the visit time in 24-hour format, service, customer, technician, appointment status, calendar sync status, and row actions when applicable.
- Keep the register tabular. The operator may cancel a booked visit and retry a pending or failed calendar sync; destructive cancellation requires confirmation and an optional reason.
- Cancellation confirmation states that the visit will be marked as cancelled and that this panel does not offer rebooking; it does not claim a domain-level guarantee.
- Provide explicit loading, permission, empty, stale, and error states. Action failures stay beside the action that caused them. An empty period is an explicit empty state, not a bare grid.
- The Agenda product change owns the available actions and surface composition; this system supplies the shared visual and accessibility grammar.

#### Agenda · visitas vencidas

The overdue band is how the agenda recovers visits whose scheduled start passed with no recorded
outcome. It is work waiting for a decision, not a period, so it never becomes another calendar state.

- The band renders **above** the calendar and the register, as a section with its own `h2` and a count
  badge. It is not a tab, not a filter, and not a second register.
- Nothing overdue means the band is absent. A recovery surface shows no empty card; the register's own
  empty state already covers "no visits".
- Row anatomy: a selection checkbox, the customer, the service, the scheduled date and time (the real
  date, never "hace N días"), and one primary row action that names the customer it closes. The row
  action opens the shared closure dialog; a visit is never closed by a bare click.
- Selection reveals exactly one bulk action, and its label carries the count. The confirmation lists the
  affected customers before submitting. A recorded closure leaves the band: the agenda already refetches,
  so a retained `Cierre registrado` row would hold space for work that no longer exists, and success is
  announced transiently outside the band instead. A failure stays in place as an `alert` with the server
  detail beside the row that caused it, because it is still work waiting for the operator. When the
  refetch fails after a recorded closure, the message names the list and never the closure.
- The band is absent when no visit is left, including when the only thing it held was a successful result.
- Closure records an outcome (`Completada` / `No completada`). The confirmation names the outcome it
  will record and never claims the closure can be undone from the agenda.
- The band carries a warning-toned leading indication together with text; never colour alone. Rows use
  the semantic surfaces (`--surface`, `--border`, `--fg-muted`) and no raw hex.
- At narrow widths a row stacks — customer and service first, date second, actions full width — with
  touch targets of at least 44px.
- The Conversaciones split view starts at `80rem`. Between the `40rem` table switch and `79.99rem`
  the queue table keeps the full content width, and the thread replaces it instead of competing for
  the same row.

A section that presents a list of entities follows the grammar of the page it sits in
(`Card`/`DataTable`/row-cards plus its own BEM block). Bare `<ul>`/`<li>` markup with no classes is an
unfinished surface, not a minimal one.

### Conversaciones and human inbox

- The queue is a five-column `DataTable` inside one `Card`: `Cliente y conversación`, `Estado y prioridad`, `Caso`, `Última actividad`, `Acciones`. Search and the assignee filter share one toolbar row at the top of that card, and the result range sits in its footer.
- From `80rem` up, the queue and the selected thread share the width: the queue is pinned at `40rem` and the thread takes every remaining pixel (`minmax(0, 1fr)`), so the thread — where operators spend their time — is the surface that grows with the window. Both scroll independently, selection is explicit, and the existing deep links are kept; an empty selection keeps a placeholder. Below `80rem` the queue table owns the full content width and the thread is its own screen with its own back action, including on direct entry.
- When the queue column cannot host the labelled row action, the action collapses to an icon button that keeps `aria-label` and `title` = `Tomar conversación` at a 44px target, and customer names truncate with `title` carrying the full value. Nothing in the card is clipped and the queue never scrolls horizontally.
- The thread header is one row at `80rem` and above: avatar, customer name, `+phone · #id`, conversation state badge, the primary take action (only when takeable) and one overflow menu holding every other header action. The customer name has priority: the phone line and then the state badge collapse before the name truncates, and the badge uses the compact labels `Agente` / `Humana` for its narrow form while keeping the full state name as its accessible name.
- List rows show customer, explicit conversation state, assignee, summary, freshness, and created date. Assignee and created date remain open: the conversation payload carries `responsible_id` without a name, and the reference shows neither field.
- Below the shared `40rem` table switch the queue becomes compact cards: the customer, summary, and conversation metadata form one visually identifiable open action with a trailing chevron, a descriptive accessible name, and a touch target at least 44px tall. Keep opening the thread separate from queue actions such as taking or closing the conversation.
- Group the conversation tabs, search, and assignee filter as one queue-control area. The tabs are filters and wrap rather than scroll horizontally, keeping every filter visible in split-view and mobile widths. `Cerradas` is the archive view requested with `state=closed`; live tabs exclude closed conversations. Show active filter context once, using removable chips; the query text stays in the search field. Let operators remove one filter without clearing the others; keep the Emergencias shortcut. Distinguish filtered-empty recovery from an empty inbox and from load errors.
- Retain the queue's query, assignee, tab, and page while moving between the mobile queue and thread, without placing the phone search in the URL. Keep the result range visible and hide pagination controls when there is only one page.
- A human-assigned row may receive a warning-tinted leading treatment, never a color-only highlight.
- The automatic H1 thread stays clearly read-only.
- The human inbox thread shows message direction, active owner, conversation state, and the 24-hour reply-window status near the composer.
- A compact thread header prioritizes identity and state. Messages occupy the scrollable middle pane, following new messages only while the reader is at the bottom. The reply controls stay in their own row; attachment and recording controls retain accessible names in compact layouts.
- Composer availability is explicit: enabled only for a human-owned conversation inside the reply window.
- Disabled composers explain the exact reason. Do not use “Bot pausado” when the state means the bot is active; copy must reflect the actual state transition.
- Outside the customer's 24-hour reply window the human-owned thread replaces the free-text/media composer with the closed-window notice and one `Enviar plantilla` action. It opens a dialog of the approved WhatsApp templates from the conversation API: each option shows the template name and content preview, selecting it reveals one labelled input per parameter (labels are the parameter names), and submit stays disabled while busy or while any parameter is blank. Submit posts the chosen event, variables and request id, then refreshes the thread, closes the dialog and reports success; a backend refusal keeps the backend `detail` inline in the dialog. The picker covers loading, an honest empty state (`No hay plantillas aprobadas disponibles`), a load error with `Reintentar`, and the 403 denied pattern. A successful send leaves the window closed until the customer replies; when the thread reopens the window the free-text composer returns.
- State actions use direct labels: `Tomar conversación`, `Cerrar conversación`, `Devolver al agente`, and `Enviar respuesta`.
- Retry is projected by the backend per message (`retry_eligible`, `retry_reason`, `retry_detail`, `retry_next_step`); the thread renders that projection and never derives eligibility from local state. `Reintentar entrega #<id>` appears only when the projection says eligible, disables while a retry is in flight, ignores a second click, refreshes the thread after 409/422 and on success, and announces the outcome (`role="status"`).
- A failed, unknown, pending or sending outbound message whose projection blocks retry shows one readable reason beside the composer and the next step named by `retry_next_step`: take control for a bot-owned conversation, reactivate attention for a closed one, open the approved-template flow for a failed template or lapsed window, unarchive from the customer record, start a new verified send when the recipient changed or is unknown/merged, reconcile an uncertain delivery, wait for an in-flight send, or attach media again. Raw provider errors and sensitive identifiers never reach this copy.
- An unknown delivery reads as uncertain (`Entrega sin confirmar`), never as a confirmed failure or an ordinary retry. A 502 reports the generic outcome `No pudimos entregar el mensaje.` without echoing the upstream body. A lapsed `reply_window_expires_at` refreshes the open thread so the composer and projection switch without a manual reload.
- Opening any conversation with `pending_emergencies` blocks every thread surface — header, messages and composer — behind the mandatory acknowledgement `Dialog` `Emergencia pendiente de atención`, which names Cliente, Motivo, Tiempo transcurrido and the exact confirmation message, with `Volver` and `Reconocer emergencia` actions. Loading the detail never reveals content before the acknowledgement state is known. Escape, the close control and `Volver` return to the queue without acknowledging; a failed acknowledgement keeps the emergency pending, shows an inline `alert` inside the dialog and allows retrying or going back. Each action acknowledges one case; when more pending cases remain the dialog shows the next one. Success refreshes the thread and queue counters without a manual reload.
- Once acknowledged, the conversation context shows the persistent, discreet indicator `Emergencia reconocida por <ack_by> · HH:MM` (local es-CL time) in place of `Pendiente`; acknowledging never resolves, closes or reassigns the case.

### Notificaciones

- Keep the notification center as the single destination at every width; the mobile bell navigates here rather than opening a separate sheet or popover.
- Each row shows a title, content, source, channel, and a readable timestamp. Unread state carries the visible label `Sin leer`, not colour alone.
- Source and channel remain available with lower visual prominence than the title, content, and timestamp.
- Filter notifications with the `Todas` and `No leídas` tabs; show the unread count on `No leídas`. Distinguish loading, session/permission errors, an empty inbox, and an empty filtered result.
- Marking one notification read updates its row and the shell unread count immediately, then reconciles with the API response. A failed request restores the unread action and shows a recoverable error beside that row.
- Keep the API's existing mark-one-read and mark-all-read actions; do not add notification actions or a second surface.
- At narrow widths rows stack and controls remain usable with touch targets of at least 44px.

### Casos

- Emergencies and unacknowledged items sort or surface before routine cases.
- Every emergency shows text plus an icon and acknowledgment state.
- Inline updates preserve the row context and prevent duplicate submission.
- Responsible person and amount edit inside the case card: each fact carries its own `Editar` trigger that reveals the control with `Guardar`/`Cancelar`, a visible pending state, and the save error beside that field. The row menu keeps the same two edits as the alternative access.
- An inline save sends only the field being edited: it never echoes status or responsible person from the view, cancelling makes no request, and the amount keeps the non-negative CLP check.
- `Reconocer emergencia` is distinct from resolving or closing the case.
- Responsible person, service, priority, status, summary, and customer remain scannable.

### Base de conocimientos

- This is an admin workspace, not a file gallery.
- Show document title, format, active version, status, provider/model when relevant, cost metadata, and available actions.
- Version creation and restoration are explicit; never overwrite history silently.
- Disabling a document requires confirmation and states how it affects agent answers.
- Upload validation covers supported format, size, processing, failure, and retry.

### Configuración

- Group settings by business consequence: agent scope, emergency detection, tone, spend limits, Meta pricing, current spend, and internal notification preferences.
- `Costos` mounts the `Histórico de gasto` card directly below `Gasto actual`, which remains the control figure used for spend limits. The card offers `Hoy / Semana / Mes / Año / Personalizado` (buttons with `aria-pressed`; date inputs for custom), a three-metric `StatCard` summary (`Gasto estimado del periodo`, `Periodo anterior` with delta or an honest `Sin comparación`, `Acumulado total` from the history start), a single-series lime bar chart (`--brand-lime`) with a visually hidden equivalent table, the breakdown `Chatbot WhatsApp`, `Asistente interno`, `Otros procesos LLM`, `Subtotal LLM`, `Tarifas Meta / WhatsApp` and `Total estimado` with USD amounts and percentage shares when computable, secondary partial tokens, and a discreet coverage note (estimates, history start, partial coverage, unknown rates, reconstructed amounts, and exclusion of external shared-API-key use). Unknown costs are never displayed as `$0`. Loading uses `Skeleton`, empty uses `EmptyState` `Sin consumo registrado`, failure uses `StateMessage` with `Reintentar`, and partial coverage adds a warning badge. Periods use the business timezone and never collapse into single-column horizontal scroll on mobile.
- The `Notificaciones` section groups one labelled per-event toggle under Visitas, Emergencias, Costos, and Fallos de entrega. Those toggles control only internal panel notifications; they never configure push, email, WhatsApp, or automation recipes.
- `Notificaciones` also carries the admin-only `Destinatarios de notificaciones` section for the four global recipient categories (`Emergencias`, `Recordatorios y escalamiento de emergencias`, `Alertas de costos`, `Alertas operativas`). Each category card lists its recipients with name, channel (`WhatsApp` / `Email`), value and audit metadata (`Creado por` / `Actualizado por`), keeps `Agregar destinatario` in the card header, and gives each row `Editar` and `Eliminar`; deletion requires a confirmation naming the recipient, channel and category. An empty category stays visible with the `Sin destinatarios` badge and a warning state instead of disappearing; an empty critical category (emergencies or emergency reminders) additionally states `Categoría crítica sin destinatarios` and that emergency response is not blocked. Add and edit open one `Dialog` with `Nombre`, `Canal` and value fields; server validation and duplicate details (422) stay inline beside the action or field that caused them, successful mutations refetch the list, and loading, retryable error, 403 and non-admin permission states replace or gate the mutating controls. This section is separate from the per-event toggles and from the automation recipe recipients editor.
- Explain effects in plain Spanish before the input, especially escalation and cost-stop behavior.
- Use one save action per independently persisted group.
- `Chatbot → Conducta` exposes `Espera antes de responder` (0–15 s, default 5): consecutive customer messages inside that silence window become one turn; 0 disables the wait and raising it delays every reply, so the helper text states both consequences.
- Show saved, saving, validation, server-error, and stale-value states.
- Keep advanced machine syntax (`category=mode`, keyword lists) visually separated from ordinary controls and validate it before saving.
- In `Cuenta → Dispositivos`, the operator sees only their own devices. Revoking a device cuts off its access immediately; identify the current device in the list rather than hiding it.
- On mobile the section rail is replaced by the two `Menu` selectors (group, then section) and the content is a single full-width column; never leave the hidden rail's grid track in place, because it renders every card in a sliver.
- On mobile a card header keeps a readable copy column and lets its trailing badge, date, or control wrap onto its own line. A title broken into one word per line is a layout bug, not a dense header.
- On mobile the capture-question table and the weekly schedule table stack into one block per row, with their field labels visible, instead of hiding the end time and row actions behind a sideways scroll. Panels that own a table keep the document within the viewport: the section itself must never scroll horizontally.
- `Operación → Respaldos` is the owner-only backup surface backed by the independent same-origin gateway under `/panel/api/backups`. Its locked state on 401 names the owner restriction and collects the backup passphrase directly into the gateway endpoints; the passphrase is never persisted, logged, sent to the main API, or shown again after submit. Copy names the passphrase as independent from the panel password, explains when each is used, and says it is not stored or shared.
- Copy distinguishes the private key file `lumat-backup-key.txt` from encrypted backups `.sql.gz.age`: the private key is generated/downloaded only in the browser and never sent to LUMAT, and downloading an encrypted backup is insufficient without that private key. Key-loss copy states old downloads cannot be recovered, a new key does not recover old downloads, new downloads of still-available backups can be generated, and a second separate safe copy is required.
- The `Estado general` block distinguishes `Operativo`, `Respaldo atrasado`, `Fallo de generación`, `Sistema no configurado`, `Información no disponible` and `Información parcial`, using `StatCard` for last successful backup date/time, age, size, frequency, retention, next run only when provided, last restore drill and explicit scope, available count and total space. Never show `Operativo` without a last successful backup timestamp; never claim an integral recovery from an integrity check or a registered drill.
- The `Seguridad de descargas` block shows key configured state, public key, fingerprint and registration date, and opens the browser-only key wizard for initial custody or rotation. Copy states that LUMAT never keeps the private key, a new key does not recover old downloads, still-available backups can generate new downloads, and a second separate safe copy is required. Registration requires downloading the private key file first, a backup passphrase plus explicit custody confirmation, sends only the public key, and warns that rotation invalidates pending download authorizations. Include non-terminal local recovery guidance using `age` and a copy action.
- The `Historial de respaldos` table is newest-first with date/time, size, format, verifiable integrity badge and download action. A row is downloadable only when `download_available` is true; blocked or incomplete rows keep the action disabled with the visible reason. Downloading first shows a sensitive-data warning that the `.sql.gz.age` file also requires `lumat-backup-key.txt`, requires a per-download backup passphrase reauth and same-origin navigation/streaming to the `.age` file without `apiFetchBlob` or loading the backup into JS memory; never show fake progress or claim the browser saved the file. Cover preparing, expired/unavailable, rate limit, rotated-key/ticket, auth and gateway errors.
- The `Cobertura` card states PostgreSQL-only scope, exclusion of external media files, no whole-infrastructure reconstruction and no integral-recovery promise. Layouts reuse Settings cards and tokens in light theme, stay keyboard/accessible, and wrap or stack at narrow widths without letting the section scroll horizontally. Dialog actions wrap on mobile and card headers keep a readable copy column.

### Proyectos (product-change contract)

- Treat Proyectos as a registry of projects and their SDB assistant artifacts; the owning product change defines its available actions.
- The administration page has a primary `Nuevo proyecto` action that opens a `Dialog` containing the slug, name, and purpose fields; creation is not an inline page form.
- The registry is a semantic table with `Proyecto`, `Propósito`, `Estado`, and a final actions column. The project name opens the detail view; row actions use the shared `Menu` primitive and include `Abrir`, `Renombrar`, `Archivar` or `Reactivar`, `Mover contexto y archivos`, and `Eliminar` (except deletion for `default`).
- Place the `Activos / Archivados / Todos` filter (default `Activos`) and name search above the table. Distinguish no projects from no matches after filtering.
- Rename preserves the slug; archive removes the project from the assistant worktree, and reactivation restores it.
- Moving transfers only files and folders, preserving folder hierarchy and linked KB documents; threads remain in the source project. Deletion is irreversible: name the affected project, enumerate the data and counts that will be removed, require the exact project name to enable confirmation, and explain that recovery is unavailable.
- In the detail view, show project name, purpose, status, and the explicit `Volver a proyectos` control.
  A project is a name plus a folder: the detail view exposes no project configuration, because the stored
  instructions, skills and inherited tool ceiling are not surfaces of the panel and nothing here edits them.
- Group artifacts by SDB entity. Use one read-only table per entity, headed by the entity name, with `Título`, `Contenido`, `Tipo`, and `Estado` columns.
- Never show raw machine identifiers. The former `Identificador técnico` column exposed `topic_key` values and must not return; raw implementation labels belong only in an explicitly advanced technical view.
- Provide loading, permission, error, empty, and filtered-empty states.

### Sesiones de planificación

- Reach the surface through the assistant section tabs: `Chat`, `Proyectos`, and `Sesiones de planificación`.
- In the list, show `Tema`, `Hilo`, and `Estado`; use the topic as the detail control and provide `Abrir hilo` as the row action.
- In the detail view, show the session topic, thread identity, status, opening and closing timestamps when present, session facts, SDB handoff status and phase, decisions, and the closing report.
- Provide `Volver a las sesiones de planificación`; show `Reabrir sesión` for closed sessions.
- Cover loading, administrator-denied, empty, and error states for reads. Surface a failed reopen as an alert with the server detail and do not navigate to the thread.

### Login

- Use the full Lumat lockup and a single compact authentication card.
- Copy is Spanish: `Usuario`, `Contraseña`, `Iniciar sesión`.
- Authentication errors are inline, non-destructive, and do not clear the username.
- Do not reveal whether a username exists.

## Component contracts

### Button

- `primary`: one per local action group; create, save, send, acknowledge, or execute the main task.
- `secondary`: neutral bordered action.
- `tertiary`: low-emphasis navigation or disclosure, introduced only when a real consumer exists.
- `danger`: destructive or irreversible action, introduced with confirmation behavior.
- Minimum control height is 40px; prefer a 44×44px target for frequent, risky, or touch-primary actions.
- Loading retains width, exposes busy state, and blocks duplicate submission.
- Disabled controls include a semantic disabled state and, when needed, a nearby explanation.

### Fields

- Labels stay visible; placeholders are examples, not labels.
- Help, constraints, and errors are connected with `aria-describedby`.
- Preserve entered data after recoverable validation and server failures.
- Error text explains what happened and how to fix it.
- Units appear in labels or adjacent text, never only in placeholders.

### Status badge

Use a dot or icon only as reinforcement. The visible label is mandatory.

| Domain | Approved user-facing labels | Guidance |
|---|---|---|
| Conversation | `Agente atendiendo`, `Atención humana`, `Cerrada` | Do not expose raw `bot`/`human`/`closed` values |
| Customer | `Nuevo`, `Contactado`, `Pendiente`, `Agendado`, `En evaluación`, `Finalizado`, `Cancelado`, `Postventa` | These are the eight real `customer_state` domain values, serialised raw by `to_customer_dict()`. `Agendado` and `Cancelado` are routine, not success or failure. Only states that need attention now carry the warning tone |
| Case | `Abierto`, `En evaluación`, `Escalado`, `Cerrado` | Escalated is attention/danger; closed is not automatically success |
| Appointment | `Reservada`, `Cancelada`, `Completada`, `No asistió` | A booking has not happened yet, so it is routine, not success; only `Completada` is a positive outcome, and `No asistió` is danger |
| KB document | `Activo`, `Deshabilitado` (persisted) | Operation lifecycle: `Procesando`, `Error` (transient, page-level, paired with a next action) |
| Reply window | `Respuesta disponible`, `Fuera de ventana` | Keep adjacent to composer |

### Data table

- Use semantic table markup and a caption or page context.
- Keep headings visible when long tables scroll.
- Align comparable numbers right and use tabular numerals.
- Keep row actions in the final region without forcing every row to become a form.
- Cover loading, empty, filtered-empty, partial-error, stale, and permission states.
- On narrow widths, preserve scanning value; do not automatically convert every table into unrelated cards.

### Cards and KPI cards

- Use cards for meaningful containment, not as the default layout primitive.
- KPI order is label, value, then verified context or change.
- State whether a direction is positive or negative in the data model; never infer meaning from arrow direction alone.
- Prefer flat regions and dividers for long settings or history surfaces.

### Feedback

- Inline feedback belongs beside fixable form and field problems.
- Page/region alerts communicate handoff, emergencies, limits, stale data, or failed dependencies.
- Toasts are reserved for completed background/global actions and never replace persistent critical errors.
- Announce meaningful asynchronous changes without moving focus.

### Dialog and disclosure

- Prefer native disclosure (`details`) for optional inline editing when interruption is unnecessary.
- Use dialogs for destructive confirmation or tasks that must block background interaction.
- Dialogs set meaningful initial focus, trap it while open, support Escape where safe, and restore focus on close.
- Confirmation names the affected customer, conversation, case, or document.

## Domain-state hierarchy

The same visual tone must mean the same degree of attention across pages.

| Level | Meaning | Examples | Treatment |
|---|---|---|---|
| Neutral | Routine information | Agent-owned conversation, inactive metadata | Neutral text/badge |
| Informational | Context or freshness | Processing, source/model details, time window open | Cyan-derived info plus text |
| Positive | Confirmed successful outcome | Settings saved, document restored | Success pair plus explicit result |
| Warning | Human attention soon/now | Human handoff, approaching spend limit, reply-window risk | Warning pair, clear next action |
| Danger | Immediate risk or failed critical task | Unacknowledged emergency, fatal send failure, exhausted spend limit | Danger pair, icon, action, and announcement |

Do not use positive green merely because an entity is closed. A closed case may be routine, successful, cancelled, or unresolved; the business outcome decides the tone.

## Content and localization

The UI language is neutral Chilean Spanish. Avoid English labels and Argentine voseo in the product surface.

Preferred terms:

- `Panel`
- `Clientes`
- `Conversaciones`
- `Casos`
- `Base de conocimientos`
- `Configuración`
- `Agente`
- `Atención humana`
- `Derivación`
- `Responsable`
- `Respuesta disponible`
- `Fuera de la ventana de 24 horas`

Use direct action labels: `Guardar`, `Agregar nota`, `Exportar CSV`, `Tomar conversación`, `Reconocer emergencia`, `Reintentar`, `Restaurar versión`.

Avoid raw implementation labels such as `bot`, `human`, `closed`, `inbound`, `outbound`, `provider/model`, and `category=mode` unless the screen is explicitly an advanced technical view. Translate or explain them.

Dates, times, currencies, decimals, and percentages follow the active Chilean locale and timezone context. Relative time supplements, but never replaces, an exact timestamp where auditability matters.

## Iconography, imagery, and motion

- Use Lucide as the single outline icon family. Icons are behavioural support,
  not decoration; critical icons always have visible text.
- Default icon sizes are 16px, 20px, and 24px with consistent optical weight.
  `--icon-sm`, `--icon-md` (20px), and `--icon-lg` are consumed by the `Icon`
  primitive.
- Use logo facets as a subtle source for rails, dividers, and selected-state geometry, not as repeated background wallpaper.
- Standard transitions use the existing 100/150/250ms tokens.
- Animate opacity and transform where appropriate; avoid layout shift.
- Honor `prefers-reduced-motion` with a designed alternative.
- No looping decorative animation in the operational panel.

## Accessibility baseline

WCAG 2.2 Level AA is the minimum.

- Normal text: at least 4.5:1 contrast.
- Large text and meaningful graphical/UI boundaries: at least 3:1. Control boundaries are an explicit product exception (2026-10-09).
- All workflows operate by keyboard with visible focus and no traps.
- Focus order matches reading and visual order.
- Sticky elements do not cover focused controls.
- Controls have accurate accessible names and connected descriptions/errors.
- Color is never the only state channel.
- Pointer targets meet at least 24×24px or a valid exception; prefer 44×44px for frequent and risky actions.
- Text resizes to 200%; narrow reflow preserves content and actions.
- On phones, form controls never render below **16px** font-size. iOS zooms the whole page on focus
  when they do, and the page then stays zoomed and off-centre; a test cannot catch it, because no
  suite reads CSS. Fix the control's size, never `maximum-scale` — pinch-zoom must stay available.
- Status, progress, errors, and completion are announced appropriately.
- Reduced motion, high contrast/forced colors, long content, and localization expansion are included in verification.
- Important tables remain semantically navigable and expose their context.

Automated accessibility checks do not prove conformance. Important flows also require keyboard, zoom/reflow, and screen-reader verification.

## Storybook contract

Storybook is the visual and state review surface for the React panel.

Every primitive or page pattern must provide:

- purpose and when-to-use guidance;
- accessible names and interaction notes;
- controls where they clarify a real contract;
- relevant visual variants;
- representative loading, empty, error, disabled, stale, permission, and success states;
- narrow, medium, and desktop viewport checks aligned with 640/1024/1280px references;
- honest mock data shaped like production serializers;
- tests for behavior and state semantics, not snapshot volume.

Page-first stories may use local helpers while the product architecture is still being proven. Promote a helper into `web/src/components/` only after multiple production consumers need the same stable contract.

## Migration contract: Jinja to React

The design system spans both surfaces during migration.

1. Preserve production behavior and route authority in Jinja until the replacement is wired and verified.
2. Use Storybook to establish the target visual, content, and state contract.
3. Migrate tokens and language consistently; do not maintain two palettes or two vocabularies.
4. Verify serializer fidelity before wiring a page.
5. Replace one bounded workflow at a time with a recoverable rollback path.
6. Do not declare parity from a screenshot; verify permissions, keyboard behavior, error recovery, and responsive states.

Known convergence work:

- move Jinja raw colors toward the shared token roles;
- translate remaining English UI labels to approved Spanish;
- replace inaccessible `--primary-600` text links with the `--primary-700` role;
- align focus styles with the existing `--focus-ring*` tokens;
- wire React pages only when their backend contracts exist.

## Implementation rules for coding agents

1. Run the project Graph Check before inspecting or changing frontend modules.
2. Read this guide, the relevant OpenSpec requirements, `tokens.css`, and the existing Storybook story before designing.
3. Reuse existing primitives and semantic tokens.
4. Add no dependency unless the approved requirement cannot be met with the existing stack or platform.
5. Add a token only for a repeated semantic role or an approved brand primitive with a real consumer.
6. Keep raw hex values inside `tokens.css` only.
7. Keep code and identifiers in English; keep user-facing copy in approved Spanish.
8. Preserve data contracts and role permissions.
9. Implement the complete relevant state model.
10. Verify the rendered surface at representative widths and with keyboard input before approval.

## Acceptance checklist

### Direction and brand

- [ ] The surface reads as a service-operation workspace, not a generic AI dashboard.
- [ ] Forest, cyan, lime, and graphite follow their defined roles.
- [ ] Lime is not used as small text, focus-only indication, or a white-text button background.
- [ ] Logo usage is restrained and based on a production-quality asset.

### Product fit

- [ ] Navigation matches the shipped information architecture and role access.
- [ ] The assistant's simple mode (the default for every role) keeps its three rail sections — threads, organizational
      projects and the selected project's worktree — names no skill or policy, offers no skills or
      tool-selection control, and keeps each project row's new-conversation control plus overflow menu
      (`Renombrar`, `Contexto y archivos`, `Eliminar proyecto`) reachable by keyboard and touch; an
      archived project's worktree is read-only and says so, and with it selected `Nueva conversación`
      is disabled with its reason named beside it; open threads stay reachable as tabs in this mode
      too, with the tab select and tab close controls operable without hover at phone widths;
      `?modo=clasico` restores the classic view.
- [ ] Dashboard metrics come from verified product data.
- [ ] Emergency, handoff, reply-window, spend-limit, and permission states are explicit.
- [ ] Raw backend state names are translated for users.

### Components and states

- [ ] Components consume semantic tokens and reuse existing primitives.
- [ ] Relevant loading, empty, filtered-empty, stale, disabled, error, success, and permission states exist.
- [ ] Destructive actions name the affected object and provide confirmation or recovery.
- [ ] Tables remain usable and meaningful at narrow widths.

### Accessibility and verification

- [ ] Normal text meets 4.5:1 contrast and meaningful non-text UI meets 3:1.
- [ ] Links on light surfaces use an accessible foreground such as `--primary-700`.
- [ ] Keyboard operation, visible focus, focus recovery, zoom/reflow, and reduced motion are verified.
- [ ] Color is never the only state channel.
- [ ] Storybook and tests cover the relevant state matrix.
- [ ] Verification evidence distinguishes measured, automated, manual, and unverified checks.

## Non-goals

- Figma or a Figma-to-code workflow.
- A new component library or CSS framework.
- A second font stack or a visual rebrand; Inter is the approved UI font and is
  loaded through the tokenized stylesheet boundary.
- Dark mode in the current slice.
- Decorative 3D, glassmorphism, gradients, parallax, or animation systems.
- New backend behavior, permissions, analytics formulas, or API contracts inferred from visual design.
- Premature abstraction of story-local helpers without proven production reuse.
