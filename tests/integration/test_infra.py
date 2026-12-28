"""T1.3 integration tests — local dev env (compose + .env.example, SH-2).

Static checks that don't require a running Docker daemon:

- infra/docker-compose.yml defines `api` + `db` (pgvector) services and the
  db/media/backups volumes (design deployment step 1)
- infra/.env.example documents ALL required env names as placeholders
  (secrets never in repo — SH-2), with no real credential values
- .gitignore keeps `.env`, `media/` and `backups/` out of the repo

The runtime acceptance (docker compose up -> api /health OK, pgvector ready,
migrate.sh in container) is verified live in the apply harness.
"""

from pathlib import Path
import gzip
import subprocess

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "infra" / "docker-compose.yml"
PROD_COMPOSE = REPO_ROOT / "infra" / "docker-compose.prod.yml"
DOCKERFILE = REPO_ROOT / "Dockerfile"
ENV_EXAMPLE = REPO_ROOT / "infra" / ".env.example"
GITIGNORE = REPO_ROOT / ".gitignore"

# Scripts invoked directly by the deploy path (compose container command,
# cron entries, ops.md) — the git index MUST carry the +x bit.
EXECUTABLE_SCRIPTS = (
    REPO_ROOT / "db" / "migrate.sh",
    REPO_ROOT / "db" / "seed.sh",
    REPO_ROOT / "infra" / "backup.sh",
    REPO_ROOT / "infra" / "monitor.sh",
    REPO_ROOT / "infra" / "restore-test.sh",
)

REQUIRED_ENV_NAMES = {
    "APP_SECRET",
    "VERIFY_TOKEN",
    "DATABASE_URL",
    "CHAT_PROVIDER",
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "CHAT_MODEL",
    "EMBED_MODEL",
    "EMBED_DIMS",
    "META_ACCESS_TOKEN",
    "META_PHONE_NUMBER_ID",
    "POSTGRES_PASSWORD",
}

# values that look like real credentials — .env.example must not contain them
SECRET_PATTERNS = ("sk-", "sha256:", "AKIA", "ghp_", "xoxb-")
# documented non-secret dev defaults (not credentials)
ALLOWED_PLAIN_VALUES = {
    "app",
    "lumat",
    "deepseek",  # CHAT_PROVIDER default
    "deepseek-chat",  # CHAT_MODEL default
    "deepseek-flash",  # ASSISTANT_CHAT_MODEL default
    "384",  # EMBED_DIMS default
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",  # EMBED_MODEL default
}


def _load_compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def test_compose_file_exists():
    assert COMPOSE.exists(), "infra/docker-compose.yml missing"
    assert COMPOSE.read_text().strip(), "infra/docker-compose.yml empty"


def test_compose_defines_api_and_db_services():
    compose = _load_compose()
    services = compose.get("services", {})
    assert "api" in services, "compose missing api service"
    assert "db" in services, "compose missing db service"


def test_db_service_uses_pgvector_image():
    compose = _load_compose()
    db = compose["services"]["db"]
    assert "pgvector" in db["image"], "db image must be pgvector"
    assert "POSTGRES_PASSWORD" in db.get("environment", {}).get("POSTGRES_PASSWORD", "").__str__() or \
        db.get("environment", {}).get("POSTGRES_PASSWORD"), "db must receive POSTGRES_PASSWORD"


def test_compose_declares_db_media_backups_volumes():
    compose = _load_compose()
    volumes = compose.get("volumes", {})
    for name in ("db", "media", "backups"):
        assert name in volumes, f"compose missing volume: {name}"


def test_api_service_wires_health_endpoint_port():
    compose = _load_compose()
    api = compose["services"]["api"]
    ports = api.get("ports", [])
    assert any("8000" in p for p in ports), "api must expose port 8000"


def test_api_forwards_meta_template_sync_env():
    """F3 template status sync reads META_WABA_ID + META_TEMPLATES_ACCESS_TOKEN.

    The api service declares its environment explicitly, so values that live
    only in infra/.env never reach the container: without these two lines the
    panel's "Plantillas" tab answers 503 with "META_WABA_ID and
    META_TEMPLATES_ACCESS_TOKEN are required to read Meta templates"
    (docs/ops.md §2.8.10). Optional at boot like the VAPID pair: unset means an
    empty value, not a boot failure.
    """
    env = _load_compose()["services"]["api"]["environment"]
    for name in ("META_WABA_ID", "META_TEMPLATES_ACCESS_TOKEN"):
        assert env.get(name) == f"${{{name}:-}}", (
            f"api must forward {name} (optional); got {env.get(name)!r}"
        )


