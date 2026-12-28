"""S4 resilience regressions: edge startup independence and transient cache recovery."""

from __future__ import annotations

import errno
from pathlib import Path

import yaml

from app.backup_gateway import manifest as manifest_module
from app.backup_gateway.keys import fingerprint_for
from app.backup_gateway.manifest import BackupStore

from unit.test_backup_gateway_support import (
    identity_and_recipient,
    make_backup_file,
    ok_attempt,
    ok_restore,
    ts,
    write_manifest,
)


class _ComposeLoader(yaml.SafeLoader):
    pass


def _construct_tagged(loader, node):
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _construct_tagged)


def test_prod_edge_starts_when_backup_gateway_is_unhealthy():
    root = Path(__file__).resolve().parents[2]
    compose = yaml.load(
        (root / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8"),
        Loader=_ComposeLoader,
    )
    assert set(compose["services"]["nginx"]["depends_on"]) == {"api"}

    snippet = (
        root / "infra" / "nginx" / "snippets" / "backup-gateway-pass.conf"
    ).read_text(encoding="utf-8")
    assert "resolver 127.0.0.11" in snippet
    assert "set $backup_gateway_upstream http://backup-gateway:8000;" in snippet
    assert "proxy_pass $backup_gateway_upstream;" in snippet
    assert "proxy_pass http://backup-gateway" not in snippet


def test_transient_inspection_failure_is_not_cached_after_recovery(
    tmp_path, monkeypatch
):
    backups = tmp_path / "backups"
    backups.mkdir()
    entry = make_backup_file(backups)
    write_manifest(
        backups,
        [entry],
        last_attempt=ok_attempt(entry["filename"], entry["created_at"]),
        last_restore_test=ok_restore(entry["filename"]),
    )
    _identity, recipient = identity_and_recipient()
    key = {
        "configured": True,
        "public_key": recipient,
        "fingerprint": fingerprint_for(recipient),
        "registered_at": "2026-11-27T03:30:00Z",
        "version": 1,
    }
    real_open = manifest_module.open_backup_file
    failures = {"left": 1}

    def flaky_open(*args, **kwargs):
        if failures["left"]:
            failures["left"] -= 1
            raise OSError(errno.EMFILE, "too many open files")
        return real_open(*args, **kwargs)

    monkeypatch.setattr(manifest_module, "open_backup_file", flaky_open)
    store = BackupStore(backups)
    now = ts("2026-11-27T04:00:00Z")

    degraded = store.status_payload(key, now=now)
    assert degraded["system_state"] == "unavailable"

    recovered = store.status_payload(key, now=now)
    assert recovered["system_state"] == "healthy"
    assert recovered["backups"][0]["integrity"] == "verified"
