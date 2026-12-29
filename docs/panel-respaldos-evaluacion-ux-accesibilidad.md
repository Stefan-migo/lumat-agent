# Panel Respaldos F2 — Scroll and accessibility evaluation (S7 / S20)

Scope: Configuración → Operación → Respaldos (`web/src/components/pages/BackupsPanel.tsx`,
`BackupsPanel.css`, rendered from `Settings.tsx:1147`) evaluated against
`web/DESIGN_SYSTEM.md`, the existing 22 PNG captures in `docs/evidence-f2/` plus the four
stabilization mobile captures (`mobile-light-error|history|rotation|locked.png`).
**Evaluation only — no code was changed.**

Method: source reading (`BackupsPanel.tsx`, `BackupsPanel.css`, `Dialog.tsx`,
`primitives.css`, `tokens.css`, `DESIGN_SYSTEM.md`) and a local Playwright probe against the
offline Storybook static build (`web/storybook-static`, synthetic fixtures) at viewport widths
320, 375 and 539 px, 923 px tall. Numbers below are the probe's observed values, not estimates.

## 1. Horizontal scroll at narrow widths

Measured document and history-table metrics (`pages-settings--backups-history`,
`pages-settings--backups`, which render the same status + key + history + coverage stack):

| Viewport | `documentElement.scrollWidth` | `clientWidth` | `.backups-panel__table-wrap` scrollWidth | wrapper clientWidth | `overflow-x` | table width |
|---|---|---|---|---|---|---|
| 320 px | 320 | 320 | 557 | 254 | `auto` | 557 |
| 375 px | 375 | 375 | 557 | 309 | `auto` | 557 |
| 539 px | 539 | 539 | 557 | 473 | `auto` | 557 |

- **Page level: no horizontal overflow** at any tested width (`scrollWidth == clientWidth`);
  the section stays inside the viewport, matching `DESIGN_SYSTEM.md:685` (“wrap or stack at
  narrow widths without letting the section scroll horizontally”).
- **Table level: the history table scrolls sideways inside its wrapper**
  (`BackupsPanel.css:38-39` `max-width: 100%; overflow-x: auto;` and `.table { min-width: 36rem }`,
  reduced to `32rem` below `40rem` at `BackupsPanel.css:73`; wrapper markup at
  `BackupsPanel.tsx:826`). At 320/375 px the wrapper shows roughly 46%/55% of the table width,
  so the download column sits partially off-screen until the user scrolls the wrapper
  (visible in `docs/evidence-f2/mobile-light-history.png`).
- The wrapper is **not a named/focusable scroll region**: no `tabindex="0"`, no
  `role="region"`, no `aria-label`. Keyboard users can still reach the download buttons, but
  they cannot focus and arrow-scroll the region itself.
- Residual UX limitation already recorded in `docs/panel-respaldos-evidencia-visual.md`:
  rows are not stacked into cards at very narrow widths (the design system asks for stacking
  in other page-architecture entries, e.g. `DESIGN_SYSTEM.md:679` for the capture-question
  table). For Respaldos (`:685`) the stated requirement is no section-level horizontal scroll,
  which holds.
- Other wide content: no other overflow found; the recovery-guide `<pre>` uses its own
  `overflow-x: auto` (`BackupsPanel.css:31`) inside the `<details>`.

**Recommendations (scroll):**

1. Below `40rem`, render the history as stacked per-row blocks (or a compact card list) so
   the download action is visible without sideways scrolling; keep the table for ≥ `40rem`.
2. If the scrollable wrapper is kept, make it an accessible scroll region
   (`role="region"`, `aria-label="Historial de respaldos"`, `tabindex="0"`, visible focus ring)
   and add a scroll hint near the header.

## 2. Touch targets

Measured bounding boxes inside `.backups-panel` at 375 px:

| Control | Height (px) | Width (px) |
|---|---|---|
| Panel action buttons (`Actualizar estado`, `Reemplazar clave pública`, `Copiar guía de recuperación`, `Descargar cifrado`) | 38 | 177 / 309 / 283 / 176 |
| Locked state primary button (`Desbloquear`) | 34 | 309 |
| Dialog actions (`Cancelar`, `Registrar clave pública`) | 34 | full width below `40rem` (`BackupsPanel.css:68-70`) |
| Dialog close (icon button, `Dialog.tsx:64`) | 30 | ~30 |
| Custody checkbox `<input>` | 20 | 20 (inside a `<label>` 341×82 → clickable target is the label) |
| Inline “age” link in the recovery guide text (`BackupsPanel.tsx:797`) | 16 | 24 |

- `DESIGN_SYSTEM.md:725` sets a minimum control height of **40 px** and prefers a 44×44 target
  for frequent/risky actions. Panel buttons (38 px) and especially dialog actions (34 px),
  `Desbloquear` (34 px) and the dialog close button (30 px) fall short of 40 px.
