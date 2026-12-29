# Panel Respaldos F2 — Operations Guide (deploy, provisioning, checks, rollback)

Scope: local/staging-safe deployment, verification and rollback guide for F2 S1–S15 and the closing round F2.1–F2.6. **This document is documentation only.** F2 was implemented locally on `odd/panel-respaldos-f2` with no production access, no push/PR/merge and no production change. Do not run these steps against production without a separate, explicitly approved change and the deploy rules in [`docs/ops.md`](ops.md) §2.1/§2.2.

Related documents:

- [`docs/panel-respaldos-arquitectura.md`](panel-respaldos-arquitectura.md) — architecture, threat model, closing-round behavior and tradeoffs.
- [`docs/panel-respaldos-propietario.md`](panel-respaldos-propietario.md) — Spanish owner guide.
- [`docs/panel-respaldos-evidencia-visual.md`](panel-respaldos-evidencia-visual.md) — visual evidence scope and Storybook story references.
- [`infra/backup-gateway/README.md`](../infra/backup-gateway/README.md) — gateway API/service summary.
- [`docs/hardening.md`](hardening.md) — host hardening checklist (§7 backups, §8 monitoring).

All commands assume the repository layout `infra/`, `db/`, `app/` and compose project name `lumat`. When using the prod override, export `GIT_SHA` first (`GIT_SHA="$(git rev-parse --short HEAD)"`), because `infra/docker-compose.prod.yml` interpolates it; and add `</dev/null` to any `docker compose exec` fed through a script over stdin.

---

## 1. What the F2 change deploys

| Area | Change | Safety property |
|---|---|---|
| Migration | `db/migrations/089_backup_owner.sql` adds `users.backup_owner` (default `false`) and partial unique index `uq_users_single_backup_owner` (`WHERE backup_owner`) | Additive; no existing admin becomes owner automatically; at most one owner at DB level. Local rename avoids the 087/088 numbers used by concurrent branch `odd/automatizaciones-notificaciones`; integration renumbering risk remains (see §4.1) |
| API capability | `require_backup_owner_json`, `/panel/api/me` flag, common-admin guards around the protected owner account, owner password change revokes other panel sessions | Deny by default; no API route grants/revokes the capability |
| Owner CLI | `python -m app.panel.provision_backup_owner <username>` | Provision/transfer/recover owner out-of-band; audits `owner.provisioned` (actor `system`) with `before={"previous_owner": …}` / `after={"new_owner": …}` |
| Gateway service | `backup-gateway` sidecar, `infra/Dockerfile.backup-gateway`, `app/backup_gateway/` | Non-root UID 10001, read-only rootfs, `tmpfs /tmp`, drop ALL caps, `no-new-privileges`, no published ports, no Docker socket, no DB/media/Meta/LLM/SMTP secrets |
| Panel owner authorization | Gateway internal client `app/backup_gateway/access.py` calls main API `/panel/api/internal/backup-access` on every protected action | Dual authorization: gateway passphrase/session **and** live current panel owner session; logout/revocation/expiry/deactivation/lock/transfer/password change denies; API unavailable fails closed `503`; sessions/tickets bound to panel cookie hash + `auth_generation` |
| Persistent download limits | `DownloadLimiter` under `/state`: `download-limits.json` + `download-limits.lock` + per-owner `download-slot-<sha256>.lock` | 5 authorizations/hour/owner and 1 concurrent download hold across restarts and processes; advisory lock auto-releases on crash/disconnect; no Redis |
| Volumes | `backups:/backups:ro` and `backup-gateway-state:/state` on gateway only; API no longer mounts `backups` | API compromise has no backup byte access; named backups volume is `lumat_backups`; gateway state persists owner/key/`auth_generation` and limit state |
| Nginx | `location ^~ /panel/api/backups/` proxies directly to `backup-gateway:8000` with buffering off; `location ^~ /panel/api/internal/` returns 404 at the public edge | Gateway owns backup auth/download; both internal audit and panel-owner access sinks stay compose-internal; no static backup serving |
| Audit sink | `POST /panel/api/internal/audit` in main API, `BACKUP_GATEWAY_AUDIT_TOKEN` shared header `X-Lumat-Audit-Token` | Token-only, constant-time compare; unset token fails closed (`503`); public edge hides it; panel denials/unavailability and invalid sessions are audited |
| Backup infra | `infra/backup.sh`, `infra/restore-test.sh`, `infra/monitor.sh`, `infra/backup_manifest.py` | Atomic temp+rename, `pipefail`, `gzip -t`, SHA-256 manifest; restore drill record; manifest-aware monitor with historical fallback; isolated env overrides preserve production defaults |
| Frontend | `BackupsPanel` under Configuración → Operación → Respaldos, browser age key generation | Private key generated with `crypto.getRandomValues` and never leaves browser; download key file required before custody confirmation; streaming download flow; explicit custody and sensitive-file confirmations; light-only design system |
| Verification scripts | `scripts/verify_f2_recovery.py` + `scripts/f2_keygen_recovery.mjs`; `scripts/verify_f2_containers.py` | Independent age CLI recovery proof (§5.1) and disposable production-compose container integration proof (§4.9); both use synthetic data only and clean up their resources |

