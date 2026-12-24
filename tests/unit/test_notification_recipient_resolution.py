"""Unit tests for the global recipient resolution layer (T2)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.services import notification_recipients as nr
from app.services.settings import DEFAULT_OWNER_EMAIL


@pytest.mark.parametrize(
    ("channel", "raw", "expected"),
    [
        ("email", " Ops@Example.COM ", "ops@example.com"),
        ("email", "team@example.com", "team@example.com"),
        ("whatsapp", "9 1234 5678", "+56912345678"),
        ("whatsapp", "+56 9 8765 4321", "+56987654321"),
    ],
)
def test_legacy_destination_is_normalized_and_accepted_when_explicit(channel, raw, expected):
    assert nr.normalize_legacy_destination(channel, raw) == expected


@pytest.mark.parametrize(
    ("channel", "raw"),
    [
        ("email", DEFAULT_OWNER_EMAIL),
        ("email", f"  {DEFAULT_OWNER_EMAIL.upper()}  "),
        ("email", ""),
        ("email", "   "),
        ("email", "not-an-email"),
        ("whatsapp", ""),
        ("whatsapp", "   "),
        ("whatsapp", "abc"),
    ],
)
def test_legacy_default_empty_and_invalid_destinations_are_rejected(channel, raw):
    assert nr.normalize_legacy_destination(channel, raw) is None


def test_monitor_snapshot_format_has_comment_header_and_tab_separated_lines():
    generated = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    content = nr.format_monitor_snapshot(
        [
            {"channel": "email", "value": "ops@example.com"},
            {"channel": "whatsapp", "value": "+56912345678"},
        ],
        generated_at=generated,
    )
    lines = content.splitlines()
    assert lines[0].startswith("#")
    assert "format_version" in lines[0]
    assert "1" in lines[0]
    assert any(line.startswith("#") and "generated_at" in line for line in lines)
    assert "2030-01-02T03:04:05Z" in content
    data_lines = [line for line in lines if not line.startswith("#")]
    assert data_lines == ["email\tops@example.com", "whatsapp\t+56912345678"]


def test_monitor_snapshot_format_with_no_recipients_is_header_only():
    content = nr.format_monitor_snapshot(
        [], generated_at=datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    )
    assert all(line.startswith("#") for line in content.splitlines())


def test_ops_recipients_snapshot_path_is_empty_by_default_and_env_driven(monkeypatch):
    monkeypatch.delenv("OPS_RECIPIENTS_SNAPSHOT_PATH", raising=False)
    assert Settings().ops_recipients_snapshot_path == ""

    monkeypatch.setenv("OPS_RECIPIENTS_SNAPSHOT_PATH", "/tmp/lumat-ops-recipients.tsv")
    assert Settings().ops_recipients_snapshot_path == "/tmp/lumat-ops-recipients.tsv"
