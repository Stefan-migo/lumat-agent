# Panel Respaldos F2 — Visual evidence (closing round)

Scope: Configuración → Operación → Respaldos (F2 S11/S12/S20). All fixtures are
synthetic Storybook mock data; no production data or production environment was
accessed. Captures were taken locally from the closing-round Storybook build
(`web/storybook-static`) with the Gentle Shell browser.

## Theme and viewport note

`web/DESIGN_SYSTEM.md` defines a **light-only** system with dark shell chrome
(“no dark mode”); there is no dark theme to render honestly. Dark-theme visual
evidence is therefore **BLOCKED/OUT OF SCOPE** for F2 and documented as an
independent product initiative; no dark screenshots are claimed. All captures
below are light theme.

- **Desktop captures:** Storybook iframe layout viewport 1280 px wide (900–1800
  px tall depending on the flow), displayed through a local same-origin wrapper
  scaled to fit the Gentle Shell browser pane (539 px wide) so the complete
  1280 px layout is visible in the screenshot. No CSS within the story was
  overridden for the capture.
- **Mobile captures:** 539×923 pane, below the project `40rem` (640 px) mobile
  breakpoint, so the compact/mobile layout and `Menu` selectors are exercised.
  The older `docs/panel-respaldos-seccion.png` and
  `docs/panel-respaldos-atrasado.png` were replaced with closing-round mobile
  captures.

## Closing-round captures (`docs/evidence-f2/`)

Desktop, light theme:

| File | Flow / state |
|---|---|
| `desktop-light-configured.png` | Configured operational status, key security, history, coverage |
| `desktop-light-unconfigured.png` | First entry without configuration |
| `desktop-light-key-wizard-generated.png` | Browser key generation + private-key download step |
| `desktop-light-key-wizard-custody.png` | Custody confirmation + public-key registration |
| `desktop-light-history.png` | History with verified, invalid and historical-gzip rows |
| `desktop-light-download-reauth.png` | Sensitive-file warning + per-download passphrase reauth |
| `desktop-light-rotation.png` | Public-key replacement / rotation warning |
| `desktop-light-key-loss.png` | Key-loss and local recovery guidance (scrolled) |
| `desktop-light-stale.png` | Respaldo atrasado |
| `desktop-light-unavailable.png` | Información no disponible / partial data |
| `desktop-light-error.png` | Query error with retry |
| `desktop-light-denied.png` | Access restricted to backup owner |
| `desktop-light-locked.png` | Locked before independent backup passphrase |

Mobile, light theme:

| File | Flow / state |
|---|---|
| `mobile-light-configured.png` | Configured operational section (mobile) |
| `mobile-light-unconfigured.png` | First entry without configuration |
| `mobile-light-key-wizard-generated.png` | Key wizard: generated key + download (`Dialog` wrap/actions) |
| `mobile-light-key-wizard-custody.png` | Key wizard: custody + registration |
| `mobile-light-download-reauth.png` | Download warning + reauth dialog |
| `mobile-light-stale.png` | Respaldo atrasado |
| `mobile-light-unavailable.png` | Información no disponible |
| `mobile-light-denied.png` | Acceso restringido |
| `mobile-light-key-loss.png` | Local recovery guidance (scrolled) |
| `mobile-light-error.png` | Query error state with retry (stabilization S7) |
| `mobile-light-history.png` | Backup history table with verified/invalid/historical rows, scrolled to the table (stabilization S7) |
| `mobile-light-rotation.png` | Public-key replacement / rotation warning dialog (stabilization S7) |
| `mobile-light-locked.png` | Locked before the independent backup passphrase (stabilization S7) |

### Reproducing the four stabilization mobile captures

The four captures added in stabilization S7 come from the same local Storybook static
build (`web/storybook-static`, synthetic fixtures only) and are produced by a
committed, offline script (no credentials, no backend, local 127.0.0.1 HTTP server):

```bash
cd web
node scripts/capture-backups-storybook-evidence.mjs
```

Story ids used (title `pages/Settings` + export in
`web/src/stories/pages/Settings.stories.tsx`), opened as
`/iframe.html?id=<story-id>&viewMode=story` at viewport **539×923** (same pane size as
the other `mobile-light-*.png` captures, below the `40rem` mobile breakpoint),
waiting for `document.fonts.ready` and a layout stable across two animation frames:

| Output | Story id |
|---|---|
| `docs/evidence-f2/mobile-light-error.png` | `pages-settings--backups-error` |
| `docs/evidence-f2/mobile-light-history.png` | `pages-settings--backups-history` (`.backups-panel__history` scrolled to the top of the pane) |
| `docs/evidence-f2/mobile-light-rotation.png` | `pages-settings--backups-rotation` |
| `docs/evidence-f2/mobile-light-locked.png` | `pages-settings--backups-locked` |

The script prints the serving origin, browser channel (`chrome` first, then bundled
chromium) and per-story page metrics. Observed run on this worktree: browser `chrome`,
`docScrollWidth == clientWidth` (539) on all four stories; page heights 990/3777/3348/990 px
(viewport screenshot 539×923 per file, matching the existing mobile evidence).
`STORYBOOK_URL` can point to an already-serving Storybook origin instead of the
built-in static server.

## UX review summary

- The four artifacts are explicitly distinguished in copy: panel password,
  independent backup passphrase, private key file `lumat-backup-key.txt`, and
  encrypted backup `.sql.gz.age`.
- The wizard requires the private-key download before enabling the custody
  confirmation, and registration requires the gateway passphrase; the panel
  states that LUMAT does not keep the private key and that an encrypted download
  alone cannot be recovered without it.
- Key loss, rotation, second safe copy, pending-authorization invalidation,
  PostgreSQL-only coverage, absence of media/integral infrastructure recovery,
  and “transfer started / file saved cannot be confirmed by the server” are
  visible in the section and/or dialogs.
- Automated coverage (`BackupsPanel.test.tsx`, `backupsAgeKey.test.ts`,
  `Settings.test.tsx`, `Settings.stories.test.tsx`) covers the complete state
  matrix, copy distinctions, focus/labels, responsive structural CSS, secure
  randomness, custody gating, no private key in network/storage/console, and
  download error handling.
- Residual UX limitation: at very narrow widths the history table remains
  horizontally scrollable inside its wrapper rather than stacking rows into
  cards; no page-level horizontal overflow or overlap was observed. An external
  GUI recovery tool for non-technical users remains a separate initiative.
