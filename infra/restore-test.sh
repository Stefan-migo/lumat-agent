#!/usr/bin/env bash
# Weekly backup restore drill (SH-3/S2): newest dump -> scratch database
# `lumat_restore_test`, verify row counts, record the drill in the manifest
# without paths, report. Fixed commands only — no user-controlled arguments
# (threat matrix N/A).
#
# Cron entry (docs/hardening.md §7):
#   0 4 * * 1 /opt/lumat/infra/restore-test.sh >> /var/log/lumat-backup.log 2>&1
set -euo pipefail

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$INFRA_DIR")"
PYTHON="${PYTHON:-python3}"
COMPOSE_PROJECT="${LUMAT_COMPOSE_PROJECT:-lumat}"

COMPOSE_FILES=(-f "$INFRA_DIR/docker-compose.yml")
if [ -f "$INFRA_DIR/docker-compose.prod.yml" ]; then
    COMPOSE_FILES+=(-f "$INFRA_DIR/docker-compose.prod.yml")
fi

# Optional isolated overrides (defaults preserve the compose deployment):
#   LUMAT_BACKUPS_DIR  use this directory instead of touching the volume
#   LUMAT_DB_CONTAINER run psql directly in this container
run_db() {
    if [ -n "${LUMAT_DB_CONTAINER:-}" ]; then
        docker exec -i "$LUMAT_DB_CONTAINER" "$@"
    else
        docker compose --project-name "$COMPOSE_PROJECT" "${COMPOSE_FILES[@]}" exec -T db "$@"
    fi
}

# T7.1: prod no longer mounts `backups` in any service — ensure the volume
# exists (backup.sh creates it; this keeps the drill runnable on its own).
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

BACKUP_NAME=""
SUCCESS=0
FAIL_RECORDED=0

fail() {
    local error="$1"
    echo "restore FAIL: $error" >&2
    if [ "$FAIL_RECORDED" -eq 0 ]; then
        FAIL_RECORDED=1
        if [ -n "$BACKUP_NAME" ]; then
            "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-restore \
                --dir "$BACKUPS_DIR" --status failed \
                --backup-filename "$BACKUP_NAME" --error "$error" \
                >/dev/null 2>&1 || true
        else
            "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-restore \
                --dir "$BACKUPS_DIR" --status failed --error "$error" \
                >/dev/null 2>&1 || true
        fi
    fi
    exit 1
}

on_exit() {
    local rc=$?
    trap - EXIT
    if [ "$SUCCESS" -ne 1 ] && [ "$FAIL_RECORDED" -eq 0 ]; then
        FAIL_RECORDED=1
        if [ -n "$BACKUP_NAME" ]; then
            "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-restore \
                --dir "$BACKUPS_DIR" --status failed \
                --backup-filename "$BACKUP_NAME" --error "restore failed" \
                >/dev/null 2>&1 || true
        else
            "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-restore \
                --dir "$BACKUPS_DIR" --status failed --error "restore failed" \
                >/dev/null 2>&1 || true
        fi
    fi
    exit "$rc"
}
trap on_exit EXIT

NEWEST="$(ls -1t "$BACKUPS_DIR"/lumat-*.sql.gz 2>/dev/null | head -1 || true)"
if [ -z "$NEWEST" ]; then
    fail "no backup found in $BACKUPS_DIR"
fi
BACKUP_NAME="$(basename "$NEWEST")"

DB=postgres
SCRATCH=lumat_restore_test

if ! run_db psql -U lumat -d "$DB" -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS $SCRATCH" -c "CREATE DATABASE $SCRATCH" >/dev/null; then
    fail "scratch database setup failed"
fi

if ! gunzip -c "$NEWEST" 2>/dev/null | run_db psql -U lumat -d "$SCRATCH" -v ON_ERROR_STOP=1 >/dev/null; then
    fail "restore failed"
fi

CUSTOMERS=""
if ! CUSTOMERS="$(run_db psql -U lumat -d "$SCRATCH" -Atc "SELECT count(*) FROM customers")"; then
    fail "row count verification failed"
fi
MESSAGES=""
if ! MESSAGES="$(run_db psql -U lumat -d "$SCRATCH" -Atc "SELECT count(*) FROM messages")"; then
    fail "row count verification failed"
fi

if ! "$PYTHON" "$INFRA_DIR/backup_manifest.py" record-restore \
    --dir "$BACKUPS_DIR" --status ok --backup-filename "$BACKUP_NAME" >/dev/null; then
    echo "restore FAIL: manifest update failed" >&2
    FAIL_RECORDED=1
    exit 1
fi

SUCCESS=1
echo "restore OK (lumat_restore_test, dump $(basename "$NEWEST"), customers=$CUSTOMERS messages=$MESSAGES)"
