"""Slice 0: read tools return explicit projections, never ORM rows or engine columns."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from app.chat.assistant.nodes import (
    _LISTING_EVIDENCE_SHARE,
    _TOOL_EVIDENCE_LIMIT,
    _render_tool_evidence,
)
from app.chat.assistant.tools.registry import MAX_ITEMS, execute_tool
from app.mcp.limits import cap_payload, render_payload


CASE_LIST_FIELDS = [
    "id",
    "customer_id",
    "conversation_id",
    "service",
    "summary",
    "status",
    "priority",
    "emergency",
    "responsible_id",
    "created_at",
    "closed_at",
]

CASE_LIST_EXCLUDED = (
    "bundle",
    "do-not-leak",
    "future_column",
    "must not leak",
    "origin_case_id",
    "simulated",
    "amount",
    "escalated_at",
    "evaluation_started_at",
    "evaluation_started_by",
    "archived_at",
    "notified_at",
    "acknowledged_at",
    "ack_by",
    "reminder_count",
)

CUSTOMER_MEMORY_FIELDS = [
    "id",
    "scope",
    "entity_id",
    "topic_key",
    "titulo",
    "tipo",
    "contenido",
    "pin",
    "review_after",
    "created_at",
    "updated_at",
]

CUSTOMER_MEMORY_EXCLUDED = (
    "embedding",
    "owner_id",
    "proyecto",
    "normalized_hash",
    "duplicate_count",
    "last_seen_at",
    "handoff",
    "status",
    "producer",
    "origin_thread_id",
    "visibility",
    "future_column",
    "must not leak",
)


def _case(index: int, **overrides):
    base = dict(
        id=index,
        conversation_id=index * 10,
        customer_id=index * 3,
        origin_case_id=None,
        simulated=False,
        created_at=datetime(2026, 1, 1, 12, 34, 56, tzinfo=timezone.utc),
        service="Mantención de caldera",
        amount=Decimal("25000"),
        priority="alta",
        status="abierto",
        emergency=False,
        responsible_id=7,
        summary="Cliente pide revisión de caldera",
        escalated_at=None,
        closed_at=None,
        evaluation_started_at=None,
        evaluation_started_by=None,
        archived_at=None,
        notified_at=None,
        acknowledged_at=None,
        ack_by=None,
        reminder_count=0,
        bundle={"internal": "do-not-leak"},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _memory_row(index: int, **overrides):
    base = dict(
        id=index,
        owner_id=1,
        proyecto="default",
        scope="customer",
        entity_id="customer:42",
        tipo="preference",
        titulo="Prefiere visitas por la mañana",
        contenido="x" * 2000,
        embedding=[0.123456] * 384,
        topic_key="agent:preference",
        normalized_hash="hash-value",
        duplicate_count=3,
        last_seen_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        pin=True,
        handoff=False,
        review_after=None,
        status="active",
        producer="assistant",
        origin_thread_id=9,
        visibility="project",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 3, tzinfo=timezone.utc),
        future_column="must not leak",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _cases_list(monkeypatch, rows):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_open_cases",
        lambda _session, limit: rows[:limit],
    )


def _run_cases_list(monkeypatch, rows, limit):
    _cases_list(monkeypatch, rows)
    return execute_tool(SimpleNamespace(), "cases.list", {"limit": limit}, role="admin")


def test_cases_list_returns_explicit_fields_and_rows_without_orm_columns(monkeypatch):
    rows = [(_case(index), SimpleNamespace(name=f"Ana {index}")) for index in range(1, MAX_ITEMS + 1)]
    response = _run_cases_list(monkeypatch, rows, MAX_ITEMS)

    payload = response["result"]
    assert payload["fields"] == CASE_LIST_FIELDS
    assert len(payload["rows"]) == MAX_ITEMS
    assert all(len(row) == len(CASE_LIST_FIELDS) for row in payload["rows"])
    assert payload["rows"][0][0] == 1
    assert payload["rows"][0][-2] == "2026-01-01T12:34"
    assert payload["rows"][0][-1] is None

    serialized = json.dumps(payload, default=str)
    for excluded in CASE_LIST_EXCLUDED:
        assert excluded not in serialized


def test_cases_list_truncates_long_listing_fields_with_an_ellipsis(monkeypatch):
    long_case = _case(1, service="S" * 200, summary="R" * 300, status="E" * 50, priority="P" * 20)
    response = _run_cases_list(monkeypatch, [(long_case, None)], 1)

    row = response["result"]["rows"][0]
    expected = {"service": 30, "summary": 40, "status": 16, "priority": 12}
    for field, limit in expected.items():
        value = row[CASE_LIST_FIELDS.index(field)]
        assert len(value) == limit and value.endswith("…"), field

    canonical = _case(2, status="en_evaluacion", priority="urgente")
    canonical_row = _run_cases_list(monkeypatch, [(canonical, None)], 1)["result"]["rows"][0]
    assert canonical_row[CASE_LIST_FIELDS.index("status")] == "en_evaluacion"
    assert canonical_row[CASE_LIST_FIELDS.index("priority")] == "urgente"


def test_cases_list_ignores_unknown_row_attributes(monkeypatch):
    case = _case(1)
    case.new_orm_column = "NEW_ORM_SENTINEL"
    response = _run_cases_list(monkeypatch, [(case, None)], 1)
    assert "NEW_ORM_SENTINEL" not in json.dumps(response["result"], default=str)


def test_cases_list_stays_within_its_evidence_share_at_max_rows_and_values(monkeypatch):
    rows = [
        (
            _case(index, service="S" * 200, summary="R" * 300, closed_at=datetime(2026, 1, 2, tzinfo=timezone.utc)),
            None,
        )
        for index in range(1, MAX_ITEMS + 1)
    ]
    response = _run_cases_list(monkeypatch, rows, MAX_ITEMS)

    rendered = _render_tool_evidence(
        {
            "tool_results": [
                {
                    "tool": "cases.list",
                    "status": "completed",
                    "arguments": {"limit": MAX_ITEMS},
                    "result": response["result"],
                }
            ]
        }
    )
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE
    assert len(response["result"]["rows"]) == MAX_ITEMS

    capped, truncated = cap_payload(response)
    assert truncated is False
    assert json.loads(render_payload(capped))["result"]["fields"] == CASE_LIST_FIELDS


def test_cases_list_stays_within_share_at_database_column_maximum_lengths(monkeypatch):
    rows = [
        (
            _case(
                10**18 + index,
                customer_id=10**18 + index,
                conversation_id=10**18 + index,
                responsible_id=10**18 + index,
                service="S" * 100,
                summary="R" * 10000,
                status="E" * 50,
                priority="P" * 20,
                created_at=datetime(2026, 1, 1, 12, 34, tzinfo=timezone.utc),
                closed_at=datetime(2026, 1, 2, 1, 2, tzinfo=timezone.utc),
            ),
            None,
        )
        for index in range(1, MAX_ITEMS + 1)
    ]
    response = _run_cases_list(monkeypatch, rows, MAX_ITEMS)
    rendered = _render_tool_evidence(
        {
            "tool_results": [
                {
                    "tool": "cases.list",
                    "status": "completed",
                    "arguments": {"limit": MAX_ITEMS},
                    "result": response["result"],
                }
            ]
        }
    )
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE
    assert len(response["result"]["rows"]) == MAX_ITEMS


def _run_memory_read(monkeypatch, rows, arguments):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.list_for_entity",
        lambda *_args, **_kwargs: rows,
    )
    return execute_tool(SimpleNamespace(), "memory.read", arguments, role="admin")


def test_memory_read_customer_returns_explicit_digest_without_internal_columns(monkeypatch):
    rows = [_memory_row(index) for index in range(1, MAX_ITEMS + 1)]
    response = _run_memory_read(
        monkeypatch, rows, {"scope": "customer", "entity_id": "customer:42", "limit": MAX_ITEMS}
    )

    result = response["result"]
    assert len(result) == MAX_ITEMS
    assert sorted(result[0]) == sorted(CUSTOMER_MEMORY_FIELDS)
    assert len(result[0]["contenido"]) == 500
    assert result[0]["pin"] is True

    serialized = json.dumps(result, default=str)
    for excluded in CUSTOMER_MEMORY_EXCLUDED:
        assert excluded not in serialized


def test_memory_read_customer_respects_topic_filter_and_limit(monkeypatch):
    rows = [
        _memory_row(1, topic_key="a"),
        _memory_row(2, topic_key="b"),
        _memory_row(3, topic_key="a"),
    ]
    response = _run_memory_read(
        monkeypatch,
        rows,
        {"scope": "customer", "entity_id": "42", "topic": "a", "limit": 1},
    )

    result = response["result"]
    assert len(result) == 1
    assert result[0]["id"] == 1
    assert sorted(result[0]) == sorted(CUSTOMER_MEMORY_FIELDS)
