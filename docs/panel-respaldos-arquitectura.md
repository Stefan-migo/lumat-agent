# Panel Respaldos F2 — Architecture, Threat Model and Tradeoffs

Status: implemented locally on `odd/panel-respaldos-f2` (F2 S1–S15 plus closing round F2.1–F2.6 documentation).
Scope: documentation only; no production deploy, push, PR or merge was performed. Closing-round verification results and review outcomes are tracked in `odd/tasks/panel-respaldos-f2.md`; this document describes the implemented behavior and does not claim unobserved runs.

Related documents:

- [`docs/panel-respaldos-propietario.md`](panel-respaldos-propietario.md) — owner guide (Spanish): key setup, downloads, rotation and local recovery.
- [`docs/panel-respaldos-operacion.md`](panel-respaldos-operacion.md) — deployment, provisioning, permissions, smoke checks, verification scripts and rollback.
- [`docs/panel-respaldos-evidencia-visual.md`](panel-respaldos-evidencia-visual.md) — Storybook story references and captured visual evidence scope.
- [`docs/hardening.md`](hardening.md) — host hardening checklist (§7 backups, §8 monitoring).
- [`infra/backup-gateway/README.md`](../infra/backup-gateway/README.md) — gateway service contract and CLI reference.

## 1. Two-level backup model

LUMAT now has two independent levels with different owners and failure domains:

| Level | Name | What it is | Who can use it | Depends on owner key/passphrase |
|---|---|---|---|---|
| A | Operational backup | Daily `pg_dump \| gzip` of PostgreSQL into the `lumat_backups` volume, 14-day retention, weekly restore drill, 5-minute monitoring | LUMAT operations (host cron and monitoring) | No |
| B | Encrypted downloadable copy | On-demand streaming `.sql.gz` → `age` encryption to the owner's authorized public key, produced by the backup gateway only | Authenticated LUMAT owner through the panel, with an active panel owner session and the independent gateway passphrase | Yes |

Level A stays fully operational if the owner never configures a key, loses the private key, rotates the key, or loses the gateway passphrase. Level B does not create a second dump or a persistent encrypted copy: every download re-reads the existing operational `.sql.gz` and streams it through `age` encryption to the current authorized recipient.

### Level A: operational backup (`infra/backup.sh`, `infra/restore-test.sh`, `infra/monitor.sh`)

`infra/backup.sh` (daily, 03:00 UTC under root cron):

1. Runs `docker compose … exec -T db pg_dump -U lumat -d lumat | gzip` with `set -euo pipefail`, writing to a temporary file `.lumat-<stamp>.sql.gz.tmp` in the same directory.
2. Validates the archive with `gzip -t`.
3. Computes SHA-256 and byte size.
4. Publishes by atomic `mv` (same filesystem rename) to `lumat-<YYYYMMDDTHHMMSSZ>.sql.gz`.
5. Applies retention with `find … -name 'lumat-*.sql.gz' -mtime +14 -delete`.
6. Records the attempt and result in `backups-manifest.json` through `infra/backup_manifest.py`.
7. On any failure, removes the temporary file and records a failed attempt with a safe stage/error.

The manifest is a strict schema-1 JSON document in the same volume, written under an exclusive lock and atomic temp+rename, with no absolute paths or secrets:

- `config`: `backup_schedule`, `backup_timezone`, `restore_schedule`, `restore_timezone`, `retention_days` (the values the scripts implement).
- `backups[]`: `filename`, `created_at`, `size_bytes`, `sha256`, `status` (`ok`).
- `last_attempt`: `at`, `status`, `filename`, `stage`, `error`.
- `last_restore_test`: `at`, `status`, `backup_filename`, `scope` (`["customers", "messages"]`), `error`.

`infra/restore-test.sh` (weekly, Monday 04:00 UTC) restores the newest `lumat-*.sql.gz` into the scratch database `lumat_restore_test`, verifies `customers` and `messages` row counts, and records `last_restore_test` (including the tested filename and explicit scope) in the manifest. It does not claim full application-level recovery: a valid gzip/checksum or a two-table row-count drill is not proof of end-to-end restorability.

`infra/monitor.sh` (every 5 minutes) keeps the `/health` and webhook probes and delegates backup freshness to `backup_manifest.py check-backup`. When a manifest exists, it checks the manifest schema, the last attempt (`failed` is never healthy), the referenced file’s presence, size, SHA-256 checksum and gzip integrity, and its age. Historical backups without a manifest keep working through the filesystem freshness fallback with gzip validation. A missing/corrupt manifest, a failed last attempt, a missing manifest file, a size/checksum mismatch, or invalid gzip fails the probe.

For isolated verification, the operational scripts accept environment overrides whose defaults preserve the compose deployment: `LUMAT_BACKUPS_DIR` (use a directory instead of the `lumat_backups` volume), `LUMAT_DB_CONTAINER` (run `pg_dump`/`psql` directly in that container), `LUMAT_COMPOSE_PROJECT` (default `lumat`), and for the monitor `LUMAT_MONITOR_HEALTH_URL` / `LUMAT_MONITOR_WEBHOOK_URL`. See [`docs/panel-respaldos-operacion.md`](panel-respaldos-operacion.md) §4.8.

### Level B: encrypted gateway download (`app/backup_gateway/`)