def test_prod_api_build_wires_deployed_identity():
    compose_text = PROD_COMPOSE.read_text().replace("!reset", "").replace("!override", "")
    compose = yaml.safe_load(compose_text)
    build_args = compose["services"]["api"]["build"]["args"]
    assert "GIT_SHA" in build_args

    dockerfile = DOCKERFILE.read_text()
    assert "ARG GIT_SHA=unknown" in dockerfile
    assert "COPY pyproject.toml ./" in dockerfile


def test_prod_image_ships_every_repo_path_the_runtime_resolves():
    """odd/prod-image-agent-dir: the image copied app/ and db/, but not agent/.

    The runtime resolves these paths relative to the image root:

    - `app/agent_registry.py:223` -> `parents[1] / "agent" / "registry.yaml"`
    - `app/services/prompts.py:30` -> `parents[2] / "agent"`
    - `app/config.py:19` -> `parents[1] / "pyproject.toml"`

    `agent/` was the missing one, so `load_registry()` raised
    `registry file not found: /app/agent/registry.yaml` on the first assistant
    turn and the panel answered with the raw error. The registry has no fallback
    (unlike `prompts.load()`, which silently serves its literal FALLBACKS), so a
    missing `agent/` is a hard failure of every assistant turn.
    """
    dockerfile = DOCKERFILE.read_text()
    for copy in ("COPY pyproject.toml ./", "COPY agent/ agent/", "COPY db/ db/"):
        assert copy in dockerfile, (
            f"the prod image must ship {copy!r}: the runtime resolves that path "
            f"relative to the image root"
        )


def test_prod_api_service_has_a_writable_embedder_cache():
    """odd/prod-embedder-cache: the prod api runs read_only, so the local embedding
    model needs an explicit writable cache. `volumes: !override` silently drops
    anything the base compose declares, which is how prod lost it in the first place.
    """
    compose_text = PROD_COMPOSE.read_text().replace("!reset", "").replace("!override", "")
    compose = yaml.safe_load(compose_text)
    api = compose["services"]["api"]

    mounts = [str(m) for m in api.get("volumes", [])]
    cache_mount = next((m for m in mounts if "/home/appuser/.cache" in m), None)
    assert cache_mount is not None, (
        f"prod api must mount a writable embedder cache, got: {mounts}"
    )
    # Source and writability matter, not just the path: `other:/home/appuser/.cache:ro`
    # satisfies a substring check and still fails exactly like the original bug.
    assert cache_mount.startswith("embed-cache:/home/appuser/.cache"), (
        f"the cache mount must come from the embed-cache volume, got: {cache_mount}"
    )
    assert ":ro" not in cache_mount, f"the cache mount must be writable, got: {cache_mount}"
    assert "embed-cache" in compose.get("volumes", {}), (
        "compose must declare the embed-cache volume"
    )

    env = api.get("environment", {})
    assert env.get("HF_HOME") == "/home/appuser/.cache/huggingface", (
        "prod api must point HF_HOME at the mounted volume (hf_hub's xet cache lives there)"
    )
    assert env.get("FASTEMBED_CACHE_PATH") == "/home/appuser/.cache/fastembed", (
        "prod api must point FASTEMBED_CACHE_PATH at the mounted volume"
    )
    # fastembed's decompress_to_cache rmtree's any cache_dir containing "tmp"
    # (model_management.py:315-316), so neither path may live under /tmp.
    for name in ("HF_HOME", "FASTEMBED_CACHE_PATH"):
        assert "tmp" not in env[name], f"{name} must not live under a 'tmp' path"

    dockerfile = DOCKERFILE.read_text()
    assert "/home/appuser/.cache" in dockerfile, (
        "Dockerfile must pre-create the cache dir so the named volume is appuser-writable"
    )

    assert api.get("read_only") is True, "the read-only hardening must stay"
    assert not api.get("ports"), "prod api must not publish host ports"


