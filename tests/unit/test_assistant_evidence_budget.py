"""Data-growing assistant tool results stay within their share of the evidence budget."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.chat.assistant import nodes
from app.chat.assistant.nodes import _LISTING_EVIDENCE_SHARE, _TOOL_EVIDENCE_LIMIT, _render_tool_evidence
from app.chat.assistant.tools.registry import MAX_ITEMS, execute_tool


@pytest.mark.parametrize("tool_name", ["conversations.list", "conversations.search"])
def test_conversation_tool_projection_stays_within_evidence_share_and_has_no_raw_rows(monkeypatch, tool_name):
    conversations = [
        (
            SimpleNamespace(
                id=index, wa_phone=f"+569{index:08d}", state=SimpleNamespace(value="bot"),
                summary="Needs repair",
                last_message_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                responsible_id=40 + index, version=index,
                captured_data={"private": "must not leak"},
            ),
            f"Ana {index}",
        )
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.conversations.list_conversations",
        lambda _session, _query, limit: conversations[:limit],
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window_open_by_conversation",
        lambda _session, ids: {conversation_id: True for conversation_id in ids},
    )
    result = execute_tool(
        SimpleNamespace(), tool_name,
        {"limit": MAX_ITEMS, **({"query": "Customer"} if tool_name.endswith("search") else {})},
        role="admin",
    )
    rendered = _render_tool_evidence({"tool_results": [{
        "tool": tool_name, "status": "completed", "arguments": {}, "result": result["result"],
    }]})

    assert len(rendered) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE
    assert result["result"]["fields"] == [
        "id", "customer_name", "phone", "state", "summary", "last_message_at",
        "responsible_id", "version", "reply_window_open",
    ]
    assert len(result["result"]["rows"]) == MAX_ITEMS
    serialized = json.dumps(result["result"])
    assert "captured_data" not in serialized
    assert "must not leak" not in serialized
    assert not any(hasattr(row, "__table__") for row in result["result"]["rows"])


# --- S5: every tool whose payload grows with data stays inside its share of the box -------------
#
# A listing or bulk tool may spend the listing share so two of them coexist in a turn; a detail tool
# may spend the detail share because it is the turn's answer. Shapes come from the real handlers over
# their service seams where the seam is trivial, and from the tool's own bounds where the payload is
# produced by a bounded reader. Each listing is measured at its DEFAULT page: that is the call a model
# makes without thinking, so it must fit whole. A wider page is the caller's choice and degrades by
# naming the steps it omitted. Adding a data-growing tool means adding its row here.
from app.chat.assistant.nodes import _DETAIL_EVIDENCE_SHARE  # noqa: E402
from app.chat.assistant.tools.fetch import MAX_PAYLOAD  # noqa: E402
from app.chat.assistant.tools.search import (  # noqa: E402
    MAX_RESULTS,
    MAX_SNIPPET_LENGTH,
    MAX_TITLE_LENGTH,
    MAX_URL_LENGTH,
)
from app.chat.assistant.tools.registry import ProjectReadFileArgs  # noqa: E402


def _one_result(tool, payload):
    return _render_tool_evidence({"tool_results": [
        {"tool": tool, "status": "completed", "arguments": {}, "result": payload},
    ]})


def _overflow_state(session=None):
    return {
        "thread_id": 42,
        "run_id": "run-123",
        "actor": "operator",
        "session": session,
        "content": "summarize these documents",
        "tool_results": [
            {"tool": "read_project_file", "status": "completed", "arguments": {"file_id": 1},
             "result": {"text": "PRIVATE_OLDEST " + "a" * 7000}},
            {"tool": "web.fetch", "status": "completed", "arguments": {},
             "result": {"text": "newest " + "b" * 7000}},
        ],
    }


def _audit_session():
    from contextlib import nullcontext

    return SimpleNamespace(begin_nested=lambda: nullcontext())


def test_tool_evidence_projection_that_fits_emits_no_audit_row(monkeypatch):
    calls = []
    monkeypatch.setattr(nodes, "record_audit", lambda *args, **kwargs: calls.append((args, kwargs)))
    state = {**_overflow_state(_audit_session()), "tool_results": [
        {"tool": "web.fetch", "status": "completed", "arguments": {}, "result": {"text": "small"}},
    ]}

    _render_tool_evidence(state)

    assert calls == []


def test_dropped_tool_result_emits_one_minimal_audit_row(monkeypatch):
    calls = []
    monkeypatch.setattr(nodes, "record_audit", lambda *args, **kwargs: calls.append((args, kwargs)))
    session = _audit_session()
    nested = []
    from contextlib import nullcontext
    session.begin_nested = lambda: (nested.append(True), nullcontext())[1]

    _render_tool_evidence(_overflow_state(session), surface="planner")

    assert nested == [True]
    assert len(calls) == 1
    args, row = calls[0]
    assert args == (session,)
    assert row["actor"] == "operator"
    assert row["action"] == "assistant.evidence_truncated"
    assert row["entity"] == "internal_chat_thread"
    assert row["entity_id"] == "42"
    assert row["after"]["run_id"] == "run-123"
    assert row["after"]["surface"] == "planner"
    assert row["after"]["tools"] == ["read_project_file"]
    assert row["after"]["dropped_chars"] > 0
    assert row["after"]["kept_results"] == 1
    assert row["after"]["omitted_results"] == 1
    assert row["after"]["budget"] == _TOOL_EVIDENCE_LIMIT


def test_a_single_result_larger_than_the_budget_records_the_cut_chars(monkeypatch):
    """The cut path is not an omission: one result is kept and its tail is what gets dropped."""
    calls = []
    monkeypatch.setattr(nodes, "record_audit", lambda *args, **kwargs: calls.append(kwargs))
    state = {
        "thread_id": 42, "run_id": "run-123", "actor": "operator",
        "session": _audit_session(),
        "tool_results": [{
            "tool": "read_project_file", "status": "completed", "arguments": {"file_id": 1},
            "result": {"text": "X" * (_TOOL_EVIDENCE_LIMIT * 2)},
        }],
    }

    rendered = _render_tool_evidence(state, surface="planner")

    assert len(calls) == 1
    row = calls[0]["after"]
    assert row["surface"] == "planner"
    assert row["tools"] == ["read_project_file"]
    assert row["kept_results"] == 1
    assert row["omitted_results"] == 0
    assert row["dropped_chars"] > 0
    # The number in the row is the number the model was told, not an estimate.
    assert f"[{row['dropped_chars']} characters dropped]" in rendered


def test_planner_and_responder_projections_audit_separately_without_changing_text(monkeypatch):
    calls = []
    monkeypatch.setattr(nodes, "record_audit", lambda *args, **kwargs: calls.append(kwargs))
    state = _overflow_state(_audit_session())
    direct = _render_tool_evidence({**state, "session": None})
    planner = nodes._planner_context_text(state).split("Prior tool evidence:\n", 1)[1]
    responder = nodes._responder_prompt(state, SimpleNamespace(prompts={"respond": "{{tool_evidence}}"}))

    assert planner == direct
    assert responder == direct
    assert [call["after"]["surface"] for call in calls] == ["planner", "responder"]


def test_failed_evidence_audit_does_not_change_rendered_text_or_raise(monkeypatch):
    monkeypatch.setattr(nodes, "record_audit", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("audit unavailable")))
    state = _overflow_state()
    expected = _render_tool_evidence(state)

    actual = _render_tool_evidence({**state, "session": _audit_session()}, surface="planner")

    assert actual == expected


def test_evidence_audit_does_not_contain_document_text(monkeypatch):
    calls = []
    monkeypatch.setattr(nodes, "record_audit", lambda *args, **kwargs: calls.append(kwargs))

    _render_tool_evidence(_overflow_state(_audit_session()))

    assert len(calls) == 1
    document_text = "PRIVATE_OLDEST " + "a" * 7000
    assert document_text not in json.dumps(calls[0]["after"])


def _project_row(index):
    return SimpleNamespace(
        id=index, owner_id=1, slug=f"project-{index}", name=f"Project {index}",
        purpose="p" * 400, purpose_embedding=[0.0] * 384,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), archived_at=None,
    )


def test_project_listing_stays_within_the_listing_share(monkeypatch):
    from app.chat.assistant.tools.registry import projects

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.list",
        lambda _session, owner_id=None: [_project_row(index) for index in range(MAX_ITEMS)],
    )
    result = execute_tool(SimpleNamespace(), "project.list", {}, role="admin", owner_id=1)["result"]

    assert len(result) == 10
    assert set(result[0]) == {"id", "slug", "name", "purpose", "created_at"}
    assert len(_one_result("project.list", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_project_find_projects_the_resolved_project_and_keeps_its_envelope(monkeypatch):
    from app.services.projects import ProjectCandidate, ProjectResult

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *_args, **_kwargs: ProjectResult(
            project=_project_row(1),
            candidates=[ProjectCandidate(f"project-{index}", f"Project {index}", 0.9) for index in range(3)],
            requires_approval=False,
        ),
    )
    result = execute_tool(SimpleNamespace(), "project.find", {"query": "project"}, role="admin", owner_id=1)["result"]

    assert set(result) == {"project", "candidates", "requires_approval"}
    assert set(result["project"]) == {"id", "slug", "name", "purpose", "created_at"}
    assert len(_one_result("project.find", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_project_file_listing_stays_within_the_listing_share(monkeypatch):
    files = [
        SimpleNamespace(
            id=index, filename=f"file-{index}.pdf", content_type="application/pdf", size=10_000,
            status="ready", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), url="https://example.test",
        )
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.project_files.owned_project",
        lambda *_args, **_kwargs: SimpleNamespace(id=1, slug="project"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.project_files.list_project_files",
        lambda _session, _project_id: files,
    )
    result = execute_tool(SimpleNamespace(), "list_project_files", {}, role="admin", owner_id=1)["result"]

    assert len(result["files"]) == 10
    assert len(_one_result("list_project_files", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_a_project_file_page_stays_within_the_detail_share():
    """The page the tool may ask for, serialized with its cursor ahead of the text, still fits."""
    page_limit = ProjectReadFileArgs(file_id=1).limit
    payload = {
        "file_id": 1,
        "filename": "contrato.pdf",
        "kind": "pdf",
        "chars": page_limit * 4,
        "offset": 0,
        "next_offset": page_limit,
        "truncated": True,
        "limit": page_limit,
        "text": "x" * page_limit,
    }

    assert len(_one_result("read_project_file", payload)) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_web_search_at_its_result_bound_stays_within_the_detail_share():
    results = [
        {
            "title": "t" * MAX_TITLE_LENGTH,
            "url": "https://example.test/" + "u" * (MAX_URL_LENGTH - 21),
            "snippet": "s" * MAX_SNIPPET_LENGTH,
        }
        for _ in range(MAX_RESULTS)
    ]

    # A search result set is the source for a research turn, like a fetched page: the reader bounds it
    # at 4,000 on its own, and the detail share is what a single source may spend.
    assert len(_one_result("web.search", results)) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_a_fetched_page_at_its_own_bound_stays_within_the_detail_share():
    payload = {"url": "https://example.test/page", "title": "A page", "text": "x" * MAX_PAYLOAD}

    assert len(_one_result("web.fetch", payload)) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_customer_search_and_upcoming_appointments_stay_within_the_listing_share(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.search_customers",
        lambda _session, _query, _limit: [
            SimpleNamespace(id=index, name=f"Customer {index}", state="active") for index in range(MAX_ITEMS)
        ],
    )
    customers_result = execute_tool(SimpleNamespace(), "customers.search", {"query": "a"}, role="admin")["result"]
    assert len(_one_result("customers.search", customers_result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE

    appointments = [
        SimpleNamespace(
            id=index, service="instalación de aire acondicionado split muro",
            starts_at=datetime.now(timezone.utc) + timedelta(hours=index + 1),
            ends_at=datetime.now(timezone.utc) + timedelta(hours=index + 2),
            status=SimpleNamespace(value="booked"), customer_id=index, case_id=index,
            technician_id=index, duration_minutes=60, timezone="America/Santiago",
            local_start=datetime(2026, 1, 1), technician_state=None,
            technician_state_at=None, created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 1),
        )
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_range",
        lambda *_args, **_kwargs: [(appointment, None, None, None, None) for appointment in appointments],
    )
    appointments_result = execute_tool(SimpleNamespace(), "appointments.upcoming", {}, role="admin")["result"]
    assert len(_one_result("appointments.upcoming", appointments_result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_conversations_get_detail_stays_within_the_detail_share(monkeypatch):
    max_bigint = 9_223_372_036_854_775_807
    conversation = SimpleNamespace(
        id=max_bigint, customer_id=max_bigint, wa_phone="+" + "5" * 19,
        state=SimpleNamespace(value="closed"), responsible_id=max_bigint,
        version=999_999_999, summary="S" * 5000,
        last_message_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
        created_at=datetime(2026, 1, 1, 10, 0, 0, 123456, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 2, 10, 0, 0, 123456, tzinfo=timezone.utc),
        captured_data={"private": "must not leak"},
    )
    customer = SimpleNamespace(id=max_bigint, name="C" * 200)
    monkeypatch.setattr(
        "app.services.conversations.get_conversation",
        lambda _session, _conversation_id: conversation,
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window",
        lambda _session, _conversation: {
            "open": True,
            "latest_inbound_id": max_bigint,
            "latest_inbound_at": datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=timezone.utc),
            "expires_at": datetime(2026, 1, 2, 12, 0, 0, 123456, tzinfo=timezone.utc),
        },
    )
    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: customer),
        "conversations.get", {"conversation_id": max_bigint}, role="admin",
    )["result"]

    assert len(_one_result("conversations.get", result)) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_cases_get_detail_stays_within_the_detail_share(monkeypatch):
    max_bigint = 9_223_372_036_854_775_807
    stamp = datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc)
    case = SimpleNamespace(
        id=max_bigint, customer_id=max_bigint, conversation_id=max_bigint,
        origin_case_id=max_bigint, service="S" * 100, summary="M" * 20000,
        amount=Decimal("99999999.99"), status="S" * 50, priority="P" * 20,
        emergency=True, responsible_id=max_bigint, created_at=stamp,
        escalated_at=stamp, closed_at=stamp, evaluation_started_at=stamp,
        evaluation_started_by="E" * 100, archived_at=stamp, notified_at=stamp,
        acknowledged_at=stamp, ack_by="A" * 100, reminder_count=999_999_999,
        bundle={"private": "must not leak"},
    )
    monkeypatch.setattr(
        "app.services.cases.get_case",
        lambda _session, _case_id: case,
    )
    result = execute_tool(
        SimpleNamespace(), "cases.get", {"case_id": max_bigint}, role="admin"
    )["result"]

    assert len(_one_result("cases.get", result)) <= _TOOL_EVIDENCE_LIMIT * _DETAIL_EVIDENCE_SHARE


def test_failed_messages_listing_stays_within_the_listing_share(monkeypatch):
    max_bigint = 9_223_372_036_854_775_807
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.get_hours_timezone",
        lambda _session: "America/Santiago",
    )
    rows = [
        (SimpleNamespace(
            id=max_bigint - index, conversation_id=max_bigint,
            msg_type=SimpleNamespace(value="contacts"), text="T" * 500,
            delivery_status=SimpleNamespace(value="failed"), delivery_error="E" * 500,
            delivery_attempts=9_999_999_999,
            last_attempt_at=datetime(2026, 1, 1, 12, 34, tzinfo=timezone.utc),
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ), SimpleNamespace(id=max_bigint, customer_id=max_bigint))
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.conversations.list_failed_messages",
        lambda _session, **_kwargs: rows,
    )
    monkeypatch.setattr(
        "app.services.conversations.latest_inbound_times",
        lambda _session, _ids: {},
    )
    monkeypatch.setattr(
        "app.services.conversations.retry_eligibility",
        lambda *_args, **_kwargs: SimpleNamespace(eligible=False),
    )
    result = execute_tool(
        SimpleNamespace(
            get=lambda _model, _cid: SimpleNamespace(
                merged_into_customer_id=None, archived_at=None
            )
        ),
        "conversations.failed_messages",
        {"limit": MAX_ITEMS},
        role="admin",
    )["result"]

    assert len(result["rows"]) == MAX_ITEMS
    assert len(_one_result("conversations.failed_messages", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_users_assignable_listing_stays_within_the_listing_share(monkeypatch):
    max_bigint = 9_223_372_036_854_775_807
    rows = [
        SimpleNamespace(
            id=max_bigint - index, username="U" * 100, name="N" * 200,
            role=SimpleNamespace(value="tecnico"),
        )
        for index in range(MAX_ITEMS)
    ]
    monkeypatch.setattr(
        "app.services.users.list_assignable_users",
        lambda _session, **_kwargs: rows,
    )
    actor = SimpleNamespace(id=1, role="admin")
    result = execute_tool(
        SimpleNamespace(get=lambda model, ident: actor),
        "users.assignable", {"domain": "cases", "limit": MAX_ITEMS},
        role="admin", owner_id=1,
    )["result"]

    assert len(result["users"]) == MAX_ITEMS
    assert len(_one_result("users.assignable", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE


def test_operational_history_listing_at_limit_stays_within_the_listing_share(monkeypatch):
    max_bigint = 9_223_372_036_854_775_807
    cases_rows = [
        SimpleNamespace(
            id=max_bigint - index, service="S" * 100, priority="P" * 20,
            status="S" * 50, summary="M" * 1000,
            created_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 2, 12, 30, 45, 123456, tzinfo=timezone.utc),
            amount=Decimal("99999999.99"),
            archived_at=datetime(2026, 1, 3, 12, 30, 45, 123456, tzinfo=timezone.utc),
            responsible_id=max_bigint,
        )
        for index in range(20)
    ]
    appointment_rows = [
        SimpleNamespace(
            id=max_bigint - index, service="S" * 100,
            status=SimpleNamespace(value="completed"),
            starts_at=datetime(2026, 1, 1, 12, 30, 45, 123456, tzinfo=timezone.utc),
            ends_at=datetime(2026, 1, 2, 12, 30, 45, 123456, tzinfo=timezone.utc),
            local_start=datetime(2026, 1, 2, 10, 0, 0, 123456),
            timezone="T" * 100,
        )
        for index in range(20)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_cases_for_customer",
        lambda _session, _customer_id, _limit: cases_rows,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_customer",
        lambda _session, _customer_id: appointment_rows,
    )
    result = execute_tool(
        SimpleNamespace(),
        "customers.operational_history",
        {"customer_id": max_bigint, "limit": MAX_ITEMS},
        role="admin",
    )["result"]

    assert len(result["cases"]) == len(result["appointments"]) == 8
    assert result["has_more"] == {"cases": True, "appointments": True}
    assert len(_one_result("customers.operational_history", result)) <= _TOOL_EVIDENCE_LIMIT * _LISTING_EVIDENCE_SHARE