- The checkbox's own box is 20×20, below the 24×24 WCAG 2.5.8 minimum, but it is wrapped in a
  full-width `<label>` (`BackupsPanel.tsx:903-911`) whose clickable area is 341×82, so the
  effective target passes; the visual box is still small for coarse pointers.
- The inline “age” link is an inline text link inside a sentence (exempt from target-size
  minimums); it opens in a new tab with `rel="noreferrer"` and no visual/new-window hint.

**Recommendations (touch):**

1. Raise `.btn` inside `.backups-panel` (and the shared dialog action row) to ≥40 px, ideally
   44 px, and give `.dialog__close` a ≥40 px hit area.
2. Keep the checkbox label wrapping; enlarge the box to 24 px for coarse pointers.
3. Add an accessible hint (or `aria-label` suffix) on the external “age” link.

## 3. Keyboard, focus and dialogs

- **Focus visibility**: first `Tab` lands on the shell's “Saltar al contenido” link with a
  `2px solid rgb(171, 195, 51)` outline; inside the key wizard dialog focus shows
  `2px solid rgb(37, 111, 81)`. `.backups-panel__guide > summary:focus-visible` is styled at
  `BackupsPanel.css:27`; buttons/inputs use the shared tokens (`primitives.css:113-115, 207`,
  `DESIGN_SYSTEM.md:887`).
- **Tab order** (rotation wizard dialog, 375 px): close → `Generar par de claves` →
  `Descargar clave privada` → checkbox → passphrase input → `Cancelar` → `Registrar clave pública`.
  This matches the visual order and the custody gating (the checkbox stays disabled until the
  private-key download is recorded — `BackupsPanel.tsx:903-906`, verified by
  `Settings.test.tsx`/`BackupsPanel.test.tsx`).
- **Dialog implementation**: native `<dialog>` opened with `showModal()` (`Dialog.tsx:29-39`),
  `aria-modal="true"`, `aria-labelledby` pointing at the dialog title `<h2>` (`Dialog.tsx:44-52`).
  Probe on Chrome: `dialog.matches(":modal") === true`, `focusInsideDialog` on open = true, and
  `Escape` closes it (`onCancel` → `onClose`, `Dialog.tsx:49-53`; `dialogOpen: false` after Escape).
- **Focus trap**: no JS focus trap; it relies on the native modal. In the probe, the 7th `Tab`
  left the document (`document.activeElement` became `<body>`, i.e. browser chrome) and the next
  `Tab` re-entered at the close button, instead of wrapping from the last action straight to the
  first control inside the dialog. `DESIGN_SYSTEM.md:777` asks dialogs to “trap it while open …
  and restore focus on close”.
- **Initial focus**: the dialog opens with focus on the **close (X) button** (the button with
  empty text in the probe), not on a meaningful first control.
- **Focus restoration on close**: the Storybook story opens the dialog programmatically on mount
  (no trigger button had focus), so after `Escape` focus lands on `<body>`; in production the
  dialog is opened from a trigger button and native `dialog.close()` should restore focus to it,
  but that path is not asserted by the probe.
- **Fixed bottom navigation**: at 375×923 `.panel-shell__footer-nav` is a fixed 56 px bar
  (`top: 867`). In the history fixture the last `Descargar cifrado` button, scrolled into view,
  sits at y 415–453 — not covered. No covered focused control was observed, but this was only
  checked for this fixture.

**Recommendations (keyboard/dialogs):**

1. Add an explicit focus trap/wrap inside the dialog (or verify native wrap in a headed browser)
   so repeated `Tab` never exits to browser chrome; restore focus to the trigger on close.
2. Set a meaningful initial focus (first form control or the dialog title/primary action) rather
   than the close button.
3. Add an automated keyboard test for the dialog: `Escape` closes, focus stays inside, focus
   returns to the trigger.

## 4. Semantics: roles, labels, headings, live regions

- **Section landmarks**: each state renders `<section className="backups-panel" aria-label="Respaldos">`
  (`BackupsPanel.tsx:560, 570, 607, 622, 691`).
- **Labels**: controls use labelled primitives — `Input label="Passphrase de respaldos"`
  (`BackupsPanel.tsx:588, 917, 958`), the custody checkbox has a wrapping `<label>` with full
  text (`:903-911`); the per-row download buttons carry
  `aria-label="Descargar respaldo cifrado <filename>"` (`:840`); the generated public key has
  `aria-label="Clave pública generada"` (`:891`); icon-only dialog close is labelled “Cerrar”
  (`Dialog.tsx:61-66`).
- **Headings**: the panel contains four `H2` cards — `Estado general`, `Seguridad de descargas`,
  `Historial de respaldos`, `Cobertura` — plus the dialog `H2` title
  (`Reemplazar clave pública` / `Configurar clave pública`). No skipped levels inside the
  panel; the Settings page owns the page-level title.