---

## 2. Pre-deployment preparation

1. Confirm you are on a local/staging worktree with no production credentials or production `.env`.
2. Record the current state and image references (rollback point), and never delete volumes:
   - `infra/docker-compose.yml` / `infra/docker-compose.prod.yml`
   - `infra/nginx/panel.lumat.cl.conf` (or the built `lumat-nginx` image)
   - database schema version (`db/migrations` applied up to 086 before this change; check the actual `schema_migrations` max version in your environment)
3. Generate an internal audit token and set it in `infra/.env` (gitignored, mode 600) for the deployment environment:

```bash
openssl rand -hex 32    # use the output as BACKUP_GATEWAY_AUDIT_TOKEN in infra/.env
```

   `BACKUP_GATEWAY_AUDIT_TOKEN` is declared in both `api` and `backup-gateway` services. **If it is unset**, the internal audit and backup-access endpoints refuse requests and the gateway fails closed for session open, key changes, authorization and download start. Never commit the real value.
4. Confirm `lumat_backups` already exists or will be created by `infra/backup.sh` (`docker volume create lumat_backups`). Do not recreate/wipe the volume during deployment.
5. Before any shared/main integration, read §4.1 on migration numbering collisions (087/088 are used by `odd/automatizaciones-notificaciones`; this branch uses 089 locally).

---

## 3. Backup and restore manifest behavior (S2)

### `infra/backup.sh`

- Dumps `lumat` from the compose `db` service through `docker compose … exec -T db pg_dump -U lumat -d lumat | gzip` under `set -euo pipefail`.
- Writes `.lumat-<YYYYMMDDTHHMMSSZ>.sql.gz.tmp` in `lumat_backups`, validates with `gzip -t`, computes `sha256sum` and byte size.
- Publishes atomically with `mv` to `lumat-<stamp>.sql.gz` on the same filesystem, then applies retention (`find … -name 'lumat-*.sql.gz' -mtime +14 -delete`).
- Records success/failure through `infra/backup_manifest.py record-backup`; failed runs remove the temp file and record stage/error without absolute paths or secrets.
- The manifest `backups-manifest.json` (schema 1) contains only `config`, `backups`, `last_attempt`, `last_restore_test` (no secrets, no internal paths). It is lock-protected and atomic (temp file + `fsync` + replace); entries whose files disappear are pruned.
- For isolated runs, `LUMAT_BACKUPS_DIR` and `LUMAT_DB_CONTAINER` override the volume/container without changing production defaults (see §4.8).

### `infra/restore-test.sh`

- Restores the newest `lumat-*.sql.gz` into scratch database `lumat_restore_test` and verifies `customers`/`messages` counts.
- Records `last_restore_test` in the manifest with `status`, `backup_filename`, `scope: ["customers", "messages"]` and optional safe error. The gateway only marks an entry `restore_verified` when the recorded successful drill matches that filename; the scope is explicit and is not a claim of full restoration.
- Accepts the same `LUMAT_BACKUPS_DIR`, `LUMAT_DB_CONTAINER` and `LUMAT_COMPOSE_PROJECT` overrides as `backup.sh`.

### `infra/monitor.sh`

- Keeps the `/health` and webhook probes; backup freshness uses `python3 infra/backup_manifest.py check-backup --dir <backups_dir> --max-age 93600`.
- Manifest-aware behavior: fails on invalid manifest, failed `last_attempt`, missing manifest-listed file, missing entry, unreadable/empty file or size mismatch; reports `manifest=ok`.
- Historical fallback: if no manifest exists, it uses the newest `lumat-*.sql.gz` file, validates gzip integrity, and reports `manifest=absent`; old/historical backups remain monitored while manifest adoption rolls forward. For manifest-tracked files it validates size, SHA-256 checksum and gzip integrity, so monitor and gateway agree that a corrupt/checksum-mismatched dump is not healthy.
- Isolated runs can override `LUMAT_BACKUPS_DIR`, `LUMAT_MONITOR_HEALTH_URL` and `LUMAT_MONITOR_WEBHOOK_URL` (SMTP credentials remain server env).

### Verification commands (local/staging)

```bash
# Validate the manifest/check logic directly against a local backups directory
python3 infra/backup_manifest.py check-backup --dir <backups_dir> --max-age 93600

# Inspect manifest shape without leaking paths
python3 - <<'PY'
import json
from pathlib import Path
p = Path("<backups_dir>/backups-manifest.json")
print(json.loads(p.read_text())["last_attempt"])
PY
```

Expected with a healthy recent backup: `backup_age=OK (<file>, <n>s old, manifest=ok)` and exit 0. With no manifest but a valid recent file: `manifest=absent` and exit 0. Never validate by restoring over production.

---

## 4. Deployment steps (local/staging)

### 4.1 Apply migration 089 (and migration numbering collision note)

`db/migrate.sh` runs automatically in the api container entrypoint, or explicitly inside the api container:

```bash
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml exec -T api sh -c \
  'DATABASE_URL=postgresql://lumat:$POSTGRES_PASSWORD@db:5432/lumat db/migrate.sh'
```