The gateway exposes same-origin endpoints under `/panel/api/backups`:

| Method and path | Purpose | Authentication |
|---|---|---|
| `POST /panel/api/backups/session` | Open a gateway session with the owner passphrase | Current panel owner authorization + passphrase |
| `GET /panel/api/backups/status` | System state, schedule, generation, restore drill, key metadata and backup history | Gateway session bound to the panel session cookie + current panel owner authorization |
| `POST /panel/api/backups/key` | Register or rotate the owner public `age1…` key | Gateway session + current panel owner authorization + passphrase re-auth + explicit custody confirmation |
| `POST /panel/api/backups/{backup_id}/authorize` | Issue a single-use, short-lived download ticket | Gateway session + current panel owner authorization + passphrase re-auth |
| `GET /panel/api/backups/{backup_id}/download` | Atomically consume the ticket and stream the encrypted file | Gateway session + current panel owner authorization + ticket cookie |
| `GET /health` | Internal container health check | Compose network only |

Gateway behavior:

- **Dual authorization lifecycle (S17).** Every protected action requires both the gateway’s independent passphrase/session state **and** a current panel owner authorization, checked live against the main API’s token-protected `GET`/`POST /panel/api/internal/backup-access` (gateway env `BACKUP_GATEWAY_PANEL_ACCESS_URL`, default compose `http://api:8000/panel/api/internal/backup-access`, using `BACKUP_GATEWAY_AUDIT_TOKEN` as `X-Lumat-Audit-Token`). The internal endpoint reads the signed panel `session` cookie, validates a presented `lumat_remember` token without rotating or issuing it, and confirms the user is active, not locked, has `backup_owner = true`, and matches the gateway state owner username. Panel logins now also persist a server-side browser-session row (`panel-session:` token hash in `panel_sessions`, hidden from the device list) referenced by the signed cookie; logout revokes that row, the remember row and the signed remember hash, so replaying a stale signed `session` cookie with no `lumat_remember` cookie is denied by both the panel auth dependency and the internal backup-access endpoint. Logout, panel session revocation (`/panel/api/sessions/revoke-all`), panel session/remember expiry, account deactivation, lockout, owner-capability removal or transfer, and an owner password change that revokes other panel sessions all deny new gateway requests. A denial (`401`/`403`) or an unavailable/misconfigured/malformed/timed-out API (`503` `panel authorization unavailable`) fails closed without metadata, cookies or bytes; the failure result is audited (`panel_access_denied` / `panel_access_unavailable`). A panel denial during a download also revokes the presented pending ticket, not merely rejects that request.
- **Session/ticket binding.** Gateway sessions and download tickets record `auth_generation` (from gateway state) and a SHA-256 hash of the signed panel `session` cookie. Requests with a different panel cookie or an outdated `auth_generation` are rejected; an `authorize` ticket is bound to owner, gateway session, backup ID, key version/fingerprint, panel cookie hash and `auth_generation`.
- **Delivered/in-progress bytes policy.** Authorization is enforced at request boundaries: session open, status, key change, download authorization and download start. Once a successful download response has started streaming, bytes already delivered cannot be retracted and the stream is not interrupted mid-flight by a later revocation; any new authorization, download start or pending ticket fails closed. Cancellation, client disconnect, server exception or completion closes the source, stops the encryption worker and releases the concurrency slot; interrupted/completed events are audited best-effort. Ownership transfer rotates credentials, clears the public key and increments `auth_generation`, so no new session, ticket or download can succeed for the previous owner or the previous key; already delivered files remain decryptable only with the corresponding old private key.
- **Backup IDs and safe file access.** Backup IDs must match `^lumat-\d{8}T\d{6}Z\.sql\.gz$`; resolution happens inside `/backups` with `openat`-style directory fd + `O_NOFOLLOW`, rejecting traversal, symlinks, directories and temp/partial files.
- **Honest states.** Status is derived from the manifest and the real directory, never from assumed health. It distinguishes `healthy`, `stale`, `generation_failed`, `unconfigured`, `unavailable`, and partial/invalid data. Historical files matching the backup pattern but absent from the manifest are reported as `historical_gzip_only` (gzip checked, not restore-verified). Entries are only `download_available` when the file is safe and its size/hash/gzip checks pass.
- **Tickets and limits (S7/S21B).** Authorizations are single-use tickets valid for 60 seconds, bound to owner, gateway session, backup ID, key version/fingerprint, panel cookie hash and `auth_generation`. The maximum is 5 authorizations per hour per owner and one concurrent download per owner. Hourly timestamps persist in `<state-dir>/download-limits.json` (mode `0600`, written atomically under an exclusive `download-limits.lock`), and the concurrency slot is an OS advisory `flock` on a per-owner file `download-slot-<sha256(owner)>.lock`, so the limits hold across gateway restarts and multiple processes; no Redis is used. The kernel releases the slot lock automatically if the gateway process crashes, and the endpoint releases it on completion/disconnect/cancel/exception. Ticket and session values live only in `HttpOnly`, `SameSite=Strict` cookies scoped to `/panel/api/backups`; never in URLs, history, Referer or logs.
- **Streaming.** The download endpoint streams `pyrage.encrypt_io` output with a bounded queue between the blocking encryption worker and the HTTP response iterator. No plaintext dump bytes leave the gateway and no persistent `.age` file is written.
- **Response headers.** `Content-Disposition: attachment; filename="<backup>.sql.gz.age"`, `Content-Type: application/octet-stream`, `Cache-Control: private, no-store`, `Pragma: no-cache`, `X-Content-Type-Options: nosniff`.
- **Key rotation and credential recovery.** A new/rotated key increments `key_version` and immediately invalidates all pending download tickets. `recover-passphrase` changes only the passphrase hash and increments `auth_generation`, invalidating existing gateway sessions/tickets while keeping the public key. `transfer-owner` reads the new owner’s passphrase from stdin, increments `auth_generation`, clears `public_key`, `fingerprint`, `key_version` and `registered_at`, and forces the new owner to register their own key. No re-encryption of stored backups is required: future downloads use the current key while the operational backup remains available.

