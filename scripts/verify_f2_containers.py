#!/usr/bin/env python3
"""F2 S19 (F2.4) disposable container integration verification.

Builds and runs an isolated copy of the PRODUCTION compose topology
(api + backup-gateway + db + nginx TLS) using synthetic data only, a unique
random compose project name, unique temporary volumes/images and ephemeral
self-signed TLS certificates in the project certificate volume. It never uses
existing project resources or credentials and removes only its own resources.

Run with the repository virtualenv (needs pyrage for decrypting the synthetic
download; the official frontend keygen module is invoked through Node):

    .venv/bin/python scripts/verify_f2_containers.py

Never prints passphrases, private keys, session/ticket cookies or synthetic
credentials. Reports exact commands/evidence and exits non-zero on failure.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

try:
    import pyrage
    from pyrage import x25519
except Exception as exc:  # pragma: no cover - environment guard
    print(
        "verify_f2_containers: run with the repo virtualenv "
        "(.venv/bin/python), pyrage is required for decrypt verification: "
        f"{type(exc).__name__}",
        file=sys.stderr,
    )
    raise SystemExit(2)

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UV_IMAGE = "ghcr.io/astral-sh/uv:python3.14-bookworm-slim"
KEYGEN_SCRIPT = REPO_ROOT / "scripts" / "f2_keygen_recovery.mjs"
COMPOSE_BASE = REPO_ROOT / "infra" / "docker-compose.yml"
COMPOSE_PROD = REPO_ROOT / "infra" / "docker-compose.prod.yml"
LARGE_SIZE = 24 * 1024 * 1024  # >= 20 MB large synthetic backup
LEGACY_NAME = "lumat-20250101T000000Z.sql.gz"
LARGE_NAME = "lumat-20250102T000000Z.sql.gz"
SYNTHETIC_DB_MARKER = "F2_SYNTHETIC_CONTAINER_ONLY_MARKER_5d91"
LARGE_MARKER = b"-- F2_SYNTHETIC_LARGE_CONTAINER_MARKER_9f3a\n"

EVIDENCE: list[str] = []
COMMANDS: list[str] = []
_SECRETS: list[str] = []
_TEMP_ROOT: str | None = None

DOCKER_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "TMPDIR",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
    "XDG_RUNTIME_DIR",
    "DOCKER_BUILDKIT",
    "COMPOSE_DOCKER_CLI_BUILD",
)


class VerificationError(Exception):
    pass


def build_isolated_env(
    host_env: Mapping[str, str], overrides: Mapping[str, str]
) -> dict[str, str]:
    """Keep only the docker CLI allowlist from the host env, then apply overrides."""
    env = {
        key: host_env[key] for key in DOCKER_ENV_ALLOWLIST if key in host_env
    }
    env.update(overrides)
    return env


def volumes_are_project_isolated(
    project: str, volume_names: Iterable[str]
) -> bool:
    names = list(volume_names)
    return bool(names) and all(
        isinstance(name, str) and name.startswith(project) for name in names
    )


def compose_down_args(isolation_confirmed: bool) -> list[str]:
    if isolation_confirmed:
        return ["down", "-v", "--remove-orphans"]
    return ["down", "--remove-orphans"]


def removable_volume_names(
    project: str, volume_names: Iterable[str]
) -> list[str]:
    return [
        name
        for name in volume_names
        if isinstance(name, str) and name.startswith(project)
    ]


def add_secret(value: str | None) -> None:
    if isinstance(value, str) and value and value not in _SECRETS:
        _SECRETS.append(value)


def scrub(value: object) -> str:
    text = str(value)
    if _TEMP_ROOT:
        text = text.replace(_TEMP_ROOT, "<tmp>")
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(scrub(message))


def note(label: str, detail: str) -> None:
    line = f"{label}: {scrub(detail)}"
    EVIDENCE.append(line)
    print(f"[PASS] {line}", flush=True)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_cmd(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 180,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    record: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    if record:
        COMMANDS.append(scrub(shlex.join(str(a) for a in args)))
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
    try:
        return subprocess.run([str(a) for a in args], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise VerificationError(
            f"command timed out after {timeout}s: "
            f"{scrub(shlex.join(str(a) for a in args))[:200]}"
        ) from exc


def require_rc(
    proc: subprocess.CompletedProcess[bytes], label: str, *, max_error: int = 400
) -> str:
    if proc.returncode != 0:
        raise VerificationError(
            f"{label} failed rc={proc.returncode}: "
            f"{scrub(proc.stderr.decode('utf-8', errors='replace')[:max_error])}"
        )
    return proc.stdout.decode("utf-8", errors="replace")


# --- HTTP client over real nginx TLS ---------------------------------------


def parse_set_cookie(value: str) -> dict[str, Any]:
    parts = value.split(";")
    first = parts[0].strip()
    if "=" not in first:
        return {"name": "", "value": "", "path": "/", "max_age": None}
    name, raw_value = first.split("=", 1)
    value_clean = raw_value.strip().strip('"')
    path = "/"
    max_age: int | None = None
    attrs_lower: list[str] = []
    for attr in parts[1:]:
        attr = attr.strip()
        attrs_lower.append(attr.lower())
        if "=" in attr:
            key, val = attr.split("=", 1)
            key = key.strip().lower()
            val = val.strip()
            if key == "path" and val:
                path = val
            elif key == "max-age":
                try:
                    max_age = int(val)
                except ValueError:
                    pass
    return {
        "name": name.strip(),
        "value": value_clean,
        "path": path,
        "max_age": max_age,
        "attrs": attrs_lower,
        "raw": value,
    }


class HttpResponse:
    def __init__(
        self,
        status: int,
        reason: str,
        header_list: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        self.status = status
        self.reason = reason
        self.raw_headers = header_list
        self.set_cookies = [
            value for key, value in header_list if key.lower() == "set-cookie"
        ]
        self.headers: dict[str, str] = {}
        for key, value in header_list:
            lower = key.lower()
            if lower == "set-cookie":
                continue
            if lower in self.headers:
                self.headers[lower] = f"{self.headers[lower]}, {value}"
            else:
                self.headers[lower] = value
        self.body = body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def cookie(self, name: str) -> str | None:
        for raw in self.set_cookies:
            parsed = parse_set_cookie(raw)
            if parsed["name"] == name and parsed["value"]:
                return parsed["value"]
        return None


def update_cookie_jar(jar: dict[str, dict[str, str]], set_cookies: list[str]) -> None:
    for raw in set_cookies:
        parsed = parse_set_cookie(raw)
        name = parsed["name"]
        if not name:
            continue
        value = parsed["value"]
        max_age = parsed["max_age"]
        if max_age is not None and max_age <= 0:
            jar.pop(name, None)
            continue
        if not value or value.lower() == "null":
            jar.pop(name, None)
            continue
        jar[name] = {"value": value, "path": parsed["path"] or "/"}
        if len(value) >= 8:
            add_secret(value)


def cookie_header_from(jar: dict[str, dict[str, str]], path: str) -> str:
    parts: list[str] = []
    for name, record in jar.items():
        cookie_path = record["path"]
        matches = (
            cookie_path == "/"
            or path == cookie_path
            or path.startswith(cookie_path.rstrip("/") + "/")
        )
        if matches:
            parts.append(f"{name}={record['value']}")
    return "; ".join(parts)


def panel_cookie_header_from(jar: dict[str, dict[str, str]]) -> str:
    parts = []
    for name in ("session", "lumat_remember"):
        record = jar.get(name)
        if record:
            parts.append(f"{name}={record['value']}")
    return "; ".join(parts)


class PanelClient:
    def __init__(self, https_port: int) -> None:
        self.port = https_port
        self.ctx = ssl._create_unverified_context()
        self.jar: dict[str, dict[str, str]] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        raw_cookie: str | None = None,
        update_jar: bool | None = None,
        timeout: int = 60,
    ) -> HttpResponse:
        hdrs: dict[str, str] = {"Host": "panel.lumat.cl"}
        body_bytes: bytes | None = None
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif body is not None:
            body_bytes = body if isinstance(body, bytes) else body.encode("utf-8")
        if headers:
            hdrs.update(headers)
        if body_bytes is not None:
            hdrs["Content-Length"] = str(len(body_bytes))
        cookie = (
            raw_cookie
            if raw_cookie is not None
            else cookie_header_from(self.jar, path)
        )
        if cookie:
            hdrs["Cookie"] = cookie
        conn = http.client.HTTPSConnection(
            "127.0.0.1", self.port, context=self.ctx, timeout=timeout
        )
        try:
            conn.request(method, path, body=body_bytes, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            result = HttpResponse(resp.status, resp.reason, resp.getheaders(), data)
        finally:
            try:
                conn.close()
            except Exception:
                pass
        should_update = raw_cookie is None if update_jar is None else update_jar
        if should_update:
            update_cookie_jar(self.jar, result.set_cookies)
        return result

    def snapshot(self) -> dict[str, dict[str, str]]:
        return {name: dict(record) for name, record in self.jar.items()}

    def stream_open(
        self,
        path: str,
        *,
        cookie_header: str,
        timeout: int = 30,
    ) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse]:
        conn = http.client.HTTPSConnection(
            "127.0.0.1", self.port, context=self.ctx, timeout=timeout
        )
        headers = {"Host": "panel.lumat.cl"}
        if cookie_header:
            headers["Cookie"] = cookie_header
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        return conn, resp


DOCKER_HTTP_SCRIPT = r"""
import sys, json, urllib.request, urllib.error
p = json.loads(sys.stdin.read())
headers = dict(p.get("headers") or {})
data = None
if p.get("json_body") is not None:
    data = json.dumps(p["json_body"]).encode("utf-8")
    headers.setdefault("Content-Type", "application/json")
req = urllib.request.Request(
    p["url"], data=data, headers=headers, method=p.get("method", "GET")
)
try:
    resp = urllib.request.urlopen(req, timeout=p.get("timeout", 15))
except urllib.error.HTTPError as exc:
    resp = exc
except Exception as exc:
    print(json.dumps({
        "status": 0,
        "headers": [],
        "body": "",
        "error": type(exc).__name__,
    }))
    raise SystemExit(0)
body = resp.read()
headers_out = [[k, v] for k, v in resp.headers.items()]
print(json.dumps({
    "status": int(resp.getcode()),
    "headers": headers_out,
    "body": body.decode("utf-8", errors="replace"),
}))
"""


def docker_http(
    container: str,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: int = 15,
) -> HttpResponse:
    payload: dict[str, Any] = {
        "url": url,
        "method": method,
        "headers": headers or {},
        "timeout": timeout,
    }
    if json_body is not None:
        payload["json_body"] = json_body
    proc = run_cmd(
        ["docker", "exec", "-i", container, "python", "-c", DOCKER_HTTP_SCRIPT],
        input_bytes=json.dumps(payload).encode("utf-8"),
        timeout=timeout + 15,
        record=False,
    )
    require_rc(proc, "internal/alt HTTP probe")
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise VerificationError("internal HTTP probe returned invalid JSON") from exc
    header_list = [(str(k), str(v)) for k, v in data.get("headers", [])]
    return HttpResponse(
        int(data["status"]),
        "",
        header_list,
        str(data.get("body", "")).encode("utf-8"),
    )


# --- container/compose helpers ---------------------------------------------


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Stack:
    def __init__(self, run_id: str, temp_root: Path) -> None:
        self.run_id = run_id
        self.project = f"lumatf2c-{run_id}"
        self.temp_root = temp_root
        self.env_file = temp_root / "empty.env"
        self.env_file.write_text("", encoding="utf-8")
        self.override_path = temp_root / "compose.override.yml"
        self.http_port = free_port()
        self.https_port = free_port()
        while self.https_port == self.http_port:
            self.https_port = free_port()
        self.api_image = f"lumat-f2c-{run_id}-api:local"
        self.gw_image = f"lumat-f2c-{run_id}-gateway:local"
        self.nginx_image = f"lumat-f2c-{run_id}-nginx:local"
        self.pg_password = secrets.token_urlsafe(18)
        self.app_db_password = secrets.token_urlsafe(18)
        self.app_secret = secrets.token_urlsafe(24)
        self.verify_token = secrets.token_urlsafe(24)
        self.meta_token = secrets.token_urlsafe(24)
        self.panel_secret = secrets.token_urlsafe(24)
        self.audit_token = secrets.token_urlsafe(28)
        self.admin_password = "SynthAdmin-" + secrets.token_urlsafe(12)
        for value in (
            self.pg_password,
            self.app_db_password,
            self.app_secret,
            self.verify_token,
            self.meta_token,
            self.panel_secret,
            self.audit_token,
            self.admin_password,
        ):
            add_secret(value)
        self.env = build_isolated_env(
            os.environ,
            {
                "GIT_SHA": "f2containers",
                "POSTGRES_PASSWORD": self.pg_password,
                "APP_SECRET": self.app_secret,
                "VERIFY_TOKEN": self.verify_token,
                "DATABASE_URL": (
                    f"postgresql+psycopg://app:{self.app_db_password}@db:5432/lumat"
                ),
                "APP_DB_PASSWORD": self.app_db_password,
                "META_ACCESS_TOKEN": self.meta_token,
                "META_PHONE_NUMBER_ID": "123456789012345",
                "PANEL_SESSION_SECRET": self.panel_secret,
                "BACKUP_GATEWAY_AUDIT_TOKEN": self.audit_token,
                "PANEL_ADMIN_USERNAME": "admin",
                "PANEL_ADMIN_PASSWORD": self.admin_password,
            },
        )
        self.compose_args = [
            "docker",
            "compose",
            "--env-file",
            str(self.env_file),
            "-p",
            self.project,
            "-f",
            str(COMPOSE_BASE),
            "-f",
            str(COMPOSE_PROD),
            "-f",
            str(self.override_path),
        ]
        self.volume_names: dict[str, str] = {}
        self.volume_isolation_confirmed = False
        self.image_tags = [self.api_image, self.gw_image, self.nginx_image]
        self.alt_containers: list[str] = []
        self.started = False

        override = f"""