Migration 089 is additive (`ALTER TABLE users ADD COLUMN IF NOT EXISTS backup_owner boolean NOT NULL DEFAULT false;` plus the partial unique index). Re-running migrations must be idempotent. Existing admin accounts keep `backup_owner = false`; nobody gets backup access until the CLI provisions them.

**Collision/integration risk (S21E):** this branch originally carried `087_backup_owner.sql`; the concurrent `odd/automatizaciones-notificaciones` branch already uses `087` and `088`, so the local file was renamed to `089_backup_owner.sql` without touching `main` or remote branches. `db/migrate.sh` applies `db/migrations/*.sql` in lexical filename order and records each filename stem as the `schema_migrations.version` primary key. Therefore:

- Before deploying on a shared/staging environment, inspect `db/migrations/` in the **merged** tree and confirm migration numbers are unique and ordered after the migrations already applied there (`schema_migrations` max). If `main` or another branch also introduces `089_*` or higher numbers before 089, renumber this migration on the integration branch **before** it is applied anywhere.
- Never edit or rename a migration that has already been applied to an environment: `schema_migrations` would contain the old stem and the renamed file would be treated as new. If a local test DB applied the former `087_backup_owner`, recreate or repair that local DB instead of assuming 089 is applied.
- On a clean environment with migrations up to `086`, 089 applies after any 087/088 from the concurrent branch. On an environment where 087/088 do not exist yet, 089 still applies lexically after 086; do not create placeholder 087/088 files just to fill gaps.

### 4.2 Build and start the gateway (and API/nginx)

```bash
GIT_SHA="$(git rev-parse --short HEAD)"
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  build api backup-gateway
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  up -d --build
```

For nginx changes, rebuild the nginx image through the project and force-recreate nginx if the image id changed; validate the config inside the new container (`nginx -t`). Never bind-mount over the image nginx config.

### 4.3 Provision the backup owner (API CLI)

```bash
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec -T api python -m app.panel.provision_backup_owner <username>
```

- Target must be an existing, active admin; otherwise the command exits non-zero and changes nothing.
- **Transfer:** run the same command with the new username; it atomically clears the previous owner and sets the new one (single transaction), auditing `owner.provisioned` with actor `system` and payload `before={"previous_owner": <old|null>}`, `after={"new_owner": <new>}` (R2-001 resolved by S21A; no history rewrite).
- **Recovery:** if the owner account is lost/inactive, provision another existing active admin; the capability cannot be self-granted or reclaimed from the panel API.
- There is no HTTP endpoint for this capability; common admins cannot edit, unlock, deactivate, delete or reset the password of the protected owner account. When the owner changes their own password, other panel sessions of that owner are revoked.

Verify after provisioning: log in as the owner and confirm `GET /panel/api/me` includes `"backup_owner": true`; as a common admin it must be `false` and `/panel/api/backups/*` must not grant access without the gateway passphrase.

### 4.4 Provision gateway state (owner + passphrase) and owner transfer

Passphrases are read from **stdin only** (first line, ≥ 8 characters, no newline inside). They are never passed as argv, environment variables or logs. The state file stores only a bcrypt hash (default rounds 12) plus owner username and `auth_generation`.

```bash
printf '%s\n' "$GATEWAY_PASSPHRASE" | docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  run --rm --no-deps -T backup-gateway \
  python -m app.backup_gateway.cli provision --username <owner>
```

The `<owner>` must match the panel username that will use Respaldos; the gateway session only accepts that owner from its own state.

Gateway CLI reference (all read/write `/state`; use `--state-dir <path>` or `BACKUP_GATEWAY_STATE_DIR` for an offline volume):

```bash
# Transfer gateway ownership. Reads the NEW passphrase from stdin; increments
# auth_generation; clears public_key/fingerprint/key_version/registered_at so the
# new owner must register their own age public key.
printf '%s\n' "$NEW_GATEWAY_PASSPHRASE" | docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  run --rm --no-deps -T backup-gateway \
  python -m app.backup_gateway.cli transfer-owner --username <new-owner>

# Recover a lost gateway passphrase (new passphrase from stdin; owner must match).
# Increments auth_generation, invalidating existing gateway sessions/tickets;
# the registered public key/fingerprint/key version stay unchanged.
printf '%s\n' "$NEW_GATEWAY_PASSPHRASE" | docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  run --rm --no-deps -T backup-gateway \
  python -m app.backup_gateway.cli recover-passphrase --username <owner>

# Show non-secret metadata: owner username + key metadata
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml run --rm --no-deps -T backup-gateway \
  python -m app.backup_gateway.cli status
```

Provisioning fails if gateway state already exists (`provision` is not overwrite); `recover-passphrase` requires the matching owner username. Public key registration/rotation is done from the browser UI (or the `/panel/api/backups/key` API) with a valid gateway session, current panel owner authorization, passphrase re-auth and custody confirmation.

**Safe coordinated owner transfer procedure.** The panel capability and gateway state are separate authorities, so transfer them in this order; the intermediate state is fail-closed:

1. Run the **API CLI** `provision_backup_owner <new-owner>` first. The previous owner immediately loses panel authorization; the new owner has the panel capability but does not match the gateway state owner yet, so the gateway denies both (`panel_denied`/`owner_mismatch`). No new session, key change, ticket or download succeeds during the gap, while Level A operational backups/restore/monitoring keep running.
2. Run the **gateway CLI** `transfer-owner --username <new-owner>` piping the new passphrase from stdin. This rotates the passphrase hash, increments `auth_generation` (invalidating old sessions/tickets), and clears the previous public key/fingerprint/key version/registration date. `transfer-owner` clears persisted per-owner download quota timestamps in `download-limits.json`; the new owner gets a fresh quota, and any prior-username quotas are removed. Old slot locks are keyed by the previous username and auto-release on process exit/disconnect.
3. Have the new owner log in to the panel, open Respaldos, generate their own keypair in the browser, download/custody `lumat-backup-key.txt`, and register the new public key. The previous owner cannot receive new encrypted backups even with the old private key because the gateway has no recipient until the new owner registers one.

Never deliver the new owner’s passphrase or private key to the previous owner; keep the previous private key only as needed by the previous owner to decrypt files already downloaded to them.

### 4.5 Volume permissions

- **`backup-gateway-state` (writable by UID 10001):** the gateway image creates `/state` owned by `gateway:gateway` (UID/GID 10001), mode `0700`. The state file `gateway-state.json` is written `0600` under a file lock; persistent limits add `download-limits.json` (`0600`), `download-limits.lock` and per-owner `download-slot-<sha256>.lock` (`0600`) in the same directory. A Docker named volume initialized from the image inherits that ownership. If the volume pre-exists with other ownership (for example a host path used for offline provisioning), fix it before starting the gateway:

```bash
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml run --rm --no-deps --user 0 backup-gateway \
  chown -R 10001:10001 /state && chmod 700 /state
```

  (Adapt the mountpoint only on a local/offline volume; never delete the state file or the download-limits files.)

- **`lumat_backups` (read-only to gateway):** mounted `:ro`. The gateway user UID 10001 needs read + directory traversal. `backup.sh` creates dumps and `backup_manifest.py` writes the manifest with default umask (`0644`, directory `0755`), which UID 10001 can read. Verify backup-generated permissions after a run: files should be readable by UID 10001 and no `.tmp`/partial files should remain. If a hardened umask produced unreadable files, grant read-only ACL/permissions to UID 10001 without making the mount writable. Verify inside a one-off gateway container:

```bash
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml run --rm --no-deps backup-gateway \
  python -c "import os; print(sorted(n for n in os.listdir('/backups') if n.startswith('lumat-'))[-3:])"
```

- **Do not** mount the backups volume into `api`, and do not mount `/state` anywhere except the gateway (and explicit offline CLI runs). Keep the state volume persistent: losing it removes the owner binding, passphrase hash, key metadata, `auth_generation` and download-limit history.

### 4.6 Environment reference

`BACKUP_GATEWAY_AUDIT_TOKEN` (required for audited actions and panel-owner access checks; unset = fail closed) must be set in the environment used by both `api` and `backup-gateway`. The same token authenticates `POST /panel/api/internal/audit` and `GET`/`POST /panel/api/internal/backup-access`.

Gateway-only variables (defaults in parentheses):

| Variable | Default | Notes |
|---|---|---|
| `BACKUP_GATEWAY_STATE_DIR` | `/state` | Gateway state directory (owner/key/`auth_generation` + persistent download limits) |
| `BACKUP_GATEWAY_BACKUPS_DIR` | `/backups` | Read-only backups directory |
| `BACKUP_GATEWAY_AUDIT_URL` | unset (compose: `http://api:8000/panel/api/internal/audit`) | Internal audit sink; unset fails audited actions closed |
| `BACKUP_GATEWAY_PANEL_ACCESS_URL` | unset (compose: `http://api:8000/panel/api/internal/backup-access`) | Internal current-panel-owner check; unset fails all protected gateway actions closed (`503`) |
| `BACKUP_GATEWAY_AUDIT_TOKEN` | unset (fail closed) | Shared internal token for both internal endpoints |
| `BACKUP_GATEWAY_COOKIE_SECURE` | `false` (prod compose: `true`) | Must be `true` behind HTTPS |
| `BACKUP_GATEWAY_SESSION_TTL_SECONDS` | `900` | Gateway passphrase session TTL |
| `BACKUP_GATEWAY_TICKET_TTL_SECONDS` | `60` | Single-use download ticket TTL |
| `BACKUP_GATEWAY_DOWNLOADS_PER_HOUR` / `BACKUP_GATEWAY_DOWNLOAD_WINDOW_SECONDS` | `5` / `3600` | Per-owner download authorization limit (persisted in `download-limits.json`) |
| `BACKUP_GATEWAY_MAX_FAILED_ATTEMPTS` / `BACKUP_GATEWAY_FAILED_LOCK_SECONDS` | `5` / `900` | Passphrase failure lockout (in-memory) |
| `BACKUP_GATEWAY_STALE_AFTER_SECONDS` | `93600` | Staleness threshold for status |
| `BACKUP_GATEWAY_BCRYPT_ROUNDS` | `12` | CLI bcrypt cost (clamped 4–31) |

