#!/usr/bin/env python3
"""S18 (F2.3) independent recovery verification for LUMAT operational backups.

Synthetic data only; isolated PostgreSQL containers (tmpfs, unique names) and a
throwaway temp directory under /tmp. The official FiloSottile/age CLI binary is
downloaded from the official GitHub release into that temp directory and used
as the ONLY decryptor (pyrage is used solely by the gateway encryption path).

The script:
  1. starts an isolated PostgreSQL container with a synthetic schema/data set
  2. runs the real infra/backup.sh (via backward-compatible env overrides)
  3. generates an age key with the real browser/frontend module
     web/src/components/pages/backupsAgeKey.ts through Node type stripping
  4. registers/validates the public key through the in-process gateway API
  5. downloads the operational backup through the gateway ticket/auth flow
  6. decrypts the .age file with the official age CLI in an isolated dir,
     compares bytes + SHA-256 with the operational dump, gzip -dc and restores
     into a second isolated PostgreSQL container, verifying data/relations/
     constraints/functional queries
  7. verifies wrong key, truncated/tampered ciphertext, rotation to a new key
     after losing the old key, and operational continuity without client keys
  8. cleans up containers, temp files and every private key file

Never prints private key material. Run with the repo virtualenv:
    .venv/bin/python scripts/verify_f2_recovery.py
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

AGE_VERSION = os.environ.get("F2_AGE_VERSION", "v1.4.0")
PG_IMAGE = os.environ.get("F2_PG_IMAGE", "pgvector/pgvector:pg16")
SYNTHETIC_MARKER = "F2_SYNTHETIC_ONLY_MARKER_7c1e"
KEYGEN_SCRIPT = REPO_ROOT / "scripts" / "f2_keygen_recovery.mjs"

# Official GitHub release asset digest (FiloSottile/age v1.4.0) used as a
# fallback if the GitHub API metadata call is unavailable.
KNOWN_AGE_DIGESTS = {
    ("v1.4.0", "linux-amd64"): (
        "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd"
    ),
}

EVIDENCE: list[str] = []
LOG_TEXTS: list[str] = []
_SECRETS: list[str] = []
_TEMP_ROOT: str | None = None


class VerificationError(Exception):
    pass


def scrub(value: object) -> str:
    text = str(value)
    if _TEMP_ROOT:
        text = text.replace(_TEMP_ROOT, "<tmp>")
    for secret in _SECRETS:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def note(label: str, detail: str) -> None:
    line = f"{label}: {scrub(detail)}"
    EVIDENCE.append(line)
    print(f"[PASS] {line}", flush=True)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_cmd(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 180,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
    }
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    else:
        kwargs["stdin"] = subprocess.DEVNULL
    proc = subprocess.run(args, **kwargs)
    LOG_TEXTS.append(proc.stdout.decode("utf-8", errors="replace"))
    LOG_TEXTS.append(proc.stderr.decode("utf-8", errors="replace"))
    return proc


# --- isolated PostgreSQL ----------------------------------------------------


class DockerIsolation:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.label = f"lumat.f2.recovery={run_id}"
        self.containers: list[str] = []

    def run(
        self,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 180,
    ) -> subprocess.CompletedProcess[bytes]:
        return run_cmd(["docker", *args], input_bytes=input_bytes, timeout=timeout)

    def start_postgres(self, name: str, db_name: str) -> None:
        image = self.run(["image", "inspect", PG_IMAGE], timeout=30)
        if image.returncode != 0:
            pulled = self.run(["pull", PG_IMAGE], timeout=600)
            require(
                pulled.returncode == 0,
                f"docker image unavailable: {scrub(pulled.stderr.decode(errors='replace'))[:240]}",
            )
        created = self.run(
            [
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--label",
                self.label,
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-e",
                "POSTGRES_USER=lumat",
                "-e",
                "POSTGRES_PASSWORD=synthetic-only",
                "-e",
                f"POSTGRES_DB={db_name}",
                PG_IMAGE,
            ],
            timeout=120,
        )
        require(
            created.returncode == 0,
            f"isolated postgres start failed: {scrub(created.stderr.decode(errors='replace'))[:240]}",
        )
        self.containers.append(name)
        deadline = time.time() + 90
        while time.time() < deadline:
            ready = self.exec(
                name,
                [
                    "psql",
                    "-U",
                    "lumat",
                    "-d",
                    db_name,
                    "-X",
                    "-q",
                    "-c",
                    "SELECT 1",
                ],
                timeout=15,
            )
            if ready.returncode == 0:
                return
            time.sleep(0.5)
        raise VerificationError("isolated postgres did not become ready")

    def exec(
        self,
        name: str,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 120,
    ) -> subprocess.CompletedProcess[bytes]:
        return self.run(
            ["exec", "-i", name, *args],
            input_bytes=input_bytes,
            timeout=timeout,
        )

    def psql(
        self,
        name: str,
        db_name: str,
        sql: str,
        *,
        tuples_only: bool = False,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[bytes]:
        args = [
            "psql",
            "-U",
            "lumat",
            "-d",
            db_name,
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        if tuples_only:
            args.extend(["-A", "-t"])
        args.extend(["-c", sql])
        return self.exec(name, args, timeout=timeout)

    def psql_out(self, name: str, db_name: str, sql: str) -> str:
        proc = self.psql(name, db_name, sql, tuples_only=True)
        require(
            proc.returncode == 0,
            f"psql query failed: {scrub(proc.stderr.decode(errors='replace'))[:240]}",
        )
        return proc.stdout.decode("utf-8", errors="replace").strip()

    def remove_container(self, name: str) -> bool:
        inspect = self.run(
            [
                "inspect",
                "-f",
                '{{index .Config.Labels "lumat.f2.recovery"}}',
                name,
            ],
            timeout=20,
        )
        if inspect.returncode != 0:
            return False
        label = inspect.stdout.decode("utf-8", errors="replace").strip()
        if label != self.run_id:
            # Never remove a container we did not create.
            return False
        self.run(["rm", "-f", name], timeout=60)
        self.containers = [c for c in self.containers if c != name]
        return True


# --- synthetic schema and canonical comparison queries ----------------------

SCHEMA_SQL = f"""
-- {SYNTHETIC_MARKER}: synthetic fixture for independent recovery verification only.
CREATE TABLE customers (
    id integer PRIMARY KEY,
    name text NOT NULL,
    email text NOT NULL UNIQUE,
    phone text NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN ('active', 'inactive'))
);
CREATE TABLE cases (
    id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    code text NOT NULL UNIQUE,
    stage text NOT NULL CHECK (stage IN ('open', 'closed')),
    amount numeric(10,2) NOT NULL CHECK (amount >= 0)
);
CREATE TABLE appointments (
    id integer PRIMARY KEY,
    case_id integer NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    scheduled_for timestamptz NOT NULL,
    UNIQUE (case_id, scheduled_for)
);
CREATE TABLE audit (
    id bigserial PRIMARY KEY,
    case_id integer REFERENCES cases(id) ON DELETE SET NULL,
    actor text NOT NULL,
    action text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    CONSTRAINT audit_payload_object CHECK (jsonb_typeof(payload) = 'object')
);
CREATE TABLE messages (
    id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    body text NOT NULL
);
INSERT INTO customers (id, name, email, phone, status) VALUES
 (1, 'Ana {SYNTHETIC_MARKER}', 'ana@example.test', '+56900000001', 'active'),
 (2, 'Beto Sintetico', 'beto@example.test', '+56900000002', 'inactive'),
 (3, 'Carla Sintetica', 'carla@example.test', '+56900000003', 'active');
