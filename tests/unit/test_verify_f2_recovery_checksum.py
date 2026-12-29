"""verify_f2_recovery.py fails closed when the official age checksum cannot be verified."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location(
        "verify_f2_recovery", REPO_ROOT / "scripts" / "verify_f2_recovery.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _OneShotResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n: int = -1) -> bytes:
        data, self._data = self._data, b""
        return data


@pytest.mark.parametrize("digest", [None, "0" * 64])
def test_install_age_cli_requires_verifiable_matching_checksum(
    tmp_path, monkeypatch, digest
):
    module = _load()
    monkeypatch.setattr(module, "_age_platform", lambda: ("linux", "amd64"))
    monkeypatch.setattr(module, "_github_release_digest", lambda *args: digest)
    monkeypatch.setattr(module, "_checksums_txt_digest", lambda *args: None)
    monkeypatch.setattr(module, "KNOWN_AGE_DIGESTS", {})
    monkeypatch.setattr(
        module.urllib.request,
        "urlopen",
        lambda *args, **kwargs: _OneShotResponse(b"probe-tarball-bytes"),
    )
    with pytest.raises(module.VerificationError) as excinfo:
        module.install_age_cli(tmp_path)
    expected = (
        "could not be verified" if digest is None else "does not match published digest"
    )
    assert expected in str(excinfo.value)


KEYGEN = REPO_ROOT / "scripts" / "f2_keygen_recovery.mjs"


FRONTEND_DEPS = REPO_ROOT / "web" / "node_modules" / "@noble" / "curves"


def _node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not available")
    version = subprocess.run([node, "--version"], capture_output=True, text=True)
    major = version.stdout.strip().lstrip("v").split(".")[0]
    if version.returncode != 0 or not major.isdigit() or int(major) < 22:
        pytest.skip("node 22+ is required for the keygen helper")
    if not FRONTEND_DEPS.is_dir():
        pytest.skip("web dependencies are required for the keygen helper (run npm ci in web/)")
    return node


def _run_keygen(node, out_path):
    return subprocess.run(
        [node, "--experimental-strip-types", str(KEYGEN), str(out_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_recovery_keygen_creates_private_key_exclusively_with_0600(tmp_path):
    node = _node()
    out = tmp_path / "key.txt"
    result = _run_keygen(node, out)
    assert result.returncode == 0, result.stderr
    assert not out.is_symlink()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert set(json.loads(result.stdout)) == {"publicKey"}
    assert "AGE-SECRET-KEY" not in result.stdout
    assert "AGE-SECRET-KEY" in out.read_text(encoding="utf-8")


def test_recovery_keygen_refuses_existing_file_and_symlink(tmp_path):
    node = _node()
    existing = tmp_path / "existing.txt"
    existing.write_text("keep", encoding="utf-8")
    os.chmod(existing, 0o644)
    refused = _run_keygen(node, existing)
    assert refused.returncode != 0
    assert existing.read_text(encoding="utf-8") == "keep"
    assert stat.S_IMODE(existing.stat().st_mode) == 0o644

    target = tmp_path / "target.txt"
    target.write_text("untouched", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(target)
    linked = _run_keygen(node, link)
    assert linked.returncode != 0
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == "untouched"