- **Live regions**:
  - status notices: `role="status"` for the transient download/key notices
    (`BackupsPanel.tsx:692-693`), the private-key-download notice (`:894`), the partial-data
    notice (`:711`) and the locked screen (`:579`);
  - errors: `role="alert"` on the denied/error screens (`:611`, `:626`) and on
    `wizardError`/`downloadError`/`sessionError` (`:595`, `:924`, `:965`);
  - loading: `StateMessage role="status"` (`:562`).
  No live region is present on the plain configured/history screens until a notice appears,
  which is correct (they are inserted when triggered); the probe confirmed `role=alert` for
  error/denied and `role=status` for locked.
- **Copy clarity**: the four artifacts (panel password, backup passphrase, private key file,
  encrypted `.sql.gz.age`) are explicitly distinguished (`BackupsPanel.tsx:584, 787-790, 880-882`).

**Recommendations (semantics):**

1. Add `aria-atomic="true"` (or ensure the whole notice text lives inside the status node) on
   the `role="status"` notices so screen readers announce the full sentence.
2. Name the scrollable history region (see §1) and give the table a `<caption>` or
   `aria-label` (“Historial de respaldos”).
3. Keep the dialog title as the `aria-labelledby` target (already done) and consider
   `role="document"`/description wiring for the long custody copy.

## 5. Color and contrast (light-only tokens)

Computed foreground/background pairs from the rendered history screen at 375 px, contrast
ratios computed with the WCAG relative-luminance formula:

| Sample | Font size | Contrast |
|---|---|---|
| `.backups-panel__meta` / `__muted` (`rgb(90,100,105)` on `rgb(232,235,228)`) | 13.6 px | 5.04:1 |
| `.backups-panel__blocked` danger text (`rgb(183,28,28)`) | 12 px | 5.45:1 |
| badge `Verificado` (`rgb(27,94,32)` on tint `rgb(232,245,233)`) | 13.6 px | 7.00:1 |
| badge `Inválida` (`rgb(183,28,28)` on tint `rgb(253,236,234)`) | 13.6 px | 5.74:1 |
| badge `Histórico (gzip verificado)` (`rgb(143,84,6)` on tint `rgb(254,243,199)`) | 13.6 px | 5.48:1 |
| table cells / body (`rgb(17,26,46)`) | 12–15.2 px | 14.40:1 |

All sampled text pairs pass WCAG AA for normal text (≥ 4.5:1); the smallest value is 5.04:1
for muted meta text. `--brand-lime` is not used as small text or a white-text button background
(`DESIGN_SYSTEM.md:252, 909`). The system is **light-only** (`DESIGN_SYSTEM.md:25`); contrast in
a dark theme is out of scope and no dark evidence is claimed.

## 6. Form input font size on phones

Probe on the locked screen at 375 px: the passphrase `<input>` computes `font-size: 16px`
(height 38 px), meeting `DESIGN_SYSTEM.md:845` (“on phones, form controls never render below
16px”). Panel action buttons are 13.6 px text — acceptable for labels, not inputs.

## 7. Summary of findings

| Area | Result |
|---|---|
| Page-level horizontal overflow | Pass — `scrollWidth == clientWidth` at 320/375/539 px |
| History table scroll | Wrapper scrolls horizontally (557 px table in 254/309/473 px wrapper); not a named/focusable region; rows do not stack below `40rem` |
| Focus visibility | Pass — visible focus ring measured on shell link and dialog button |
| Touch targets | Panel buttons 38 px, locked/dialog actions 34 px, dialog close 30 px — below the 40 px minimum (`DESIGN_SYSTEM.md:725`); checkbox 20 px inside 341×82 label; inline “age” link 24×16 (inline exemption) |
| Keyboard order & dialog | Logical order; native modal with `aria-modal` + labelled title + `Escape` close; no explicit focus wrap (7th `Tab` exits to browser chrome); initial focus on close button; focus restore on close not proved by the probe |
| ARIA labels / roles / headings | Section `aria-label`, labelled inputs, labelled icon button, per-row download `aria-label`, four `H2` card headings, dialog `H2` |
| Live regions | `role="status"` for notices, `role="alert"` for errors, `role="status"` loading; recommend `aria-atomic` |
| Contrast (light) | All sampled text pairs ≥ 4.5:1 (min 5.04:1) |
| Phone input font size | 16 px (pass) |
| Dark theme | Not supported by the design system; out of scope |

## 8. Priorities (evaluation only, not implemented)

1. (Medium) Stack history rows into cards below `40rem`, or make the scroll wrapper an
   accessible, named, focusable region.
2. (Medium) Bring panel/dialog touch targets to ≥40 px (prefer 44 px) and enlarge the dialog
   close hit area.
3. (Medium) Dialog keyboard hardening: explicit focus wrap, meaningful initial focus, verified
   focus restoration on close.
4. (Low) `aria-atomic` on status notices; table caption/region label; new-window hint on the
   external “age” link.

No automated test was added or modified for these findings in this task; the existing frontend
tests (`BackupsPanel.test.tsx`, `backupsAgeKey.test.ts`, `Settings.test.tsx`,
`Settings.stories.test.tsx`) were not re-run here.