## 2. Deployed architecture and isolation

```
Browser (panel SPA)
  │ same-origin HTTPS
  ▼
nginx (panel.lumat.cl)
  ├─ /panel/api/backups/  ──► backup-gateway:8000  (streaming proxy, no buffering)
  ├─ /panel/api/internal/ ──► 404 at the public edge
  └─ /panel/api/*         ──► api:8000             (panel/API, no /backups mount)
                                      │
                                      ├─ internal token audit POST
                                      └─ internal token panel-owner access GET
                            api DB (PostgreSQL)

backup-gateway
  ├─ /backups (lumat_backups, read-only)
  └─ /state   (backup-gateway-state, writable, gateway-only)
```

Implemented deployment properties:

- **Separate service and image.** `infra/Dockerfile.backup-gateway` starts from `python:3.12-slim-bookworm`, installs only `fastapi`, `uvicorn`, `bcrypt`, `httpx` and `pyrage`, copies only `app/__init__.py` and `app/backup_gateway/`, and runs as non-root UID/GID `10001` (`gateway`). It contains no main-app code or database driver.
- **Minimal runtime.** `backup-gateway` has `read_only: true`, a `/tmp` tmpfs, `no-new-privileges:true`, `cap_drop: [ALL]`, no published ports, no Docker socket, no PostgreSQL credentials, no media volume and no Meta/LLM/SMTP secrets. Its only volumes are `backups:/backups:ro` and `backup-gateway-state:/state`; its only environment variables are the `BACKUP_GATEWAY_*` namespace plus the shared internal token.
- **Main API loses the backups mount.** `infra/docker-compose.yml` no longer mounts the backups volume in `api`. There is no fallback path in the API to read backup files.
- **Nginx routes directly to the gateway.** `/panel/api/backups/` proxies to `backup-gateway:8000` with request/response buffering disabled and long streaming timeouts; `/panel/api/internal/` (including `/audit` and `/backup-access`) is hidden at the public edge. Backup files are never served by nginx static file handling.
- **Gateway-owned state.** The `backup-gateway-state` volume (directory mode `0700`, files `0600`) holds `gateway-state.json` (schema 1, atomic write with file lock) with owner username, bcrypt passphrase hash, authorized public key, SHA-256 fingerprint, key version, timestamps and `auth_generation`; plus `gateway-state.lock`, `download-limits.json`, `download-limits.lock` and per-owner `download-slot-<sha256>.lock` files for persistent download limits. It never stores the plaintext passphrase or any private key.

### Owner capability and CLI provisioning (S5)

Migration `089_backup_owner.sql` adds `users.backup_owner boolean NOT NULL DEFAULT false` and a partial unique index `uq_users_single_backup_owner ON users (backup_owner) WHERE backup_owner`, enforcing at most one backup owner in the database.

- **Migration numbering and integration risk (S21E).** This branch originally created `087_backup_owner.sql`; the concurrent `odd/automatizaciones-notificaciones` branch already uses `087`/`088`, so the local file was renamed to `089_backup_owner.sql` without touching `main` or remote branches. `db/migrate.sh` sorts migration filenames lexically and keys `schema_migrations` by filename stem, so integration must verify that the merged tree has unique migration numbers and no reordering of already-applied versions. Never edit or rename a migration that has already been applied to an environment: if `main` later claims `089` or introduces migrations after `086`, renumber this additive migration on the integration branch before running it on a fresh/updated database. If the old `087_backup_owner` version was applied in a local test database, it is recorded under a different version stem; recreate/reconcile that local DB rather than assuming `089` was applied.
- There is no HTTP endpoint to grant, revoke or transfer the capability. Provisioning is server-side CLI only: `python -m app.panel.provision_backup_owner <username>`.
- The target must be an existing, active admin; the command clears any previous owner and sets the new one in one transaction, then audits `owner.provisioned` (actor `system`) with the fixed payload contract `before={"previous_owner": <username|null>}`, `after={"new_owner": <username>}` (R2-001 resolved; regression tests cover first provisioning and transfer).
- The panel API enforces the capability with `require_backup_owner_json` (deny by default, `403` without the flag); `/panel/api/me` exposes `backup_owner` for UI gating.
- Common admins cannot edit, unlock, deactivate, delete or reset the password of the protected backup-owner account (`_guard_backup_owner`); the owner account is recovered out-of-band by re-running the provisioning CLI on another active admin. When the owner changes their own password, other panel sessions of that owner are revoked.
- The gateway itself does not query the panel database. Its boundary is its own state plus the gateway passphrase plus the main API’s current-owner answer from `/panel/api/internal/backup-access`; the `backup_owner` capability controls panel entitlement and protects the owner account in the main API.

