#!/usr/bin/env bash
# 5-minute monitoring probe (SH-3): service uptime via the public /health,
# webhook signature-gate POST probe, and backup freshness. Any failed check
# exits 1 and sends an SMTP alert. Fixed commands only — no user-controlled
# arguments (threat matrix N/A).
#
# Initiative 1 T3 (S16): also checks the ops runtime container (worker/sweep
# run through `docker exec lumat-api-1`) and the worker/sweep heartbeats in
# `ops_heartbeats`. A database that cannot be queried is itself a failure
# class. Alert recipients come from the synchronized operational-recipient
# snapshot at OPS_RECIPIENTS_SNAPSHOT_PATH (email lines only, deduped); when
# the snapshot is missing, empty or malformed the monitor falls back to
# SMTP_TO. The alert path uses only curl + server env + the snapshot file so
# it never depends on the API, the database or the workers being alive.
#
# Cron entry (docs/hardening.md §8):
#   */5 * * * * /opt/lumat/infra/monitor.sh >> /var/log/lumat-monitor.log 2>&1
#
# SMTP alert uses curl (stdlib — no local MTA, no extra deps) with the
# credentials read from the SERVER environment (SH-2: secrets never in the
# repo): SMTP_HOST, SMTP_PORT (default 587), SMTP_FROM, SMTP_TO,
# SMTP_USER/SMTP_PASS (leave unset for an unauthenticated relay).
set -euo pipefail

HEALTH_URL="${LUMAT_MONITOR_HEALTH_URL:-https://agente.lumat.cl/health}"
WEBHOOK_URL="${LUMAT_MONITOR_WEBHOOK_URL:-https://agente.lumat.cl/webhook/whatsapp}"
BACKUP_MAX_AGE_SECONDS=93600  # 26 h — daily dump at 03:00, enough slack
OPS_CONTAINER="lumat-api-1"
DB_CONTAINER="lumat-db-1"

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$INFRA_DIR")"
PYTHON="${PYTHON:-python3}"
LOG_TAG="[$(date -u +%FT%TZ)]"