def test_env_example_exists_and_has_required_names():
    assert ENV_EXAMPLE.exists(), "infra/.env.example missing"
    content = ENV_EXAMPLE.read_text()
    for name in REQUIRED_ENV_NAMES:
        assert name in content, f".env.example missing env name: {name}"


def test_env_example_has_no_real_secrets():
    """SH-2: secrets never in repo — .env.example carries placeholders only."""
    content = ENV_EXAMPLE.read_text()
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        assert "=" in line, f".env.example line has no '=': {line!r}"
        _key, _, value = line.partition("=")
        assert value.strip(), f".env.example key {_key!r} has empty value"
        assert not any(p in value for p in SECRET_PATTERNS), (
            f".env.example {_key!r} looks like a real secret: {value!r}"
        )
        # placeholder convention: documented token or explicit dev default
        # (e.g. APP_DB_PASSWORD=app for the local role), never a live credential
        assert (
            "change-me" in value
            or "your-" in value
            or value in ALLOWED_PLAIN_VALUES
            # DATABASE_URL embeds the same documented dev role (app:app)
            or "app:app@" in value
        ), (
            f".env.example {_key!r} value is not an obvious placeholder: {value!r}"
        )


def test_gitignore_covers_secrets_and_runtime_data():
    content = GITIGNORE.read_text()
    assert ".env" in content, ".gitignore must ignore .env (SH-2)"
    assert "media/" in content, ".gitignore must ignore media/"
    assert "backups/" in content, ".gitignore must ignore backups/"
    assert "!infra/.env.example" in content, ".gitignore must whitelist .env.example"


