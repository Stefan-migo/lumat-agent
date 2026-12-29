"""Unit tests for the isolation helpers in scripts/verify_f2_containers.py.

These tests never execute the script's main() and never touch docker or a
database; they import the module and exercise the pure helpers that decide
which host environment variables reach subprocesses and whether compose
volumes are safe to remove.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_f2_containers.py"


def _load_script_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "verify_f2_containers_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify = _load_script_module()


def test_build_isolated_env_drops_host_secrets_and_keeps_docker_allowlist() -> None:
    host_env = {
        "PATH": "/usr/local/bin:/usr/bin",
        "HOME": "/home/tester",
        "USER": "tester",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "DOCKER_CONFIG": "/tmp/docker-config",
        "DOCKER_CONTEXT": "default",
        "DOCKER_BUILDKIT": "1",
        "COMPOSE_DOCKER_CLI_BUILD": "1",
        "TMPDIR": "/tmp",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        # Host values that look like real credentials or production paths.
        "META_ACCESS_TOKEN": "EAAB-real-looking-host-token",
        "DEEPSEEK_API_KEY": "sk-real-looking-host-key",
        "SMTP_PASSWORD": "real-looking-smtp-password",
        "LUMAT_BACKUPS_DIR": "/srv/lumat/backups",
        "PANEL_ADMIN_PASSWORD": "real-looking-panel-password",
        "POSTGRES_PASSWORD": "real-looking-postgres-password",
        # Unrelated host state must not leak either.
        "UNRELATED_HOST_VAR": "should-not-pass-through",
        "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
    }
    overrides = {
        "POSTGRES_PASSWORD": "synthetic-postgres-password",
        "META_ACCESS_TOKEN": "synthetic-meta-token",
        "GIT_SHA": "f2containers",
    }

    result = verify.build_isolated_env(host_env, overrides)

    assert result == {
        "PATH": "/usr/local/bin:/usr/bin",
        "HOME": "/home/tester",
        "USER": "tester",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "DOCKER_CONFIG": "/tmp/docker-config",
        "DOCKER_CONTEXT": "default",
        "DOCKER_BUILDKIT": "1",
        "COMPOSE_DOCKER_CLI_BUILD": "1",
        "TMPDIR": "/tmp",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "POSTGRES_PASSWORD": "synthetic-postgres-password",
        "META_ACCESS_TOKEN": "synthetic-meta-token",
        "GIT_SHA": "f2containers",
    }
    for secret_key in (
        "DEEPSEEK_API_KEY",
        "SMTP_PASSWORD",
        "LUMAT_BACKUPS_DIR",
        "PANEL_ADMIN_PASSWORD",
        "UNRELATED_HOST_VAR",
        "SSH_AUTH_SOCK",
    ):
        assert secret_key not in result
    assert host_env["POSTGRES_PASSWORD"] == "real-looking-postgres-password"


def test_build_isolated_env_omits_absent_allowlisted_vars() -> None:
    result = verify.build_isolated_env(
        {"PATH": "/usr/bin", "DEEPSEEK_API_KEY": "sk-real"},
        {"APP_SECRET": "synthetic"},
    )

    assert result == {"PATH": "/usr/bin", "APP_SECRET": "synthetic"}


def test_volumes_are_project_isolated_rejects_empty_and_foreign_names() -> None:
    project = "lumatf2c-1234-abcd"

    assert verify.volumes_are_project_isolated(project, []) is False
    assert verify.volumes_are_project_isolated(project, iter([])) is False
    assert verify.volumes_are_project_isolated(project, ["lumat_backups"]) is False
    assert (
        verify.volumes_are_project_isolated(project, ["other_backups"])
        is False
    )
    assert (
        verify.volumes_are_project_isolated(
            project, [f"{project}_backups", "lumat_backups"]
        )
        is False
    )
    assert (
        verify.volumes_are_project_isolated(
            project, [f"{project}_backups", "lumatf2c-other_backups"]
        )
        is False
    )


def test_volumes_are_project_isolated_accepts_only_all_prefixed_names() -> None:
    project = "lumatf2c-1234-abcd"
    names = [
        f"{project}_backups",
        f"{project}_backup-gateway-state",
        f"{project}_db",
    ]

    assert verify.volumes_are_project_isolated(project, names) is True
    assert verify.volumes_are_project_isolated(project, iter(names)) is True


def test_compose_down_args_only_uses_volume_flag_when_isolation_confirmed() -> None:
    assert verify.compose_down_args(False) == ["down", "--remove-orphans"]
    assert verify.compose_down_args(True) == ["down", "-v", "--remove-orphans"]


def test_removable_volume_names_never_returns_names_outside_project() -> None:
    project = "lumatf2c-1234-abcd"
    names = [
        f"{project}_backups",
        "lumat_backups",
        "other_backups",
        f"prefix-{project}_backups",
        f"{project}_backup-gateway-state",
    ]

    assert verify.removable_volume_names(project, names) == [
        f"{project}_backups",
        f"{project}_backup-gateway-state",
    ]
    assert verify.removable_volume_names(project, []) == []


def test_build_isolated_env_keeps_docker_tls_and_api_version_but_drops_secrets() -> None:
    host_env = {
        "PATH": "/usr/bin",
        "DOCKER_HOST": "tcp://docker.example:2376",
        "DOCKER_TLS_VERIFY": "1",
        "DOCKER_CERT_PATH": "/home/tester/.docker/certs",
        "DOCKER_API_VERSION": "1.44",
        "DEEPSEEK_API_KEY": "sk-real-looking-host-key",
        "SMTP_PASS": "real-looking-smtp-password",
        "OPENROUTER_API_KEY": "sk-or-real-looking",
    }

    result = verify.build_isolated_env(host_env, {})

    assert result == {
        "PATH": "/usr/bin",
        "DOCKER_HOST": "tcp://docker.example:2376",
        "DOCKER_TLS_VERIFY": "1",
        "DOCKER_CERT_PATH": "/home/tester/.docker/certs",
        "DOCKER_API_VERSION": "1.44",
    }
    for secret_key in ("DEEPSEEK_API_KEY", "SMTP_PASS", "OPENROUTER_API_KEY"):
        assert secret_key not in result


def test_stack_isolated_env_drops_host_secrets_and_uses_empty_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_secret = "sk-fake-host-secret-value"
    monkeypatch.setenv("DEEPSEEK_API_KEY", host_secret)
    monkeypatch.setenv("SMTP_PASS", "fake-smtp-pass")
    monkeypatch.setenv("OPENROUTER_API_KEY", host_secret)

    stack = verify.Stack("x", tmp_path)

    assert "DEEPSEEK_API_KEY" not in stack.env
    assert "SMTP_PASS" not in stack.env
    assert "OPENROUTER_API_KEY" not in stack.env
    assert host_secret not in stack.env.values()
    assert all(host_secret not in value for value in stack.env.values())

    assert "--env-file" in stack.compose_args
    index = stack.compose_args.index("--env-file")
    env_file = Path(stack.compose_args[index + 1])
    assert env_file.is_absolute()
    assert env_file.resolve().is_relative_to(tmp_path.resolve())
    assert env_file.is_file()
    assert env_file.read_text(encoding="utf-8") == ""


def test_load_config_rejects_global_volume_and_keeps_volume_flag_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = verify.Stack("x", tmp_path)
    config = {"volumes": {"backups": {"name": "lumat_backups"}}, "services": {}}
    proc = subprocess.CompletedProcess(
        args=["docker", "compose", "config"],
        returncode=0,
        stdout=json.dumps(config).encode("utf-8"),
        stderr=b"",
    )
    monkeypatch.setattr(stack, "compose", lambda *args, **kwargs: proc)

    with pytest.raises(verify.VerificationError):
        stack.load_config()

    assert stack.volume_isolation_confirmed is False
    assert (
        verify.volumes_are_project_isolated(stack.project, ["lumat_backups"])
        is False
    )
    down_args = verify.compose_down_args(stack.volume_isolation_confirmed)
    assert "-v" not in down_args
    assert down_args == ["down", "--remove-orphans"]