### Safe coordinated owner transfer

The two CLIs must be run in a deliberate order; the intermediate window fails closed:

1. **Panel side:** `python -m app.panel.provision_backup_owner <new-owner>` transfers the DB capability atomically. The previous owner immediately fails panel owner authorization; the new owner has panel entitlement but does not match the gateway state owner yet, so the gateway denies access (`owner_mismatch`/`panel_denied`). No one can use the gateway during the gap.
2. **Gateway side:** pipe the **new** passphrase to `python -m app.backup_gateway.cli transfer-owner --username <new-owner>`. This rotates the passphrase hash, increments `auth_generation`, clears the previous public key/fingerprint/key version/registration date, and invalidates old gateway sessions and pending tickets. `transfer-owner` also clears persisted per-owner download quota timestamps in `download-limits.json`, so prior-owner hourly entries are removed and the new owner starts with a fresh quota.
3. **New owner setup:** the new owner logs in to the panel, opens Respaldos, generates a keypair in their own browser, registers their own public key, and downloads from then on. The previous owner cannot decrypt new downloads even if they kept the old private key, because the gateway has no public key until the new owner registers one and encryption then targets the new key.

If step 2 is delayed, the system remains fail-closed for backup downloads while Level A operational backups, restore drills and monitoring continue. `recover-passphrase --username <owner>` (new passphrase from stdin, owner must match) rotates only the passphrase and increments `auth_generation`, invalidating sessions/tickets while keeping the registered public key.

## 3. Passphrase authority and threat model

### Why the gateway owns passphrase/key authority

The gateway keeps the passphrase hash and authorized public key in its own volume, which the main API does not mount and cannot write. Nginx routes backup operations directly to the gateway, so the main API never sees the passphrase, session cookies or backup ticket cookies (all scoped to `/panel/api/backups` and `HttpOnly`). The gateway also does not trust the API blindly: it asks the API whether the browser still represents the current active backup owner on every protected request, and requires its own independent passphrase session. Consequences under an API-only compromise:

- **Cannot download backups.** The API has no `/backups` mount, no plaintext dump bytes in its database or media volume, and no gateway state. To open a gateway session, obtain a download ticket and pass the download checks an attacker needs the owner passphrase (stored only as a bcrypt hash) plus the owner’s gateway session/ticket cookies and the gateway state volume. A panel session alone is not accepted as a gateway session, and a gateway session alone is rejected unless the current panel owner authorization succeeds.
- **Cannot substitute the public key.** Key registration requires an existing gateway session, current panel owner authorization, a fresh passphrase re-authentication, explicit custody confirmation and a valid canonical `age1…` recipient. The authorized key and its fingerprint live in the gateway state volume, not in the API database or API environment. Rotating the key is audited and invalidates pending tickets. An API-only attacker cannot write the gateway volume, cannot call the key endpoint successfully without the passphrase, and cannot replace the recipient used for encryption.
- **Can still cause limited damage.** An API compromise could DoS the gateway/API (including making panel-owner authorization fail closed), read or alter data the API legitimately owns (including audit rows it is allowed to append), or attempt brute-force passphrase guesses; the gateway rate-limits failed attempts (5 failures → 15-minute lockout by default). If the attacker also controls API secrets/DB it may be able to influence panel-session verification, but still cannot mint a gateway passphrase session, ticket or encryption recipient without the gateway passphrase/state and owner browser access.

### Assets, actors and trust boundaries

Assets: the operational PostgreSQL dump and its contents; the owner’s age private key; the gateway passphrase and its bcrypt hash; the authorized public key and fingerprint; gateway state volume (including persistent download-limit state); audit trail; panel/owner accounts.

Trust boundaries:

1. Public browser ↔ nginx (TLS; panel login and same-origin cookies).
2. nginx ↔ main API (panel session and business data) versus nginx ↔ backup gateway (gateway passphrase session and download ticket).
3. Main API ↔ PostgreSQL (business data, panel sessions, owner capability and append-only audit table); main API has no backup-file access.
4. Gateway ↔ backups volume (read-only) and gateway state volume (read/write, gateway only).
5. Gateway ↔ API internal endpoints (compose network only, shared token header; audit and panel-owner access, both blocked at the nginx public edge).
6. Host/root cron ↔ backups volume (Level A generation, restore drill, monitoring).

Primary mitigations:

| Threat | Mitigation |
|---|---|
| API compromise downloads dumps | No API backups mount; gateway-owned session/passphrase/tickets; same-origin cookie scoping; no API access to gateway state; gateway additionally requires live current panel owner authorization |
| API compromise replaces recipient key to receive future dumps | Gateway-owned key state; re-auth + passphrase + current panel owner authorization + custody confirmation; key rotation invalidates tickets; audit fail-closed |
| Admin self-grants or tampers with owner account | DB partial unique index; CLI-only provisioning; common-admin guards on owner account; deny-by-default capability |
| Unauthorized user lists/reads/downloads | Gateway requires current panel owner authorization on every protected request + passphrase/session; no user enumeration; generic errors; no path leakage; `owner` capability in panel |
| Lost/revoked/transferred panel access keeps working at gateway | Panel access rechecked per request; gateway sessions/tickets bound to panel cookie hash + `auth_generation`; logout/session revoke/expiry/deactivation/lock/transfer/password change denies; panel denial revokes pending ticket; API unavailable fails closed |
| Ticket theft/replay/concurrency | Single-use 60 s ticket in HttpOnly SameSite=Strict cookie; bound to owner/session/backup/key version+fingerprint/panel cookie/generation; atomic consume; persistent one-concurrent slot; persistent 5/hour |
| Path traversal/symlink/temp file serving | Whitelist filename regex; directory-fd open with `O_NOFOLLOW`; regular-file check; temp/partial/symlink excluded from listing and download |
| Plaintext dump exposure on network/disk | Streaming `age` encryption in gateway; no plaintext bytes or persistent `.age` copy; `no-store` headers; no static serving |
| Private key exfiltration | Generated with browser `crypto.getRandomValues` and kept only in the browser; only public key POSTed; never persisted/logged/audited; key file downloaded directly via Blob after generation, with custody confirmation gated on the download step |
| Passphrase brute force | bcrypt hash (default cost 12); 5-failure 15-minute lockout per owner; passphrase from stdin only in CLI; no plaintext in argv/env/logs |
| Tampered/corrupt backups presented as healthy | Atomic temp+rename, `pipefail`, `gzip -t`, SHA-256/size manifest; gateway re-verifies gzip/hash/size; states degrade instead of inventing health |
| Audit tampering/omission around security actions | Internal token endpoint, append-only audit table grants, sanitized fields; pre-actions fail closed (`503`) if audit unavailable |

### Residual risks (explicitly not solved)

- **No offsite / disaster recovery (DR) copy.** Both levels live on the same host/volumes; host, disk or VPS loss destroys both.
- **No media or infrastructure backup.** Level A/B cover PostgreSQL only. WhatsApp/media files in `lumat_media`, env/secrets, nginx/compose configuration, installed packages and host state are not included.
- **Browser or endpoint compromise.** Malware, a compromised browser extension, a stolen unlocked session or a malicious page on the owner device can read the private key file or the passphrase; the browser boundary cannot defend a compromised client. A stolen panel session alone still lacks the gateway passphrase, but malware on the owner device can capture both.
- **Private key loss is irreversible.** LUMAT does not retain the key; lost private key means old `.age` downloads are permanently undecryptable. New downloads of still-retained operational backups remain possible with a new key.
- **Gateway state loss.** Losing `backup-gateway-state` forces reprovisioning owner/passphrase; the authorized public key must be re-registered (or rotated). Old downloads remain decryptable with the owner private key, but pending sessions/tickets, key version metadata and persisted download-limit history are lost.
- **Gateway session/ticket/lockout state is in memory.** Sessions, single-use tickets and passphrase lockout counters are process-local; a restart clears them (invalidating sessions/tickets, which is fail-closed, and resetting lockout counters), and the gateway is designed for a single uvicorn worker for those in-memory structures. Download rate/concurrency limits are persistent across restarts and processes via `download-limits.json` + per-owner `flock` slot files; running multiple workers would still split the in-memory session/ticket store.
- **Panel authorization availability coupling.** The gateway now asks the main API `/panel/api/internal/backup-access` on every protected request. A main API outage, token mismatch, malformed response or timeout makes all gateway operations fail closed (`503`); Level A operational backups/monitoring remain independent.
- **Delivered/in-progress downloads cannot be recalled.** Logout, revocation, transfer or deactivation denies new requests and revokes pending tickets, but bytes already delivered cannot be retracted and a stream already in progress is not interrupted mid-flight by a later panel denial.
- **Audit availability coupling.** Fail-closed pre-actions mean an unreachable/misconfigured API audit sink (`BACKUP_GATEWAY_AUDIT_TOKEN` unset or API down) blocks new sessions, key changes, tickets and download starts. Post-stream completion/interruption events are best-effort because delivered bytes cannot be retracted.
- **Host/root compromise.** Root on the host can read the gateway state, backups and runtime memory, alter compose/nginx or disable auditing; this design isolates the API process, not a compromised host.
- **Retention window.** Because Level B encrypts operational dumps on demand and Level A keeps 14 days, downloadable history is bounded by the operational retention window.
- **Weak passphrase or sharing.** The gateway passphrase is a shared-secret boundary; sharing it or choosing a weak one bypasses the intended single-owner control.
- **Limited restore evidence.** Weekly drill restores into a scratch DB and checks `customers`/`messages` counts only. It does not prove full schema/extension/app-level correctness or that media references are usable. `historical_gzip_only` files have gzip verification only.
- **No independent verification of encryption output at download time** beyond client-side `age -d`; the owner must keep a trusted `age` implementation and verify the public-key fingerprint shown in the panel. The independent recovery script covers the production code path with the official binary but is not run automatically on every production download.
- **Operational scripts and manifest share the backups volume.** Host root controls both; tampering with host scripts or manifest is outside the gateway threat model.
- **No product dark theme.** `web/DESIGN_SYSTEM.md` defines a light-only panel with a dark shell chrome; there is no dark mode to capture or validate. Dark-theme visual evidence is a limitation/independent product initiative, not a claimed screenshot.
- **Migration 089 integration risk.** The local rename avoids the 087/088 collision, but a merge with `main`/other concurrent branches can still collide on 089 or order migrations differently; renumber before applying on shared environments and never rewrite an applied migration.