def test_deploy_scripts_tracked_as_executable():
    """Deploy scripts must be executable IN THE GIT INDEX (100755), not just in
    the working tree: a fresh clone/bundle drops working-tree chmods, and a
    100644 index breaks the api container (`db/migrate.sh: Permission denied`
    in the compose command) and the cron jobs. Caught by the T7.2 clean-deploy
    rehearsal on a fresh clone."""
    for script in EXECUTABLE_SCRIPTS:
        assert script.exists(), f"missing deploy script: {script}"
        relative = script.relative_to(REPO_ROOT)
        staged = subprocess.run(
            ["git", "ls-files", "--stage", "--", str(relative)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()[0]
        assert staged == "100755", (
            f"{relative} is mode {staged} in the git index; run "
            f"`git update-index --chmod=+x {relative}`"
        )


# ---------------------------------------------------------------------------
# External monitor runtime (Iniciativa 1 T3 / S16)
# ---------------------------------------------------------------------------

MONITOR = REPO_ROOT / "infra" / "monitor.sh"
CURL_SHIM = """#!/usr/bin/env bash
set -euo pipefail
{
  printf 'CALL'
  for arg in "$@"; do printf '|%s' "$arg"; done
  printf '\\n'
} >> "$FAKE_CURL_LOG"
has_smtp=0
has_health=0
has_webhook=0
for arg in "$@"; do
  case "$arg" in
    smtp://*) has_smtp=1 ;;
    */health) has_health=1 ;;
    */webhook/whatsapp) has_webhook=1 ;;
  esac
done
if [ "$has_smtp" -eq 1 ]; then
  exit 0
fi
if [ "$has_webhook" -eq 1 ]; then
  printf '403'
  exit 0
fi
if [ "$has_health" -eq 1 ]; then
  printf '{"status":"ok"}'
  exit 0
fi
exit 0
"""
DOCKER_SHIM = """#!/usr/bin/env bash
set -euo pipefail
{
  printf 'DOCKER'
  for arg in "$@"; do printf '|%s' "$arg"; done
  printf '\\n'
} >> "$FAKE_DOCKER_LOG"
case "${1:-}" in
  volume)
    case "${2:-}" in
      inspect)
        if [ -n "${FAKE_BACKUPS_DIR:-}" ]; then
          printf '%s\\n' "$FAKE_BACKUPS_DIR"
          exit 0
        fi
        exit 1
        ;;
      *) exit 0 ;;
    esac
    ;;
  inspect)
    printf '%s\\n' "${FAKE_CONTAINER_STATE:-running|healthy}"
    exit 0
    ;;
  exec)
    if [ "${2:-}" = "lumat-db-1" ] && [ "${3:-}" = "psql" ]; then
      shift 3
      exec psql "$@"
    fi
    exit 0
    ;;
esac
exit 0
"""
PSQL_SHIM = """#!/usr/bin/env bash
set -euo pipefail
{
  printf 'PSQL'
  for arg in "$@"; do printf '|%s' "$arg"; done
  printf '\\n'
} >> "$FAKE_PSQL_LOG"
if [ "${FAKE_PSQL_HANG_SECONDS:-0}" != "0" ]; then
  sleep "$FAKE_PSQL_HANG_SECONDS"
fi
if [ "${FAKE_DB_UNREACHABLE:-0}" = "1" ]; then
  exit 1
fi
printf '%s\\n' "${FAKE_HEARTBEATS:-}"
"""
VALID_SNAPSHOT_HEADER = (
    "# lumat-ops-recipients format_version: 1\n"
    "# generated_at: 2026-01-01T00:00:00Z\n"
    "# note: the external monitor sends SMTP only; email entries are usable\n"
)


def _write_shim(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _run_monitor(
    tmp_path: Path,
    *,
    container_state: str = "running|healthy",
    heartbeats: str = "sweep|30\nworker|40",
    db_unreachable: bool = False,
    psql_hang_seconds: int = 0,
    process_timeout: float | None = None,
    backups_fresh: bool = True,
    snapshot_content: str | None = None,
    env_overrides: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    _write_shim(shim_dir / "curl", CURL_SHIM)
    _write_shim(shim_dir / "docker", DOCKER_SHIM)
    _write_shim(shim_dir / "psql", PSQL_SHIM)

    infra_dir = tmp_path / "infra"
    infra_dir.mkdir()
    script = infra_dir / "monitor.sh"
    script.write_text(MONITOR.read_text(encoding="utf-8"), encoding="utf-8")
    # The merged monitor validates backup integrity through its sibling manifest
    # helper (F2 S2); copy it next to the script in the isolated harness.
    manifest_src = REPO_ROOT / "infra" / "backup_manifest.py"
    (infra_dir / "backup_manifest.py").write_bytes(manifest_src.read_bytes())

    backups = tmp_path / "backups"
    backups.mkdir()
    if backups_fresh:
        # The merged F2 monitor validates gzip integrity through backup_manifest.py
        # (S2), so the healthy fixture must be a real gzip stream.
        (backups / "lumat-20260101T030000Z.sql.gz").write_bytes(
            gzip.compress(b"-- synthetic dump\n")
        )

    curl_log = tmp_path / "curl.log"
    docker_log = tmp_path / "docker.log"
    psql_log = tmp_path / "psql.log"
    for log in (curl_log, docker_log, psql_log):
        log.write_text("", encoding="utf-8")

    env = {
        "PATH": f"{shim_dir}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_CURL_LOG": str(curl_log),
        "FAKE_DOCKER_LOG": str(docker_log),
        "FAKE_PSQL_LOG": str(psql_log),
        "FAKE_BACKUPS_DIR": str(backups),
        "FAKE_CONTAINER_STATE": container_state,
        "FAKE_HEARTBEATS": heartbeats,
        "FAKE_DB_UNREACHABLE": "1" if db_unreachable else "0",
        "FAKE_PSQL_HANG_SECONDS": str(psql_hang_seconds),
        "SMTP_HOST": "smtp.test.invalid",
        "SMTP_PORT": "587",
        "SMTP_FROM": "monitor@lumat.test",
        "SMTP_TO": "fallback@example.com",
    }
    if snapshot_content is not None:
        snapshot = tmp_path / "ops-recipients.tsv"
        snapshot.write_text(snapshot_content, encoding="utf-8")
        env["OPS_RECIPIENTS_SNAPSHOT_PATH"] = str(snapshot)
    if env_overrides:
        env.update(env_overrides)

    result = subprocess.run(
        ["bash", str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=process_timeout,
    )

    recipients: list[str] = []
    for line in curl_log.read_text(encoding="utf-8").splitlines():
        parts = line.split("|")
        if not any(part.startswith("smtp://") for part in parts):
            continue
        for index, part in enumerate(parts):
            if part == "--mail-rcpt" and index + 1 < len(parts):
                recipients.append(parts[index + 1])
    return result, recipients


def test_monitor_all_healthy_exits_zero_without_alert(tmp_path: Path):
    result, recipients = _run_monitor(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "health=OK" in result.stdout
    assert "webhook_probe=OK" in result.stdout
    assert "backup_age=OK" in result.stdout
    assert "ops_container=OK" in result.stdout
    assert "worker_heartbeat=OK" in result.stdout
    assert "sweep_heartbeat=OK" in result.stdout
    assert recipients == []


def test_monitor_fails_when_worker_container_is_stopped(tmp_path: Path):
    result, recipients = _run_monitor(tmp_path, container_state="exited|")

    assert result.returncode == 1
    assert "ops_container=FAIL(stopped)" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_fails_when_worker_container_is_unhealthy(tmp_path: Path):
    result, recipients = _run_monitor(tmp_path, container_state="running|unhealthy")

    assert result.returncode == 1
    assert "ops_container=FAIL(unhealthy)" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_fails_when_worker_heartbeat_is_overdue(tmp_path: Path):
    result, recipients = _run_monitor(
        tmp_path, heartbeats="sweep|30\nworker|1200"
    )

    assert result.returncode == 1
    assert "worker_heartbeat=FAIL(overdue 1200s)" in result.stderr
    assert "sweep_heartbeat=OK" in result.stdout
    assert recipients == ["fallback@example.com"]


def test_monitor_fails_when_sweep_heartbeat_is_overdue(tmp_path: Path):
    result, recipients = _run_monitor(
        tmp_path, heartbeats="sweep|1200\nworker|30"
    )

    assert result.returncode == 1
    assert "worker_heartbeat=OK" in result.stdout
    assert "sweep_heartbeat=FAIL(overdue 1200s)" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_reports_database_unreachable_as_a_failure(tmp_path: Path):
    result, recipients = _run_monitor(tmp_path, db_unreachable=True)

    assert result.returncode == 1
    assert "heartbeat_db=FAIL(database unreachable)" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_bounds_hung_database_query_and_reports_unreachable(tmp_path: Path):
    result, recipients = _run_monitor(
        tmp_path,
        psql_hang_seconds=5,
        process_timeout=4,
        env_overrides={"LUMAT_MONITOR_PSQL_TIMEOUT_SECONDS": "1"},
    )

    assert result.returncode == 1
    assert "heartbeat_db=FAIL(database unreachable)" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_sends_alert_to_both_snapshot_email_recipients(tmp_path: Path):
    snapshot = (
        VALID_SNAPSHOT_HEADER
        + "email\tone@example.com\n"
        + "whatsapp\t+56912345678\n"
        + "email\ttwo@example.com\n"
    )
    result, recipients = _run_monitor(
        tmp_path, container_state="exited|", snapshot_content=snapshot
    )

    assert result.returncode == 1
    assert sorted(recipients) == ["one@example.com", "two@example.com"]
    assert "fallback@example.com" not in recipients


def test_monitor_uses_smtp_to_when_snapshot_is_missing(tmp_path: Path):
    result, recipients = _run_monitor(
        tmp_path,
        container_state="exited|",
        env_overrides={
            "OPS_RECIPIENTS_SNAPSHOT_PATH": str(tmp_path / "missing.tsv")
        },
    )

    assert result.returncode == 1
    assert recipients == ["fallback@example.com"]


@pytest.mark.parametrize(
    "snapshot",
    [
        "not a snapshot at all\nemail\tbroken\n",
        VALID_SNAPSHOT_HEADER
        + "email\tvalid@example.com\n"
        + "this line has no tab\n",
        VALID_SNAPSHOT_HEADER + "email\tnot-an-email\n",
        "",
        VALID_SNAPSHOT_HEADER + "whatsapp\t+56912345678\n",
    ],
)
def test_monitor_falls_back_to_smtp_to_when_snapshot_is_unusable(
    tmp_path: Path, snapshot: str
):
    result, recipients = _run_monitor(
        tmp_path, container_state="exited|", snapshot_content=snapshot
    )

    assert result.returncode == 1
    assert "ALERT:" in result.stderr
    assert recipients == ["fallback@example.com"]


def test_monitor_sends_duplicate_snapshot_recipient_only_once(tmp_path: Path):
    snapshot = (
        VALID_SNAPSHOT_HEADER
        + "email\tdup@example.com\n"
        + "email\tdup@example.com\n"
    )
    result, recipients = _run_monitor(
        tmp_path, container_state="exited|", snapshot_content=snapshot
    )

    assert result.returncode == 1
    assert recipients == ["dup@example.com"]
