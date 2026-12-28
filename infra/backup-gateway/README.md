# Lumat backup gateway sidecar (F2 S3/S4/S6/S7/S8/S10/S13/S17/S21B)

Minimal standalone FastAPI service that owns the backup download authority. It
mounts `/backups` read-only, keeps its own state in `/state` (owner identity,
bcrypt passphrase hash, authorized `age` recipient, `auth_generation`, and
persistent download-limit files), has no database credentials, no media mount,
no Docker socket, no Meta/LLM/SMTP secrets, no public ports and runs as a
non-root read-only container.

The gateway also requires the main API's live panel-owner authorization on every
protected request, so it does not blindly trust a request merely because it
reaches the sidecar: see "Dual authorization" below. Panel login persists a
server-side browser-session row so logout/revocation/expiry reject replayed
signed session cookies even when the remember cookie is absent.

## Deployment wiring

- `infra/Dockerfile.backup-gateway` installs the pinned gateway-only
  requirements from the build-context mirror `app/backup_gateway/requirements.txt`
  (byte-identical to `infra/backup-gateway/requirements.txt`, because
  `.dockerignore` excludes `infra/*`) and copies only `app/__init__.py` and
  `app/backup_gateway/`.
- `infra/docker-compose.prod.yml` adds `backup-gateway` on the `default`
  network, mounts `backups:/backups:ro` and `backup-gateway-state:/state`,
  drops all capabilities, enables `no-new-privileges`, uses a read-only rootfs
  with a `/tmp` tmpfs, and publishes no ports. The main `api` service no longer
  mounts the backups volume.
- `infra/nginx/panel.lumat.cl.conf` routes `/panel/api/backups/` directly to
  `backup-gateway:8000` with proxy buffering disabled, and hides the internal
  endpoints `/panel/api/internal/audit` and
  `/panel/api/internal/backup-access` from the public edge.

Required compose/env names for the two containers (never commit real values):

- `BACKUP_GATEWAY_AUDIT_TOKEN` — shared internal token for both internal API
  endpoints (`/panel/api/internal/audit` and `/panel/api/internal/backup-access`)
  and the gateway clients. Unset refuses requests and fails closed.
- `BACKUP_GATEWAY_PANEL_ACCESS_URL` — internal owner-verification URL; compose
  sets `http://api:8000/panel/api/internal/backup-access`.

Gateway-only env names (defaults in parentheses):

- `BACKUP_GATEWAY_STATE_DIR` (`/state`)
- `BACKUP_GATEWAY_BACKUPS_DIR` (`/backups`)
- `BACKUP_GATEWAY_AUDIT_URL` (unset; compose sets `http://api:8000/panel/api/internal/audit`)
- `BACKUP_GATEWAY_PANEL_ACCESS_URL` (unset; compose sets `http://api:8000/panel/api/internal/backup-access`)
- `BACKUP_GATEWAY_AUDIT_TOKEN` (unset; fail closed)
- `BACKUP_GATEWAY_COOKIE_SECURE` (`false`; production sets `true`)
- `BACKUP_GATEWAY_SESSION_TTL_SECONDS` (900)
- `BACKUP_GATEWAY_TICKET_TTL_SECONDS` (60)
- `BACKUP_GATEWAY_DOWNLOADS_PER_HOUR` (5), `BACKUP_GATEWAY_DOWNLOAD_WINDOW_SECONDS` (3600)
- `BACKUP_GATEWAY_MAX_FAILED_ATTEMPTS` (5), `BACKUP_GATEWAY_FAILED_LOCK_SECONDS` (900)

## Provisioning, transfer and recovery

Passphrases are read from **stdin only** — never argv, environment or logs. The
state file `gateway-state.json` stores a bcrypt hash (0600, atomic write under a
file lock), the authorized public `age1...` recipient, and `auth_generation`; no
plaintext passphrase or private key ever reaches the server.

```bash
# Initial owner + gateway passphrase.
printf '%s\n' "$GATEWAY_PASSPHRASE" | \
  docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  run --rm --no-deps -T backup-gateway \
  python -m app.backup_gateway.cli provision --username <owner>

# Transfer ownership: pipe the NEW owner's passphrase on stdin.
# Rotates passphrase hash, bumps auth_generation (invalidates old sessions/tickets),
# clears public_key/fingerprint/key_version/registered_at, and clears persisted
# download quotas. The new owner must register their own public key.
printf '%s\n' "$NEW_GATEWAY_PASSPHRASE" | \
  ... backup-gateway python -m app.backup_gateway.cli transfer-owner --username <new-owner>

# Recover a lost gateway passphrase (reads new passphrase from stdin; preserves key;
# bumps auth_generation so old gateway sessions/tickets are invalid).
printf '%s\n' "$NEW_GATEWAY_PASSPHRASE" | \
  ... backup-gateway python -m app.backup_gateway.cli recover-passphrase --username <owner>

# Show non-secret state metadata:
... backup-gateway python -m app.backup_gateway.cli status
```

Transfer procedure: run the main API CLI
`python -m app.panel.provision_backup_owner <new-owner>` and the gateway CLI
`transfer-owner` above. Between the two commands the gateway is fail-closed
(old panel owner denied by API; new owner does not match the old gateway owner).
The new owner then opens a gateway session with the new passphrase and registers
a newly generated public key in the panel. Old sessions/tickets stop working as
soon as either side changes; already delivered bytes cannot be recalled.