## 4. Tradeoffs

- **On-demand encryption vs stored encrypted copies.** Level B avoids a second persistent copy and lets key rotation apply to future downloads without re-encrypting data, but relies on the operational backup still existing and on the gateway being up at download time.
- **Gateway sidecar vs API-hosted download.** A separate non-root, read-only, minimal service with its own state removes backup access from the API blast radius, at the cost of a new container, state volume, CLI provisioning, passphrase lifecycle and nginx split routing.
- **Dual authorization vs single sidecar authority.** Requiring both the gateway passphrase session and a live panel owner check means panel logout/deactivation/transfer revokes backup access immediately, and an unavailable API fails closed; the cost is that backup downloads depend on API availability and require both the panel session cookie and the gateway passphrase.
- **Persistent local limits vs Redis.** A JSON file + advisory flock under the gateway state volume meets the 5/hour and one-concurrent limits across restarts/processes without adding a network datastore or another credential, at the cost of filesystem locks and a single shared state volume.
- **Fail-closed audit/authorization vs availability.** Blocking session/key/ticket/download start on audit or panel-authorization unavailability prioritizes accountability and current entitlement; a broken token or API outage makes the owner panel unusable until fixed.
- **Strict manifest/state validation vs resilience.** Corrupt manifests and invalid state degrade to explicit error states instead of guessing health; operators must repair them (`restore`/re-provision) rather than seeing a misleading green status.
- **Browser-only key generation.** Avoids server-side key custody and repo/DB/VPS secret exposure, but makes the browser and owner’s storage responsible for custody, and precludes server-side key recovery by design.
- **Short-lived tickets and rate limits.** 60 s single-use tickets, one concurrent download, 5/hour and 15-minute lockout reduce replay/abuse risk but can interrupt slow/restarted downloads and require re-authorization.
- **Two-level independence.** Keeping Level A free of key/passphrase dependencies guarantees operational continuity even when the owner has not configured or has lost a key; the cost is two operational surfaces and the need to keep the manifest and gateway views consistent.
- **No API fallback.** Deliberately removing the API backups mount avoids an easy circumvention path but means rolling back the gateway/nginx change removes panel download capability (Level A remains intact).

## 5. Cryptographic choices, browser keygen and independent recovery

- **Encryption format: age (X25519 recipients), implemented by `pyrage`.**
  - `pyrage` is the maintained Rust `age` implementation; `pyrage.encrypt_io` streams encryption with constant memory through a bounded writer bridge, so backup size does not translate into memory or temp-disk usage.
  - Recipients are canonical lower-case `age1…` strings validated for shape/length (`≤128`) and bech32 checksum by `pyrage.x25519.Recipient`; fingerprints are SHA-256 hex of the canonical recipient string.
  - The resulting `.sql.gz.age` file is interoperable with the standard `age` CLI (`age -d -i lumat-backup-key.txt <file>.age`).
- **Browser key generation: `@noble/curves` + `@scure/base` (S4/S21C).**
  - `generateAgeKeypair` obtains a fresh 32-byte seed exclusively from `crypto.getRandomValues` (throwing a clear error if secure randomness is unavailable or fails; never `Math.random`), derives the X25519 public key (`x25519.getPublicKey`) and bech32-encodes `AGE-SECRET-KEY-1…` / `age1…` with age-compatible human-readable parts. Unit tests pin an age X25519 known vector and verify randomness use and failure messages.
  - The private key stays in browser memory / the downloaded `lumat-backup-key.txt` file (which also carries non-terminal recovery instructions as comments); only the public key is sent to the gateway. The key wizard disables the custody confirmation checkbox until the private key file has been downloaded, and registration stays disabled until a key is generated, downloaded, custody is confirmed and the passphrase is supplied.
  - The private key is never sent in network requests, stored in localStorage/sessionStorage, logged, audited or written to server temp files; only the public key, fingerprint and metadata are registered.
- **Passphrase storage: bcrypt (default cost 12).** The gateway state stores only the bcrypt hash; `provision`, `transfer-owner` and `recover-passphrase` read the passphrase from stdin only. The plaintext passphrase travels only in the HTTPS request body to the gateway and is never persisted, logged or audited. `transfer-owner` and `recover-passphrase` increment `auth_generation` to invalidate in-memory sessions/tickets.
- **Gateway state file.** Atomic write (temp file + `fsync` + `os.replace` + directory fsync) under an exclusive `flock`, mode `0600`, directory `0700`; includes `auth_generation`; no plaintext secrets or private keys. Download limits persist atomically in `download-limits.json` under a separate lock.
- **TLS and cookies.** Production sets `BACKUP_GATEWAY_COOKIE_SECURE=true`; session/ticket cookies are `HttpOnly`, `SameSite=Strict`, scoped to `/panel/api/backups`. Nginx terminates TLS and forwards same-origin requests directly to the gateway.
- **Independent recovery proof (S18, `scripts/verify_f2_recovery.py`).**
  - The script runs a synthetic-only end-to-end path: isolated tmpfs PostgreSQL with synthetic schema/data → real `infra/backup.sh` operational backup → browser keygen via the actual frontend module/Node → public-key registration through the in-process gateway API → ticket-authorized download → decryption with the official FiloSottile `age` CLI binary `v1.4.0` downloaded and checksum-verified inside a throwaway temp directory (never a global tool install and never pyrage as decryptor) → exact bytes/SHA-256 comparison and `gzip -t` → restore into a second isolated PostgreSQL container verifying tables/data/relations/constraints/queries. It also covers wrong key, truncated/tampered ciphertext, key rotation/new key after loss, new download of a still-available operational backup, and operational backup/restore/monitor continuity without any client key. Synthetic private keys are written only as `0600` temp files, never printed or committed, and are deleted in cleanup along with containers and temp files.
  - How to run and the distinction between file recovery, database restore and full application recovery are documented in [`docs/panel-respaldos-operacion.md`](panel-respaldos-operacion.md) §5.1.