# The alert path reads its SMTP credentials from the environment (SH-2: secrets
# live on the server, never in the repo), and cron starts a job with almost no
# environment of its own. Load infra/.env when it is there: without this every
# check can pass while every alert dies on `SMTP_HOST unset`, which is worse
# than having no monitor at all — a silent monitor is a false sense of safety.
if [ -f "$INFRA_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    . "$INFRA_DIR/.env"
    set +a
fi

# Same env contract as app/services/ops_health.py: LUMAT_OPS_STALE_SECONDS,
# default 900 s. Read after infra/.env is loaded so the host file configures it.
HEARTBEAT_MAX_AGE_SECONDS="${LUMAT_OPS_STALE_SECONDS:-900}"
if ! [[ "$HEARTBEAT_MAX_AGE_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
    HEARTBEAT_MAX_AGE_SECONDS=900
fi

# Bound the heartbeat query so a hung database cannot block the monitor (and
# its SMTP alert) indefinitely. Same env contract as the other monitor knobs.
PSQL_TIMEOUT_SECONDS="${LUMAT_MONITOR_PSQL_TIMEOUT_SECONDS:-10}"
if ! [[ "$PSQL_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
    PSQL_TIMEOUT_SECONDS=10
fi

# T7.1: prod no longer mounts `backups` in any service — ensure the volume
# exists (backup.sh creates it; keeps the freshness check meaningful).
# LUMAT_BACKUPS_DIR overrides the directory without touching the volume.
if [ -n "${LUMAT_BACKUPS_DIR:-}" ]; then
    BACKUPS_DIR="$LUMAT_BACKUPS_DIR"
else
    docker volume create lumat_backups >/dev/null 2>&1 || true
    if docker volume inspect lumat_backups >/dev/null 2>&1; then
        BACKUPS_DIR="$(docker volume inspect -f '{{.Mountpoint}}' lumat_backups)"
    else
        BACKUPS_DIR="$REPO_DIR/backups"
    fi
fi

# Read usable email recipients from the synchronized operational snapshot.
# Prints one recipient per line and returns 0 only for a well-formed snapshot
# with at least one email entry; malformed files never abort the alert path.
resolve_alert_recipients() {
    local snapshot_path="${OPS_RECIPIENTS_SNAPSHOT_PATH:-}"
    local line
    if [ -n "$snapshot_path" ] && [ -f "$snapshot_path" ] && [ -r "$snapshot_path" ]; then
        local emails
        if emails="$(awk -F '\t' '
            NR == 1 {
                if ($0 != "# lumat-ops-recipients format_version: 1") { bad = 1; exit 1 }
                header_ok = 1
                next
            }
            /^#/ { next }
            /^[[:space:]]*$/ { next }
            {
                if (NF != 2) { bad = 1; exit 1 }
                channel = $1
                value = $2
                if (channel == "email") {
                    if (value !~ /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$/) { bad = 1; exit 1 }
                    key = tolower(value)
                    if (!(key in seen)) {
                        seen[key] = 1
                        print value
                    }
                } else if (channel == "whatsapp") {
                    if (value == "") { bad = 1; exit 1 }
                } else {
                    bad = 1
                    exit 1
                }
            }
            END {
                if (bad || !header_ok) exit 1
            }
        ' "$snapshot_path" 2>/dev/null)" && [ -n "$emails" ]; then
            while IFS= read -r line; do
                if [ -n "$line" ]; then
                    printf '%s\n' "$line"
                fi
            done <<<"$emails"
            return 0
        fi
    fi
    local fallback="${SMTP_TO:-}"
    fallback="${fallback#"${fallback%%[![:space:]]*}"}"
    fallback="${fallback%"${fallback##*[![:space:]]}"}"
    if [ -n "$fallback" ]; then
        printf '%s\n' "$fallback"
        return 0
    fi
    return 1
}

alert() {
    : "${SMTP_HOST:?SMTP_HOST unset — cannot send monitoring alert}"
    : "${SMTP_FROM:?SMTP_FROM unset — cannot send monitoring alert}"
    local recipients_raw
    if ! recipients_raw="$(resolve_alert_recipients)"; then
        : "${SMTP_TO:?SMTP_TO unset — cannot send monitoring alert}"
        recipients_raw="$SMTP_TO"
    fi
    local -a recipients=()
    local line
    while IFS= read -r line; do
        if [ -n "$line" ]; then
            recipients+=("$line")
        fi
    done <<<"$recipients_raw"
    local subject="$1" port="${SMTP_PORT:-587}"
    local to_header="" rcpt
    local -a rcpt_args=()
    for rcpt in "${recipients[@]}"; do
        if [ -n "$to_header" ]; then
            to_header="${to_header}, "
        fi
        to_header="${to_header}<${rcpt}>"
        rcpt_args+=(--mail-rcpt "$rcpt")
    done
    local body
    body="From: <${SMTP_FROM}>
To: ${to_header}
Subject: [lumat] monitoring alert: ${subject}
Date: $(date -R)

Lumat monitoring failure on $(hostname) at $(date -u -Iseconds):
${subject}
"
    if [ -n "${SMTP_USER:-}" ]; then
        curl -fsS --max-time 15 --ssl-reqd --url "smtp://${SMTP_HOST}:${port}" \
            --mail-from "${SMTP_FROM}" "${rcpt_args[@]}" \
            --user "${SMTP_USER}:${SMTP_PASS}" --upload-file - <<<"$body"
    else
        curl -fsS --max-time 15 --ssl-reqd --url "smtp://${SMTP_HOST}:${port}" \
            --mail-from "${SMTP_FROM}" "${rcpt_args[@]}" --upload-file - <<<"$body"
    fi
}

failures=""

# 1. service uptime — public /health through nginx + TLS.
if curl -fsS --max-time 10 "$HEALTH_URL" >/dev/null 2>&1; then
    echo "$LOG_TAG health=OK"
else
    failures="${failures}health=FAIL "
fi

# 2. webhook signature gate — an UNSIGNED POST must be rejected 403: proves
#    the endpoint is up AND the gate drops payloads (never persisted).
code="$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' \
    -X POST -H 'Content-Type: application/json' -d '{"probe":true}' \
    "$WEBHOOK_URL" 2>/dev/null || echo 000)"
if [ "$code" = "403" ]; then
    echo "$LOG_TAG webhook_probe=OK (unsigned POST rejected 403)"
else
    failures="${failures}webhook_probe=FAIL(HTTP $code) "
fi

# 3. backup freshness/consistency — atomic files plus manifest when present.
#    Historical backups without a manifest keep working through the filesystem
#    check; a failed last attempt or inconsistent manifest is never healthy.
backup_status=""
if backup_status="$("$PYTHON" "$INFRA_DIR/backup_manifest.py" check-backup \
    --dir "$BACKUPS_DIR" --max-age "$BACKUP_MAX_AGE_SECONDS" 2>/dev/null)"; then
    echo "$LOG_TAG $backup_status"
else
    if [ -z "$backup_status" ]; then
        backup_status="backup_age=FAIL(check failed)"
    fi
    failures="${failures}${backup_status} "
fi

# 4. ops runtime container — worker and sweep cron jobs run through
#    `docker exec lumat-api-1`, so a stopped or unhealthy container means the
#    liveness probes cannot run even when the public API still answers.
container_state="$(docker inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$OPS_CONTAINER" 2>/dev/null || true)"
container_status="${container_state%%|*}"
container_health="${container_state#*|}"
if [ -z "$container_state" ]; then
    failures="${failures}ops_container=FAIL(unavailable) "
elif [ "$container_status" != "running" ]; then
    failures="${failures}ops_container=FAIL(stopped) "
elif [ "$container_health" = "unhealthy" ]; then
    failures="${failures}ops_container=FAIL(unhealthy) "
else
    echo "$LOG_TAG ops_container=OK ($container_status${container_health:+, health=$container_health})"
fi

# 5. worker/sweep heartbeats — read the ops_heartbeats table through the db
#    container. A database that cannot be queried is a failure class of its
#    own and is reported through the same alert path (never silence).
heartbeat_query="SELECT p.name || '|' || CASE WHEN h.process IS NULL OR COALESCE(h.last_finished_at, h.last_started_at) IS NULL THEN 'missing' ELSE GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (now() - COALESCE(h.last_finished_at, h.last_started_at))))::bigint)::text END FROM (VALUES ('worker'), ('sweep')) AS p(name) LEFT JOIN ops_heartbeats h ON h.process = p.name ORDER BY p.name"
if ! heartbeat_output="$(timeout -k 2 "$PSQL_TIMEOUT_SECONDS" docker exec "$DB_CONTAINER" psql -U lumat -d lumat -Atc "$heartbeat_query" 2>/dev/null)"; then
    failures="${failures}heartbeat_db=FAIL(database unreachable) "
else
    declare -A heartbeat_seen=()
    while IFS='|' read -r process value; do
        if [ -z "$process" ]; then
            continue
        fi
        case "$process" in
            worker | sweep) ;;
            *) continue ;;
        esac
        heartbeat_seen["$process"]=1
        if [ "$value" = "missing" ]; then
            failures="${failures}${process}_heartbeat=FAIL(no heartbeat) "
        elif ! [[ "$value" =~ ^[0-9]+$ ]]; then
            failures="${failures}${process}_heartbeat=FAIL(unreadable) "
        elif [ "$value" -ge "$HEARTBEAT_MAX_AGE_SECONDS" ]; then
            failures="${failures}${process}_heartbeat=FAIL(overdue ${value}s) "
        else
            echo "$LOG_TAG ${process}_heartbeat=OK (${value}s old)"
        fi
    done <<<"$heartbeat_output"
    for process in worker sweep; do
        if [ -z "${heartbeat_seen[$process]:-}" ]; then
            failures="${failures}${process}_heartbeat=FAIL(no heartbeat) "
        fi
    done
    unset heartbeat_seen
fi

if [ -n "$failures" ]; then
    echo "$LOG_TAG ALERT: ${failures}" >&2
    alert "$failures"
    exit 1
fi
exit 0