services:
  api:
    image: {self.api_image}
    environment:
      EMBED_PREWARM: "false"
  backup-gateway:
    image: {self.gw_image}
  nginx:
    image: {self.nginx_image}
    ports: !override
      - "127.0.0.1:{self.https_port}:443"
      - "127.0.0.1:{self.http_port}:80"
volumes:
  backups:
    name: {self.project}_backups
  backup-gateway-state:
    name: {self.project}_state
"""
        self.override_path.write_text(override, encoding="utf-8")

    def compose(
        self,
        *args: str,
        timeout: int = 180,
        input_bytes: bytes | None = None,
        record: bool = False,
    ) -> subprocess.CompletedProcess[bytes]:
        return run_cmd(
            self.compose_args + list(args),
            timeout=timeout,
            input_bytes=input_bytes,
            env=self.env,
            record=record,
        )

    def load_config(self) -> None:
        proc = self.compose("config", "--format", "json", timeout=60)
        require_rc(proc, "docker compose config")
        try:
            config = json.loads(proc.stdout.decode("utf-8"))
        except ValueError as exc:
            raise VerificationError("compose config returned invalid JSON") from exc
        volumes = config.get("volumes", {})
        for logical, data in volumes.items():
            name = data.get("name") if isinstance(data, dict) else None
            require(
                volumes_are_project_isolated(
                    self.project, [name] if isinstance(name, str) else []
                ),
                f"compose volume {logical} is not project-isolated: {name!r}",
            )
            self.volume_names[logical] = name
        for needed in (
            "backups",
            "backup-gateway-state",
            "certbot-certs",
            "db",
            "media",
            "embed-cache",
        ):
            require(
                needed in self.volume_names,
                f"compose volume {needed} missing from config",
            )
        require(
            self.volume_names["backups"] != "lumat_backups",
            "isolated backups volume would collide with global lumat_backups",
        )
        services = config.get("services", {})
        require(
            set(services) == {"api", "backup-gateway", "db", "nginx"},
            f"unexpected compose services: {sorted(services)}",
        )
        nginx_ports = services["nginx"].get("ports", [])
        published = {str(p.get("published")) for p in nginx_ports if isinstance(p, dict)}
        require(
            published == {str(self.https_port), str(self.http_port)},
            f"unexpected nginx published ports: {published}",
        )
        note(
            "compose_isolation",
            f"project={self.project} services=api,backup-gateway,db,nginx "
            f"nginx_ports=127.0.0.1:{self.http_port},127.0.0.1:{self.https_port} "
            f"backups_volume={self.volume_names['backups']} "
            "no_global_lumat_backups=true",
        )
        self.volume_isolation_confirmed = volumes_are_project_isolated(
            self.project, self.volume_names.values()
        )

    def build(self) -> None:
        started = time.time()
        proc = self.compose("build", timeout=1800, record=True)
        require_rc(proc, "docker compose build prod images", max_error=800)
        note(
            "prod_image_build",
            f"compose build rc=0 elapsed={round(time.time() - started, 1)}s "
            f"images={self.api_image},{self.gw_image},{self.nginx_image}",
        )

    def install_cert(self, cert_dir: Path) -> None:
        script = (
            "set -e; "
            "mkdir -p /certs/live/agente.lumat.cl; "
            "cp /cert/fullchain.pem /certs/live/agente.lumat.cl/fullchain.pem; "
            "cp /cert/privkey.pem /certs/live/agente.lumat.cl/privkey.pem; "
            "chown -R 0:0 /certs/live; "
            "chmod 755 /certs/live /certs/live/agente.lumat.cl; "
            "chmod 644 /certs/live/agente.lumat.cl/fullchain.pem; "
            "chmod 600 /certs/live/agente.lumat.cl/privkey.pem"
        )
        helper_bash(
            script,
            mounts=[
                (str(cert_dir), "/cert", "ro"),
                (self.volume_names["certbot-certs"], "/certs", "rw"),
            ],
            timeout=60,
        )

    def up(self) -> None:
        proc = self.compose("up", "-d", timeout=600, record=True)
        require_rc(proc, "docker compose up -d", max_error=800)
        self.started = True

    def container_id(self, service: str) -> str:
        proc = self.compose("ps", "-q", service, timeout=30)
        output = require_rc(proc, f"compose ps {service}").strip().splitlines()
        require(bool(output), f"no container found for service {service}")
        return output[0].strip()

    def container_name(self, service: str) -> str:
        cid = self.container_id(service)
        proc = run_cmd(
            ["docker", "inspect", "--format", "{{.Name}}", cid], timeout=30
        )
        return require_rc(proc, "inspect container name").strip().lstrip("/")

    def inspect(self, service: str) -> dict[str, Any]:
        cid = self.container_id(service)
        proc = run_cmd(["docker", "inspect", cid], timeout=30)
        data = json.loads(require_rc(proc, f"inspect {service}"))
        require(isinstance(data, list) and data, f"inspect {service} empty")
        return data[0]

    def wait_healthy(self, timeout: int = 300) -> dict[str, dict[str, Any]]:
        services = ("db", "api", "backup-gateway", "nginx")
        deadline = time.time() + timeout
        last: dict[str, str] = {}
        while time.time() < deadline:
            states: dict[str, dict[str, Any]] = {}
            ready = True
            for service in services:
                cid = self.compose("ps", "-q", service, timeout=20).stdout.decode().strip()
                if not cid:
                    ready = False
                    last[service] = "no-container"
                    continue
                proc = run_cmd(["docker", "inspect", cid], timeout=20)
                if proc.returncode != 0:
                    ready = False
                    last[service] = "inspect-failed"
                    continue
                info = json.loads(proc.stdout.decode())[0]
                state = info.get("State", {})
                health = (state.get("Health") or {}).get("Status")
                status = state.get("Status")
                last[service] = f"{status}/{health}"
                if status != "running" or health != "healthy":
                    ready = False
                states[service] = info
            if ready:
                return states
            time.sleep(2)
        raise VerificationError(f"services did not become healthy: {last}")

    def wait_service_healthy(self, service: str, timeout: int = 180) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            cid = self.container_id(service)
            proc = run_cmd(["docker", "inspect", cid], timeout=20)
            if proc.returncode == 0:
                info = json.loads(proc.stdout.decode())[0]
                state = info.get("State", {})
                health = (state.get("Health") or {}).get("Status")
                if state.get("Status") == "running" and health == "healthy":
                    return
            time.sleep(2)
        raise VerificationError(f"service {service} did not become healthy")

    def add_alt_container(self, name: str, args: list[str]) -> None:
        self.alt_containers.append(name)
        proc = run_cmd(["docker", "run", "-d", "--name", name, *args], timeout=120)
        require_rc(proc, f"start alt gateway {name}")


def helper_python(
    script: str,
    *,
    mounts: list[tuple[str, str, str]] | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[bytes]:
    args = ["docker", "run", "--rm", "--network", "none", "--user", "0:0"]
    for source, target, mode in mounts or []:
        args += ["-v", f"{source}:{target}:{mode}"]
    args += ["--entrypoint", "python3", UV_IMAGE, "-c", script]
    return run_cmd(args, timeout=timeout, record=False)


def helper_bash(
    script: str,
    *,
    mounts: list[tuple[str, str, str]] | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[bytes]:
    args = ["docker", "run", "--rm", "--network", "none", "--user", "0:0"]
    for source, target, mode in mounts or []:
        args += ["-v", f"{source}:{target}:{mode}"]
    args += ["--entrypoint", "bash", UV_IMAGE, "-c", script]
    return run_cmd(args, timeout=timeout, record=False)


def docker_exec(container: str, args: list[str], *, timeout: int = 60) -> str:
    proc = run_cmd(["docker", "exec", container, *args], timeout=timeout)
    return require_rc(proc, f"docker exec {container} {' '.join(args[:2])}")


def generate_frontend_key(key_path: Path) -> tuple[str, str, Any]:
    key_path.parent.mkdir(parents=True, exist_ok=True)
    env = build_isolated_env(os.environ, {"NODE_NO_WARNINGS": "1"})
    proc = run_cmd(
        [
            "node",
            "--experimental-strip-types",
            str(KEYGEN_SCRIPT),
            str(key_path),
        ],
        timeout=60,
        env=env,
        cwd=REPO_ROOT,
    )
    require_rc(proc, "frontend age keygen")
    require(
        key_path.is_file() and not key_path.is_symlink(),
        "frontend keygen did not create a regular key file",
    )
    require(
        stat.S_IMODE(key_path.stat().st_mode) == 0o600,
        "frontend key file mode is not 0600",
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
    require(len(secret_lines) == 1, "key file missing age secret key")
    secret = secret_lines[0]
    add_secret(secret)
    identity = x25519.Identity.from_str(secret)
    require(
        str(identity.to_public()) == public_key,
        "derived age public key does not match frontend public key",
    )
    return public_key, secret, identity


def panel_login(client: PanelClient, username: str, password: str) -> None:
    response = client.request(
        "POST",
        "/panel/api/login",
        json_body={"username": username, "password": password, "remember": True},
    )
    require(
        response.status == 200,
        f"panel login {username} failed status={response.status}",
    )
    require(
        "session" in client.jar and "lumat_remember" in client.jar,
        f"panel login {username} did not set session/remember cookies",
    )


def panel_me(client: PanelClient) -> dict[str, Any]:
    response = client.request("GET", "/panel/api/me")
    require(response.status == 200, f"/panel/api/me failed status={response.status}")
    return response.json()


def gateway_open_session(
    client: PanelClient, passphrase: str, *, check_cookie_flags: bool = True
) -> str:
    response = client.request(
        "POST",
        "/panel/api/backups/session",
        json_body={"passphrase": passphrase},
        timeout=30,
    )
    require(
        response.status == 204,
        f"gateway session failed status={response.status} detail={scrub(response.text)[:160]}",
    )
    cookie_value = response.cookie("lumat_backup_session")
    require(cookie_value is not None, "gateway session did not set session cookie")
    add_secret(cookie_value)
    raw_cookie = next(
        (
            raw
            for raw in response.set_cookies
            if parse_set_cookie(raw)["name"] == "lumat_backup_session"
        ),
        "",
    )
    if check_cookie_flags:
        lowered = raw_cookie.lower()
        require("httponly" in lowered, "gateway session cookie missing HttpOnly")
        require("samesite=strict" in lowered, "gateway session cookie missing SameSite=Strict")
        require(
            "path=/panel/api/backups" in lowered,
            "gateway session cookie path mismatch",
        )
        require("secure" in lowered, "gateway session cookie missing Secure")
    return cookie_value


def gateway_status(client: PanelClient) -> dict[str, Any]:
    response = client.request("GET", "/panel/api/backups/status", timeout=60)
    require(
        response.status == 200,
        f"gateway status failed status={response.status} detail={scrub(response.text)[:160]}",
    )
    require(
        "no-store" in response.headers.get("cache-control", "").lower(),
        "gateway status missing Cache-Control no-store",
    )
    require(
        "nosniff" in response.headers.get("x-content-type-options", "").lower(),
        f"gateway status missing nosniff (got {response.headers.get('x-content-type-options')!r})",
    )
    return response.json()


def gateway_authorize(
    client: PanelClient, backup_id: str, passphrase: str, *, expect: int = 200
) -> HttpResponse:
    response = client.request(
        "POST",
        f"/panel/api/backups/{backup_id}/authorize",
        json_body={"passphrase": passphrase},
        timeout=30,
    )
    if expect is not None:
        require(
            response.status == expect,
            f"gateway authorize {backup_id} status={response.status} "
            f"expected={expect} detail={scrub(response.text)[:180]}",
        )
    if response.status == 200:
        ticket = response.cookie("lumat_backup_download")
        require(ticket is not None, "authorize did not issue download ticket cookie")
        add_secret(ticket)
    return response


def gateway_download(
    client: PanelClient, backup_id: str, *, raw_cookie: str | None = None, timeout: int = 120
) -> HttpResponse:
    return client.request(
        "GET",
        f"/panel/api/backups/{backup_id}/download",
        raw_cookie=raw_cookie,
        timeout=timeout,
    )


def verify_download_headers(response: HttpResponse, backup_id: str) -> None:
    require(
        response.headers.get("content-disposition")
        == f'attachment; filename="{backup_id}.age"',
        "download Content-Disposition mismatch",
    )
    require(
        response.headers.get("content-type") == "application/octet-stream",
        "download Content-Type mismatch",
    )
    cache_control = response.headers.get("cache-control", "").lower()
    require(
        "private" in cache_control and "no-store" in cache_control,
        "download Cache-Control mismatch",
    )
    require(
        "nosniff" in response.headers.get("x-content-type-options", "").lower(),
        "download X-Content-Type-Options nosniff missing",
    )
    require(
        "no-cache" in response.headers.get("pragma", "").lower(),
        "download Pragma no-cache missing",
    )


def stat_backups(backups_volume: str) -> list[dict[str, Any]]:
    script = r"""