Run CLI commands against the gateway's own `/state` volume (or `--state-dir` on
an offline volume). The browser generates the age keypair; only the public
recipient is sent to `POST /panel/api/backups/key` (reauthentication, explicit
custody confirmation, and private-key-file download step required; rotation sets
`rotate: true`, increments `version`, and invalidates all pending download
tickets). Losing the private key does not stop operational backup
generation/restore/monitoring; already available `.sql.gz` backups can be
re-authorized/encrypted to the new public key on future downloads.

## Dual authorization lifecycle (S17)

Every protected endpoint requires both:

1. the gateway's independent passphrase session (`POST /session`) and, where
   applicable, passphrase reauthentication for key changes and downloads; and
2. a live panel-owner authorization: the gateway forwards only the browser's
   `session`/`lumat_remember` cookies to the token-protected
   `/panel/api/internal/backup-access` endpoint. That endpoint requires a valid
   signed panel session, an active non-locked user with `backup_owner=true`, and
   rejects revoked/expired remember tokens without rotating them.

Any denial, mismatch, timeout, malformed response, missing token or unreachable
API fails closed (401/503), is audited, and never returns metadata or backup
bytes. Panel logout, panel session revocation/expiry, account deactivation or
lockout, owner capability removal/transfer, owner password change revoking other
remembered sessions, or API unavailability deny new gateway actions; a panel
denial during a pending download revokes the presented ticket. Gateway sessions
and tickets also bind `auth_generation` and a SHA-256 hash of the panel session
cookie.

Gateway state, session-store and ticket-store processes are intended for one
uvicorn worker; persistent file locks keep the hourly quota and single
concurrent-download slot authoritative across restarts and multiple processes.

## API surface

All endpoints are same-origin under `/panel/api/backups` and JSON errors never
include filesystem paths:

- `POST /session` `{passphrase}` → `204` + HttpOnly SameSite=Strict cookie
  `lumat_backup_session` (Path=/panel/api/backups, TTL 900 s).
- `GET /status` → generation/schedule/restore/storage/key metadata and backup
  history. Missing/corrupt/checksum-mismatched manifest entries are reported
  `invalid` and force `system_state="unavailable"` (never healthy). Historical
  files matching `^lumat-\d{8}T\d{6}Z\.sql\.gz$` that are absent from the
  manifest are explicitly `historical_gzip_only` when gzip-valid (never claimed
  as restore-verified); temp/partial/symlink files are excluded.
- `POST /key` `{passphrase, public_key, confirm_custody, rotate?}` → validates
  the age recipient/checksum, records fingerprint/version and audits. Returns
  only public metadata; never the passphrase hash.
- `POST /{backup_id}/authorize` `{passphrase}` → issues a single-use 60 s
  ticket bound to owner, gateway session, backup id, key version/fingerprint,
  panel session hash and `auth_generation` in HttpOnly SameSite=Strict cookie
  `lumat_backup_download` (never in URL or logs). Max 5 authorizations/hour/owner
  and 1 concurrent download.
- `GET /{backup_id}/download` → atomically consumes the ticket and streams the
  stored `.sql.gz` encrypted with **age** via `pyrage.encrypt_io` to the
  authorized public key with constant memory. Response headers:
  `Content-Disposition: attachment; filename="<original>.age"`,
  `Content-Type: application/octet-stream`, `Cache-Control: private, no-store`,
  `Pragma: no-cache`, `X-Content-Type-Options: nosniff`. No plaintext dump bytes
  or persistent `.age` copy are produced; cancellation/disconnect releases the
  concurrency slot and audits interruption. The `.age` file is interoperable
  with the official `age` tool (`age -d -i identity.txt <file>.age > <file>.sql.gz`).
- `GET /health` → internal compose health check.

## Persistent download limits (S21B)

- Hourly authorization timestamps live in `<state-dir>/download-limits.json`
  (mode 0600, atomic write under `<state-dir>/download-limits.lock`), so the
  5/hour/owner policy survives restarts and multiple processes.
- The single concurrent download slot is an OS advisory `flock` held for the
  download lifetime on `<state-dir>/download-slot-<sha256(owner)>.lock`; the
  kernel auto-releases it if the process crashes or disconnects, and errors
  release it explicitly.
- Ownership transfer clears previous authorization timestamps; old slot locks
  are keyed by the previous username. No Redis/external store is used.

## Audit decision

Security-critical pre-actions (session open/fail, key registration/rotation,
download authorization, download start, and panel-access denials) fail closed
with `503` if the internal audit sink is not configured/reachable/rejecting —
no session, key change, ticket, limiter slot charge or response bytes proceed
without the audit write. Completion/interruption audit after bytes have started
streaming is best-effort (logging only the action name, never secrets or payload)
because delivered bytes cannot be retracted. Audit events carry actor, timestamp
(via `audit_log`), action, backup id/filename, key version/fingerprint and safe
result/reason codes; passphrases, private keys, ticket values, backup contents,
secrets and internal paths are stripped by both the gateway client and internal
endpoint. The main API owner-provisioning audit uses
`before={"previous_owner": ...}` / `after={"new_owner": ...}`.