Rotating `BACKUP_GATEWAY_AUDIT_TOKEN` requires recreating both `api` and `backup-gateway` with the new value; if they diverge, audited gateway actions and panel-owner access checks fail closed with `503`.

### 4.7 Gateway isolation checks

Run these on the deployed (local/staging) stack; expected results are shown:

```bash
# No published ports on backup-gateway (empty output expected)
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml ps backup-gateway
docker inspect lumat-backup-gateway-1 --format '{{json .NetworkSettings.Ports}}'   # {"8000/tcp":null} or {}

# Hardening flags
docker inspect lumat-backup-gateway-1 --format '{{.Config.User}}'                   # 10001 or gateway
docker inspect lumat-backup-gateway-1 --format '{{.HostConfig.ReadonlyRootfs}}'    # true
docker inspect lumat-backup-gateway-1 --format '{{.HostConfig.Privileged}}'        # false
docker inspect lumat-backup-gateway-1 --format '{{.HostConfig.SecurityOpt}}'       # [no-new-privileges:true]
docker inspect lumat-backup-gateway-1 --format '{{.HostConfig.CapDrop}}'           # [ALL]
docker inspect lumat-backup-gateway-1 --format '{{json .Mounts}}'                  # only /backups (ro) and /state (rw)

# API has no backups mount
docker inspect lumat-api-1 --format '{{json .Mounts}}' | grep -i backups || echo "api has no backups mount"

# Gateway environment exposes no DB/media/Meta/LLM/SMTP secrets (names only)
docker inspect lumat-backup-gateway-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1
```

Expected environment names on the gateway: only `BACKUP_GATEWAY_*` plus base image/PATH/HOME/locale variables — no `DATABASE_URL`, `POSTGRES_*`, `META_*`, `OPENAI_*`, `SMTP_*`, `APP_SECRET`, etc. Do not print secret values in logs or tickets.

Nginx routing check:

```bash
# Public edge hides the internal audit and panel-owner access sinks
curl -s -o /dev/null -w '%{http_code}\n' https://panel.lumat.cl/panel/api/internal/audit         # 404
curl -s -o /dev/null -w '%{http_code}\n' https://panel.lumat.cl/panel/api/internal/backup-access # 404

# Backups route reaches the gateway directly (without gateway session -> 401 JSON, not an API 404)
curl -s -o /dev/null -w '%{http_code}\n' https://panel.lumat.cl/panel/api/backups/status   # 401

# Inside the compose network the gateway /health works (no public port)
docker compose --project-name lumat -f infra/docker-compose.yml \
  -f infra/docker-compose.prod.yml exec -T backup-gateway \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"   # {"status":"ok"}
```

Also confirm the gateway image contains no main-app code or DB driver (`app/backup_gateway` only) and that nginx never serves backup files statically.

### 4.8 Operational script env overrides for isolated backup integration

`infra/backup.sh`, `infra/restore-test.sh` and `infra/monitor.sh` accept optional overrides for disposable isolated runs. **Defaults preserve the compose deployment** (`lumat` project, `db` service, `lumat_backups` volume, production probe URLs).

| Variable | Default when unset | Effect |
|---|---|---|
| `LUMAT_BACKUPS_DIR` | resolved `lumat_backups` volume path (or `<repo>/backups` fallback) | Uses this directory instead of touching the Docker volume |
| `LUMAT_DB_CONTAINER` | `docker compose … exec -T db` | Runs `pg_dump`/`psql` directly in this container |
| `LUMAT_COMPOSE_PROJECT` | `lumat` | Compose project name used by default DB calls |
| `LUMAT_MONITOR_HEALTH_URL` | `https://agente.lumat.cl/health` | Health probe URL for `monitor.sh` |
| `LUMAT_MONITOR_WEBHOOK_URL` | `https://agente.lumat.cl/webhook/whatsapp` | Unsigned-POST webhook probe URL for `monitor.sh` |

Use only disposable containers/directories with synthetic data; never point these overrides at production resources.

### 4.9 Container integration checklist (S19)

`scripts/verify_f2_containers.py` builds and runs an isolated disposable production-compose stack (API, backup-gateway, PostgreSQL, nginx TLS with ephemeral certs, unique compose project/ports/volumes) using synthetic data only. It was executed end-to-end in this closing round (rc=0) and verified the following; re-run it after changes rather than citing an older run:

- startup of API, gateway, PostgreSQL and nginx; gateway runs non-root (UID 10001), read-only rootfs, `tmpfs /tmp`, drop ALL caps, `no-new-privileges`, no published ports;
- mounts: gateway has `/backups:ro` + `/state:rw`, API has no `/backups` mount, no Docker socket/DB/media/Meta/LLM/SMTP secrets in gateway;
- state persistence across gateway restart (`gateway-state.json`, `download-limits.json`, slot lock files) and session/ticket invalidation on restart;
- nginx routing to gateway for `/panel/api/backups/`, public `404` for `/panel/api/internal/audit` and `/panel/api/internal/backup-access`, no static backup serving;
- internal audit/access inter-service calls with token; API or audit unavailable fails closed (`503`); wrong/missing token fails closed;
- panel cookie + gateway passphrase session + re-auth + encrypted download headers/body; panel logout/revocation/transfer denies new downloads and revokes pending tickets;
- missing backups volume, inconsistent/corrupt manifest, expired/missing file, cancel/disconnect during stream, no-buffering streaming, resource/concurrency-slot release, backup-generated permissions, historical backup preservation;
- rollback checks from §6.