import json, os, stat
out = []
for name in sorted(os.listdir('/backups')):
    p = os.path.join('/backups', name)
    st = os.lstat(p)
    out.append({
        "name": name,
        "uid": st.st_uid,
        "gid": st.st_gid,
        "mode": stat.S_IMODE(st.st_mode),
        "mode_text": f"{stat.S_IMODE(st.st_mode):04o}",
        "size": st.st_size,
        "is_symlink": stat.S_ISLNK(st.st_mode),
    })
st = os.stat('/backups')
print(json.dumps({
    "dir": {"uid": st.st_uid, "gid": st.st_gid, "mode_text": f"{stat.S_IMODE(st.st_mode):04o}"},
    "files": out,
}))
"""
    proc = helper_python(script, mounts=[(backups_volume, "/backups", "rw")])
    require_rc(proc, "stat backups volume")
    return json.loads(proc.stdout.decode("utf-8"))


def mem_mib(container: str) -> float:
    proc = run_cmd(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
        timeout=30,
    )
    text = require_rc(proc, "docker stats").strip()
    match = re.match(r"([0-9.]+)\s*([KMG]i?B)", text)
    if not match:
        raise VerificationError(f"cannot parse memory usage: {text[:80]}")
    value = float(match.group(1))
    unit = match.group(2)
    factor = {
        "B": 1 / (1024 * 1024),
        "KiB": 1 / 1024,
        "MiB": 1.0,
        "GiB": 1024.0,
    }.get(unit, 1.0)
    return value * factor


def fetch_audit_rows(db_container: str) -> list[dict[str, Any]]:
    sql = (
        "SELECT COALESCE(json_agg(row_to_json(t)), '[]'::json) FROM ("
        "SELECT id, actor, action, entity, entity_id, before, after, "
        "to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') AS created_at "
        "FROM audit_log ORDER BY id) t;"
    )
    output = docker_exec(
        db_container,
        ["psql", "-U", "lumat", "-d", "lumat", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
        timeout=60,
    ).strip()
    try:
        rows = json.loads(output)
    except ValueError as exc:
        raise VerificationError("could not parse audit_log JSON from database") from exc
    require(isinstance(rows, list), "audit_log query did not return a list")
    return rows


def main() -> int:
    global _TEMP_ROOT

    run_id = f"{os.getpid()}-{secrets.token_hex(4)}"
    temp_root = Path(tempfile.mkdtemp(prefix="lumat-f2-containers-", dir="/tmp"))
    _TEMP_ROOT = str(temp_root)
    stack = Stack(run_id, temp_root)
    exit_code = 0
    failure_message: str | None = None
    cleanup_issues: list[str] = []
    began = time.time()

    try:
        note(
            "synthetic_scope",
            "synthetic data only; isolated production compose topology; "
            f"project={stack.project}; temp=<tmp>; marker={SYNTHETIC_DB_MARKER}",
        )

        stack.load_config()
        stack.build()

        cert_dir = temp_root / "tls"
        cert_dir.mkdir(parents=True, exist_ok=True)
        cert_proc = run_cmd(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(cert_dir / "privkey.pem"),
                "-out",
                str(cert_dir / "fullchain.pem"),
                "-days",
                "2",
                "-subj",
                "/CN=agente.lumat.cl",
                "-addext",
                "subjectAltName=DNS:agente.lumat.cl,DNS:panel.lumat.cl",
            ],
            timeout=60,
            record=False,
        )
        require_rc(cert_proc, "generate ephemeral self-signed TLS certificate")
        os.chmod(cert_dir / "privkey.pem", 0o600)
        stack.install_cert(cert_dir)
        note(
            "ephemeral_tls_cert",
            "self-signed SAN=agente.lumat.cl,panel.lumat.cl installed in isolated "
            f"{stack.volume_names['certbot-certs']} volume; production nginx config untouched",
        )

        stack.up()
        states = stack.wait_healthy(timeout=300)
        health_summary = {}
        for service in ("api", "backup-gateway", "db", "nginx"):
            state = states[service]["State"]
            health_summary[service] = f"{state.get('Status')}/{(state.get('Health') or {}).get('Status')}"
        note("stack_health", "healthy=" + ",".join(f"{k}:{v}" for k, v in health_summary.items()))

        api_cid = stack.container_id("api")
        gw_cid = stack.container_id("backup-gateway")
        db_cid = stack.container_id("db")
        nginx_cid = stack.container_id("nginx")
        db_name = stack.container_name("db")
        gw_name = stack.container_name("backup-gateway")
        backups_vol = stack.volume_names["backups"]
        state_vol = stack.volume_names["backup-gateway-state"]

        # --- effective mounts / hardening / isolation -----------------------
        api_info = stack.inspect("api")
        gw_info = stack.inspect("backup-gateway")
        db_info = stack.inspect("db")
        nginx_info = stack.inspect("nginx")
        gw_host = gw_info["HostConfig"]
        gw_mounts = {m["Destination"]: m for m in gw_info.get("Mounts", [])}
        require("/backups" in gw_mounts, "gateway missing /backups mount")
        require("/state" in gw_mounts, "gateway missing /state mount")
        require(
            gw_mounts["/backups"]["RW"] is False,
            "gateway /backups mount is not read-only",
        )
        require(
            gw_mounts["/backups"]["Source"] == backups_vol
            or backups_vol in str(gw_mounts["/backups"].get("Name", "")),
            "gateway /backups mount source mismatch",
        )
        require(gw_mounts["/state"]["RW"] is True, "gateway /state mount is not writable")
        require(
            set(gw_mounts) == {"/backups", "/state"},
            f"gateway has unexpected mounts: {sorted(gw_mounts)}",
        )
        require(
            not any("docker.sock" in str(m) for m in gw_info.get("Mounts", [])),
            "gateway mounts docker socket",
        )
        require(
            not any("docker.sock" in str(m) for m in api_info.get("Mounts", [])),
            "api mounts docker socket",
        )
        api_targets = {m["Destination"] for m in api_info.get("Mounts", [])}
        require(
            "/backups" not in api_targets
            and not any("backup" in str(m).lower() for m in api_info.get("Mounts", [])),
            f"api has a backups mount: {sorted(api_targets)}",
        )
        require(
            backups_vol not in json.dumps(api_info.get("Mounts", [])),
            "api references isolated backups volume in mounts",
        )
        db_targets = {m["Destination"] for m in db_info.get("Mounts", [])}
        require("/backups" not in db_targets, "db unexpectedly mounts backups")
        nginx_targets = {m["Destination"] for m in nginx_info.get("Mounts", [])}
        require("/backups" not in nginx_targets, "nginx unexpectedly mounts backups")
        note(
            "effective_mounts",
            f"api_targets={sorted(api_targets)} gateway_mounts="
            f"/backups(ro,source={gw_mounts['/backups'].get('Name') or backups_vol}),"
            f"/state(rw) db_targets={sorted(db_targets)} "
            f"nginx_targets={sorted(nginx_targets)} docker_socket_mounts=0",
        )

        gw_ports = gw_info.get("NetworkSettings", {}).get("Ports") or {}
        published_gw_ports = [
            (container_port, binding)
            for container_port, bindings in gw_ports.items()
            for binding in (bindings or [])
        ]
        require(
            not published_gw_ports,
            f"gateway publishes host ports: {published_gw_ports}",
        )
        require(
            gw_host.get("ReadonlyRootfs") is True,
            "gateway root filesystem is not read-only",
        )
        require(
            gw_host.get("Privileged") in (False, None),
            "gateway is privileged",
        )
        cap_drop = [str(c).upper() for c in (gw_host.get("CapDrop") or [])]
        require("ALL" in cap_drop, f"gateway CapDrop not ALL: {cap_drop}")
        require(
            not (gw_host.get("CapAdd") or []),
            f"gateway has added capabilities: {gw_host.get('CapAdd')}",
        )
        security_opt = [str(opt).lower() for opt in (gw_host.get("SecurityOpt") or [])]
        require(
            any("no-new-privileges:true" in opt for opt in security_opt),
            f"gateway missing no-new-privileges: {security_opt}",
        )
        require("/tmp" in (gw_host.get("Tmpfs") or {}), "gateway missing /tmp tmpfs")
        gw_uid = docker_exec(gw_cid, ["id", "-u"], timeout=30).strip()
        gw_gid = docker_exec(gw_cid, ["id", "-g"], timeout=30).strip()
        require(gw_uid == "10001" and gw_gid == "10001", f"gateway UID/GID={gw_uid}:{gw_gid}")
        root_write_proc = run_cmd(
            [
                "docker",
                "exec",
                gw_cid,
                "python",
                "-c",
                "open('/f2-rootfs-write-probe','w').write('x')",
            ],
            timeout=30,
        )
        require(
            root_write_proc.returncode != 0,
            "gateway could write to read-only rootfs",
        )
        tmp_write = docker_exec(
            gw_cid,
            ["python", "-c", "import pathlib; p=pathlib.Path('/tmp/f2-probe'); p.write_text('ok'); print(p.read_text()); p.unlink()"],
            timeout=30,
        ).strip()
        require(tmp_write == "ok", "gateway /tmp tmpfs not writable")
        note(
            "gateway_hardening",
            f"uid={gw_uid} gid={gw_gid} readonly_rootfs=true privileged=false "
            "cap_drop=ALL cap_add=none security_opt=no-new-privileges:true "
            "tmpfs=/tmp published_ports=0 rootfs_write_rejected=true",
        )

        gw_env = {}
        for item in gw_info.get("Config", {}).get("Env", []):
            key, _, value = item.partition("=")
            gw_env[key] = value
        forbidden_env_prefixes = (
            "DATABASE_URL",
            "POSTGRES",
            "META_",
            "DEEPSEEK",
            "OPENAI",
            "OPENROUTER",
            "SMTP_",
            "APP_SECRET",
            "VERIFY_TOKEN",
            "PANEL_",
            "MEDIA_",
            "VAPID",
            "SETTINGS_",
            "BRAVE_",
            "ASSISTANT_",
            "CHAT_",
        )
        bad_keys = [
            key
            for key in gw_env
            if any(key == prefix or key.startswith(prefix) for prefix in forbidden_env_prefixes)
        ]
        require(not bad_keys, f"gateway has forbidden env vars: {bad_keys}")
        forbidden_values = [
            stack.pg_password,
            stack.app_db_password,
            stack.app_secret,
            stack.verify_token,
            stack.meta_token,
            stack.panel_secret,
            stack.admin_password,
        ]
        gw_env_blob = json.dumps(gw_env)
        require(
            not any(value in gw_env_blob for value in forbidden_values),
            "gateway env contains an API/DB/Meta/LLM/SMTP synthetic secret",
        )
        require(
            gw_env.get("BACKUP_GATEWAY_COOKIE_SECURE", "").lower() == "true",
            "gateway prod cookie secure flag is not true",
        )
        require(
            gw_env.get("BACKUP_GATEWAY_AUDIT_TOKEN") == stack.audit_token,
            "gateway audit token not wired",
        )
        image_check = docker_exec(
            gw_cid,
            [
                "python",
                "-c",
                (
                    "import importlib.util, os, json; print(json.dumps({"
                    "'psycopg': importlib.util.find_spec('psycopg') is not None,"
                    "'sqlalchemy': importlib.util.find_spec('sqlalchemy') is not None,"
                    "'main_py': os.path.exists('/app/app/main.py'),"
                    "'db_py': os.path.exists('/app/app/db.py'),"
                    "'gateway_py': os.path.exists('/app/app/backup_gateway/app.py')}))"
                ),
            ],
            timeout=30,
        )
        image_modules = json.loads(image_check)
        require(
            image_modules == {
                "psycopg": False,
                "sqlalchemy": False,
                "main_py": False,
                "db_py": False,
                "gateway_py": True,
            },
            f"gateway image content check failed: {image_modules}",
        )
        note(
            "gateway_env_and_image",
            f"env_keys={sorted(gw_env)} forbidden_env_keys=0 "
            "api_db_meta_llm_smtp_secret_values_in_gateway=0 "
            "main_app_code_present=false db_driver_present=false",
        )

        # --- synthetic DB marker + seed admin/owner users -------------------
        docker_exec(
            db_cid,
            [
                "psql",
                "-U",
                "lumat",
                "-d",
                "lumat",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "INSERT INTO audit_log (actor, action, entity, entity_id) "
                f"VALUES ('{SYNTHETIC_DB_MARKER}', 'synthetic.container.backup', 'synthetic', 'marker')",
            ],
            timeout=60,
        )
        seed_proc = stack.compose("exec", "-T", "api", "bash", "db/seed.sh", timeout=120, record=True)
        seed_output = require_rc(seed_proc, "db/seed.sh in api container")
        require("created admin user 'admin'" in seed_output, "seed admin did not create admin")
        note("api_seed", f"db/seed.sh rc=0 output={scrub(seed_output.strip().splitlines()[-1])}")

        admin_password = stack.admin_password
        owner_password = "SynthOwner-" + secrets.token_urlsafe(12)
        common_password = "SynthCommon-" + secrets.token_urlsafe(12)
        owner2_password = "SynthOwner2-" + secrets.token_urlsafe(12)
        for value in (owner_password, common_password, owner2_password):
            add_secret(value)

        admin_client = PanelClient(stack.https_port)
        panel_login(admin_client, "admin", admin_password)
        admin_me = panel_me(admin_client)
        require(
            admin_me.get("backup_owner") is False,
            "seed admin unexpectedly has backup_owner",
        )

        def create_admin(username: str, password: str) -> int:
            response = admin_client.request(
                "POST",
                "/panel/api/users",
                json_body={
                    "username": username,
                    "password": password,
                    "role": "admin",
                },
            )
            require(
                response.status == 201,
                f"create admin {username} failed status={response.status}",
            )
            return int(response.json()["user"]["id"])

        owner_id = create_admin("owner", owner_password)
        common_id = create_admin("common", common_password)
        owner2_id = create_admin("owner2", owner2_password)
        note(
            "panel_users_created",
            f"admin(id=1) owner(id={owner_id}) common(id={common_id}) owner2(id={owner2_id}) "
            "all role=admin via real panel API",
        )

        # Legacy historical backup exists before any manifest.
        legacy_script = r"""