INSERT INTO cases (id, customer_id, code, stage, amount) VALUES
 (10, 1, 'CASE-001', 'open', 125.50),
 (11, 1, 'CASE-002', 'closed', 0.00),
 (12, 2, 'CASE-003', 'open', 999.99),
 (13, 3, 'CASE-004', 'open', 42.00);
INSERT INTO appointments (id, case_id, scheduled_for) VALUES
 (100, 10, '2026-01-05T09:00:00Z'),
 (101, 10, '2026-01-12T09:00:00Z'),
 (102, 12, '2026-02-01T10:30:00Z'),
 (103, 13, '2026-02-03T11:00:00Z'),
 (104, 13, '2026-02-10T11:00:00Z');
INSERT INTO audit (id, case_id, actor, action, payload) VALUES
 (1, 10, 'owner', 'case.created', '{{"code":"CASE-001"}}'),
 (2, 11, 'owner', 'case.closed', '{{"code":"CASE-002"}}'),
 (3, 12, 'assistant', 'appointment.created', '{{"appt":102}}'),
 (4, 13, 'owner', 'case.created', '{{"code":"CASE-004"}}'),
 (5, 10, 'system', 'backup.checked', '{{"ok":true}}'),
 (6, 12, 'system', 'audit.synthetic', '{{"marker":"{SYNTHETIC_MARKER}"}}');
INSERT INTO messages (id, customer_id, body) VALUES
 (1, 1, 'Hola {SYNTHETIC_MARKER}'),
 (2, 1, 'Segundo mensaje sintetico'),
 (3, 2, 'Tercer mensaje sintetico'),
 (4, 3, 'Cuarto mensaje sintetico');
