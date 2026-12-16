#!/usr/bin/env bash
# install-lumat-crons.sh — versioned, idempotent bootstrap of the host crons
# that drive Lumat's operations entrypoints.
#
# Installs (append-only: every existing crontab line is preserved and an entry
# already present is not duplicated):
#
#   */5 * * * * /usr/bin/docker exec <container> python -m app.ops.sweep >> <logdir>/lumat-sweep.log 2>&1
#   */5 * * * * /usr/bin/docker exec <container> python -m app.ops.worker >> <logdir>/lumat-worker.log 2>&1
#   */5 * * * * /usr/bin/docker exec <container> python -m app.ops.transcribe >> <logdir>/lumat-transcribe.log 2>&1
#
# Run it as the host user `deploy`: it installs into the invoking user's crontab
# and never calls sudo or edits another user's crontab.
#
#   sudo -u deploy /opt/lumat/infra/cron/install-lumat-crons.sh
#   # or, already as deploy:
#   /opt/lumat/infra/cron/install-lumat-crons.sh
#
# Configuration (defaults in parentheses). Flags take precedence over env:
#   --container NAME    / LUMAT_CONTAINER   (lumat-api-1)
#   --log-dir DIR       / LUMAT_LOG_DIR     (/home/deploy)
#   -h, --help
#
# Examples:
#   LUMAT_CONTAINER=lumat-api-1 LUMAT_LOG_DIR=/home/deploy \
#     infra/cron/install-lumat-crons.sh
#   infra/cron/install-lumat-crons.sh --container lumat-api-1 --log-dir /srv/lumat/logs
#
# The script is safe to run repeatedly: a second run adds nothing and reports
# "no changes". It fails with a non-zero exit when `crontab` is unavailable or
# cannot be read, instead of pretending the entries were installed.
set -euo pipefail

usage() {
    sed -n '2,31p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

container="${LUMAT_CONTAINER:-lumat-api-1}"
log_dir="${LUMAT_LOG_DIR:-/home/deploy}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --container)
            [[ $# -ge 2 ]] || { echo "error: --container needs a value" >&2; exit 2; }
            container="$2"
            shift 2
            ;;
        --container=*)
            container="${1#*=}"
            shift
            ;;
        --log-dir)
            [[ $# -ge 2 ]] || { echo "error: --log-dir needs a value" >&2; exit 2; }
            log_dir="$2"
            shift 2
            ;;
        --log-dir=*)
            log_dir="${1#*=}"
            shift
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "$container" || "$container" =~ [[:space:]] ]]; then
    echo "error: --container / LUMAT_CONTAINER must be a non-empty name without whitespace" >&2
    exit 2
fi
if [[ -z "$log_dir" || "$log_dir" =~ [[:space:]] ]]; then
    echo "error: --log-dir / LUMAT_LOG_DIR must be a non-empty path without whitespace" >&2
    exit 2
fi
if [[ "$log_dir" != "/" ]]; then
    log_dir="${log_dir%/}"
fi

if ! command -v crontab >/dev/null 2>&1; then
    echo "error: crontab is not available in PATH; refusing to pretend the cron entries were installed" >&2
    exit 127
fi

err_file="$(mktemp)"
trap 'rm -f "$err_file"' EXIT

set +e
current="$(crontab -l 2>"$err_file")"
read_rc=$?
set -e
if [[ $read_rc -ne 0 ]]; then
    err="$(cat "$err_file")"
    if [[ $read_rc -eq 1 ]] && { [[ -z "$err" ]] || printf '%s' "$err" | grep -qi 'no crontab'; }; then
        current=""
    else
        echo "error: failed to read the current crontab (exit $read_rc): $err" >&2
        exit "$read_rc"
    fi
fi

entries=(
    "*/5 * * * * /usr/bin/docker exec ${container} python -m app.ops.sweep >> ${log_dir}/lumat-sweep.log 2>&1"
    "*/5 * * * * /usr/bin/docker exec ${container} python -m app.ops.worker >> ${log_dir}/lumat-worker.log 2>&1"
    "*/5 * * * * /usr/bin/docker exec ${container} python -m app.ops.transcribe >> ${log_dir}/lumat-transcribe.log 2>&1"
)

existing_lines=()
if [[ -n "$current" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        existing_lines+=("$line")
    done <<< "$current"
fi

added=()
for entry in "${entries[@]}"; do
    present=0
    for ((i = 0; i < ${#existing_lines[@]}; i++)); do
        if [[ "${existing_lines[$i]}" == "$entry" ]]; then
            present=1
            break
        fi
    done
    if [[ $present -eq 0 ]]; then
        existing_lines+=("$entry")
        added+=("$entry")
    fi
done

if [[ ${#added[@]} -eq 0 ]]; then
    echo "no changes: all ${#entries[@]} cron entries already present"
    exit 0
fi

if ! printf '%s\n' "${existing_lines[@]}" | crontab -; then
    echo "error: failed to install the updated crontab" >&2
    exit 1
fi

for entry in "${added[@]}"; do
    echo "added: $entry"
done
echo "installed ${#added[@]} new cron entry(ies); existing crontab lines preserved"