## 6. Audit model

- The gateway posts security events to the main API’s internal endpoint `POST /panel/api/internal/audit` using `BACKUP_GATEWAY_AUDIT_TOKEN` in the `X-Lumat-Audit-Token` header (constant-time compare). If the token is unset the endpoint refuses all requests (`503`); nginx returns `404` for `/panel/api/internal/` at the public edge, so the sink is reachable only on the compose network.
- The gateway also calls the token-protected `GET`/`POST /panel/api/internal/backup-access` with the browser’s signed panel cookies (forwarding only `session` and `lumat_remember`, never gateway session/ticket cookies) to verify current panel owner entitlement. Both internal endpoints share `BACKUP_GATEWAY_AUDIT_TOKEN` and are hidden at the public edge.
- Events are written through `record_audit` into the append-only `audit_log` table (`app` role has INSERT/SELECT only), with actor, timestamp, action, entity `backup`, backup id/filename (when safe), and safe result/reason codes. Actions include session open/failure, status denial, key change request/registration/rotation/failure, download request/authorization/failure, download start/completion/interruption; panel denial/unavailability and invalid/expired sessions are audited as safe result codes (`panel_access_denied`, `panel_access_unavailable`, `session_required`, `session_invalid`).
- Owner provisioning/transfer records `owner.provisioned` with entity `user`, actor `system`, and the fixed payload contract `before={"previous_owner": <username|null>}`, `after={"new_owner": <username>}`; R2-001 is resolved with regression tests (no history rewrite).
- Remote events cover both the gateway client and the internal endpoint: keys containing `pass`, `secret`, `private`, `ticket`, `token`, `password`, `credential`, `content` or `path` are dropped; strings are newline-normalized, absolute paths replaced with `[path]`, and length-capped (240 chars). Passphrases, private keys, ticket values, backup contents, secrets and unnecessary internal paths are never stored.
- **Fail-closed pre-actions:** session open/failure, key registration/rotation, download authorization and download start must successfully write the audit event before the action proceeds (no session, key change, ticket, limiter charge or response bytes otherwise). Panel owner authorization denials/unavailability also emit a required audit event before rejecting.
- **Best-effort completion:** after bytes start streaming, completion/interruption audit is best-effort (logging only the action name) because already-delivered bytes cannot be retracted. Interrupted/cancelled downloads release the concurrency slot and record `backup.download_interrupted` when possible.
- The audit trail records actions and results; it never asserts that the client saved or kept the downloaded file.

## 7. Independent initiatives (out of scope for F2)

These are tracked as separate initiatives; F2 does not implement them:

1. **DR / offsite storage.** Replicate operational backups (and/or encrypted copies) to independent storage/host, define RPO/RTO, retention, encryption-at-rest, access control and periodic offsite restore tests.
2. **Media backup.** Back up the `lumat_media` volume / WhatsApp media objects with their own retention and restore procedure; the PostgreSQL dump references media but does not contain the files.
3. **Cron reconciliation.** Make cron installation declarative/idempotent for backup, restore-test and monitor jobs, and reconcile the manifest’s reported schedule/timezone/retention against the actual host crontab and scripts; alert on drift.
4. **Deeper restore tests.** Expand beyond scratch-DB `customers`/`messages` counts: full schema/migration version checks, broader table/sequence/extension verification, application-level smoke against a restored staging instance, media-reference checks, key-loss/rotation drills and documented recovery time.
5. **External GUI recovery tool.** The owner guide documents `age` CLI recovery and notes that non-terminal users need a trusted age-compatible tool or IT help. LUMAT does not ship a GUI recovery app or recovery upload service; such a tool, if pursued, must stay local/offline-friendly and never receive the private key or encrypted backup over an untrusted service.
6. **Dark theme.** `web/DESIGN_SYSTEM.md` currently defines a light-only system with dark shell chrome, not a dark mode. Dark-theme support and its visual evidence remain a product-level initiative; no dark screenshots are claimed.

## 8. Delivery, evidence and review status

