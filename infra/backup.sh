#!/usr/bin/env bash
# Daily PostgreSQL backup (SH-3/S2): pg_dump the lumat DB into the compose
# `backups` volume, 14-day retention. Writes a temporary file, validates gzip,
# computes SHA-256/size, publishes by atomic rename and records a structured
# manifest without paths or secrets. Fixed commands only — no user-controlled
# arguments (threat matrix N/A).
#
# Cron entry (docs/hardening.md §7):
#   0 3 * * * /opt/lumat/infra/backup.sh >> /var/log/lumat-backup.log 2>&1
set -euo pipefail

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$INFRA_DIR")"
PYTHON="${PYTHON:-python3}"
COMPOSE_PROJECT="${LUMAT_COMPOSE_PROJECT:-lumat}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_NAME="lumat-$STAMP.sql.gz"
TMP_NAME=".lumat-$STAMP.sql.gz.tmp"

# Compose invocation: base file + prod override when present (created in T7.1).
# `--project-name lumat` pins the resource names (lumat-db, lumat_backups)
# regardless of the checkout directory name.
COMPOSE_FILES=(-f "$INFRA_DIR/docker-compose.yml")
if [ -f "$INFRA_DIR/docker-compose.prod.yml" ]; then
    COMPOSE_FILES+=(-f "$INFRA_DIR/docker-compose.prod.yml")
fi

# Optional isolated overrides (defaults preserve the compose deployment):
#   LUMAT_BACKUPS_DIR  use this directory instead of touching the volume
#   LUMAT_DB_CONTAINER run pg_dump/psql directly in this container
run_db() {
    if [ -n "${LUMAT_DB_CONTAINER:-}" ]; then
        docker exec -i "$LUMAT_DB_CONTAINER" "$@"
    else
        docker compose --project-name "$COMPOSE_PROJECT" "${COMPOSE_FILES[@]}" exec -T db "$@"
    fi
}

# Backups live in the compose `backups` volume; fall back to <repo>/backups
# when the stack has never been brought up (dev machine, volume absent).
# T7.1: prod no longer mounts `backups` in any service, so create the volume
# explicitly — otherwise nothing ever materializes it.
if [ -n "${LUMAT_BACKUPS_DIR:-}" ]; then
    BACKUPS_DIR="$LUMAT_BACKUPS_DIR"
    mkdir -p "$BACKUPS_DIR"
else
    docker volume create lumat_backups >/dev/null 2>&1 || true
    if docker volume inspect lumat_backups >/dev/null 2>&1; then
        BACKUPS_DIR="$(docker volume inspect -f '{{.Mountpoint}}' lumat_backups)"
    else
        BACKUPS_DIR="$REPO_DIR/backups"
        mkdir -p "$BACKUPS_DIR"
    fi
fi

OUT_FILE="$BACKUPS_DIR/$OUT_NAME"
TMP_FILE="$BACKUPS_DIR/$TMP_NAME"
STAGE="init"
SUCCESS=0
FAIL_RECORDED=0

fail() {
    local stage="$1" error="$2"
    STAGE="$stage"
    echo "backup FAIL ($stage): $error" >&2
    if [ "$FAIL_RECORDED" -eq 0 ]; then
        FAIL_RECORDED=1
        "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-backup \
            --dir "$BACKUPS_DIR" --status failed --stage "$stage" --error "$error" \
            >/dev/null 2>&1 || true
    fi
    exit 1
}

on_exit() {
    local rc=$?
    trap - EXIT
    if [ "$SUCCESS" -ne 1 ]; then
        if [ -n "${TMP_FILE:-}" ] && [ -e "$TMP_FILE" ]; then
            rm -f -- "$TMP_FILE" || true
        fi
        if [ "$FAIL_RECORDED" -eq 0 ]; then
            FAIL_RECORDED=1
            "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-backup \
                --dir "$BACKUPS_DIR" --status failed \
                --stage "${STAGE:-unknown}" --error "unexpected failure" \
                >/dev/null 2>&1 || true
        fi
    fi
    exit "$rc"
}
trap on_exit EXIT

STAGE="dump"
# pipefail makes a pg_dump or gzip failure abort the pipeline even if the
# downstream process exits 0; the temporary file is never published.
if ! run_db pg_dump -U lumat -d lumat | gzip > "$TMP_FILE" 2>/dev/null; then
    fail "dump" "pg_dump or gzip failed"
fi

STAGE="validate"
if ! gzip -t "$TMP_FILE" 2>/dev/null; then
    fail "validate" "gzip validation failed"
fi

STAGE="checksum"
SHA256=""
if ! SHA256="$(sha256sum "$TMP_FILE" 2>/dev/null | awk '{print $1}')" || [ -z "$SHA256" ]; then
    fail "checksum" "checksum calculation failed"
fi
SIZE=""
if ! SIZE="$(stat -c %s "$TMP_FILE" 2>/dev/null)" || [ -z "$SIZE" ]; then
    fail "checksum" "size calculation failed"
fi

STAGE="publish"
if ! mv -f -- "$TMP_FILE" "$OUT_FILE" 2>/dev/null; then
    fail "publish" "atomic publish failed"
fi
TMP_FILE=""

# 14-day retention (SH-3): anything older than 14 days is deleted.
STAGE="retention"
if ! find "$BACKUPS_DIR" -name 'lumat-*.sql.gz' -mtime +14 -delete 2>/dev/null; then
    fail "retention" "retention cleanup failed"
fi

STAGE="manifest"
if ! "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-backup \
    --dir "$BACKUPS_DIR" --status ok --filename "$OUT_NAME" \
    --size "$SIZE" --sha256 "$SHA256" >/dev/null; then
    fail "manifest" "manifest update failed"
fi

SUCCESS=1
echo "backup OK: $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"