import gzip, json, os, pathlib
data = (b"-- F2 synthetic legacy backup only\nSELECT 1;\n") * 128
path = pathlib.Path('/backups') / %r
path.write_bytes(gzip.compress(data, compresslevel=9, mtime=0))
os.chmod(path, 0o644)
print(json.dumps({"filename": path.name, "size": path.stat().st_size}))
""" % LEGACY_NAME
        legacy_proc = helper_python(
            legacy_script, mounts=[(backups_vol, "/backups", "rw")]
        )
        legacy_info = json.loads(require_rc(legacy_proc, "create legacy backup"))
        require(
            len(stat_backups(backups_vol)["files"]) >= 1,
            "legacy backup missing",
        )
        note(
            "legacy_backup_created",
            f"file={LEGACY_NAME} size={legacy_info['size']} manifest_present=false "
            "root_owned_umask_022=true",
        )

        # --- panel owner capability + gateway CLI provisioning --------------
        provision_proc = stack.compose(
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "app.panel.provision_backup_owner",
            "owner",
            timeout=60,
            record=True,
        )
        provision_output = require_rc(provision_proc, "provision backup owner CLI")
        require("provisioned backup owner 'owner'" in provision_output, "owner CLI mismatch")
        owner_client = PanelClient(stack.https_port)
        panel_login(owner_client, "owner", owner_password)
        owner_me = panel_me(owner_client)
        require(
            owner_me.get("backup_owner") is True,
            "provisioned owner lacks backup_owner flag",
        )
        note(
            "panel_owner_provisioned",
            f"CLI owner.provisioned; owner_id={owner_me['id']} backup_owner=true; "
            "no HTTP grant endpoint",
        )

        passphrase1 = "SynthGatewayPass-" + secrets.token_urlsafe(18)
        passphrase2 = "SynthGatewayPass2-" + secrets.token_urlsafe(18)
        add_secret(passphrase1)
        add_secret(passphrase2)
        gw_provision = stack.compose(
            "exec",
            "-T",
            "backup-gateway",
            "python",
            "-m",
            "app.backup_gateway.cli",
            "provision",
            "--username",
            "owner",
            timeout=60,
            input_bytes=(passphrase1 + "\n").encode("utf-8"),
            record=True,
        )
        gw_provision_output = require_rc(gw_provision, "gateway CLI provision")
        require(
            "provisioned gateway owner owner" in gw_provision_output,
            "gateway provision output mismatch",
        )

        common_client = PanelClient(stack.https_port)
        panel_login(common_client, "common", common_password)
        common_me = panel_me(common_client)
        require(
            common_me.get("backup_owner") is False,
            "common admin unexpectedly has backup_owner",
        )
        wrong_passphrase = "wrong-" + secrets.token_hex(8)
        denied_session = common_client.request(
            "POST",
            "/panel/api/backups/session",
            json_body={"passphrase": wrong_passphrase},
        )
        require(
            denied_session.status == 401,
            f"common admin reached gateway session: status={denied_session.status}",
        )
        require(
            "lumat_backup_session" not in denied_session.headers.get("set-cookie", ""),
            "common admin received gateway session cookie",
        )
        protected_checks = []
        for method, path, body in (
            ("PATCH", f"/panel/api/users/{owner_id}", {"name": "mutated"}),
            ("POST", f"/panel/api/users/{owner_id}/reset-password", {"password": "Reset-" + secrets.token_hex(6)}),
            ("POST", f"/panel/api/users/{owner_id}/toggle-active", None),
            ("DELETE", f"/panel/api/users/{owner_id}", None),
        ):
            response = common_client.request(method, path, json_body=body)
            require(
                response.status == 403,
                f"common admin mutated protected owner via {method} {path}: "
                f"status={response.status}",
            )
            protected_checks.append(f"{method}:{response.status}")
        require(
            common_client.request(
                "POST",
                "/panel/api/users",
                json_body={
                    "username": "selfgrant",
                    "password": "Synth-" + secrets.token_hex(6),
                    "role": "admin",
                    "backup_owner": True,
                },
            ).status == 422,
            "user creation accepted extra backup_owner field",
        )
        common_me2 = panel_me(common_client)
        require(common_me2.get("backup_owner") is False, "common admin gained backup_owner")
        note(
            "common_admin_denied",
            "backup_owner=false gateway_session=401 protected_owner_mutations="
            f"{','.join(protected_checks)} self_grant_field=422",
        )
        state_stat = docker_exec(
            gw_cid,
            [
                "python",
                "-c",
                (
                    "import os,stat; "
                    "print(f\"{stat.S_IMODE(os.stat('/state').st_mode):o}\", "
                    "f\"{stat.S_IMODE(os.stat('/state/gateway-state.json').st_mode):o}\", "
                    "os.stat('/state/gateway-state.json').st_uid)"
                ),
            ],
            timeout=30,
        ).strip()
        require("700 600 10001" in state_stat, f"unexpected gateway state perms: {state_stat}")

        # Public gateway status (no panel session) via nginx proves direct
        # gateway routing + audit; also check gateway/api logs for route split.
        gw_log_before = run_cmd(["docker", "logs", gw_cid], timeout=30)
        api_log_before = run_cmd(["docker", "logs", api_cid], timeout=30)
        unauth_status = owner_client.request(
            "GET",
            "/panel/api/backups/status",
            raw_cookie="",
        )
        require(
            unauth_status.status == 401,
            f"unauthenticated gateway status expected 401 got {unauth_status.status}",
        )
        time.sleep(0.4)
        gw_logs_after = run_cmd(["docker", "logs", gw_cid], timeout=30)
        api_logs_after = run_cmd(["docker", "logs", api_cid], timeout=30)
        gw_log_text = (
            gw_logs_after.stdout.decode("utf-8", errors="replace")
            + gw_logs_after.stderr.decode("utf-8", errors="replace")
        )
        api_log_text = (
            api_logs_after.stdout.decode("utf-8", errors="replace")
            + api_logs_after.stderr.decode("utf-8", errors="replace")
        )
        require(
            "/panel/api/backups/status" in gw_log_text,
            "nginx /panel/api/backups/status did not reach gateway",
        )
        require(
            "/panel/api/backups/status" not in api_log_text,
            "nginx /panel/api/backups/status reached main API",
        )

        public_internal = owner_client.request(
            "POST",
            "/panel/api/internal/audit",
            json_body={"actor": "probe", "action": "probe"},
            raw_cookie="",
        )
        require(
            public_internal.status == 404,
            f"public /panel/api/internal/audit expected 404 got {public_internal.status}",
        )
        public_access = owner_client.request(
            "GET", "/panel/api/internal/backup-access", raw_cookie=""
        )
        require(
            public_access.status == 404,
            f"public /panel/api/internal/backup-access expected 404 got {public_access.status}",
        )
        note(
            "nginx_routing",
            "backups_status_reached_gateway=true api_received_backups_route=false "
            "public_internal_audit=404 public_internal_backup_access=404",
        )

        # Internal audit endpoint reachable from compose network with token.
        internal_probe = docker_http(
            gw_name,
            "http://api:8000/panel/api/internal/audit",
            method="POST",
            headers={"X-Lumat-Audit-Token": stack.audit_token},
            json_body={
                "actor": "verify-container-probe",
                "action": "verify.internal.audit",
                "entity": "backup",
                "entity_id": "probe",
                "after": {"result": "reachable"},
            },
        )
        require(
            internal_probe.status == 200 and internal_probe.json().get("ok") is True,
            f"internal audit endpoint failed: status={internal_probe.status}",
        )
        internal_denied = docker_http(
            gw_name,
            "http://api:8000/panel/api/internal/audit",
            method="POST",
            headers={"X-Lumat-Audit-Token": "wrong-token"},
            json_body={"actor": "probe", "action": "probe"},
        )
        require(
            internal_denied.status == 401,
            f"internal audit endpoint accepted wrong token: {internal_denied.status}",
        )
        note(
            "internal_audit_endpoint",
            "gateway->api token=200 wrong_token=401 public_edge=404",
        )

        gateway_open_session(owner_client, passphrase1)
        status0 = gateway_status(owner_client)
        require(
            status0["system_state"] == "unconfigured",
            f"expected unconfigured without manifest, got {status0['system_state']}",
        )
        legacy_records = {
            item["filename"]: item for item in status0.get("backups", [])
        }
        require(
            LEGACY_NAME in legacy_records
            and legacy_records[LEGACY_NAME]["integrity"] == "historical_gzip_only",
            "historical legacy backup not listed as historical_gzip_only without manifest",
        )
        require(
            status0["key"]["configured"] is False,
            "key reports configured before registration",
        )
        note(
            "historical_no_manifest",
            f"system_state=unconfigured legacy={LEGACY_NAME} "
            "integrity=historical_gzip_only key_configured=false",
        )

        # --- real backup.sh + restore-test.sh in the stack ------------------
        backup_script = (
            "set -e; umask 022; "
            "export LUMAT_BACKUPS_DIR=/backups "
            f"LUMAT_DB_CONTAINER={shlex.quote(db_name)} PYTHON=python3; "
            "bash /repo/infra/backup.sh"
        )
        backup_proc = helper_bash(
            backup_script,
            mounts=[
                (str(REPO_ROOT), "/repo", "ro"),
                (backups_vol, "/backups", "rw"),
                (shutil.which("docker") or "/usr/bin/docker", "/usr/bin/docker", "ro"),
                ("/var/run/docker.sock", "/var/run/docker.sock", "rw"),
            ],
            timeout=180,
        )
        backup_output = require_rc(backup_proc, "infra/backup.sh in isolated container")
        match = re.search(r"backup OK: (?:\S*/)?(lumat-\d{8}T\d{6}Z\.sql\.gz)", backup_output)
        require(match is not None, "backup.sh output missing published backup")
        main_backup = match.group(1)
        require(main_backup != LEGACY_NAME and main_backup != LARGE_NAME, "backup name collision")
        note(
            "operational_backup_container",
            f"backup.sh rc=0 file={main_backup} output={scrub(backup_output.strip().splitlines()[-1])}",
        )

        restore_script = (
            "set -e; umask 022; "
            "export LUMAT_BACKUPS_DIR=/backups "
            f"LUMAT_DB_CONTAINER={shlex.quote(db_name)} PYTHON=python3; "
            "bash /repo/infra/restore-test.sh"
        )
        restore_proc = helper_bash(
            restore_script,
            mounts=[
                (str(REPO_ROOT), "/repo", "ro"),
                (backups_vol, "/backups", "rw"),
                (shutil.which("docker") or "/usr/bin/docker", "/usr/bin/docker", "ro"),
                ("/var/run/docker.sock", "/var/run/docker.sock", "rw"),
            ],
            timeout=180,
        )
        restore_output = require_rc(restore_proc, "infra/restore-test.sh in isolated container")
        require(
            "restore OK (lumat_restore_test" in restore_output
            and main_backup in restore_output,
            "restore-test.sh did not restore the operational backup",
        )
        note(
            "restore_drill_container",
            f"restore-test.sh rc=0 {scrub(restore_output.strip().splitlines()[-1])}",
        )

        stats = stat_backups(backups_vol)
        files_by_name = {item["name"]: item for item in stats["files"]}
        require(main_backup in files_by_name, "main backup missing in volume")
        require(LEGACY_NAME in files_by_name, "legacy backup was not preserved")
        require(
            files_by_name[main_backup]["uid"] == 0
            and files_by_name[main_backup]["mode"] & 0o002 == 0
            and files_by_name[main_backup]["mode_text"] == "0644",
            f"backup file permissions unexpected: {files_by_name[main_backup]}",
        )
        require(
            stats["dir"]["uid"] == 0 and stats["dir"]["mode_text"] == "0755",
            f"backups volume dir permissions unexpected: {stats['dir']}",
        )
        require(
            all(item["uid"] == 0 and item["mode"] & 0o002 == 0 for item in stats["files"]),
            "some backups-volume entries are not root-owned or are world-writable",
        )
        # Gateway can read every backup file.
        readable = docker_exec(
            gw_cid,
            [
                "python",
                "-c",
                (
                    "import os,sys; "
                    "[open('/backups/'+n,'rb').read(1) for n in os.listdir('/backups') if n.startswith('lumat-')]; "
                    "print('readable')"
                ),
            ],
            timeout=30,
        ).strip()
        require(readable == "readable", "gateway cannot read backups as uid 10001")
        # Gateway cannot modify or delete backups.
        write_probe = docker_exec(
            gw_cid,
            [
                "python",
                "-c",
                (
                    "import json; "
                    f"p='/backups/{main_backup}'; "
                    "res={};\n"
                    "try:\n open(p,'r+b').write(b'x'); res['write']='unexpected'\nexcept OSError as e: res['write']=type(e).__name__\n"
                    "try:\n import os; os.unlink(p); res['delete']='unexpected'\nexcept OSError as e: res['delete']=type(e).__name__\n"
                    "print(json.dumps(res))"
                ),
            ],
            timeout=30,
        )
        write_probe_result = json.loads(write_probe.strip())
        require(
            write_probe_result.get("write") != "unexpected"
            and write_probe_result.get("delete") != "unexpected",
            f"gateway modified/deleted a backup: {write_probe_result}",
        )
        main_stat_after = {
            item["name"]: item for item in stat_backups(backups_vol)["files"]
        }[main_backup]
        require(
            main_stat_after["size"] == files_by_name[main_backup]["size"],
            "backup size changed after gateway write attempt",
        )
        note(
            "backup_permissions_and_ro_mount",
            f"backup={main_backup} owner=0:0 mode=0644 dir_mode=0755 "
            "world_writable=false gateway_read_ok=true "
            f"gateway_write_rejected={write_probe_result['write']} "
            f"gateway_delete_rejected={write_probe_result['delete']} legacy_preserved=true",
        )

        status1 = gateway_status(owner_client)
        records1 = {item["filename"]: item for item in status1.get("backups", [])}
        require(
            status1["system_state"] == "healthy",
            f"status not healthy after backup+restore: {status1['system_state']}",
        )
        require(
            records1[main_backup]["integrity"] == "verified"
            and records1[main_backup]["restore_verified"] is True
            and records1[main_backup]["download_available"] is False
            and records1[main_backup]["blocked_reason"] == "key_not_configured",
            "main backup status before key registration mismatch",
        )
        require(
            records1[LEGACY_NAME]["integrity"] == "historical_gzip_only",
            "legacy backup lost historical_gzip_only after manifest created",
        )
        note(
            "status_after_backup_restore",
            f"system_state=healthy main={main_backup} integrity=verified "
            "restore_verified=true legacy=historical_gzip_only key_configured=false",
        )

        # --- synthetic age key registration ---------------------------------
        key1_path = temp_root / "keys" / "key1.txt"
        key2_path = temp_root / "keys" / "key2.txt"
        public_key1, secret1, identity1 = generate_frontend_key(key1_path)
        public_key2, secret2, identity2 = generate_frontend_key(key2_path)
        fingerprint1 = hashlib.sha256(public_key1.encode()).hexdigest()
        fingerprint2 = hashlib.sha256(public_key2.encode()).hexdigest()

        invalid_key = owner_client.request(
            "POST",
            "/panel/api/backups/key",
            json_body={
                "passphrase": passphrase1,
                "public_key": "age1invalid",
                "confirm_custody": True,
            },
        )
        require(
            invalid_key.status == 400
            and invalid_key.json().get("detail") == "invalid age recipient",
            "gateway did not reject invalid age recipient",
        )
        no_custody = owner_client.request(
            "POST",
            "/panel/api/backups/key",
            json_body={
                "passphrase": passphrase1,
                "public_key": public_key1,
                "confirm_custody": False,
            },
        )
        require(
            no_custody.status == 400
            and "custody" in no_custody.json().get("detail", "").lower(),
            "gateway did not require custody confirmation",
        )
        state_after_bad = json.loads(
            docker_exec(gw_cid, ["cat", "/state/gateway-state.json"], timeout=30)
        )
        require(
            state_after_bad.get("public_key") is None
            and state_after_bad.get("key_version") == 0,
            "invalid key/custody attempts mutated gateway state",
        )
        registered = owner_client.request(
            "POST",
            "/panel/api/backups/key",
            json_body={
                "passphrase": passphrase1,
                "public_key": public_key1,
                "confirm_custody": True,
            },
        )
        require(
            registered.status == 200,
            f"valid key registration failed status={registered.status}",
        )
        reg_payload = registered.json()
        require(
            reg_payload.get("public_key") == public_key1
            and reg_payload.get("fingerprint") == fingerprint1
            and reg_payload.get("version") == 1,
            "registered key payload mismatch",
        )
        state_text = docker_exec(gw_cid, ["cat", "/state/gateway-state.json"], timeout=30)
        require(
            passphrase1 not in state_text
            and secret1 not in state_text
            and "AGE-SECRET-KEY" not in state_text,
            "gateway state contains private key or passphrase",
        )
        note(
            "gateway_key_registration",
            f"invalid_recipient=400 custody_required=400 registered_version=1 "
            f"fingerprint={fingerprint1} invalid_attempts_state_unchanged=true "
            "private_key_or_passphrase_in_state=false",
        )

        status2 = gateway_status(owner_client)
        require(
            status2["key"]["configured"] is True
            and status2["key"]["fingerprint"] == fingerprint1
            and status2["key"]["version"] == 1,
            "status key metadata after registration mismatch",
        )
        records2 = {item["filename"]: item for item in status2.get("backups", [])}
        require(
            records2[main_backup]["download_available"] is True
            and records2[main_backup]["blocked_reason"] is None,
            "main backup not available after key registration",
        )

        # --- E2E encrypted download through real nginx + official age -------
        main_plain = helper_python(
            "import pathlib, sys; "
            f"sys.stdout.buffer.write(pathlib.Path('/backups/{main_backup}').read_bytes())",
            mounts=[(backups_vol, "/backups", "ro")],
            timeout=60,
        )
        require_rc(main_plain, "read main backup for comparison")
        main_bytes = main_plain.stdout
        main_sha = sha256_bytes(main_bytes)

        gw_authorize = gateway_authorize(owner_client, main_backup, passphrase1)
        require(
            gw_authorize.json().get("filename") == f"{main_backup}.age",
            "authorize response filename mismatch",
        )
        ticket_main = gw_authorize.cookie("lumat_backup_download")
        require(
            ticket_main not in gw_authorize.text,
            "download ticket leaked in authorize response body",
        )
        download1 = gateway_download(owner_client, main_backup)
        require(
            download1.status == 200,
            f"E2E download failed status={download1.status} detail={scrub(download1.text)[:160]}",
        )
        verify_download_headers(download1, main_backup)
        require(
            download1.body.startswith(b"age-encryption.org/v1"),
            "download payload is not age ciphertext",
        )
        require(
            download1.body != main_bytes,
            "download payload equals plaintext backup",
        )
        require(
            b"CREATE TABLE" not in download1.body
            and b"pg_dump" not in download1.body
            and SYNTHETIC_DB_MARKER.encode() not in download1.body,
            "plaintext marker found in downloaded ciphertext",
        )
        decrypted_main = pyrage.decrypt(download1.body, [identity1])
        require(
            decrypted_main == main_bytes and sha256_bytes(decrypted_main) == main_sha,
            "decrypted backup differs from operational backup bytes",
        )
        decompressed_main = gzip.decompress(decrypted_main)
        require(
            SYNTHETIC_DB_MARKER.encode() in decompressed_main,
            "decrypted/decompressed dump missing synthetic DB marker",
        )
        note(
            "e2e_encrypted_download",
            f"file={main_backup}.age size={len(download1.body)} "
            f"sha256={sha256_bytes(download1.body)} headers=attachment/octet-stream/"
            "private-no-store/nosniff/pragma-no-cache age_decrypt_equal=true "
            "plaintext_marker_in_ciphertext=false synthetic_db_marker_restored=true",
        )

        # Ticket single-use: replaying the consumed ticket cookie fails.
        replay = owner_client.request(
            "GET",
            f"/panel/api/backups/{main_backup}/download",
            raw_cookie=(
                f"{panel_cookie_header_from(owner_client.jar)}; "
                f"lumat_backup_session={owner_client.jar['lumat_backup_session']['value']}; "
                f"lumat_backup_download={ticket_main}"
            ),
            update_jar=False,
        )
        require(
            replay.status == 401,
            f"reused ticket expected 401 got {replay.status}",
        )
        note(
            "ticket_single_use",
            f"replay_status=401 detail={scrub(replay.text)[:80]} no_ciphertext_bytes=true",
        )

        # --- panel logout + session revocation enforced via nginx/API -------
        owner_snapshot = owner_client.snapshot()
        logout_resp = owner_client.request("POST", "/panel/api/logout")
        require(logout_resp.status == 200, f"panel logout failed status={logout_resp.status}")
        require(
            "session" not in owner_client.jar
            and "lumat_remember" not in owner_client.jar,
            "logout did not clear panel cookies",
        )
        replay_old = owner_client.request(
            "GET",
            "/panel/api/backups/status",
            raw_cookie=cookie_header_from(owner_snapshot, "/panel/api/backups/status"),
            update_jar=False,
        )
        require(
            replay_old.status == 401,
            f"replayed post-logout cookies reached gateway: {replay_old.status}",
        )
        # Re-login on device A; old gateway session is bound to the old panel cookie.
        panel_login(owner_client, "owner", owner_password)
        old_gw_session = owner_snapshot.get("lumat_backup_session", {}).get("value")
        require(old_gw_session is not None, "missing pre-logout gateway session")
        bound_check = owner_client.request(
            "GET",
            "/panel/api/backups/status",
            raw_cookie=(
                f"{panel_cookie_header_from(owner_client.jar)}; "
                f"lumat_backup_session={old_gw_session}"
            ),
            update_jar=False,
        )
        require(
            bound_check.status == 401,
            f"old gateway session accepted after panel session change: {bound_check.status}",
        )
        # Open a fresh valid gateway session for device A BEFORE device B
        # revokes all remembered sessions; that session must then be denied.
        gateway_open_session(owner_client, passphrase1)
        device_b = PanelClient(stack.https_port)
        panel_login(device_b, "owner", owner_password)
        revoke_all = device_b.request("POST", "/panel/api/sessions/revoke-all")
        require(revoke_all.status == 200, "revoke-all failed")
        revoked_replay = owner_client.request(
            "GET",
            "/panel/api/backups/status",
            raw_cookie=cookie_header_from(owner_client.jar, "/panel/api/backups/status"),
            update_jar=False,
        )
        # Device A session cookie is still signed but its remember token is revoked.
        require(
            revoked_replay.status == 401,
            f"revoked remember token reached gateway: {revoked_replay.status}",
        )
        # Re-login owner clean for subsequent phases.
        panel_login(owner_client, "owner", owner_password)
        gateway_open_session(owner_client, passphrase1)
        note(
            "panel_logout_and_revocation",
            "logout_replay_status=401 old_gateway_session_binding=401 "
            "revoke_all_replay_status=401",
        )

        # --- expired/moved file between list, authorize and download --------
        require(
            any(item["filename"] == main_backup for item in gateway_status(owner_client)["backups"]),
            "main backup missing from list before expiry test",
        )
        move_script = (
            "import os,sys; "
            f"src='/backups/{main_backup}'; dst='/backups/.moved-{main_backup}'; "
            "os.replace(src, dst) if os.path.exists(src) else os.replace(dst, src)"
        )
        move_out = helper_python(move_script, mounts=[(backups_vol, "/backups", "rw")])
        require_rc(move_out, "move backup out of volume")
        missing_authorize = gateway_authorize(
            owner_client, main_backup, passphrase1, expect=None
        )
        require(
            missing_authorize.status == 410
            and "missing" in missing_authorize.json().get("detail", ""),
            f"authorize missing file expected 410 missing got {missing_authorize.status} "
            f"{scrub(missing_authorize.text)[:120]}",
        )
        require_rc(
            helper_python(move_script, mounts=[(backups_vol, "/backups", "rw")]),
            "restore backup into volume",
        )
        authorized_missing_later = gateway_authorize(owner_client, main_backup, passphrase1)
        ticket_missing = authorized_missing_later.cookie("lumat_backup_download")
        require(ticket_missing is not None, "missing-download ticket not issued")
        require_rc(
            helper_python(move_script, mounts=[(backups_vol, "/backups", "rw")]),
            "move backup out between authorize/download",
        )
        missing_download = gateway_download(owner_client, main_backup)
        require(
            missing_download.status == 410
            and "missing" in missing_download.json().get("detail", ""),
            f"download missing file expected 410 missing got {missing_download.status} "
            f"{scrub(missing_download.text)[:120]}",
        )
        require_rc(
            helper_python(move_script, mounts=[(backups_vol, "/backups", "rw")]),
            "restore backup after expiry test",
        )
        require(
            gateway_status(owner_client)["system_state"] == "healthy",
            "backup status unhealthy after restoring moved file",
        )
        note(
            "expired_missing_file",
            "between_list_and_authorize=410:backup unavailable: missing "
            "between_authorize_and_download=410:backup unavailable: missing",
        )

        # --- large synthetic backup + streaming/cancel/slot release ---------
        large_script = r"""