Observed closing-round runs (real containers, synthetic data; latest rc=0, duration 238.7 s, project `lumatf2c-486020-03b00c56`, 4 services): 4/4 services healthy; API had no backups mount; gateway UID 10001 with read-only `/backups`, writable `/state`, cap_drop/no-new-privileges/read-only rootfs, no forbidden env/secrets; root-owned 0644 backup files readable but not writable by gateway; historical legacy backup listed `historical_gzip_only`; nginx routed `/panel/api/backups/` to gateway and returned 404 for public `/panel/api/internal/*`; E2E age download decrypt matched; 25,167,811-byte streaming test first byte in ~0.08s with bounded memory/no large proxy temp files and slot release on disconnect; restart preserved owner/key/limits and invalidated old session/ticket; upload/transfer/audit/fail-closed checks passed; 131 audit rows with 0 leaked synthetic secrets; all isolated containers/images/volumes/networks/temp removed. Also fixed a real build defect found by the integration run: `.dockerignore` excludes `infra/*`, so the gateway requirements mirror lives at `app/backup_gateway/requirements.txt` and a regression test enforces equality with `infra/backup-gateway/requirements.txt`.

---

## 5. Smoke checks (local/staging, synthetic data only)

Use synthetic fixtures only; never copy production dumps into tests or local repositories. After the stack is up and owner/gateway are provisioned:

1. **Operational backup path (Level A):** run `infra/backup.sh` locally against the dev/staging DB, verify a new `lumat-*.sql.gz` appears, `gzip -t` passes, and `backups-manifest.json` records the successful attempt and SHA-256/size. Run `infra/restore-test.sh` and verify `last_restore_test` records the tested filename and scope.
2. **Gateway status/state:** with an active panel owner session and a gateway session opened via the UI or `POST /panel/api/backups/session` using the provisioned passphrase, `GET /panel/api/backups/status` returns schedule/config from the manifest, backup history with integrity states, and `key.configured: false` before browser key registration.
3. **Key registration:** in Configuración → Operación → Respaldos, generate the browser keypair (`crypto.getRandomValues`), download `lumat-backup-key.txt`, confirm custody (the checkbox stays disabled until the file download step is done), and register the public key with the gateway passphrase. Verify only `age1…` + fingerprint + version appear in status; no private key is present in API/gateway logs, state, database, `audit_log`, localStorage or server temp files.
4. **Encrypted download:** download a synthetic backup, confirm response headers (`Content-Disposition: attachment`, `Content-Type: application/octet-stream`, `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`), no plaintext dump is served, and the `.sql.gz.age` decrypts with the official `age -d -i lumat-backup-key.txt` and `gzip -t`. Confirm a second concurrent download for the same owner is rejected and the 5/hour quota persists across a gateway restart (`download-limits.json`). Also verify `scripts/verify_f2_containers.py` and `scripts/verify_f2_recovery.py` remain green after any change.
5. **Audit:** verify `audit_log` rows exist for session open, key registration/rotation, download authorization/start/completion (and denial/panel-access results where applicable), with actor/timestamp/action/backup id/result and without passphrases, private keys, tickets or backup content. Verify that with `BACKUP_GATEWAY_AUDIT_TOKEN` unset, security pre-actions fail closed with `503`. Also check `owner.provisioned` uses `before.previous_owner` / `after.new_owner`.
6. **Authorization/denial lifecycle:** a common admin gets no backup-owner access and cannot mutate the owner account; unauthenticated/wrong-passphrase/expired/reused ticket/rate-limit cases return the documented errors without leaking paths. Logging out of the panel, revoking panel sessions, expiring a panel session, deactivating/locking the owner, changing the owner password (other sessions), transferring owner capability, or making `/panel/api/internal/backup-access` unreachable must deny new gateway requests; a panel denial during a pending download revokes that ticket; delivered/in-progress bytes cannot be recalled. Also verify an owner transfer via §4.4 leaves the gateway fail-closed until both CLIs and key re-registration are complete.
7. **Gateway isolation:** repeat the §4.7 checks; confirm `/panel/api/internal/audit` and `/panel/api/internal/backup-access` are hidden publicly and the API has no backups mount.
8. **Frontend:** load the panel section in light/responsive layouts (the project design system is light-only with dark shell chrome; there is no dark mode to test); verify locked/denied/error/partial states, custody and sensitive-download confirmations, the four-way copy distinction (panel password vs backup passphrase vs private key file vs encrypted backup), and that downloading does not use an in-memory blob fetch of the whole backup.

Record exact commands, outputs, migration result, audit rows and any deviation in the change record. Backend/frontend test suites and the full verification matrix are defined by the repository gates (`bash scripts/test.sh quick` / `full`, `npm ci && npm run build && npm test`); this document does not claim they were run against production.

### 5.1 Independent recovery verification (S18)