SELECT setval(pg_get_serial_sequence('audit', 'id'), (SELECT max(id) FROM audit));
"""

EXPECTED_COUNTS = {
    "appointments": "5",
    "audit": "6",
    "cases": "4",
    "customers": "3",
    "messages": "4",
}

CANONICAL_QUERIES = {
    "counts": (
        "SELECT 'appointments', count(*) FROM appointments "
        "UNION ALL SELECT 'audit', count(*) FROM audit "
        "UNION ALL SELECT 'cases', count(*) FROM cases "
        "UNION ALL SELECT 'customers', count(*) FROM customers "
        "UNION ALL SELECT 'messages', count(*) FROM messages ORDER BY 1"
    ),
    "relations": (
        "SELECT c.relname || ':' || c.relkind::text FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'S') ORDER BY 1"
    ),
    "constraints": (
        "SELECT conrelid::regclass::text || '|' || conname || '|' || contype::text "
        "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1"
    ),
    "indexes": (
        "SELECT indexname || '|' || indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' ORDER BY indexname"
    ),
    "functional_join": (
        "SELECT cu.id || '|' || cu.name || '|' || count(DISTINCT ca.id) || '|' || "
        "count(DISTINCT ap.id) || '|' || coalesce(sum(ca.amount), 0)::text "
        "FROM customers cu "
        "LEFT JOIN cases ca ON ca.customer_id = cu.id "
        "LEFT JOIN appointments ap ON ap.case_id = ca.id "
        "GROUP BY cu.id, cu.name ORDER BY cu.id"
    ),
    "case_aggregate": (
        "SELECT stage || '|' || count(*) || '|' || sum(amount)::text "
        "FROM cases GROUP BY stage ORDER BY stage"
    ),
    "appointments_join": (
        "SELECT ap.id || '|' || ca.code || '|' || "
        "to_char(ap.scheduled_for AT TIME ZONE 'UTC', 'YYYY-MM-DD\"HH24:MI:SS') "
        "FROM appointments ap JOIN cases ca ON ca.id = ap.case_id ORDER BY ap.id"
    ),
    "messages_join": (
        "SELECT m.id || '|' || cu.email || '|' || m.body FROM messages m "
        "JOIN customers cu ON cu.id = m.customer_id ORDER BY m.id"
    ),
    "audit_rows": "SELECT id || '|' || action || '|' || actor FROM audit ORDER BY id",
    "sequence": "SELECT last_value::text || '|' || is_called::text FROM audit_id_seq",
}


def parse_counts(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        name, _, count = line.partition("|")
        result[name] = count
    return result


# --- official age CLI installation ------------------------------------------


def _age_platform() -> tuple[str, str]:
    system = sys.platform
    if system.startswith("linux"):
        os_name = "linux"
    elif system == "darwin":
        os_name = "darwin"
    else:
        raise VerificationError(f"unsupported age platform: {system}")
    machine = platform.machine().lower()
    arch_map = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "armv7l": "arm",
        "armv6l": "arm",
    }
    arch = arch_map.get(machine)
    if arch is None:
        raise VerificationError(f"unsupported age architecture: {machine}")
    return os_name, arch


def _github_release_digest(version: str, asset_name: str) -> str | None:
    url = f"https://api.github.com/repos/FiloSottile/age/releases/tags/{version}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "lumat-f2-recovery-verifier"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    for asset in release.get("assets", []):
        if asset.get("name") != asset_name:
            continue
        digest = asset.get("digest")
        if isinstance(digest, str) and digest.startswith("sha256:"):
            return digest.split(":", 1)[1]
    return None


def _checksums_txt_digest(version: str, asset_name: str) -> str | None:
    url = (
        "https://github.com/FiloSottile/age/releases/download/"
        f"{version}/checksums.txt"
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "lumat-f2-recovery-verifier"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8", errors="replace")
    except Exception:
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == asset_name:
            return parts[0].lower()
    return None


def install_age_cli(temp_root: Path) -> tuple[Path, str, str]:
    age_dir = temp_root / "age-install"
    age_dir.mkdir(parents=True, exist_ok=True)
    os_name, arch = _age_platform()
    asset = f"age-{AGE_VERSION}-{os_name}-{arch}.tar.gz"
    url = (
        "https://github.com/FiloSottile/age/releases/download/"
        f"{AGE_VERSION}/{asset}"
    )
    tarball = age_dir / asset
    request = urllib.request.Request(
        url, headers={"User-Agent": "lumat-f2-recovery-verifier"}
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            with tarball.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
    except Exception as exc:
        raise VerificationError(
            "official age binary unavailable from GitHub release "
            f"({url}): {type(exc).__name__}: {scrub(exc)}; refusing to substitute pyrage"
        ) from exc

    actual_digest = sha256_file(tarball)
    expected_digest = _github_release_digest(AGE_VERSION, asset)
    digest_source = "GitHub release asset digest"
    if expected_digest is None:
        expected_digest = _checksums_txt_digest(AGE_VERSION, asset)
        digest_source = "release checksums.txt"
    if expected_digest is None:
        expected_digest = KNOWN_AGE_DIGESTS.get((AGE_VERSION, f"{os_name}-{arch}"))
        digest_source = "pinned official release digest"
    if expected_digest is None:
        raise VerificationError(
            "official age tarball checksum could not be verified from GitHub digest, "
            "checksums.txt or pinned official digest"
        )
    require(
        actual_digest == expected_digest.lower(),
        "official age release tarball SHA-256 does not match published digest",
    )
    checksum_status = "verified"

    extract_dir = age_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball, "r:gz") as archive:
        for member in archive.getmembers():
            member_path = Path(member.name)
            require(
                not member_path.is_absolute() and ".." not in member_path.parts,
                "unsafe member in age release archive",
            )
        archive.extractall(extract_dir, filter="data")

    candidates = sorted(
        path
        for path in extract_dir.rglob("age")
        if path.is_file() and not path.is_symlink()
    )
    require(len(candidates) >= 1, "age binary missing from official release archive")
    preferred = extract_dir / "age" / "age"
    age_bin = preferred if preferred in candidates else candidates[0]
    if not os.access(age_bin, os.X_OK):
        age_bin.chmod(0o755)

    version_proc = run_cmd([str(age_bin), "--version"], timeout=30)
    require(version_proc.returncode == 0, "age --version failed")
    version_text = (
        version_proc.stdout.decode("utf-8", errors="replace").strip()
        or version_proc.stderr.decode("utf-8", errors="replace").strip()
    )
    note(
        "age_binary",
        f"official FiloSottile/age {AGE_VERSION} installed isolated under <tmp>; "
        f"version={version_text or 'unknown'}; tarball_sha256={actual_digest}; "
        f"checksum={checksum_status} ({digest_source})",
    )
    return age_bin, actual_digest, checksum_status


# --- frontend key generation ------------------------------------------------


def generate_frontend_key(key_path: Path) -> tuple[str, str]:
    key_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["NODE_NO_WARNINGS"] = "1"
    proc = run_cmd(
        ["node", "--experimental-strip-types", str(KEYGEN_SCRIPT), str(key_path)],
        timeout=60,
        cwd=REPO_ROOT,
        env=env,
    )
    require(
        proc.returncode == 0,
        "frontend keygen failed rc="
        f"{proc.returncode}: {scrub(proc.stderr.decode(errors='replace'))[:240]}",
    )
    require(
        key_path.is_file() and not key_path.is_symlink(),
        "frontend keygen did not create a regular key file",
    )
    require(
        stat.S_IMODE(key_path.stat().st_mode) == 0o600,
        "frontend key file permissions are not 0600",
    )
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise VerificationError("frontend keygen returned invalid JSON") from exc
    public_key = data.get("publicKey")
    require(
        isinstance(public_key, str) and public_key.startswith("age1"),
        "frontend keygen did not return an age1 public key",
    )
    content = key_path.read_text(encoding="utf-8")
    secret_lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip().startswith("AGE-SECRET-KEY-1")
    ]
    require(
        len(secret_lines) == 1,
        "frontend key file does not contain exactly one age secret key",
    )
    secret = secret_lines[0]
    _SECRETS.append(secret)
    output_text = proc.stdout.decode("utf-8", errors="replace")
    error_text = proc.stderr.decode("utf-8", errors="replace")
    require(
        secret not in output_text and secret not in error_text,
        "frontend keygen emitted private key material",
    )
    return public_key, secret


# --- operational scripts ----------------------------------------------------


def run_backup_script(backups_dir: Path, db_container: str) -> tuple[Path, dict[str, Any]]:
    env = os.environ.copy()
    env.update(
        {
            "PYTHON": sys.executable,
            "LUMAT_BACKUPS_DIR": str(backups_dir),
            "LUMAT_DB_CONTAINER": db_container,
        }
    )
    proc = run_cmd(
        ["bash", str(REPO_ROOT / "infra" / "backup.sh")],
        timeout=180,
        env=env,
    )
    require(
        proc.returncode == 0,
        f"backup.sh failed rc={proc.returncode}: {scrub(proc.stderr.decode(errors='replace'))[:300]}",
    )
    stdout = proc.stdout.decode("utf-8", errors="replace")
    match = re.search(r"backup OK: (?:\S*/)?(lumat-\d{8}T\d{6}Z\.sql\.gz)", stdout)
    require(match is not None, "backup.sh output missing published filename")
    filename = match.group(1)
    backup_path = backups_dir / filename
    require(backup_path.is_file(), "published operational backup missing")
    require(not list(backups_dir.glob("*.tmp")), "backup temporary file left behind")
    manifest = json.loads(
        (backups_dir / "backups-manifest.json").read_text(encoding="utf-8")
    )
    entry = next(
        (item for item in manifest["backups"] if item["filename"] == filename),
        None,
    )
    require(entry is not None, "manifest missing published backup entry")
    actual_sha = sha256_file(backup_path)
    require(entry["sha256"] == actual_sha, "manifest sha256 mismatch")
    require(
        entry["size_bytes"] == backup_path.stat().st_size,
        "manifest size mismatch",
    )
    require(
        manifest["last_attempt"]["status"] == "ok"
        and manifest["last_attempt"]["filename"] == filename,
        "manifest last attempt not ok",
    )
    gzip_check = run_cmd(["gzip", "-t", str(backup_path)], timeout=60)
    require(gzip_check.returncode == 0, "gzip -t failed on operational backup")
    return backup_path, manifest


def wait_for_new_backup_stamp(backups_dir: Path) -> None:
    existing = {p.name for p in backups_dir.glob("lumat-*.sql.gz")}
    for _ in range(30):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if f"lumat-{stamp}.sql.gz" not in existing:
            return
        time.sleep(0.2)
    raise VerificationError("could not obtain a distinct backup timestamp")


# --- gateway in-process flow ------------------------------------------------


def gateway_flow(
    temp_root: Path,
    backups_dir: Path,
    backup1_name: str,
    original_bytes1: bytes,
    original_sha1: str,
    key1_path: Path,
    key2_path: Path,
) -> dict[str, Any]:
    import httpx
    from fastapi.testclient import TestClient

    from app.backup_gateway.app import create_app
    from app.backup_gateway.config import GatewaySettings
    from app.backup_gateway.keys import fingerprint_for
    from app.backup_gateway.state import StateStore

    passphrase = secrets.token_urlsafe(24)
    state_dir = temp_root / "gateway-state"
    settings = GatewaySettings(
        state_dir=state_dir,
        backups_dir=backups_dir,
        audit_url="http://audit.internal/panel/api/internal/audit",
        audit_token=secrets.token_urlsafe(16),
        panel_access_url="http://api.internal/panel/api/internal/backup-access",
        cookie_secure=False,
        bcrypt_rounds=4,
        stale_after_seconds=93600,
    )
    store = StateStore(state_dir)
    store.provision("owner", passphrase, bcrypt_rounds=settings.bcrypt_rounds)
    audit_events: list[dict[str, Any]] = []
    panel_access_calls: list[dict[str, Any]] = []
    panel_session_cookie = secrets.token_urlsafe(16)

    def audit_handler(request: httpx.Request) -> httpx.Response:
        try:
            event = json.loads(request.content.decode("utf-8"))
        except ValueError:
            event = {"invalid": True}
        audit_events.append(event)
        return httpx.Response(200, json={"ok": True})

    def panel_access_handler(request: httpx.Request) -> httpx.Response:
        panel_access_calls.append(
            {
                "cookie": request.headers.get("cookie", ""),
                "token_ok": request.headers.get("x-lumat-audit-token")
                == settings.audit_token,
            }
        )
        if request.headers.get("x-lumat-audit-token") != settings.audit_token:
            return httpx.Response(403, json={"detail": "forbidden"})
        cookie_header = request.headers.get("cookie", "")
        if f"session={panel_session_cookie}" not in cookie_header:
            return httpx.Response(401, json={"detail": "unauthorized"})
        return httpx.Response(200, json={"username": "owner", "user_id": 1})

    app = create_app(
        settings,
        audit_transport=httpx.MockTransport(audit_handler),
        panel_access_transport=httpx.MockTransport(panel_access_handler),
    )
    public_key1, _secret1 = generate_frontend_key(key1_path)
    fingerprint1 = fingerprint_for(public_key1)

    results: dict[str, Any] = {}

    with TestClient(app) as client:
        client.cookies.set("session", panel_session_cookie)
        session = client.post(
            "/panel/api/backups/session", json={"passphrase": passphrase}
        )
        require(
            session.status_code == 204,
            f"gateway session failed status={session.status_code}",
        )

        invalid = client.post(
            "/panel/api/backups/key",
            json={
                "passphrase": passphrase,
                "public_key": "age1invalid",
                "confirm_custody": True,
            },
        )
        require(
            invalid.status_code == 400
            and invalid.json().get("detail") == "invalid age recipient",
            "gateway did not reject invalid age recipient",
        )
        require(
            store.load().public_key is None,
            "invalid public key registration mutated gateway state",
        )
        no_custody = client.post(
            "/panel/api/backups/key",
            json={
                "passphrase": passphrase,
                "public_key": public_key1,
                "confirm_custody": False,
            },
        )
        require(
            no_custody.status_code == 400
            and "custody" in no_custody.json().get("detail", ""),
            "gateway did not require explicit custody confirmation",
        )
        registered = client.post(
            "/panel/api/backups/key",
            json={
                "passphrase": passphrase,
                "public_key": public_key1,
                "confirm_custody": True,
            },
        )
        require(
            registered.status_code == 200,
            f"public key registration failed status={registered.status_code}",
        )
        registered_payload = registered.json()
        require(
            registered_payload.get("public_key") == public_key1
            and registered_payload.get("fingerprint") == fingerprint1
            and registered_payload.get("version") == 1,
            "registered key payload mismatch",
        )
        state_text = (state_dir / "gateway-state.json").read_text(encoding="utf-8")
        require(
            "AGE-SECRET-KEY" not in state_text and _secret1 not in state_text,
            "private key material found in gateway state",
        )
        note(
            "gateway_key_registration",
            "invalid_recipient=400; custody_not_confirmed=400; "
            f"registered public fingerprint={fingerprint1} version=1; "
            f"panel_authorization_checks={len(panel_access_calls)}; "
            "gateway_state_contains_private_key=false",
        )

        status = client.get("/panel/api/backups/status")
        require(status.status_code == 200, "gateway status failed")
        status_payload = status.json()
        require(
            status_payload["key"]["configured"] is True
            and status_payload["key"]["fingerprint"] == fingerprint1,
            "gateway status key metadata mismatch",
        )
        records = {
            item["filename"]: item for item in status_payload.get("backups", [])
        }
        require(
            backup1_name in records
            and records[backup1_name]["integrity"] == "verified"
            and records[backup1_name]["download_available"] is True,
            "gateway does not report operational backup as verified/downloadable",
        )

        def download_via_gateway(filename: str) -> tuple[bytes, dict[str, str], str]:
            authorized = client.post(
                f"/panel/api/backups/{filename}/authorize",
                json={"passphrase": passphrase},
            )
            require(
                authorized.status_code == 200,
                f"gateway authorize failed status={authorized.status_code}: "
                f"{scrub(authorized.text)[:200]}",
            )
            auth_body = authorized.json()
            require(
                auth_body.get("ok") is True
                and auth_body.get("filename") == f"{filename}.age",
                "gateway authorize payload mismatch",
            )
            ticket = ""
            set_cookie = authorized.headers.get("set-cookie", "")
            match = re.search(r"lumat_backup_download=([^;]+)", set_cookie)
            if match:
                ticket = match.group(1)
                require(
                    ticket not in authorized.text,
                    "download ticket exposed in authorize response body",
                )
            response = client.get(f"/panel/api/backups/{filename}/download")
            require(
                response.status_code == 200,
                f"gateway download failed status={response.status_code}: "
                f"{scrub(response.text)[:200]}",
            )
            headers = {key.lower(): value for key, value in response.headers.items()}
            require(
                headers.get("content-disposition")
                == f'attachment; filename="{filename}.age"',
                "download Content-Disposition mismatch",
            )
            require(
                headers.get("content-type") == "application/octet-stream",
                "download Content-Type mismatch",
            )
            cache_control = headers.get("cache-control", "")
            require(
                "private" in cache_control and "no-store" in cache_control,
                "download Cache-Control mismatch",
            )
            require(
                headers.get("x-content-type-options") == "nosniff",
                "download nosniff header missing",
            )
            return response.content, headers, ticket

        ciphertext1, _headers1, ticket1 = download_via_gateway(backup1_name)
        require(
            ciphertext1.startswith(b"age-encryption.org/v1"),
            "downloaded payload is not age ciphertext",
        )
        require(
            ciphertext1 != original_bytes1,
            "downloaded payload equals plaintext operational dump",
        )
        marker_bytes = SYNTHETIC_MARKER.encode("utf-8")
        require(
            marker_bytes not in ciphertext1,
            "synthetic plaintext marker found in downloaded ciphertext",
        )
        for needle in (b"CREATE TABLE", b"INSERT INTO", b"pg_dump"):
            require(
                needle not in ciphertext1,
                f"plaintext marker {needle!r} found in downloaded ciphertext",
            )
        allowed_backup_entries = {
            ".backups-manifest.lock",
            "backups-manifest.json",
            backup1_name,
        }
        unexpected_entries = sorted(
            p.name
            for p in backups_dir.iterdir()
            if p.name not in allowed_backup_entries
        )
        require(
            not unexpected_entries,
            f"unexpected persistent files in backups dir: {unexpected_entries}",
        )

        results.update(
            {
                "passphrase": passphrase,
                "state_dir": state_dir,
                "client_public_key1": public_key1,
                "fingerprint1": fingerprint1,
                "ciphertext1": ciphertext1,
                "ticket1": ticket1,
                "backup1_name": backup1_name,
            }
        )
        note(
            "gateway_download_initial",
            f"file={backup1_name}.age size={len(ciphertext1)} "
            f"sha256={sha256_bytes(ciphertext1)} age_header=age-encryption.org/v1 "
            "plaintext_marker_present=false persistent_plaintext_or_age_file=false "
            "headers_disposition_contenttype_cachecontrol_nosniff=ok",
        )

        # Rotation: new key after losing the old one (simulated).
        public_key2, _secret2 = generate_frontend_key(key2_path)
        fingerprint2 = fingerprint_for(public_key2)
        guard = client.post(
            "/panel/api/backups/key",
            json={
                "passphrase": passphrase,
                "public_key": public_key2,
                "confirm_custody": True,
                "rotate": False,
            },
        )
        require(
            guard.status_code == 409
            and "rotation" in guard.json().get("detail", ""),
            "gateway did not require explicit rotation confirmation",
        )
        rotated = client.post(
            "/panel/api/backups/key",
            json={
                "passphrase": passphrase,
                "public_key": public_key2,
                "confirm_custody": True,
                "rotate": True,
            },
        )
        require(
            rotated.status_code == 200,
            f"key rotation failed status={rotated.status_code}",
        )
        rotated_payload = rotated.json()
        require(
            rotated_payload.get("public_key") == public_key2
            and rotated_payload.get("fingerprint") == fingerprint2
            and rotated_payload.get("version") == 2,
            "rotated key payload mismatch",
        )
        ciphertext2, _headers2, ticket2 = download_via_gateway(backup1_name)
        require(
            ciphertext2.startswith(b"age-encryption.org/v1")
            and ciphertext2 != original_bytes1
            and ciphertext2 != ciphertext1,
            "rotated download is not fresh age ciphertext",
        )
        require(
            marker_bytes not in ciphertext2,
            "synthetic plaintext marker found in rotated ciphertext",
        )
        status2 = client.get("/panel/api/backups/status")
        require(status2.status_code == 200, "status after rotation failed")
        status2_payload = status2.json()
        require(
            status2_payload["key"]["version"] == 2
            and status2_payload["key"]["fingerprint"] == fingerprint2,
            "status after rotation key metadata mismatch",
        )
        require(
            backup1_name in {
                item["filename"] for item in status2_payload.get("backups", [])
            },
            "still-available operational backup missing after rotation",
        )
        unexpected_after_rotation = sorted(
            p.name
            for p in backups_dir.iterdir()
            if p.name
            not in {".backups-manifest.lock", "backups-manifest.json", backup1_name}
        )
        require(
            not unexpected_after_rotation,
            "unexpected persistent files after rotation download: "
            f"{unexpected_after_rotation}",
        )
        results.update(
            {
                "client_public_key2": public_key2,
                "fingerprint2": fingerprint2,
                "ciphertext2": ciphertext2,
                "ticket2": ticket2,
            }
        )
        note(
            "gateway_key_rotation_download",
            f"rotate_guard=409; registered_version=2 fingerprint={fingerprint2}; "
            f"new_download_file={backup1_name}.age size={len(ciphertext2)} "
            f"sha256={sha256_bytes(ciphertext2)} "
            "still_available_backup=true plaintext_marker_present=false",
        )

        actions = [str(event.get("action", "")) for event in audit_events]
        require(
            "backup.key_registered" in actions
            and "backup.key_rotated" in actions
            and "backup.download_authorized" in actions
            and "backup.download_completed" in actions,
            "expected gateway audit actions missing",
        )
        audit_text = json.dumps(audit_events)
        require(
            passphrase not in audit_text
            and _secret1 not in audit_text
            and _secret2 not in audit_text,
            "secret material appeared in gateway audit events",
        )
        if ticket1:
            require(
                ticket1 not in audit_text and ticket2 not in audit_text,
                "download ticket appeared in gateway audit events",
            )
        results["audit_events"] = audit_events
        results["audit_actions"] = len(audit_events)

    return results


# --- verification phases ----------------------------------------------------


class HttpProbe(BaseHTTPRequestHandler):
    seen: list[tuple[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).seen.append(("GET", self.path))
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        type(self).seen.append(("POST", self.path))
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        if self.path == "/webhook/whatsapp":
            self.send_response(403)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt: str, *args: Any) -> None:
        return None


def main() -> int:
    global _TEMP_ROOT

    temp_root = Path(tempfile.mkdtemp(prefix="lumat-f2-recovery-", dir="/tmp"))
    _TEMP_ROOT = str(temp_root)
    run_id = f"{os.getpid()}-{secrets.token_hex(4)}"
    docker = DockerIsolation(run_id)
    http_server: ThreadingHTTPServer | None = None
    key_paths: list[Path] = []
    exit_code = 0
    failure_message: str | None = None

    try:
        backups_dir = temp_root / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        note(
            "synthetic_scope",
            "synthetic data only; isolated tmpfs PostgreSQL containers with unique "
            f"names; temp dir=<tmp>; marker={SYNTHETIC_MARKER}",
        )

        age_bin, _age_sha, _age_checksum = install_age_cli(temp_root)

        db1 = f"lumat-f2-rec-{run_id}-db1"
        docker.start_postgres(db1, "lumat")
        schema_proc = docker.exec(
            db1,
            [
                "psql",
                "-U",
                "lumat",
                "-d",
                "lumat",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-q",
            ],
            input_bytes=SCHEMA_SQL.encode("utf-8"),
            timeout=90,
        )
        require(
            schema_proc.returncode == 0,
            "synthetic schema load failed: "
            f"{scrub(schema_proc.stderr.decode(errors='replace'))[:300]}",
        )
        counts1 = parse_counts(
            docker.psql_out(db1, "lumat", CANONICAL_QUERIES["counts"])
        )
        require(counts1 == EXPECTED_COUNTS, f"unexpected synthetic counts: {counts1}")
        note(
            "isolated_source_db",
            "container=isolated-db-1 tmpfs=true synthetic counts="
            + ",".join(f"{k}:{counts1[k]}" for k in sorted(counts1)),
        )

        # Operational backup #1: generated before any client key exists.
        backup1_path, manifest1 = run_backup_script(backups_dir, db1)
        backup1_name = backup1_path.name
        original1 = backup1_path.read_bytes()
        backup1_sha = sha256_file(backup1_path)
        require(
            manifest1["backups"][0]["sha256"] == backup1_sha,
            "manifest checksum mismatch on first backup",
        )
        require(
            manifest1["last_attempt"]["status"] == "ok",
            "first backup manifest attempt not ok",
        )
        note(
            "operational_backup_without_client_key",
            f"backup={backup1_name} size={len(original1)} sha256={backup1_sha} "
            "atomic_publish=true gzip_t=ok manifest_ok=true client_key_present=false",
        )

        # Frontend key generation (two identities + one wrong key).
        key1_path = temp_root / "generated" / "key1.txt"
        key2_path = temp_root / "generated" / "key2.txt"
        wrong_key_path = temp_root / "generated" / "wrong.txt"
        key_paths.extend([key1_path, key2_path, wrong_key_path])
        gateway = gateway_flow(
            temp_root,
            backups_dir,
            backup1_name,
            original1,
            backup1_sha,
            key1_path,
            key2_path,
        )
        ciphertext1 = gateway["ciphertext1"]
        ciphertext2 = gateway["ciphertext2"]

        # Move ciphertext + synthetic private key to isolated recovery dirs.
        recovery1 = temp_root / "recovery-initial"
        recovery1.mkdir(parents=True, exist_ok=True)
        key1_recovery = recovery1 / "lumat-backup-key.txt"
        os.replace(key1_path, key1_recovery)
        cipher1_recovery = recovery1 / f"{backup1_name}.age"
        cipher1_recovery.write_bytes(ciphertext1)
        require(
            stat.S_IMODE(key1_recovery.stat().st_mode) == 0o600,
            "recovery key file permissions are not 0600",
        )

        decrypt1 = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                key1_recovery.name,
                cipher1_recovery.name,
            ],
            timeout=120,
            cwd=recovery1,
        )
        require(
            decrypt1.returncode == 0,
            f"official age decrypt failed rc={decrypt1.returncode}: "
            f"{scrub(decrypt1.stderr.decode(errors='replace'))[:240]}",
        )
        decrypted1 = decrypt1.stdout
        require(
            decrypted1 == original1,
            "decrypted bytes differ from original operational backup",
        )
        require(
            sha256_bytes(decrypted1) == backup1_sha,
            "decrypted SHA-256 differs from operational backup",
        )
        decrypted1_path = recovery1 / "decrypted.sql.gz"
        decrypted1_path.write_bytes(decrypted1)
        gzip_t = run_cmd(["gzip", "-t", str(decrypted1_path)], timeout=60)
        require(gzip_t.returncode == 0, "gzip -t failed on decrypted backup")
        gzip_dc = run_cmd(["gzip", "-dc", str(decrypted1_path)], timeout=60)
        require(gzip_dc.returncode == 0, "gzip -dc failed on decrypted backup")
        decompressed1 = gzip_dc.stdout
        require(
            gzip.decompress(original1) == decompressed1,
            "gzip -dc output differs from original compressed payload",
        )
        note(
            "official_age_decrypt",
            f"binary=official-age-cli version={AGE_VERSION}; "
            f"decrypted_sha256={sha256_bytes(decrypted1)} "
            "byte_for_byte_equal=true sha256_match=true gzip_t=ok "
            f"decompressed_sha256={sha256_bytes(decompressed1)}",
        )

        # Restore decrypted dump into isolated second PostgreSQL container.
        db2 = f"lumat-f2-rec-{run_id}-db2"
        docker.start_postgres(db2, "lumat_restore_f2")
        restore_proc = docker.exec(
            db2,
            [
                "psql",
                "-U",
                "lumat",
                "-d",
                "lumat_restore_f2",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-q",
            ],
            input_bytes=decompressed1,
            timeout=120,
        )
        require(
            restore_proc.returncode == 0,
            "restore into second isolated postgres failed: "
            f"{scrub(restore_proc.stderr.decode(errors='replace'))[:300]}",
        )
        original_queries = {
            key: docker.psql_out(db1, "lumat", query)
            for key, query in CANONICAL_QUERIES.items()
        }
        restored_queries = {
            key: docker.psql_out(db2, "lumat_restore_f2", query)
            for key, query in CANONICAL_QUERIES.items()
        }
        for query_name in CANONICAL_QUERIES:
            require(
                original_queries[query_name] == restored_queries[query_name],
                f"restored {query_name} query output differs from original",
            )
        restored_counts = parse_counts(restored_queries["counts"])
        require(
            restored_counts == EXPECTED_COUNTS,
            f"unexpected restored counts: {restored_counts}",
        )
        constraint_types = {
            line.rsplit("|", 1)[-1]
            for line in restored_queries["constraints"].splitlines()
        }
        require(
            {"p", "f", "u", "c"}.issubset(constraint_types),
            "restored schema missing primary/foreign/unique/check constraints",
        )
        note(
            "isolated_restore",
            "container=isolated-db-2 gzip_-dc_restore=true canonical_queries_match="
            f"{len(CANONICAL_QUERIES)}/{len(CANONICAL_QUERIES)} counts="
            + ",".join(f"{k}:{restored_counts[k]}" for k in sorted(restored_counts))
            + " constraints_types=primary,foreign,unique,check",
        )

        # Constraint enforcement on the restored database.
        before_constraints = docker.psql_out(
            db2, "lumat_restore_f2", CANONICAL_QUERIES["counts"]
        )
        failing_constraints = [
            (
                "unique_customers_email",
                "INSERT INTO customers (id, name, email, phone, status) VALUES "
                "(90, 'Dup', 'ana@example.test', '+56999999990', 'active')",
                "duplicate key",
            ),
            (
                "foreign_key_cases_customer",
                "INSERT INTO cases (id, customer_id, code, stage, amount) VALUES "
                "(90, 9999, 'CASE-ORPHAN', 'open', 10.00)",
                "foreign key",
            ),
            (
                "check_cases_amount",
                "INSERT INTO cases (id, customer_id, code, stage, amount) VALUES "
                "(91, 1, 'CASE-NEG', 'open', -1.00)",
                "check constraint",
            ),
            (
                "unique_appointments_case_time",
                "INSERT INTO appointments (id, case_id, scheduled_for) VALUES "
                "(900, 10, '2026-01-05T09:00:00Z')",
                "duplicate key",
            ),
            (
                "check_audit_payload_object",
                "INSERT INTO audit (id, case_id, actor, action, payload) VALUES "
                "(99, 10, 'verify', 'bad', '[]'::jsonb)",
                "check constraint",
            ),
        ]
        for label, sql, expected_error in failing_constraints:
            rejected = docker.exec(
                db2,
                [
                    "psql",
                    "-U",
                    "lumat",
                    "-d",
                    "lumat_restore_f2",
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-A",
                    "-t",
                    "-c",
                    sql,
                ],
                timeout=60,
            )
            error_text = rejected.stderr.decode("utf-8", errors="replace").lower()
            require(
                rejected.returncode != 0 and expected_error in error_text,
                f"constraint not enforced: {label}",
            )
        after_constraints = docker.psql_out(
            db2, "lumat_restore_f2", CANONICAL_QUERIES["counts"]
        )
        require(
            before_constraints == after_constraints,
            "rejected constraint mutations changed restored data",
        )
        valid_insert = docker.exec(
            db2,
            [
                "psql",
                "-U",
                "lumat",
                "-d",
                "lumat_restore_f2",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-q",
                "-A",
                "-t",
                "-c",
                "INSERT INTO audit (case_id, actor, action, payload) VALUES "
                "(10, 'verify', 'recovery.check', '{\"ok\":true}'::jsonb) "
                "RETURNING id",
            ],
            timeout=60,
        )
        valid_insert_stdout = valid_insert.stdout.decode(
            "utf-8", errors="replace"
        ).strip()
        valid_insert_stderr = valid_insert.stderr.decode(
            "utf-8", errors="replace"
        ).strip()
        require(
            valid_insert.returncode == 0 and valid_insert_stdout == "7",
            "restored sequence/functional insert failed "
            f"rc={valid_insert.returncode} stdout={valid_insert_stdout!r} "
            f"stderr={scrub(valid_insert_stderr)[:160]!r}",
        )
        note(
            "restored_constraints_and_queries",
            f"enforced={len(failing_constraints)}/{len(failing_constraints)} "
            "rejected_mutations_changed_rows=false "
            "sequence_next_insert_id=7",
        )

        # Wrong private key / truncated / tampered ciphertext must fail.
        public_key_wrong, _secret_wrong = generate_frontend_key(wrong_key_path)
        recovery_wrong = temp_root / "recovery-wrong"
        recovery_wrong.mkdir(parents=True, exist_ok=True)
        wrong_recovery_path = recovery_wrong / "lumat-backup-key.txt"
        os.replace(wrong_key_path, wrong_recovery_path)
        wrong_decrypt = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                wrong_recovery_path.name,
                str(cipher1_recovery),
            ],
            timeout=60,
            cwd=recovery_wrong,
        )
        require(
            wrong_decrypt.returncode != 0,
            "wrong private key unexpectedly decrypted the operational backup",
        )
        require(
            wrong_decrypt.stdout != original1,
            "wrong private key produced original plaintext bytes",
        )
        require(
            SYNTHETIC_MARKER.encode() not in wrong_decrypt.stdout,
            "wrong private key produced synthetic plaintext marker",
        )
        wrong_recovery_path.unlink()
        note(
            "wrong_private_key_fails",
            f"public_key={public_key_wrong[:12]}... age_rc={wrong_decrypt.returncode} "
            "plaintext_bytes_delivered=false",
        )

        tamper_dir = temp_root / "recovery-tamper"
        tamper_dir.mkdir(parents=True, exist_ok=True)
        truncated_path = tamper_dir / "truncated.age"
        truncated_path.write_bytes(ciphertext1[: max(1, len(ciphertext1) // 2)])
        truncated = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                str(key1_recovery),
                str(truncated_path),
            ],
            timeout=60,
            cwd=tamper_dir,
        )
        require(
            truncated.returncode != 0,
            "truncated ciphertext unexpectedly decrypted",
        )
        require(
            truncated.stdout != original1,
            "truncated ciphertext produced original plaintext bytes",
        )
        tampered_bytes = bytearray(ciphertext1)
        tamper_index = max(1, len(tampered_bytes) * 2 // 3)
        tampered_bytes[tamper_index] ^= 0x01
        tampered_path = tamper_dir / "tampered.age"
        tampered_path.write_bytes(bytes(tampered_bytes))
        tampered = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                str(key1_recovery),
                str(tampered_path),
            ],
            timeout=60,
            cwd=tamper_dir,
        )
        require(
            tampered.returncode != 0,
            "tampered ciphertext unexpectedly decrypted",
        )
        require(
            tampered.stdout != original1,
            "tampered ciphertext produced original plaintext bytes",
        )
        note(
            "corrupt_ciphertext_fails",
            f"truncated_age_rc={truncated.returncode} "
            f"tampered_age_rc={tampered.returncode} plaintext_bytes_delivered=false",
        )

        # Rotation recovery: new key decrypts fresh download; old key cannot.
        key2_recovery_dir = temp_root / "recovery-rotation"
        key2_recovery_dir.mkdir(parents=True, exist_ok=True)
        key2_recovery = key2_recovery_dir / "lumat-backup-key.txt"
        os.replace(key2_path, key2_recovery)
        cipher2_recovery = key2_recovery_dir / f"{backup1_name}.age"
        cipher2_recovery.write_bytes(ciphertext2)
        require(
            stat.S_IMODE(key2_recovery.stat().st_mode) == 0o600,
            "rotation recovery key permissions are not 0600",
        )
        decrypt2 = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                key2_recovery.name,
                cipher2_recovery.name,
            ],
            timeout=120,
            cwd=key2_recovery_dir,
        )
        require(
            decrypt2.returncode == 0,
            f"new rotation key failed to decrypt fresh download rc={decrypt2.returncode}",
        )
        require(
            decrypt2.stdout == original1
            and sha256_bytes(decrypt2.stdout) == backup1_sha,
            "rotation download decrypt differs from still-available operational backup",
        )
        old_key_rejected = run_cmd(
            [
                str(age_bin),
                "-d",
                "-i",
                str(key1_recovery),
                cipher2_recovery.name,
            ],
            timeout=60,
            cwd=key2_recovery_dir,
        )
        require(
            old_key_rejected.returncode != 0
            and old_key_rejected.stdout != original1,
            "old private key decrypted ciphertext generated for rotated public key",
        )
        note(
            "rotation_recovery",
            f"new_key_decrypt_sha256={sha256_bytes(decrypt2.stdout)} "
            "new_key_matches_operational_backup=true "
            f"old_key_age_rc={old_key_rejected.returncode} old_key_decrypt=false "
            "still_available_backup_reencrypted_for_download=true",
        )

        # Simulate loss/absence of client private keys and public key config:
        # remove all client key files and the gateway state directory.
        key1_recovery.unlink()
        key2_recovery.unlink()
        if gateway["state_dir"].exists():
            shutil.rmtree(gateway["state_dir"])
        for path in key_paths:
            if path.exists():
                path.unlink()
        remaining_keys = [str(p) for p in key_paths if p.exists()]
        require(not remaining_keys, "client key files still present after simulated loss")
        require(
            not gateway["state_dir"].exists(),
            "gateway state still present after simulated client key loss",
        )
        note(
            "client_keys_removed",
            "private_key_files_remaining=0 gateway_state_present=false "
            "(simulates loss/absence of client public/private key)",
        )

        # Operational continuity without any client key/public key configuration.
        wait_for_new_backup_stamp(backups_dir)
        backup2_path, manifest2 = run_backup_script(backups_dir, db1)
        backup2_name = backup2_path.name
        require(
            backup2_name != backup1_name,
            "second operational backup reused first filename",
        )
        manifest2_entries = {
            item["filename"]: item for item in manifest2["backups"]
        }
        require(
            backup1_name in manifest2_entries
            and backup2_name in manifest2_entries,
            "manifest lost an available operational backup",
        )
        backup2_sha = sha256_file(backup2_path)
        require(
            manifest2_entries[backup2_name]["sha256"] == backup2_sha
            and manifest2["last_attempt"]["status"] == "ok"
            and manifest2["last_attempt"]["filename"] == backup2_name,
            "second operational backup manifest checksum/attempt mismatch",
        )

        restore_env = os.environ.copy()
        restore_env.update(
            {
                "PYTHON": sys.executable,
                "LUMAT_BACKUPS_DIR": str(backups_dir),
                "LUMAT_DB_CONTAINER": db1,
            }
        )
        restore_drill = run_cmd(
            ["bash", str(REPO_ROOT / "infra" / "restore-test.sh")],
            timeout=180,
            env=restore_env,
        )
        require(
            restore_drill.returncode == 0,
            "restore-test.sh failed without client key rc="
            f"{restore_drill.returncode}: "
            f"{scrub(restore_drill.stderr.decode(errors='replace'))[:240]}",
        )
        restore_stdout = restore_drill.stdout.decode("utf-8", errors="replace")
        expected_restore = (
            f"restore OK (lumat_restore_test, dump {backup2_name}, "
            "customers=3 messages=4)"
        )
        require(
            expected_restore in restore_stdout,
            "restore-test.sh drill output mismatch",
        )
        manifest_after_drill = json.loads(
            (backups_dir / "backups-manifest.json").read_text(encoding="utf-8")
        )
        require(
            manifest_after_drill["last_restore_test"]["status"] == "ok"
            and manifest_after_drill["last_restore_test"]["backup_filename"]
            == backup2_name,
            "restore-test.sh manifest drill record mismatch",
        )

        HttpProbe.seen = []
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), HttpProbe)
        server_thread = threading.Thread(
            target=http_server.serve_forever, daemon=True
        )
        server_thread.start()
        port = http_server.server_address[1]
        # The merged monitor (Iniciativa 1 T3) also probes the ops runtime
        # container and the worker/sweep heartbeats through docker. This
        # synthetic recovery environment has neither, so shadow the docker CLI
        # with an isolated stub that reports a healthy runtime and fresh
        # heartbeats; the backup checks still run against the real files.
        monitor_shim_dir = temp_root / "monitor-bin"
        monitor_shim_dir.mkdir(parents=True, exist_ok=True)
        docker_shim = monitor_shim_dir / "docker"
        docker_shim.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"${1:-}\" = \"inspect\" ]; then\n"
            "  printf '%s\\n' 'running|'\n"
            "  exit 0\n"
            "fi\n"
            "case \"$*\" in\n"
            "  *ops_heartbeats*)\n"
            "    printf '%s\\n' 'worker|30'\n"
            "    printf '%s\\n' 'sweep|30'\n"
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            "exit 0\n",
            encoding="utf-8",
        )
        docker_shim.chmod(0o755)
        monitor_env = os.environ.copy()
        monitor_env.update(
            {
                "PYTHON": sys.executable,
                "PATH": f"{monitor_shim_dir}:{os.environ.get('PATH', '')}",
                "LUMAT_BACKUPS_DIR": str(backups_dir),
                "LUMAT_MONITOR_HEALTH_URL": f"http://127.0.0.1:{port}/health",
                "LUMAT_MONITOR_WEBHOOK_URL": (
                    f"http://127.0.0.1:{port}/webhook/whatsapp"
                ),
            }
        )
        try:
            monitor_proc = run_cmd(
                ["bash", str(REPO_ROOT / "infra" / "monitor.sh")],
                timeout=90,
                env=monitor_env,
            )
        finally:
            http_server.shutdown()
            http_server.server_close()
            server_thread.join(timeout=5)
            http_server = None
        require(
            monitor_proc.returncode == 0,
            "monitor.sh failed without client key rc="
            f"{monitor_proc.returncode}: "
            f"{scrub(monitor_proc.stderr.decode(errors='replace'))[:240]}",
        )
        monitor_stdout = monitor_proc.stdout.decode("utf-8", errors="replace")
        require(
            f"backup_age=OK ({backup2_name}" in monitor_stdout
            and "manifest=ok" in monitor_stdout,
            "monitor.sh did not report healthy manifest-backed backup",
        )
        require(
            "ops_container=OK (running)" in monitor_stdout
            and "worker_heartbeat=OK" in monitor_stdout
            and "sweep_heartbeat=OK" in monitor_stdout,
            "merged monitor.sh did not report healthy ops runtime and heartbeats",
        )
        require(
            ("GET", "/health") in HttpProbe.seen
            and ("POST", "/webhook/whatsapp") in HttpProbe.seen,
            "monitor.sh did not probe local health/webhook endpoints",
        )
        note(
            "operational_continuity_without_client_key",
            f"backup={backup2_name} size={backup2_path.stat().st_size} "
            f"sha256={backup2_sha} manifest_backups=2 last_attempt=ok "
            f"restore_drill=ok({backup2_name}, customers=3, messages=4) "
            f"monitor=ok(backup_age=OK, manifest=ok) client_key_present=false",
        )

        # Confirm no private key material leaked into evidence/logs/audit.
        audit_and_evidence = "\n".join(EVIDENCE) + "\n".join(LOG_TEXTS)
        if gateway.get("audit_events") is not None:
            audit_and_evidence += json.dumps(gateway["audit_events"])
        for secret in _SECRETS:
            require(
                secret not in audit_and_evidence,
                "private key material leaked into evidence/logs/audit",
            )
        note(
            "secret_hygiene",
            f"checked_secrets={len(_SECRETS)} leaked_in_evidence_logs_audit=false",
        )

        status_text = (
            f"containers_created={len(docker.containers)} "
            f"source_backup_sha256={backup1_sha} "
            f"restored_backup_sha256={backup1_sha} "
            f"rotated_ciphertext_sha256={sha256_bytes(ciphertext2)}"
        )
        note("summary", status_text)

    except VerificationError as exc:
        exit_code = 1
        failure_message = scrub(str(exc))
    except Exception as exc:  # noqa: BLE001
        exit_code = 1
        failure_message = f"{type(exc).__name__}: {scrub(exc)}"
    finally:
        # Stop any probe server before deleting temp files.
        if http_server is not None:
            try:
                http_server.shutdown()
                http_server.server_close()
            except Exception:
                pass
        created_containers = list(docker.containers)
        removed_containers = 0
        for container_name in created_containers:
            try:
                if docker.remove_container(container_name):
                    removed_containers += 1
            except Exception:
                pass
        remaining_containers = 0
        if created_containers:
            try:
                listing = docker.run(
                    ["ps", "-a", "--format", "{{.Names}}"], timeout=30
                )
                if listing.returncode == 0:
                    names = set(
                        listing.stdout.decode("utf-8", errors="replace").splitlines()
                    )
                    remaining_containers = len(
                        [name for name in created_containers if name in names]
                    )
            except Exception:
                remaining_containers = -1
        for path in key_paths:
            try:
                if path.exists() or path.is_symlink():
                    path.unlink()
            except OSError:
                pass
        # Also remove recovery-mounted copies of the synthetic keys.
        for key_name in (
            "lumat-backup-key.txt",
            "decrypted.sql.gz",
        ):
            for candidate in temp_root.rglob(key_name):
                try:
                    if candidate.is_file() or candidate.is_symlink():
                        candidate.unlink()
                except OSError:
                    pass
        temp_removed = False
        try:
            shutil.rmtree(temp_root)
            temp_removed = not temp_root.exists()
        except OSError:
            temp_removed = False
        remaining_keys = [p for p in key_paths if p.exists()]
        cleanup_line = (
            f"containers_removed={removed_containers} "
            f"containers_remaining={remaining_containers} "
            f"temp_removed={str(temp_removed).lower()} "
            f"private_key_files_remaining={len(remaining_keys)}"
        )
        EVIDENCE.append(f"cleanup: {cleanup_line}")
        print(f"[CLEANUP] {scrub(cleanup_line)}", flush=True)
        if not temp_removed or remaining_containers > 0:
            exit_code = exit_code or 1

    if failure_message is not None:
        print(f"[FAIL] {failure_message}", file=sys.stderr, flush=True)
        return exit_code or 1
    if exit_code != 0:
        return exit_code
    print("[OK] S18 independent recovery verification complete", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