- **Visual evidence (S20).** Closing-round captures are committed under `docs/evidence-f2/` (desktop 1280px layout and mobile 539×923, light theme) for configured/unconfigured/key wizard/custody/history/download reauth/rotation/key loss/stale/unavailable/error/denied/locked flows; `docs/panel-respaldos-seccion.png` and `docs/panel-respaldos-atrasado.png` were replaced with closing-round mobile captures. The stabilization round completed the four missing mobile captures (`mobile-light-error`, `-history`, `-rotation`, `-locked`) via `web/scripts/capture-backups-storybook-evidence.mjs`; the scroll/accessibility evaluation is in [`docs/panel-respaldos-evaluacion-ux-accesibilidad.md`](panel-respaldos-evaluacion-ux-accesibilidad.md) and the conceptual external recovery GUI proposal in [`docs/panel-respaldos-recuperacion-externa.md`](panel-respaldos-recuperacion-externa.md). Theme limitation: the repository design system is light-only, so dark-theme screenshots are not claimed; see [`docs/panel-respaldos-evidencia-visual.md`](panel-respaldos-evidencia-visual.md).
- **Container integration (S19).** `scripts/verify_f2_containers.py` is present and was run end-to-end across closing runs (latest rc=0, 238.7 s, project `lumatf2c-486020-03b00c56`, 4 services, 131 audit rows, 0 leaked synthetic secrets, cleanup issues 0) against an isolated disposable production-compose stack; see [`docs/panel-respaldos-operacion.md`](panel-respaldos-operacion.md) §4.9 for the verified checks and cleanup evidence.
- **Independent recovery (S18).** `scripts/verify_f2_recovery.py` plus its helper `scripts/f2_keygen_recovery.mjs` were executed end-to-end in the closing round (exit 0, ~14 s with official age v1.4.0 checksum verified): exact dump/decrypted SHA-256 match, isolated restore 10/10 queries and 5/5 constraints, wrong/truncated/tampered/old-key failures, rotation download, and operational continuity without client key. Run instructions and scope are in [`docs/panel-respaldos-operacion.md`](panel-respaldos-operacion.md) §5.1.
- **Native review status (S16).** From `odd/tasks/panel-respaldos-f2.md` L3/L5: the owner-capability candidate `59f76d1f1` was **approved** by RDD native review (lineage `review-f670028193b83e95`, authority burned) with non-blocking advisory R2-001, now resolved (`previous_owner`/`new_owner`). The gateway candidate `fc1f6ed92` was **not approved**: provider stop `lens_context_budget_exceeded` (31 files; no authority created); splitting/re-review requires an owner decision. Closing slice review lineage `review-16ebd9582f315988` (base `e3b9eb09b`) found CRITICAL `R4-001` plus advisories `R3-001`/`R3-002`; correction `2e4a26f96` was rejected by targeted validation for regressions, then fixed in `dc05d00e5`. The authority is **escalated / native_stop_required**; it was not reset, abandoned or retried. Infra/frontend/docs commits from the first round were not individually reviewed.
  - **Recorded final state (A18/A19; supersedes the earlier BLOCKED note above, which is kept as history).** The escalated authority was released with the official `gentle-ai review repair` disposition (A1; does not approve the candidate). The corrected scope was then reviewed slice by slice on auxiliary branch `review/panel-respaldos-f2-slices`: **S1–S14 all approved with authority burned**; **S15 evaluated as passive** (docs/evidence only, no native lineage required). Final gates ran on that tree: `scripts/test.sh quick` exit 0, `scripts/test.sh full` exit 0, frontend `npm ci` → `npm run build` → `npm test` exit 0 (132 files, 1790 tests), `scripts/verify_f2_recovery.py` exit 0, `scripts/verify_f2_containers.py` exit 0, compose dev/prod config exit 0. F2 was therefore technically closed and eligible for the owner's publication decision; no push/PR/merge/deploy/VPS occurred.
  - **Advisory follow-up and later work.** Every recorded advisory (69 findings across S3–S14, owner-capability candidate, rejected lineage, A2 candidate and the stabilization review `review-8b1f92e80e7a423c`, deduplicated to 60 rows) is tracked with status, evidence and an individual disposition in [`docs/panel-respaldos-advisories.md`](panel-respaldos-advisories.md). None is blocking for eligibility; one advisory (S4 R4-005, remember-credential precedence in `app/panel/deps.py` and `internal_audit.py`) remains present in code and needs the owner's accept-or-schedule decision.
  - **Local stabilization round (Etapa 2).** After the owner's NO-GO for publication, two authorized corrections landed locally on `odd/panel-respaldos-f2`: `076d968e6` + `08d621c8e` guarantee download-slot release on cancellation (S3 R3-002) and `5a828e082` + `08d621c8e` isolate the synthetic container environment and guard pre-existing volumes (S11 R1-002/R1-003), together with the related allowlist regression (DOCKER_TLS_VERIFY/DOCKER_CERT_PATH). `scripts/verify_f2_containers.py` has **not** been re-executed since those corrections; re-verification and publication remain parent/owner decisions.
- **Naming note — two different “F1”.** The F2 review-chain slice labelled “F1” (commit `7ba9ec806`, gateway hardening: `app/backup_gateway/config.py`, `crypto.py`, `storage.py`) is **unrelated** to the historical panel white-screen fix “F1” (`Case.service` NULL → `motivoAccent` TypeError; commits `be65e6a1` + `da871c8c`, PR #318, released in v2026.09.4 `12ccfd43`).
