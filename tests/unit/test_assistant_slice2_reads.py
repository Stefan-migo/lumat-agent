"""Slice 2 operational reads on the assistant tool registry.

Covers the four new read-only tools (`conversations.get`, `conversations.failed_messages`,
`cases.get`, `users.assignable`) and the two listing amplifications (`conversations.list`,
`customers.operational_history`) through their explicit argument contracts, projections,
service seams and evidence budgets. No database is touched here.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from app.chat.assistant.nodes import (
    _DETAIL_EVIDENCE_SHARE,
    _LISTING_EVIDENCE_SHARE,
    _TOOL_EVIDENCE_LIMIT,
    _render_tool_evidence,
)
from app.chat.assistant.tools.registry import (
    MAX_ITEMS,
    ApprovalClass,
    ToolValidationError,
    execute_tool,
    get_tool,
)
from app.mcp.catalog import CATALOG_NAMES
from app.models import (
    AppointmentStatus,
    ConversationState,
    DeliveryStatus,
    MessageType,
    UserRole,
)

NEW_TOOLS = (
    "conversations.get",
    "conversations.failed_messages",
    "cases.get",
    "users.assignable",
)
MAX_BIGINT = 9_223_372_036_854_775_807


def _render_result(tool: str, arguments: dict, result) -> str:
    return _render_tool_evidence(
        {"tool_results": [{
            "tool": tool,
            "status": "completed",
            "arguments": arguments,
            "result": result,
        }]}
    )


# ---------------------------------------------------------------------------
# Registration, role matrix and closed MCP catalog
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", NEW_TOOLS)
def test_new_tools_are_registered_read_only_default_and_denied_to_technician(name):
    from app.chat.assistant.tools.registry import (
        ROLE_TOOL_ALLOWLIST,
        is_tool_allowed_for_role,
    )

    definition = get_tool(name)
    assert definition.read_only is True
    assert definition.tier == "default"
    assert definition.approval is ApprovalClass.READ_ONLY
    assert definition.justification == ""
    assert ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
    assert is_tool_allowed_for_role(name, "admin") is True
    assert is_tool_allowed_for_role(name, "operador") is True
    assert is_tool_allowed_for_role(name, "tecnico") is False
    assert name in CATALOG_NAMES


# ---------------------------------------------------------------------------
# Argument validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tool_name,payload", [
    ("conversations.get", {}),
    ("conversations.get", {"conversation_id": 0}),
    ("conversations.get", {"conversation_id": 1, "actor_id": 2}),
    ("cases.get", {}),
    ("cases.get", {"case_id": 0}),
    ("cases.get", {"case_id": 1, "role": "admin"}),
    ("users.assignable", {}),
    ("users.assignable", {"domain": "cases", "role": "admin"}),
    ("users.assignable", {"domain": "everything"}),
    ("users.assignable", {"domain": "cases", "limit": 0}),
    ("users.assignable", {"domain": "cases", "limit": MAX_ITEMS + 1}),
    ("users.assignable", {"domain": "cases", "query": "x" * 201}),
    ("conversations.failed_messages", {"date_from": date(2026, 9, 7), "date_to": date(2026, 9, 6)}),
    ("conversations.failed_messages", {"since_hours": 24, "date_from": date(2026, 9, 6)}),
    ("conversations.failed_messages", {"since_hours": 24, "date_to": date(2026, 9, 6)}),
    ("conversations.failed_messages", {"since_hours": 0}),
    ("conversations.failed_messages", {"since_hours": 745}),
    ("conversations.failed_messages", {"limit": 0}),
    ("conversations.failed_messages", {"limit": MAX_ITEMS + 1}),
    ("conversations.failed_messages", {"actor": "admin"}),
    ("conversations.failed_messages", {"conversation_id": 0}),
    ("conversations.failed_messages", {"customer_id": 0}),
])
def test_new_tool_arguments_reject_invalid_input(tool_name, payload):
    with pytest.raises(ValueError):
        get_tool(tool_name).args_model.model_validate(payload)


def test_failed_messages_rejects_contradictory_and_inverted_time_filters_with_exact_messages():
    model = get_tool("conversations.failed_messages").args_model
    with pytest.raises(ValueError, match="date_from must not be after date_to"):
        model.model_validate({"date_from": date(2026, 9, 7), "date_to": date(2026, 9, 6)})
    with pytest.raises(ValueError, match="since_hours cannot be combined with date_from or date_to"):
        model.model_validate({"since_hours": 24, "date_from": date(2026, 9, 6)})


def test_failed_messages_rejects_date_to_at_max_date_through_controlled_validation():
    model = get_tool("conversations.failed_messages").args_model
    with pytest.raises(ValueError, match="date_to must be earlier than 9999-12-31"):
        model.model_validate({"date_to": date(9999, 12, 31)})
    with pytest.raises(ToolValidationError, match="invalid arguments for conversations.failed_messages"):
        execute_tool(
            SimpleNamespace(),
            "conversations.failed_messages",
            {"date_to": "9999-12-31"},
            role="admin",
        )
    # date_from alone at the maximum date stays valid; only the inclusive upper bound overflows.
    assert model.model_validate({"date_from": date(9999, 12, 31)}).date_from == date(9999, 12, 31)


def test_failed_messages_accepts_date_to_boundary_with_exclusive_upper_bound(monkeypatch):
    from zoneinfo import ZoneInfo

    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda session: "America/Santiago",
    )
    monkeypatch.setattr(
        "app.services.conversations.list_failed_messages",
        lambda session, **kwargs: calls.append(kwargs) or [],
    )
    monkeypatch.setattr("app.services.conversations.latest_inbound_times", lambda session, ids: {})

    execute_tool(
        SimpleNamespace(),
        "conversations.failed_messages",
        {"date_to": date(9999, 12, 30)},
        role="admin",
    )

    expected = datetime.combine(
        date(9999, 12, 31), datetime.min.time(), tzinfo=ZoneInfo("America/Santiago")
    ).astimezone(timezone.utc)
    assert calls[-1]["attempt_from"] is None
    assert calls[-1]["attempt_to"] == expected
    assert calls[-1]["attempt_to"].date() == date(9999, 12, 31)


def test_failed_messages_defaults_and_bound_are_explicit():
    model = get_tool("conversations.failed_messages").args_model
    parsed = model.model_validate({})
    assert parsed.conversation_id is None
    assert parsed.customer_id is None
    assert parsed.date_from is None
    assert parsed.date_to is None
    assert parsed.since_hours is None
    assert parsed.limit == 10
    assert model.model_validate({"since_hours": 744, "limit": MAX_ITEMS}).since_hours == 744


# ---------------------------------------------------------------------------
# conversations.get
# ---------------------------------------------------------------------------

def test_conversations_get_projects_exact_detail_and_hides_internal_columns(monkeypatch):
    conversation = SimpleNamespace(
        id=12,
        customer_id=34,
        wa_phone="+56912345678",
        state=ConversationState.HUMAN,
        responsible_id=56,
        version=7,
        summary="S" * 2001,
        captured_data={"secret": True},
        bundle={"hidden": "bundle"},
        turn_count=9,
        simulated=True,
        new_orm_column="sentinel",
        last_message_at=datetime(2026, 1, 1, 12, 30, 45, tzinfo=timezone.utc),
        created_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
        closed_at=None,
    )
    customer = SimpleNamespace(id=34, name="Ana Example", email="private@example.test")
    monkeypatch.setattr(
        "app.services.conversations.get_conversation",
        lambda session, conversation_id: conversation,
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window",
        lambda session, conv: {
            "open": True,
            "latest_inbound_id": 88,
            "latest_inbound_at": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
            "expires_at": datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc),
        },
    )

    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: customer),
        "conversations.get",
        {"conversation_id": 12},
        role="admin",
    )["result"]

    assert list(result) == [
        "id", "customer_id", "customer_name", "wa_phone", "state",
        "responsible_id", "version", "summary", "reply_window",
        "last_message_at", "created_at", "closed_at",
    ]
    assert result["id"] == 12
    assert result["customer_id"] == 34
    assert result["customer_name"] == "Ana Example"
    assert result["wa_phone"] == "+56912345678"
    assert result["state"] == "human"
    assert result["responsible_id"] == 56
    assert result["version"] == 7
    assert result["summary"] == "S" * 1999 + "…"
    assert result["reply_window"] == {
        "open": True,
        "latest_inbound_id": 88,
        "latest_inbound_at": "2026-01-01T12:00:00+00:00",
        "expires_at": "2026-01-02T12:00:00+00:00",
    }
    assert result["last_message_at"] == "2026-01-01T12:30:45+00:00"
    assert result["created_at"] == "2026-01-01T10:00:00+00:00"
    assert result["closed_at"] is None
    serialized = json.dumps(result)
    for leaked in (
        "captured_data", "secret", "bundle", "turn_count", "simulated",
        "new_orm_column", "sentinel", "private@example.test",
    ):
        assert leaked not in serialized


def test_conversations_get_tolerates_missing_customer_and_rejects_missing_conversation(monkeypatch):
    conversation = SimpleNamespace(
        id=12, customer_id=34, wa_phone="+56912345678", state=ConversationState.BOT,
        responsible_id=None, version=0, summary=None, last_message_at=None,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), closed_at=None,
    )
    monkeypatch.setattr("app.services.conversations.get_conversation", lambda *_a: conversation)
    monkeypatch.setattr(
        "app.services.conversations.reply_window",
        lambda *_a: {
            "open": False, "latest_inbound_id": None,
            "latest_inbound_at": None, "expires_at": None,
        },
    )
    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: None),
        "conversations.get",
        {"conversation_id": 12},
        role="admin",
    )["result"]
    assert result["customer_name"] is None
    assert result["reply_window"] == {
        "open": False, "latest_inbound_id": None,
        "latest_inbound_at": None, "expires_at": None,
    }

    monkeypatch.setattr("app.services.conversations.get_conversation", lambda *_a: None)
    with pytest.raises(ToolValidationError, match="conversation not found"):
        execute_tool(SimpleNamespace(), "conversations.get", {"conversation_id": 99}, role="admin")


# ---------------------------------------------------------------------------
# cases.get
# ---------------------------------------------------------------------------

def test_cases_get_projects_exact_detail_and_preserves_historical_strings(monkeypatch):
    case = SimpleNamespace(
        id=7,
        customer_id=8,
        conversation_id=9,
        origin_case_id=3,
        service="Reparación",
        summary="M" * 6001,
        amount=Decimal("123.45"),
        status="escalado",
        priority="alta",
        emergency=1,
        responsible_id=55,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        escalated_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        closed_at=None,
        evaluation_started_at=datetime(2026, 1, 3, tzinfo=timezone.utc),
        evaluation_started_by="operador:ana",
        archived_at=None,
        notified_at=datetime(2026, 1, 4, tzinfo=timezone.utc),
        acknowledged_at=datetime(2026, 1, 5, tzinfo=timezone.utc),
        ack_by="legacy-ack-identifier",
        reminder_count=2,
        bundle={"history": ["private"]},
        simulated=True,
        new_orm_column="sentinel",
    )
    monkeypatch.setattr("app.services.cases.get_case", lambda session, case_id: case)

    result = execute_tool(SimpleNamespace(), "cases.get", {"case_id": 7}, role="admin")["result"]

    assert list(result) == [
        "id", "customer_id", "conversation_id", "origin_case_id", "service",
        "summary", "amount", "status", "priority", "emergency", "responsible_id",
        "created_at", "escalated_at", "closed_at", "evaluation_started_at",
        "evaluation_started_by", "archived_at", "notified_at", "acknowledged_at",
        "ack_by", "reminder_count",
    ]
    assert result["id"] == 7
    assert result["customer_id"] == 8
    assert result["conversation_id"] == 9
    assert result["origin_case_id"] == 3
    assert result["service"] == "Reparación"
    assert result["summary"] == "M" * 5999 + "…"
    assert result["amount"] == 123.45
    assert result["status"] == "escalado"
    assert result["priority"] == "alta"
    assert result["emergency"] is True
    assert result["responsible_id"] == 55
    assert result["created_at"] == "2026-01-01T00:00:00+00:00"
    assert result["escalated_at"] == "2026-01-02T00:00:00+00:00"
    assert result["closed_at"] is None
    assert result["evaluation_started_at"] == "2026-01-03T00:00:00+00:00"
    assert result["evaluation_started_by"] == "operador:ana"
    assert result["archived_at"] is None
    assert result["notified_at"] == "2026-01-04T00:00:00+00:00"
    assert result["acknowledged_at"] == "2026-01-05T00:00:00+00:00"
    assert result["ack_by"] == "legacy-ack-identifier"
    assert result["reminder_count"] == 2
    serialized = json.dumps(result)
    for leaked in ("bundle", "private", "simulated", "new_orm_column", "sentinel"):
        assert leaked not in serialized


def test_cases_get_keeps_missing_historical_identifiers_null_and_rejects_missing_case(monkeypatch):
    case = SimpleNamespace(
        id=7, customer_id=8, conversation_id=None, origin_case_id=None,
        service=None, summary=None, amount=None, status=None, priority=None,
        emergency=False, responsible_id=None, created_at=None, escalated_at=None,
        closed_at=None, evaluation_started_at=None, evaluation_started_by=None,
        archived_at=None, notified_at=None, acknowledged_at=None, ack_by=None,
        reminder_count=0,
    )
    monkeypatch.setattr("app.services.cases.get_case", lambda session, case_id: case)
    result = execute_tool(SimpleNamespace(), "cases.get", {"case_id": 7}, role="admin")["result"]
    assert result["evaluation_started_by"] is None
    assert result["ack_by"] is None
    assert result["amount"] is None
    assert result["emergency"] is False

    monkeypatch.setattr("app.services.cases.get_case", lambda session, case_id: None)
    with pytest.raises(ToolValidationError, match="case not found"):
        execute_tool(SimpleNamespace(), "cases.get", {"case_id": 99}, role="admin")


# ---------------------------------------------------------------------------
# conversations.failed_messages
# ---------------------------------------------------------------------------

def test_failed_messages_projects_rows_uses_attempt_fallback_and_flags_has_more(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda session: "America/Santiago",
    )
    first_attempt = datetime(2026, 1, 1, 12, 34, 56, tzinfo=timezone.utc)
    created = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    message_one = SimpleNamespace(
        id=101,
        conversation_id=11,
        msg_type=MessageType.TEXT,
        text="T" * 100,
        delivery_status=DeliveryStatus.FAILED,
        delivery_error="E" * 100,
        delivery_attempts=3,
        last_attempt_at=first_attempt,
        created_at=created,
    )
    message_two = SimpleNamespace(
        id=102,
        conversation_id=12,
        msg_type=MessageType.IMAGE,
        text=None,
        delivery_status=DeliveryStatus.FAILED,
        delivery_error=None,
        delivery_attempts=0,
        last_attempt_at=None,
        created_at=datetime(2026, 1, 1, 9, 15, tzinfo=timezone.utc),
    )
    conversation_one = SimpleNamespace(id=11, customer_id=21)
    conversation_two = SimpleNamespace(id=12, customer_id=22)
    calls = []
    eligible_calls = []

    def fake_list(session, **kwargs):
        calls.append(kwargs)
        return [(message_one, conversation_one), (message_two, conversation_two)]

    def fake_eligible(*, message, conversation, latest_inbound_at, now):
        eligible_calls.append((message.id, conversation.id, latest_inbound_at, now))
        return message.id == 101

    inbound = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.conversations.list_failed_messages", fake_list)
    monkeypatch.setattr(
        "app.services.conversations.latest_inbound_times",
        lambda session, ids: {11: inbound} if ids else {},
    )

    def fake_eligibility(message, conversation, **kwargs):
        eligible_calls.append((message.id, conversation.id, kwargs["latest_inbound_at"], kwargs["now"]))
        assert kwargs["consumer"] == "assistant"
        return SimpleNamespace(eligible=message.id == 101)

    monkeypatch.setattr("app.services.conversations.retry_eligibility", fake_eligibility)
    stub_session = SimpleNamespace(
        get=lambda model, cid: SimpleNamespace(merged_into_customer_id=None, archived_at=None)
    )

    result = execute_tool(
        stub_session,
        "conversations.failed_messages",
        {"conversation_id": 11, "customer_id": 21, "limit": 1},
        role="admin",
    )["result"]

    assert calls == [{
        "conversation_id": 11,
        "customer_id": 21,
        "attempt_from": None,
        "attempt_to": None,
        "limit": 2,
    }]
    assert eligible_calls[0][0] == 101
    assert eligible_calls[0][1] == 11
    assert eligible_calls[0][2] == inbound
    assert eligible_calls[0][3].tzinfo is timezone.utc
    assert result == {
        "timezone": "America/Santiago",
        "fields": [
            "id", "conversation_id", "customer_id", "msg_type", "text",
            "delivery_status", "delivery_error", "delivery_attempts",
            "attempt_at", "retryable",
        ],
        "rows": [[
            101,
            11,
            21,
            "text",
            "T" * 47 + "…",
            "failed",
            "E" * 29 + "…",
            3,
            "2026-01-01T12:34",
            True,
        ]],
        "has_more": True,
    }

    second = execute_tool(
        stub_session,
        "conversations.failed_messages",
        {"limit": 2},
        role="admin",
    )["result"]
    assert second["has_more"] is False
    assert second["rows"][1] == [
        102,
        12,
        22,
        "image",
        None,
        "failed",
        None,
        0,
        "2026-01-01T09:15",
        False,
    ]
    assert second["rows"][0][9] is True


def test_failed_messages_calendar_days_use_business_timezone_utc_bounds_across_dst(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda session: "America/Santiago",
    )
    monkeypatch.setattr(
        "app.services.conversations.list_failed_messages",
        lambda session, **kwargs: calls.append(kwargs) or [],
    )
    monkeypatch.setattr("app.services.conversations.latest_inbound_times", lambda session, ids: {})

    execute_tool(
        SimpleNamespace(),
        "conversations.failed_messages",
        {"date_from": date(2026, 9, 6), "date_to": date(2026, 9, 6), "limit": 5},
        role="admin",
    )

    assert calls[-1]["attempt_from"] == datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)
    assert calls[-1]["attempt_to"] == datetime(2026, 9, 7, 3, 0, tzinfo=timezone.utc)
    assert calls[-1]["limit"] == 6

    execute_tool(
        SimpleNamespace(),
        "conversations.failed_messages",
        {"date_from": date(2026, 9, 5)},
        role="admin",
    )
    assert calls[-1]["attempt_from"] == datetime(2026, 9, 5, 4, 0, tzinfo=timezone.utc)
    assert calls[-1]["attempt_to"] is None

    execute_tool(
        SimpleNamespace(),
        "conversations.failed_messages",
        {"date_to": date(2026, 9, 5)},
        role="admin",
    )
    assert calls[-1]["attempt_from"] is None
    assert calls[-1]["attempt_to"] == datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)


def test_failed_messages_since_hours_uses_a_rolling_window_from_now(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda session: "UTC",
    )
    monkeypatch.setattr(
        "app.services.conversations.list_failed_messages",
        lambda session, **kwargs: calls.append(kwargs) or [],
    )
    monkeypatch.setattr("app.services.conversations.latest_inbound_times", lambda session, ids: {})

    before = datetime.now(timezone.utc)
    execute_tool(
        SimpleNamespace(),
        "conversations.failed_messages",
        {"since_hours": 48},
        role="admin",
    )
    after = datetime.now(timezone.utc)

    assert calls[-1]["attempt_from"] is not None
    assert calls[-1]["attempt_to"] is None
    assert before - timedelta(hours=48) <= calls[-1]["attempt_from"] <= after - timedelta(hours=48)


# ---------------------------------------------------------------------------
# users.assignable
# ---------------------------------------------------------------------------

def test_users_assignable_projects_minimal_users_and_omits_missing_name(monkeypatch):
    captured = {}

    def fake_list(session, *, domain, actor, query, limit):
        captured.update(domain=domain, actor=actor, query=query, limit=limit)
        return [
            SimpleNamespace(
                id=12,
                username="U" * 100,
                name="N" * 100,
                role=UserRole.TECNICO,
                email="private@example.test",
                phone="+56999999999",
                password_hash="hash-sentinel",
                position="position-sentinel",
                mcp_enabled=True,
            ),
            SimpleNamespace(
                id=13,
                username="bob",
                name=None,
                role=UserRole.OPERADOR,
                email="private2@example.test",
            ),
        ]

    monkeypatch.setattr("app.services.users.list_assignable_users", fake_list)
    actor = SimpleNamespace(id=1, role=UserRole.ADMIN)
    session = SimpleNamespace(get=lambda model, ident: actor)

    result = execute_tool(
        session,
        "users.assignable",
        {"domain": "cases", "query": "bo", "limit": 5},
        role="admin",
        owner_id=1,
    )["result"]

    assert captured == {
        "domain": "cases",
        "actor": actor,
        "query": "bo",
        "limit": 5,
    }
    assert result == {
        "users": [
            {"id": 12, "username": "U" * 39 + "…", "name": "N" * 59 + "…", "role": "tecnico"},
            {"id": 13, "username": "bob", "role": "operador"},
        ]
    }
    assert "name" not in result["users"][1]
    serialized = json.dumps(result)
    for leaked in (
        "private@example.test", "private2@example.test",
        "+56999999999", "hash-sentinel", "position-sentinel", "mcp_enabled",
    ):
        assert leaked not in serialized


def test_users_assignable_conversations_operator_without_actor_is_rejected(monkeypatch):
    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("service must not be called without an operator actor")

    monkeypatch.setattr("app.services.users.list_assignable_users", unexpected_call)
    tool = get_tool("users.assignable")
    with pytest.raises(
        ToolValidationError,
        match="assignable users require the authenticated actor",
    ):
        tool.handler(
            SimpleNamespace(),
            tool.args_model(domain="conversations"),
            role="operador",
            actor=None,
        )


# ---------------------------------------------------------------------------
# Amplified listings
# ---------------------------------------------------------------------------

def test_conversations_list_adds_operational_columns_and_queries_reply_window_for_the_page(monkeypatch):
    rows = [
        (SimpleNamespace(
            id=index,
            wa_phone=f"+5690000000{index}",
            state=ConversationState.BOT,
            summary="summary",
            last_message_at=datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc),
            responsible_id=40 + index,
            version=index,
        ), f"Name {index}")
        for index in range(3)
    ]
    captured = []

    def fake_reply_windows(session, ids):
        captured.append(list(ids))
        return {conversation_id: True for conversation_id in ids}

    monkeypatch.setattr(
        "app.services.conversations.list_conversations",
        lambda session, query, limit: rows,
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window_open_by_conversation",
        fake_reply_windows,
    )

    result = execute_tool(
        SimpleNamespace(),
        "conversations.list",
        {"limit": 1, "offset": 1},
        role="admin",
    )["result"]

    assert captured == [[1]]
    assert result["fields"] == [
        "id", "customer_name", "phone", "state", "summary", "last_message_at",
        "responsible_id", "version", "reply_window_open",
    ]
    assert result["rows"] == [[
        1,
        "Name 1",
        "+56900000001",
        "bot",
        "summary",
        "2026-01-01T12:30",
        41,
        1,
        True,
    ]]


def test_operational_history_uses_positional_sections_with_new_fields_and_has_more(monkeypatch):
    cases_rows = [
        SimpleNamespace(
            id=index,
            service="S" * 50,
            priority="P" * 20,
            status="STATUS",
            summary="M" * 100,
            created_at=datetime(2026, 1, 1, 12, 30, 45, tzinfo=timezone.utc),
            closed_at=None,
            amount=Decimal("123.45") if index == 1 else None,
            archived_at=datetime(2026, 1, 2, tzinfo=timezone.utc) if index == 1 else None,
            responsible_id=70 + index,
            customer_id=999,
            internal="excluded",
        )
        for index in range(1, 5)
    ]
    appointment_rows = [
        SimpleNamespace(
            id=10 + index,
            service="Service " + "x" * 50,
            status=AppointmentStatus.COMPLETED,
            starts_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 2, 1, tzinfo=timezone.utc),
            local_start=datetime(2026, 1, 2, 10, 0),
            timezone="America/Santiago",
            customer_id=999,
            internal="excluded",
        )
        for index in range(1, 4)
    ]
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_cases_for_customer",
        lambda session, customer_id, limit: calls.append(("cases", customer_id, limit)) or cases_rows,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_customer",
        lambda session, customer_id: calls.append(("appointments", customer_id)) or appointment_rows,
    )

    result = execute_tool(
        SimpleNamespace(),
        "customers.operational_history",
        {"customer_id": 7, "limit": 2},
        role="admin",
    )["result"]

    assert calls == [("cases", 7, 3), ("appointments", 7)]
    assert list(result) == ["cases", "appointments", "has_more"]
    assert len(result["cases"]) == len(result["appointments"]) == 2
    assert list(result["cases"][0]) == ["id", "service", "priority", "status", "summary", "created_at", "closed_at", "amount", "archived_at", "responsible_id"]
    assert list(result["appointments"][0]) == ["id", "service", "status", "starts_at", "ends_at", "local_start", "timezone"]
    assert result["cases"][0]["service"] == "S" * 15 + "…"
    assert result["cases"][0]["summary"] == "M" * 23 + "…"
    assert result["cases"][0]["created_at"] == "2026-01-01T12:30:45+00:00" and result["cases"][0]["amount"] == 123.45 and result["cases"][1]["amount"] is None
    assert result["cases"][1]["archived_at"] is None and result["appointments"][0]["status"] == "completed"
    assert result["has_more"] == {"cases": True, "appointments": True}
    serialized = json.dumps(result)
    for leaked in ("customer_id", "internal", "excluded"):
        assert leaked not in serialized


def test_operational_history_caps_each_section_at_ten_and_flags_more(monkeypatch):
    cases_rows = [
        SimpleNamespace(
            id=index, service="repair", priority="high", status="closed",
            summary="Completed", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            closed_at=None, amount=None, archived_at=None, responsible_id=None,
        )
        for index in range(1, 21)
    ]
    appointment_rows = [
        SimpleNamespace(
            id=index, service="inspection", status=AppointmentStatus.BOOKED,
            starts_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 2, 1, tzinfo=timezone.utc),
            local_start=datetime(2026, 1, 2, 10, 0), timezone="America/Santiago",
        )
        for index in range(1, 13)
    ]
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_cases_for_customer",
        lambda session, customer_id, limit: calls.append(("cases", limit)) or cases_rows,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_customer",
        lambda session, customer_id: calls.append(("appointments", None)) or appointment_rows,
    )

    result = execute_tool(
        SimpleNamespace(),
        "customers.operational_history",
        {"customer_id": 7, "limit": MAX_ITEMS},
        role="admin",
    )["result"]

    assert calls == [("cases", MAX_ITEMS + 1), ("appointments", None)]
    assert len(result["cases"]) == len(result["appointments"]) == 8
    assert result["has_more"] == {"cases": True, "appointments": True}


# ---------------------------------------------------------------------------
# Evidence budgets
# ---------------------------------------------------------------------------

def test_conversations_list_max_rows_and_values_fit_the_listing_share(monkeypatch):
    rows = [
        (SimpleNamespace(
            id=MAX_BIGINT - index,
            wa_phone="+" + "5" * 19,
            state=ConversationState.CLOSED,
            summary="S" * 500,
            last_message_at=datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc),
            responsible_id=MAX_BIGINT,
            version=999_999_999,
            captured_data={"private": "must not leak"},
        ), "C" * 200)
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.conversations.list_conversations",
        lambda session, query, limit: rows[:limit],
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window_open_by_conversation",
        lambda session, ids: {conversation_id: True for conversation_id in ids},
    )
    arguments = {"limit": MAX_ITEMS}
    result = execute_tool(SimpleNamespace(), "conversations.list", arguments, role="admin")["result"]

    assert len(result["rows"]) == MAX_ITEMS
    rendered = _render_result("conversations.list", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_failed_messages_max_rows_and_values_fit_the_listing_share(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda session: "America/Santiago",
    )
    rows = [
        (SimpleNamespace(
            id=MAX_BIGINT - index,
            conversation_id=MAX_BIGINT,
            msg_type=MessageType.CONTACTS,
            text="T" * 500,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="E" * 500,
            delivery_attempts=9_999_999_999,
            last_attempt_at=datetime(2026, 1, 1, 12, 34, tzinfo=timezone.utc),
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ), SimpleNamespace(id=MAX_BIGINT, customer_id=MAX_BIGINT))
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.conversations.list_failed_messages",
        lambda session, **kwargs: rows,
    )
    monkeypatch.setattr(
        "app.services.conversations.latest_inbound_times",
        lambda session, ids: {},
    )
    monkeypatch.setattr(
        "app.services.conversations.retry_eligibility",
        lambda *args, **kwargs: SimpleNamespace(eligible=False),
    )
    arguments = {"limit": MAX_ITEMS}
    result = execute_tool(
        SimpleNamespace(
            get=lambda model, cid: SimpleNamespace(merged_into_customer_id=None, archived_at=None)
        ),
        "conversations.failed_messages",
        arguments,
        role="admin",
    )["result"]

    assert len(result["rows"]) == MAX_ITEMS
    rendered = _render_result("conversations.failed_messages", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_users_assignable_max_rows_and_values_fit_the_listing_share(monkeypatch):
    rows = [
        SimpleNamespace(
            id=MAX_BIGINT - index,
            username="U" * 100,
            name="N" * 200,
            role=UserRole.TECNICO,
            email="private@example.test",
        )
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.users.list_assignable_users",
        lambda session, **kwargs: rows,
    )
    actor = SimpleNamespace(id=1, role=UserRole.ADMIN)
    arguments = {"domain": "cases", "limit": MAX_ITEMS}
    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: actor),
        "users.assignable",
        arguments,
        role="admin",
        owner_id=1,
    )["result"]

    assert len(result["users"]) == MAX_ITEMS
    rendered = _render_result("users.assignable", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


@pytest.mark.parametrize(
    "timezone_name",
    [
        "America/Santiago",
        "America/Argentina/Buenos_Aires",
        "America/Argentina/ComodRivadavia",
        "T" * 100,
    ],
)
def test_operational_history_max_rows_and_values_fit_the_listing_share(monkeypatch, timezone_name):
    cases_rows = [
        SimpleNamespace(
            id=MAX_BIGINT - index,
            service="S" * 100,
            priority="P" * 20,
            status="S" * 50,
            summary="M" * 1000,
            created_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 2, 12, 30, 45, 123456, tzinfo=timezone.utc),
            amount=Decimal("99999999.99"),
            archived_at=datetime(2026, 1, 3, 12, 30, 45, 123456, tzinfo=timezone.utc),
            responsible_id=MAX_BIGINT,
        )
        for index in range(20)
    ]
    appointment_rows = [
        SimpleNamespace(
            id=MAX_BIGINT - index,
            service="S" * 100,
            status=AppointmentStatus.COMPLETED,
            starts_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 2, 12, 30, 45, 123456, tzinfo=timezone.utc),
            local_start=datetime(2026, 1, 2, 10, 0, 0, 123456),
            timezone=timezone_name,
        )
        for index in range(20)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_cases_for_customer",
        lambda session, customer_id, limit: cases_rows,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_customer",
        lambda session, customer_id: appointment_rows,
    )
    arguments = {"customer_id": MAX_BIGINT, "limit": MAX_ITEMS}
    result = execute_tool(
        SimpleNamespace(),
        "customers.operational_history",
        arguments,
        role="admin",
    )["result"]

    assert len(result["cases"]) == len(result["appointments"]) == 8
    assert result["has_more"] == {"cases": True, "appointments": True}
    for row in result["appointments"]:
        assert len(row["timezone"]) <= 16
        if len(timezone_name) > 16:
            assert row["timezone"].endswith("…")
    rendered = _render_result("customers.operational_history", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_conversations_get_max_values_fit_the_detail_share(monkeypatch):
    conversation = SimpleNamespace(
        id=MAX_BIGINT,
        customer_id=MAX_BIGINT,
        wa_phone="+" + "5" * 19,
        state=ConversationState.CLOSED,
        responsible_id=MAX_BIGINT,
        version=999_999_999,
        summary="S" * 5000,
        captured_data={"private": "must not leak"},
        last_message_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
        created_at=datetime(2026, 1, 1, 10, 0, 0, 123456, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 2, 10, 0, 0, 123456, tzinfo=timezone.utc),
    )
    customer = SimpleNamespace(id=MAX_BIGINT, name="C" * 200)
    monkeypatch.setattr(
        "app.services.conversations.get_conversation",
        lambda session, conversation_id: conversation,
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window",
        lambda session, conv: {
            "open": True,
            "latest_inbound_id": MAX_BIGINT,
            "latest_inbound_at": datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=timezone.utc),
            "expires_at": datetime(2026, 1, 2, 12, 0, 0, 123456, tzinfo=timezone.utc),
        },
    )
    arguments = {"conversation_id": MAX_BIGINT}
    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: customer),
        "conversations.get",
        arguments,
        role="admin",
    )["result"]

    rendered = _render_result("conversations.get", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_cases_get_max_values_fit_the_detail_share(monkeypatch):
    case = SimpleNamespace(
        id=MAX_BIGINT,
        customer_id=MAX_BIGINT,
        conversation_id=MAX_BIGINT,
        origin_case_id=MAX_BIGINT,
        service="S" * 100,
        summary="M" * 20000,
        amount=Decimal("99999999.99"),
        status="S" * 50,
        priority="P" * 20,
        emergency=True,
        responsible_id=MAX_BIGINT,
        created_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        escalated_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        evaluation_started_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        evaluation_started_by="E" * 100,
        archived_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        notified_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        acknowledged_at=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        ack_by="A" * 100,
        reminder_count=999_999_999,
        bundle={"private": "must not leak"},
    )
    monkeypatch.setattr("app.services.cases.get_case", lambda session, case_id: case)
    arguments = {"case_id": MAX_BIGINT}
    result = execute_tool(SimpleNamespace(), "cases.get", arguments, role="admin")["result"]

    rendered = _render_result("cases.get", arguments, result)
    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


@pytest.mark.parametrize("name", NEW_TOOLS)
def test_new_reads_are_in_the_mcp_catalog_and_pass_the_adapter_name_gate(monkeypatch, name):
    import app.chat.assistant.tools.registry as registry
    from app.mcp.adapter import call_tool

    calls: list[tuple[tuple, dict]] = []

    def fake_execute_tool(*args, **kwargs):
        calls.append((args, kwargs))
        return {"delegated": True}

    monkeypatch.setattr(registry, "execute_tool", fake_execute_tool)

    assert name in CATALOG_NAMES
    assert len(CATALOG_NAMES) == 21
    result = call_tool(SimpleNamespace(), name, {}, owner_id=1, role="admin")
    assert result == {"delegated": True}
    assert len(calls) == 1
    assert calls[0][0][1] == name