import gzip, hashlib, json, os, pathlib, random, subprocess, sys
size = %d
marker = %r
rnd = random.Random(20261221)
data = marker + rnd.randbytes(size)
comp = gzip.compress(data, compresslevel=0, mtime=0)
path = pathlib.Path('/backups') / %r
path.write_bytes(comp)
os.chmod(path, 0o644)
sha = hashlib.sha256(comp).hexdigest()
subprocess.run([
    "python3", "/repo/infra/backup_manifest.py", "record-backup",
    "--dir", "/backups", "--status", "ok",
    "--filename", %r, "--size", str(len(comp)), "--sha256", sha,
], check=True)
print(json.dumps({"filename": %r, "size": len(comp), "sha256": sha}))
""" % (LARGE_SIZE, LARGE_MARKER, LARGE_NAME, LARGE_NAME, LARGE_NAME)
        large_proc = helper_python(
            large_script,
            mounts=[
                (str(REPO_ROOT), "/repo", "ro"),
                (backups_vol, "/backups", "rw"),
            ],
            timeout=180,
        )
        large_info = json.loads(require_rc(large_proc, "create large synthetic backup"))
        require(
            large_info["size"] >= 20 * 1024 * 1024,
            f"large backup too small: {large_info['size']}",
        )
        large_sha = large_info["sha256"]
        note(
            "large_synthetic_backup",
            f"file={LARGE_NAME} size={large_info['size']} sha256={large_sha} >=20MB=true",
        )

        # Authorization #3: slow reader, measure first bytes + bounded memory.
        gateway_authorize(owner_client, LARGE_NAME, passphrase1)
        large_ticket = owner_client.jar["lumat_backup_download"]["value"]
        slow_cookie = (
            f"{panel_cookie_header_from(owner_client.jar)}; "
            f"lumat_backup_session={owner_client.jar['lumat_backup_session']['value']}; "
            f"lumat_backup_download={large_ticket}"
        )
        baseline_gw = mem_mib(gw_cid)
        baseline_nginx = mem_mib(nginx_cid)
        started_stream = time.time()
        conn, resp = owner_client.stream_open(
            f"/panel/api/backups/{LARGE_NAME}/download",
            cookie_header=slow_cookie,
            timeout=45,
        )
        require(
            resp.status == 200,
            f"slow large download failed status={resp.status}",
        )
        first_chunk = resp.read(4096)
        first_byte_elapsed = time.time() - started_stream
        require(
            first_chunk.startswith(b"age-encryption.org/v1"),
            "first streamed bytes are not age header",
        )
        require(
            first_byte_elapsed < 5.0,
            f"first stream bytes arrived too late: {first_byte_elapsed:.2f}s",
        )
        # Pause reading to exercise backpressure while sampling memory/cache.
        pause_started = time.time()
        time.sleep(1.5)
        mid_gw = mem_mib(gw_cid)
        mid_nginx = mem_mib(nginx_cid)
        temp_files = docker_exec(
            nginx_cid,
            [
                "sh",
                "-c",
                "find /var/cache/nginx -type f -size +1M 2>/dev/null | wc -l",
            ],
            timeout=30,
        ).strip()
        require(
            temp_files == "0",
            f"nginx wrote large proxy temp files during streaming: {temp_files}",
        )
        # Read a couple more small chunks while still throttled.
        received = len(first_chunk)
        for _ in range(3):
            time.sleep(0.25)
            piece = resp.read(8192)
            if not piece:
                break
            received += len(piece)
        require(
            received < large_info["size"] // 2,
            f"slow reader received too much too fast: {received}",
        )
        mid_elapsed = time.time() - started_stream
        gw_delta = max(mid_gw - baseline_gw, 0.0)
        nginx_delta = max(mid_nginx - baseline_nginx, 0.0)
        max_allowed_delta = 12.0
        require(
            gw_delta < max_allowed_delta and nginx_delta < max_allowed_delta,
            f"unbounded memory during streaming: gateway_delta={gw_delta:.1f}MiB "
            f"nginx_delta={nginx_delta:.1f}MiB",
        )
        # Disconnect mid-download; slot must release.
        try:
            resp.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        note(
            "streaming_slow_reader",
            f"file_size={large_info['size']} first_byte_elapsed={first_byte_elapsed:.2f}s "
            f"elapsed_at_mid={mid_elapsed:.2f}s received={received} "
            f"gateway_mem_baseline={baseline_gw:.1f}MiB delta={gw_delta:.1f}MiB "
            f"nginx_mem_baseline={baseline_nginx:.1f}MiB delta={nginx_delta:.1f}MiB "
            f"nginx_large_temp_files={temp_files} backpressure_bounded=true",
        )

        # Authorization #4: full large download after disconnect proves slot
        # was released and the stream decrypts correctly.
        gateway_authorize(owner_client, LARGE_NAME, passphrase1)
        large_full = None
        deadline = time.time() + 12
        while time.time() < deadline:
            large_full = gateway_download(owner_client, LARGE_NAME, timeout=120)
            if large_full.status == 429:
                time.sleep(0.5)
                continue
            break
        require(
            large_full is not None and large_full.status == 200,
            f"large download after cancel failed status={getattr(large_full, 'status', None)}",
        )
        verify_download_headers(large_full, LARGE_NAME)
        require(
            sha256_bytes(pyrage.decrypt(large_full.body, [identity1])) == large_sha,
            "large full download decrypt mismatch",
        )
        note(
            "streaming_slot_release_and_full_download",
            f"after_disconnect_download=200 size={len(large_full.body)} "
            "decrypt_sha_match=true concurrency_slot_released=true",
        )

        # --- gateway restart: state persists, sessions/tickets invalidated ---
        gateway_authorize(owner_client, main_backup, passphrase1)  # auth #5
        pre_restart_jar = owner_client.snapshot()
        pre_restart_ticket = pre_restart_jar["lumat_backup_download"]["value"]
        old_session_cookie = pre_restart_jar["lumat_backup_session"]["value"]
        panel_cookie_value = panel_cookie_header_from(pre_restart_jar)

        restart_proc = stack.compose("restart", "backup-gateway", timeout=120, record=True)
        require_rc(restart_proc, "docker compose restart backup-gateway")
        deadline = time.time() + 60
        healthy = False
        while time.time() < deadline:
            health_probe = docker_http(
                gw_name, "http://127.0.0.1:8000/health", timeout=5
            )
            if health_probe.status == 200:
                healthy = True
                break
            time.sleep(0.5)
        require(healthy, "gateway did not become ready after restart")
        gw_cid = stack.container_id("backup-gateway")
        gw_name = stack.container_name("backup-gateway")

        old_session_after = owner_client.request(
            "GET",
            "/panel/api/backups/status",
            raw_cookie=f"{panel_cookie_value}; lumat_backup_session={old_session_cookie}",
            update_jar=False,
        )
        require(
            old_session_after.status == 401,
            f"old gateway session survived restart: {old_session_after.status}",
        )
        # State persisted across restart; re-open session with same passphrase.
        owner_client.jar.pop("lumat_backup_session", None)
        gateway_open_session(owner_client, passphrase1)
        status_after_restart = gateway_status(owner_client)
        require(
            status_after_restart["key"]["fingerprint"] == fingerprint1
            and status_after_restart["key"]["version"] == 1,
            "gateway key metadata did not persist across restart",
        )
        require(
            any(
                item["filename"] == LEGACY_NAME
                and item["integrity"] == "historical_gzip_only"
                for item in status_after_restart["backups"]
            ),
            "legacy backup missing after gateway restart",
        )
        state_after_restart = json.loads(
            docker_exec(gw_cid, ["cat", "/state/gateway-state.json"], timeout=30)
        )
        require(
            state_after_restart.get("owner_username") == "owner"
            and state_after_restart.get("public_key") == public_key1
            and state_after_restart.get("key_version") == 1,
            "gateway state file did not persist owner/key metadata",
        )
        # Old ticket issued before restart is invalid even with a fresh session.
        new_session_cookie = owner_client.jar["lumat_backup_session"]["value"]
        old_ticket_attempt = owner_client.request(
            "GET",
            f"/panel/api/backups/{main_backup}/download",
            raw_cookie=(
                f"{panel_cookie_header_from(owner_client.jar)}; "
                f"lumat_backup_session={new_session_cookie}; "
                f"lumat_backup_download={pre_restart_ticket}"
            ),
            update_jar=False,
        )
        require(
            old_ticket_attempt.status == 401,
            f"old ticket survived restart: {old_ticket_attempt.status}",
        )
        # 6th authorization for owner must be rate limited (quota persisted).
        rate_limited = gateway_authorize(
            owner_client, main_backup, passphrase1, expect=None
        )
        require(
            rate_limited.status == 429
            and "rate limit" in rate_limited.json().get("detail", "").lower(),
            f"6th authorization expected 429 rate limit got {rate_limited.status} "
            f"{scrub(rate_limited.text)[:120]}",
        )
        note(
            "gateway_restart_persistence_and_limits",
            "owner/key_state_persisted=true old_session=401 old_ticket=401 "
            "reopened_with_same_passphrase=204 6th_authorization=429:rate_limit "
            "hourly_limit_persisted_across_restart=true",
        )

        # --- transfer-owner: API CLI + gateway CLI --------------------------
        transfer_proc = stack.compose(
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "app.panel.provision_backup_owner",
            "owner2",
            timeout=60,
            record=True,
        )
        require_rc(transfer_proc, "provision backup owner owner2")
        old_owner_me = panel_me(owner_client)
        require(
            old_owner_me.get("backup_owner") is False,
            "old owner kept backup_owner after API transfer",
        )
        owner2_client = PanelClient(stack.https_port)
        panel_login(owner2_client, "owner2", owner2_password)
        owner2_me = panel_me(owner2_client)
        require(owner2_me.get("backup_owner") is True, "owner2 not backup owner")

        gw_transfer = stack.compose(
            "exec",
            "-T",
            "backup-gateway",
            "python",
            "-m",
            "app.backup_gateway.cli",
            "transfer-owner",
            "--username",
            "owner2",
            timeout=60,
            input_bytes=(passphrase2 + "\n").encode("utf-8"),
            record=True,
        )
        require_rc(gw_transfer, "gateway CLI transfer-owner")
        old_owner_gateway = owner_client.request(
            "POST",
            "/panel/api/backups/session",
            json_body={"passphrase": passphrase2},
        )
        require(
            old_owner_gateway.status == 401,
            f"old owner panel session reached gateway after transfer: {old_owner_gateway.status}",
        )
        old_pass_attempt = owner2_client.request(
            "POST",
            "/panel/api/backups/session",
            json_body={"passphrase": passphrase1},
        )
        require(
            old_pass_attempt.status == 401,
            f"old gateway passphrase accepted after transfer: {old_pass_attempt.status}",
        )
        gateway_open_session(owner2_client, passphrase2)
        status_transfer = gateway_status(owner2_client)
        require(
            status_transfer["key"]["configured"] is False
            and status_transfer["key"]["version"] == 0,
            "transfer-owner did not reset authorized key",
        )
        require(
            any(
                item["filename"] == LEGACY_NAME
                and item["integrity"] == "historical_gzip_only"
                for item in status_transfer["backups"]
            ),
            "legacy backup missing after owner transfer",
        )
        registered2 = owner2_client.request(
            "POST",
            "/panel/api/backups/key",
            json_body={
                "passphrase": passphrase2,
                "public_key": public_key2,
                "confirm_custody": True,
            },
        )
        require(
            registered2.status == 200,
            f"owner2 key registration failed status={registered2.status}",
        )
        reg2 = registered2.json()
        require(
            reg2.get("fingerprint") == fingerprint2
            and reg2.get("version") == 1,
            "owner2 key registration metadata mismatch",
        )
        state_final = json.loads(
            docker_exec(gw_cid, ["cat", "/state/gateway-state.json"], timeout=30)
        )
        require(
            state_final.get("owner_username") == "owner2"
            and state_final.get("public_key") == public_key2
            and state_final.get("key_version") == 1
            and state_final.get("auth_generation", 0) >= 1
            and state_final.get("passphrase_hash", "").startswith("$2"),
            "gateway state after transfer/key2 mismatch",
        )
        state_final_text = json.dumps(state_final)
        require(
            passphrase1 not in state_final_text
            and passphrase2 not in state_final_text
            and secret1 not in state_final_text
            and secret2 not in state_final_text,
            "gateway state leaked passphrase or private key",
        )
        note(
            "transfer_owner",
            "api CLI owner2 backup_owner=true old_owner=false; gateway CLI "
            "transfer-owner; old_passphrase=401 old_owner_panel=401 "
            "old_key_reset=true key2_registered_version=1 state_owner=owner2",
        )

        # --- one concurrent download + 429 second, then release ------------
        gateway_authorize(owner2_client, LARGE_NAME, passphrase2)  # owner2 auth #1
        ticket_a = owner2_client.jar["lumat_backup_download"]["value"]
        cookie_a = (
            f"{panel_cookie_header_from(owner2_client.jar)}; "
            f"lumat_backup_session={owner2_client.jar['lumat_backup_session']['value']}; "
            f"lumat_backup_download={ticket_a}"
        )
        conn_a, resp_a = owner2_client.stream_open(
            f"/panel/api/backups/{LARGE_NAME}/download",
            cookie_header=cookie_a,
            timeout=45,
        )
        require(resp_a.status == 200, f"first concurrent download failed: {resp_a.status}")
        first_a = resp_a.read(4096)
        require(
            first_a.startswith(b"age-encryption.org/v1"),
            "first concurrent download did not stream age bytes",
        )
        gateway_authorize(owner2_client, LARGE_NAME, passphrase2)  # owner2 auth #2
        ticket_b = owner2_client.jar["lumat_backup_download"]["value"]
        second_cookie = (
            f"{panel_cookie_header_from(owner2_client.jar)}; "
            f"lumat_backup_session={owner2_client.jar['lumat_backup_session']['value']}; "
            f"lumat_backup_download={ticket_b}"
        )
        second_attempt = owner2_client.request(
            "GET",
            f"/panel/api/backups/{LARGE_NAME}/download",
            raw_cookie=second_cookie,
            update_jar=False,
        )
        require(
            second_attempt.status == 429
            and "in progress" in second_attempt.json().get("detail", "").lower(),
            f"second concurrent download expected 429 in progress got {second_attempt.status}",
        )
        # Close A; B ticket was not consumed by the 429 and now succeeds.
        try:
            resp_a.close()
        except Exception:
            pass
        try:
            conn_a.close()
        except Exception:
            pass
        time.sleep(0.7)
        full_b = None
        deadline = time.time() + 15
        while time.time() < deadline:
            full_b = owner2_client.request(
                "GET",
                f"/panel/api/backups/{LARGE_NAME}/download",
                raw_cookie=second_cookie,
                update_jar=False,
                timeout=120,
            )
            if full_b.status == 429:
                time.sleep(0.5)
                continue
            break
        require(
            full_b is not None and full_b.status == 200,
            f"second download after first cancellation failed status={getattr(full_b, 'status', None)}",
        )
        require(
            sha256_bytes(pyrage.decrypt(full_b.body, [identity2])) == large_sha,
            "second download decrypt mismatch with rotated key",
        )
        note(
            "concurrency_limit_and_slot_release",
            "concurrent_second_download=429:download already in progress "
            "ticket_not_consumed=true after_disconnect_second_download=200 "
            "decrypt_with_key2=true",
        )

        # --- bad manifest / missing volume degrade safely -------------------
        manifest_original = docker_exec(
            gw_cid, ["cat", "/backups/backups-manifest.json"], timeout=30
        ).encode("utf-8")
        corrupt_script = (
            "import pathlib; p=pathlib.Path('/backups/backups-manifest.json'); "
            "p.write_text('{not-json', encoding='utf-8')"
        )
        require_rc(
            helper_python(corrupt_script, mounts=[(backups_vol, "/backups", "rw")]),
            "corrupt manifest",
        )
        bad_status = gateway_status(owner2_client)
        require(
            bad_status["system_state"] == "unavailable",
            f"bad manifest did not degrade to unavailable: {bad_status['system_state']}",
        )
        bad_legacy = {
            item["filename"]: item for item in bad_status.get("backups", [])
        }
        require(
            bad_legacy.get(LEGACY_NAME, {}).get("integrity") == "historical_gzip_only",
            "bad manifest did not list historical legacy backup safely",
        )
        import base64 as _b64

        # Restore the original manifest bytes in a root helper (no stdin).
        encoded = _b64.b64encode(manifest_original).decode("ascii")
        restore_proc = helper_python(
            "import pathlib, base64; "
            f"pathlib.Path('/backups/backups-manifest.json').write_bytes(base64.b64decode({encoded!r}))",
            mounts=[(backups_vol, "/backups", "rw")],
        )
        require_rc(restore_proc, "restore manifest")
        require(
            gateway_status(owner2_client)["system_state"] == "healthy",
            "status not healthy after restoring manifest",
        )
        note(
            "bad_manifest_degrade",
            "system_state=unavailable legacy=historical_gzip_only no_500=true "
            "restored_status=healthy",
        )

        # Missing volume: separate one-off gateway on the compose network with
        # same state volume, no backups mount, no persisted state mutation.
        alt_missing = f"{stack.project}-alt-missing"
        alt_args = [
            "--network",
            f"{stack.project}_default",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--security-opt",
            "no-new-privileges:true",
            "--cap-drop",
            "ALL",
            "--user",
            "10001:10001",
            "-e",
            "BACKUP_GATEWAY_STATE_DIR=/state",
            "-e",
            "BACKUP_GATEWAY_BACKUPS_DIR=/missing-backups",
            "-e",
            "BACKUP_GATEWAY_AUDIT_URL=http://api:8000/panel/api/internal/audit",
            "-e",
            "BACKUP_GATEWAY_PANEL_ACCESS_URL=http://api:8000/panel/api/internal/backup-access",
            "-e",
            "BACKUP_GATEWAY_AUDIT_TOKEN",
            "-e",
            "BACKUP_GATEWAY_COOKIE_SECURE=true",
            "-v",
            f"{state_vol}:/state:ro",
            stack.gw_image,
        ]
        alt_env = build_isolated_env(
            os.environ, {"BACKUP_GATEWAY_AUDIT_TOKEN": stack.audit_token}
        )
        proc = run_cmd(
            ["docker", "run", "-d", "--name", alt_missing, *alt_args],
            timeout=120,
            env=alt_env,
        )
        require_rc(proc, "start missing-volume alt gateway")
        stack.alt_containers.append(alt_missing)
        deadline = time.time() + 20
        ready = False
        while time.time() < deadline:
            probe = docker_http(
                gw_name, f"http://{alt_missing}:8000/health", timeout=5
            )
            if probe.status == 200:
                ready = True
                break
            time.sleep(0.3)
        require(ready, "missing-volume alt gateway did not start")
        owner2_panel_cookie = panel_cookie_header_from(owner2_client.jar)
        alt_login = docker_http(
            gw_name,
            f"http://{alt_missing}:8000/panel/api/backups/session",
            method="POST",
            headers={"Cookie": owner2_panel_cookie},
            json_body={"passphrase": passphrase2},
        )
        require(
            alt_login.status == 204,
            f"missing-volume alt session failed status={alt_login.status}",
        )
        alt_session = alt_login.cookie("lumat_backup_session")
        require(alt_session is not None, "missing-volume alt session cookie missing")
        alt_status_resp = docker_http(
            gw_name,
            f"http://{alt_missing}:8000/panel/api/backups/status",
            headers={
                "Cookie": f"{owner2_panel_cookie}; lumat_backup_session={alt_session}"
            },
        )
        require(
            alt_status_resp.status == 200,
            f"missing-volume status failed status={alt_status_resp.status}",
        )
        alt_status = alt_status_resp.json()
        require(
            alt_status["system_state"] == "unavailable"
            and alt_status["storage"]["available_backups"] == 0
            and alt_status["backups"] == [],
            f"missing volume degraded payload unexpected: {alt_status.get('system_state')}",
        )
        note(
            "missing_volume_degrade",
            "alt_gateway_no_backups_mount status=200 system_state=unavailable "
            "available_backups=0 no_500=true",
        )

        # Audit unavailable: panel auth works, audit sink path rejects (404).
        alt_audit = f"{stack.project}-alt-audit"
        alt_audit_args = [
            "--network",
            f"{stack.project}_default",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--security-opt",
            "no-new-privileges:true",
            "--cap-drop",
            "ALL",
            "--user",
            "10001:10001",
            "-e",
            "BACKUP_GATEWAY_STATE_DIR=/state",
            "-e",
            "BACKUP_GATEWAY_BACKUPS_DIR=/backups",
            "-e",
            "BACKUP_GATEWAY_AUDIT_URL=http://api:8000/panel/api/internal/audit-unavailable",
            "-e",
            "BACKUP_GATEWAY_PANEL_ACCESS_URL=http://api:8000/panel/api/internal/backup-access",
            "-e",
            "BACKUP_GATEWAY_AUDIT_TOKEN",
            "-e",
            "BACKUP_GATEWAY_COOKIE_SECURE=true",
            "-v",
            f"{state_vol}:/state:ro",
            "-v",
            f"{backups_vol}:/backups:ro",
            stack.gw_image,
        ]
        proc = run_cmd(
            ["docker", "run", "-d", "--name", alt_audit, *alt_audit_args],
            timeout=120,
            env=alt_env,
        )
        require_rc(proc, "start audit-unavailable alt gateway")
        stack.alt_containers.append(alt_audit)
        deadline = time.time() + 20
        ready = False
        while time.time() < deadline:
            probe = docker_http(
                gw_name, f"http://{alt_audit}:8000/health", timeout=5
            )
            if probe.status == 200:
                ready = True
                break
            time.sleep(0.3)
        require(ready, "audit-unavailable alt gateway did not start")
        alt_audit_login = docker_http(
            gw_name,
            f"http://{alt_audit}:8000/panel/api/backups/session",
            method="POST",
            headers={"Cookie": owner2_panel_cookie},
            json_body={"passphrase": passphrase2},
        )
        require(
            alt_audit_login.status == 503
            and "audit" in alt_audit_login.json().get("detail", "").lower(),
            f"audit-unavailable session expected 503 got {alt_audit_login.status} "
            f"{scrub(alt_audit_login.text)[:120]}",
        )
        require(
            "lumat_backup_session" not in alt_audit_login.headers.get("set-cookie", ""),
            "audit-unavailable session issued cookie",
        )
        note(
            "audit_unavailable_fail_closed",
            "panel_access_ok audit_sink_404 -> session=503:audit unavailable "
            "no_session_cookie=true",
        )

        # --- API unavailable fails closed, then recovers --------------------
        stop_proc = stack.compose("stop", "api", timeout=60, record=True)
        require_rc(stop_proc, "docker compose stop api")
        api_down = owner2_client.request("GET", "/panel/api/backups/status", timeout=30)
        require(
            api_down.status == 503,
            f"gateway did not fail closed with api down: {api_down.status}",
        )
        api_down_login = owner2_client.request(
            "POST",
            "/panel/api/backups/session",
            json_body={"passphrase": passphrase2},
            timeout=30,
        )
        require(
            api_down_login.status == 503,
            f"gateway session did not fail closed with api down: {api_down_login.status}",
        )
        require(
            "lumat_backup_session" not in api_down_login.headers.get("set-cookie", ""),
            "session issued while API unavailable",
        )
        start_proc = stack.compose("start", "api", timeout=60, record=True)
        require_rc(start_proc, "docker compose start api")
        stack.wait_service_healthy("api", timeout=180)
        recovered = gateway_status(owner2_client)
        require(
            recovered["key"]["fingerprint"] == fingerprint2,
            "gateway did not recover after API restart",
        )
        note(
            "api_unavailable_fail_closed",
            f"api_stopped status={api_down.status} session={api_down_login.status} "
            "no_metadata_or_cookie=true api_restarted status_recovers=200",
        )

        # --- audit rows + secret hygiene ------------------------------------
        required_actions = {
            "owner.provisioned",
            "auth.login",
            "auth.logout",
            "backup.session_opened",
            "backup.session_failed",
            "backup.key_failed",
            "backup.key_registered",
            "backup.download_requested",
            "backup.download_authorized",
            "backup.download_started",
            "backup.download_completed",
            "backup.download_interrupted",
            "backup.download_failed",
            "backup.download_authorize_failed",
        }
        rows: list[dict[str, Any]] = []
        deadline = time.time() + 12
        while time.time() < deadline:
            rows = fetch_audit_rows(db_cid)
            actions_now = {str(r["action"]) for r in rows}
            if required_actions.issubset(actions_now):
                break
            time.sleep(0.5)
        actions = {str(r["action"]) for r in rows}
        missing_actions = sorted(required_actions - actions)
        require(not missing_actions, f"missing audit actions: {missing_actions}")
        backup_rows = [r for r in rows if r.get("entity") == "backup"]
        for row in rows:
            require(
                isinstance(row.get("actor"), str) and row["actor"].strip(),
                f"audit row {row.get('id')} missing actor",
            )
            require(
                isinstance(row.get("created_at"), str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", row["created_at"]),
                f"audit row {row.get('id')} has invalid timestamp",
            )
        provision_rows = [r for r in rows if r.get("action") == "owner.provisioned"]
        new_owners = [r.get("after", {}).get("new_owner") for r in provision_rows]
        require(
            new_owners == ["owner", "owner2"]
            and all(r.get("actor") == "system" for r in provision_rows),
            f"owner.provisioned audit rows unexpected: {new_owners}",
        )
        result_values = {
            str((r.get("after") or {}).get("result"))
            for r in backup_rows
            if isinstance(r.get("after"), dict)
        }
        for expected_result in (
            "invalid_credentials",
            "unavailable:missing",
            "invalid_ticket",
            "download_in_progress",
            "interrupted",
            "completed",
        ):
            require(
                expected_result in result_values,
                f"audit missing result {expected_result}",
            )
        filenames_expected = {LEGACY_NAME, main_backup, LARGE_NAME}
        backup_entity_ids = {
            r.get("entity_id") for r in backup_rows if r.get("entity_id")
        }
        require(
            main_backup in backup_entity_ids and LARGE_NAME in backup_entity_ids,
            "audit rows missing backup entity_id",
        )
        rendered_audit = json.dumps(rows, ensure_ascii=False)
        for secret in _SECRETS:
            require(
                secret not in rendered_audit,
                "secret material leaked into audit_log",
            )
        for forbidden in (
            "/backups",
            "/state",
            "/var/lib/docker",
            str(temp_root),
            "AGE-SECRET-KEY",
            "lumat_backup_download=",
        ):
            require(
                forbidden not in rendered_audit,
                f"forbidden path/secret marker in audit_log: {forbidden[:30]}",
            )
        note(
            "audit_rows_verified",
            f"total_rows={len(rows)} backup_rows={len(backup_rows)} "
            f"actions={','.join(sorted(actions))} actors_ok=true timestamps=ISO_Z "
            "owner_provisioned_actor=system secrets_paths_tickets_absent=true",
        )

        # Panel owner flags in DB after transfer.
        flags = docker_exec(
            db_cid,
            [
                "psql",
                "-U",
                "lumat",
                "-d",
                "lumat",
                "-X",
                "-A",
                "-t",
                "-F",
                ":",
                "-c",
                "SELECT username, backup_owner FROM users ORDER BY username",
            ],
            timeout=30,
        )
        flag_map = dict(line.split(":", 1) for line in flags.strip().splitlines() if ":" in line)
        require(
            flag_map.get("owner2") == "t"
            and flag_map.get("owner") == "f"
            and flag_map.get("common") == "f"
            and flag_map.get("admin") == "f",
            f"backup_owner DB flags unexpected: {flag_map}",
        )
        note(
            "owner_capability_db",
            "users backup_owner: owner2=true owner=false common=false admin=false",
        )

        # Container logs and host temp must not hold synthetic secrets.
        combined_logs = ""
        for service in ("api", "backup-gateway", "nginx", "db"):
            cid = stack.container_id(service)
            proc = run_cmd(["docker", "logs", cid], timeout=60)
            combined_logs += proc.stdout.decode("utf-8", errors="replace")
            combined_logs += proc.stderr.decode("utf-8", errors="replace")
        leaked = [
            index
            for index, secret in enumerate(_SECRETS)
            if secret in combined_logs
        ]
        require(not leaked, f"synthetic secret leaked into container logs ({len(leaked)})")
        require(
            str(temp_root) not in combined_logs,
            "temp path leaked into container logs",
        )
        note(
            "log_secret_hygiene",
            f"checked_secrets={len(_SECRETS)} leaked_in_container_logs=0",
        )

        # Nginx TLS redirect check on the isolated high HTTP port.
        plain = http.client.HTTPConnection("127.0.0.1", stack.http_port, timeout=15)
        try:
            plain.request("GET", "/panel/api/backups/status", headers={"Host": "panel.lumat.cl"})
            plain_resp = plain.getresponse()
            plain_resp.read()
            require(
                plain_resp.status == 301,
                f"nginx HTTP expected 301 redirect got {plain_resp.status}",
            )
            location = plain_resp.getheader("Location", "")
            require(
                location.startswith("https://panel.lumat.cl/"),
                f"nginx redirect Location unexpected: {location[:80]}",
            )
        finally:
            plain.close()
        nginx_test_proc = run_cmd(
            ["docker", "exec", nginx_cid, "nginx", "-t"], timeout=30
        )
        nginx_test_text = (
            nginx_test_proc.stdout.decode("utf-8", errors="replace")
            + nginx_test_proc.stderr.decode("utf-8", errors="replace")
        )
        require(
            nginx_test_proc.returncode == 0
            and "successful" in nginx_test_text.lower(),
            "nginx -t failed",
        )
        note(
            "nginx_tls",
            "self_signed_cert_loaded=true https_proxy=ok http_redirect=301 nginx_config_test=ok",
        )

        note(
            "summary",
            f"duration={round(time.time() - began, 1)}s project={stack.project} "
            "containers=4(api,backup-gateway,db,nginx) all_checks_passed=true",
        )

    except VerificationError as exc:
        exit_code = 1
        failure_message = scrub(str(exc))
    except Exception as exc:  # noqa: BLE001
        exit_code = 1
        failure_message = f"{type(exc).__name__}: {scrub(exc)}"
    finally:
        # Remove only this run's alt containers, compose project resources,
        # unique images and host temp files. Never prune globally.
        for alt_name in stack.alt_containers:
            try:
                run_cmd(["docker", "rm", "-f", alt_name], timeout=60)
            except Exception:
                cleanup_issues.append(f"alt container remove failed: {alt_name}")
        isolation_confirmed = (
            stack.volume_isolation_confirmed
            and volumes_are_project_isolated(
                stack.project, stack.volume_names.values()
            )
        )
        if stack.override_path.exists():
            try:
                proc = stack.compose(
                    *compose_down_args(isolation_confirmed), timeout=180
                )
                if proc.returncode != 0:
                    cleanup_issues.append(
                        f"compose down rc={proc.returncode}"
                    )
            except Exception as exc:
                cleanup_issues.append(f"compose down failed: {type(exc).__name__}")
        # Ensure any known project volumes left behind are removed only when
        # their names are scoped to our unique project.
        for volume_name in removable_volume_names(
            stack.project, stack.volume_names.values()
        ):
            inspect_proc = run_cmd(
                ["docker", "volume", "inspect", volume_name], timeout=30
            )
            if inspect_proc.returncode == 0:
                rm_proc = run_cmd(
                    ["docker", "volume", "rm", volume_name], timeout=60
                )
                if rm_proc.returncode != 0:
                    cleanup_issues.append(f"volume remove failed: {volume_name}")
        for image_tag in stack.image_tags:
            inspect_proc = run_cmd(
                ["docker", "image", "inspect", image_tag], timeout=30
            )
            if inspect_proc.returncode == 0:
                rm_proc = run_cmd(
                    ["docker", "image", "rm", image_tag], timeout=120
                )
                if rm_proc.returncode != 0:
                    cleanup_issues.append(f"image remove failed: {image_tag}")
        # Verify no containers/volumes/networks from our project remain.
        try:
            ps_proc = run_cmd(
                ["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=30
            )
            names = ps_proc.stdout.decode("utf-8", errors="replace").splitlines()
            leftovers = [n for n in names if stack.project in n]
            if leftovers:
                cleanup_issues.append(f"leftover containers: {leftovers}")
            vol_proc = run_cmd(
                ["docker", "volume", "ls", "-q"], timeout=30
            )
            volumes = vol_proc.stdout.decode("utf-8", errors="replace").splitlines()
            vol_left = [v for v in volumes if v.startswith(stack.project)]
            if vol_left:
                cleanup_issues.append(f"leftover volumes: {vol_left}")
            net_proc = run_cmd(
                ["docker", "network", "ls", "--format", "{{.Name}}"], timeout=30
            )
            networks = net_proc.stdout.decode("utf-8", errors="replace").splitlines()
            net_left = [n for n in networks if n.startswith(stack.project)]
            if net_left:
                cleanup_issues.append(f"leftover networks: {net_left}")
        except Exception as exc:
            cleanup_issues.append(f"leftover inspection failed: {type(exc).__name__}")

        temp_removed = False
        try:
            shutil.rmtree(temp_root)
            temp_removed = not temp_root.exists()
        except OSError:
            temp_removed = False
        if not temp_removed:
            cleanup_issues.append("temp directory not removed")
        private_key_files = list(temp_root.rglob("*")) if temp_root.exists() else []
        cleanup_line = (
            f"alt_containers_removed={len(stack.alt_containers)} "
            f"images_removed={len(stack.image_tags)} "
            f"temp_removed={str(temp_removed).lower()} "
            f"temp_files_remaining={len(private_key_files)} "
            f"cleanup_issues={len(cleanup_issues)}"
        )
        note("cleanup", cleanup_line)
        if cleanup_issues:
            print(f"[CLEANUP] {'; '.join(scrub(i) for i in cleanup_issues)}", file=sys.stderr, flush=True)
            if failure_message is None:
                exit_code = 1
                failure_message = "cleanup issues: " + "; ".join(cleanup_issues)

    if COMMANDS:
        # Commands are printed only at the end, scrubbed of any secret material.
        print("[COMMANDS]")
        for command in COMMANDS:
            print(f"  $ {scrub(command)}")
    if failure_message is not None:
        print(f"[FAIL] {failure_message}", file=sys.stderr, flush=True)
        return exit_code or 1
    if exit_code != 0:
        return exit_code
    print("[OK] F2 S19 container integration verification complete", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