`scripts/verify_f2_recovery.py` is the reproducible synthetic recovery proof, executed end-to-end in the closing round (exit 0). It is intentionally independent of LUMAT’s encryption path for decryption: it downloads and checksum-verifies the **official FiloSottile `age` CLI binary `v1.4.0`** (release asset digest checked) into a throwaway temp directory (no global install) and uses that binary as the only decryptor; pyrage is used only by the gateway to encrypt, as in production. Observed evidence (multiple closing runs; exact filenames/digests are non-secret synthetic output printed by the script): operational backup written atomically with valid gzip/SHA-256 manifest, official age decrypt byte-for-byte/SHA-256 match, restore into a second isolated PostgreSQL with 10/10 canonical queries and 5/5 constraints enforced, wrong key/truncated/tampered/old-key-after-rotation all rejected, new download after key rotation decryptable only with new key, operational backup/restore/monitor continuity without client key, and synthetic private keys/temp containers removed. `scripts/verify_f2_recovery.py` now fails closed if the official age release checksum cannot be verified from GitHub digest, checksums.txt or the pinned official digest.

Prerequisites:

- repository virtualenv with project dependencies (`.venv/bin/python`), `bash`, `gzip`, `python3`/`node` (Node with `--experimental-strip-types` for the real frontend keygen helper), and Docker for isolated disposable PostgreSQL containers (`pgvector/pgvector:pg16` by default);
- network access to the official `FiloSottile/age` GitHub release for the binary download (or use the pinned digest fallback metadata); never substitute pyrage for the official binary if it cannot be obtained — register a real blocker instead;
- synthetic data only; the script uses unique container names labeled for the run, tmpfs PostgreSQL, a `/tmp` temp directory and synthetic fixtures (`F2_SYNTHETIC_ONLY_MARKER_7c1e`). It removes its containers, temporary files and every synthetic private key in cleanup, and never prints private key material.

How to run:

```bash
.venv/bin/python scripts/verify_f2_recovery.py
```

Optional overrides: `F2_AGE_VERSION` (default `v1.4.0`), `F2_PG_IMAGE` (default `pgvector/pgvector:pg16`). Expected success output ends with `[OK] S18 independent recovery verification complete` plus `[PASS]` evidence lines and a `[CLEANUP]` line reporting containers removed, temp removed and `private_key_files_remaining=0`. The script is also invoked with the operational script env overrides from §4.8 (`LUMAT_BACKUPS_DIR`, `LUMAT_DB_CONTAINER`, `LUMAT_MONITOR_HEALTH_URL`, `LUMAT_MONITOR_WEBHOOK_URL`).

What it verifies: synthetic PostgreSQL → real `infra/backup.sh` operational backup (including continuity without any client key) → age key generated by the actual frontend browser module → public-key registration through the gateway API (including invalid recipient/custody failures and no private key in gateway state) → ticket-authorized encrypted download → decryption with the official `age` binary → exact bytes/SHA-256 match with the operational dump and `gzip -t` → restore into a second isolated PostgreSQL and verification of tables/data/relations/constraints/queries; plus wrong key denial, truncated/tampered ciphertext failure, new-key rotation after losing the old key, new download of a still-available operational backup, and restore-test/monitor continuity.

**Distinguish what “recovery” means here:**

- **File recovery / decryption:** obtaining a readable `.sql.gz` from a `.sql.gz.age` file plus the matching `lumat-backup-key.txt` using `age`. Without the private key, the encrypted download is not recoverable.
- **Database restore:** decompressing the `.sql.gz` and loading the SQL into PostgreSQL (`gzip -dc … | psql …`). The script verifies this against synthetic schema/data and relations/constraints; the weekly LUMAT drill only checks `customers`/`messages` row counts.
- **Full application recovery:** recreating the LUMAT service end-to-end (PostgreSQL plus media files, env/secrets, nginx/compose, installed packages, external integrations and app-level validation). F2 does **not** back up or prove this; media, infrastructure and offsite DR remain independent initiatives (arquitectura §7).

---

## 6. Rollback

Rollback is code/configuration only and **never deletes operational backups or rolls back data**.

### 6.1 Keep operational backups intact

- Never run `docker compose down -v`; it would remove `lumat_backups` (and other volumes). Do not delete or recreate `lumat_backups` or its dumps/manifest.
- If rolling back the backup scripts too, existing `lumat-*.sql.gz` dumps remain valid for the older scripts; the newer `backups-manifest.json` and `.backups-manifest.lock` are harmless metadata files. If running new `backup.sh` with old monitor/cron or vice versa, keep the manifest-aware scripts together: old `backup.sh` does not update the manifest, and old `monitor.sh` ignores it (filesystem fallback).

### 6.2 Revert gateway, nginx and API configuration

1. Check out the previous known-good tag/commit in the local/staging worktree (or revert the F2 change commit).
2. Rebuild images through compose and bring the stack back:

```bash
GIT_SHA="$(git rev-parse --short HEAD)"
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  build api nginx
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  up -d --force-recreate --no-deps api nginx
# If the gateway service is removed in the reverted compose, stop it explicitly first:
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  stop backup-gateway || true
docker compose --project-name lumat \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec -T nginx nginx -t </dev/null
```

Notes:

- Reverting nginx removes the `/panel/api/backups/` direct route and restores the previous public behavior. By design there is **no fallback** to serving backups from the API, so the panel Respaldos section stops working while the API has no backups mount; Level A operational backups, restore drills and monitoring continue.
- Keep the `backup-gateway-state` volume if you may re-enable the gateway later; removing it destroys the passphrase hash, authorized public key, key version, owner binding, `auth_generation` and persistent download-limit state, requiring full gateway re-provisioning and key re-registration. If you intentionally retire it, remove only the stopped container and leave volumes in place unless the owner explicitly approves volume deletion.
- `BACKUP_GATEWAY_AUDIT_TOKEN`: if rollback leaves the token set it is inert once the gateway/endpoints are reverted; if unset, the internal endpoints (if still present) refuse requests (`503`). This fails closed and is safe.
- Reverting the API without reverting the gateway removes `/panel/api/internal/backup-access`; the gateway then fails closed (`503 panel authorization unavailable`) for all protected actions. Either revert both routing pieces together or keep the API internal endpoint while the gateway is active.

### 6.3 Migration 089 caveat

- Migration 089 is **forward-only additive**: never roll back database data, and do not `DELETE`/reset audit rows. With code rolled back, the extra `users.backup_owner` column and `uq_users_single_backup_owner` index are inert and harmless; old code ignores them. Leaving them in place is the recommended rollback.
- If a later decision explicitly requires removing them (only with owner approval and a verified full backup, never on production without an approved change), the migration’s reverse SQL is:

```sql
DROP INDEX IF EXISTS uq_users_single_backup_owner;
ALTER TABLE users DROP COLUMN IF EXISTS backup_owner;
```

  Dropping `backup_owner` loses the owner assignment and requires re-provisioning after re-applying 089 (or the renumbered equivalent on the integrated branch). Do not run this as an implicit rollback step. If integration renumbered the migration, adjust the version recorded in `schema_migrations` only as part of that explicitly approved integration plan; never rewrite applied migration history silently.

### 6.4 Partial rollback options

- **Disable only the panel download path:** revert nginx/compose to remove `backup-gateway` routing and mount; Level A (backup/restore/monitor) is independent and unaffected.
- **Keep new infra scripts but revert gateway/API/UI:** `infra/backup.sh`, `infra/restore-test.sh`, `infra/monitor.sh`, `infra/backup_manifest.py` are standalone and do not depend on the gateway; keep them to preserve atomic backups, manifest and restore-drill records.
- **Key/passphrase issue (no code rollback):** use `recover-passphrase` (owner username required) for a lost gateway passphrase; use the panel key wizard to rotate the owner public key. Neither requires redeploying code or reverting migration 089. Note `recover-passphrase` increments `auth_generation` (log out/reopen gateway session); `transfer-owner` clears the public key and requires the new owner to register their own key.

---

## 7. Operational notes and constraints

- No production access, no `git push`, no PR/merge and no deploy were performed for F2; this guide is the procedure to follow only after explicit authorization.
- The gateway keeps sessions, single-use tickets and passphrase lockout counters in memory; it is intended for a single uvicorn worker for those structures. Restarting it invalidates sessions/tickets (fail-closed) and resets lockout counters. Download limits (5/hour/owner, 1 concurrent) persist across restart and process boundaries via `download-limits.json` and per-owner `flock` slot files; there is no Redis, and a crashed holder’s lock is released by the kernel.
- Every protected gateway action requires **both** the gateway passphrase session **and** current panel owner authorization via `/panel/api/internal/backup-access`; panel logout/session revocation/expiry/deactivation/lock/transfer/password change denies access; panel denial revokes a pending ticket; API/token/malformed verification failures fail closed with `503` (no metadata, cookies or bytes).
- Delivered/in-progress downloads: enforcement happens at request boundaries; bytes already delivered cannot be recalled and a stream already in progress is not interrupted mid-flight by a later panel denial. Cancellation/disconnect/exception closes the source and releases the concurrency slot.
- The gateway CLI `transfer-owner` reads the new passphrase from stdin, increments `auth_generation`, and clears `public_key`/`fingerprint`/`key_version`/`registered_at`; `recover-passphrase` reads the new passphrase from stdin, increments `auth_generation`, and preserves the public key. Always transfer panel capability (`provision_backup_owner`) and gateway ownership (`transfer-owner`) as the coordinated sequence in §4.4; the gap is fail-closed.
- Backups and manifest are on the same host volume as the stack: they do not provide offsite disaster recovery or media backup. Those, plus cron reconciliation, deeper restore tests, an external GUI recovery tool, dark theme and pending native review candidates, remain independent initiatives/status items (see arquitectura §7–§8).
- The backup gateway has no DB access; the main API and gateway share only the internal token and compose network. Do not add `/backups` or `/state` to the API, and do not pass real passphrases on command lines, in environment files, or through logs.
- Migration numbering: local file is `089_backup_owner.sql` because 087/088 are used by `odd/automatizaciones-notificaciones`; verify uniqueness/order on the merged branch before applying and report collisions rather than rewriting applied history (§4.1).
- No panel dark mode exists in `web/DESIGN_SYSTEM.md` (light-only system with dark shell chrome); visual evidence is light-theme only and dark screenshots are not claimed.
