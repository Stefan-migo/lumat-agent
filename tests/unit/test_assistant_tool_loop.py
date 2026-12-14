"""Contracts for narrating a completed panel assistant tool call."""

import json
from types import SimpleNamespace

import pytest

from app.chat.assistant.graph import END, _after_cost_gate, _after_execute, _after_guardrails, _after_tool_loop, build_assistant_graph, run_assistant
from app.chat.assistant.tools.registry import ToolExecutionError, ToolValidationError
from app.chat.assistant.nodes import (
    MAX_ASSISTANT_TOOL_STEPS,
    _TOOL_EVIDENCE_LIMIT,
    _context_text,
    _render_tool_evidence,
    execute,
    memory_bootstrap,
    guardrails,
    plan_llm,
    tool_loop_head,
    verify_effects,
)


def _tool_state(**overrides):
    state = {
        "thread_id": 7,
        "run_id": "run-tool-loop",
        "content": "Find Ana",
        "plan": {
            "kind": "tool",
            "tool": "customers.search",
            "arguments": {"query": "Ana"},
            "requires_approval": False,
        },
        "guardrails": {"cost_allowed": True},
        "evidence": [],
    }
    state.update(overrides)
    return state


def _client(calls, plans, text="Ana is a customer"):
    plan_index = 0

    def create(**kwargs):
        nonlocal plan_index
        calls.append(kwargs)
        if kwargs.get("stream"):
            return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])]
        plan = plans[plan_index]
        plan_index += 1
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=plan))])

    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create)
        )
    )


def _streaming_client(calls, text="Ana is a customer"):
    return _client(calls, [], text)


def test_completed_tool_routes_through_opt_in_loop_head():
    graph = build_assistant_graph()
    edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}

    assert ("execute_tool", "tool_loop_head") in edges
    assert ("tool_loop_head", "plan_llm") in edges
    assert ("tool_loop_head", "respond_stream") not in edges
    assert ("tool_loop_head", "verify_effects") in edges
    assert ("verify_effects", "respond_stream") in edges
    assert ("tool_loop_head", "assemble_context") not in edges
    assert ("tool_loop_head", "panel_cost_gate") not in edges
    assert all(source != "cortex_turn" and target != "cortex_turn" for source, target in edges)


def test_memory_bootstrap_is_on_initial_plan_path_only():
    graph = build_assistant_graph()
    edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}

    assert ("panel_cost_gate", "memory_bootstrap") in edges
    assert ("memory_bootstrap", "plan_llm") in edges
    assert ("tool_loop_head", "memory_bootstrap") not in edges
    assert _after_cost_gate({"cost_mode": "blocked"}) == "evidence"
    assert _after_cost_gate({"cost_mode": "normal"}) == "memory_bootstrap"


def test_memory_bootstrap_adds_bounded_own_memory_context_not_tool_evidence(monkeypatch):
    calls = []

    def read(_session, name, arguments, **kwargs):
        calls.append((name, arguments, kwargs))
        return {"tool": name, "status": "completed", "result": [{"contenido": "remembered"}]}

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", read)
    state = {"thread_id": 7, "user_id": 2, "session": object(), "tool_results": [], "tool_steps": 0, "context": {"items": []}}
    result = memory_bootstrap(state)
    merged = {**state, **result}

    assert len(calls) == 1
    assert calls[0][0] == "memory.read"
    assert calls[0][1]["scope"] == "own"
    assert merged["tool_results"] == []
    assert len(merged["context"]["items"]) == 1
    memory_context = merged["context"]["items"][0]
    assert memory_context["source"] == "own_memory"
    assert "project/thread memory read by the harness before this turn" in memory_context["content"].lower()
    assert "not the result of any tool of this turn" in memory_context["content"].lower()
    assert "remembered" in memory_context["content"]
    assert _render_tool_evidence(merged) == ""
    client = _client(calls, ['{"kind":"respond","tool":null,"arguments":{},"summary":"Done","requires_approval":false}'])
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)
    plan_llm({**merged, "content": "What do you remember?", "plan": None})
    assert "remembered" in calls[-1]["messages"][-1]["content"]
    assert merged.get("tool_steps", 0) == 0
    assert "tool_result" not in result
    monkeypatch.setattr("app.chat.assistant.nodes.run_verification", lambda **_kwargs: pytest.fail("bootstrap read must not require verification"))
    assert verify_effects(merged) == {}

    from app.chat.assistant.verification import verification_required

    assert verification_required(dispatched_tools=[]) == (False, "not-required")
    assert verification_required(dispatched_tools=["memory.update"]) == (True, "effect-tool")


def test_memory_bootstrap_empty_and_missing_scope_are_noop(monkeypatch):
    from app.chat.assistant.nodes import assemble_context_node

    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *_args, **_kwargs: {"tool": "memory.read", "status": "completed", "result": []},
    )
    state = {"thread_id": 7, "user_id": 2, "session": object(), "tool_results": [], "context": {"items": []}, "status": "planned"}
    assert memory_bootstrap(state) == {}
    assert memory_bootstrap({**state, "session": None}) == {}
    assert memory_bootstrap({**state, "thread_id": None}) == {}
    assert "memory" not in assemble_context_node({"session": None, "context": {"items": [], "meta": {}}})["context"]


def test_memory_bootstrap_failure_does_not_change_turn_or_verification(monkeypatch):
    from app.chat.assistant.nodes import ToolExecutionError, ToolValidationError
    from app.chat.assistant.verification import verification_required

    for error in (ToolExecutionError("unavailable"), ToolValidationError("invalid")):
        def fail(*_args, _error=error, **_kwargs):
            raise _error

        monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", fail)
        state = {"thread_id": 7, "user_id": 2, "session": object(), "tool_results": [], "tool_steps": 0, "status": "planned"}
        assert memory_bootstrap(state) == {}
        assert state["status"] == "planned"
        assert state["tool_steps"] == 0
        assert verification_required(dispatched_tools=["memory.read"]) == (False, "not-required")


def test_verify_effects_is_noop_without_gate(monkeypatch):
    monkeypatch.setattr("app.chat.assistant.nodes.run_verification", lambda **_kwargs: pytest.fail("unexpected verifier call"))
    assert verify_effects({"tool_results": [], "evidence": []}) == {}


def test_verify_effects_runs_for_memory_update_and_binds_read_only_executor(monkeypatch):
    captured = {}

    def verify(**kwargs):
        captured.update(kwargs)
        with pytest.raises(Exception):
            kwargs["tool_executor"]("project.create", {})
        return SimpleNamespace(status="failed", reason="not found")

    monkeypatch.setattr("app.chat.assistant.nodes.run_verification", verify)
    state = _tool_state(
        plan={"success_criterion": "Memory changed"},
        tool_results=[{"tool": "memory.update", "arguments": {"id": 4}, "result": {"status": "completed"}}],
        evidence=[{"tool": "memory.update", "status": "completed"}],
        session=object(), user_id=9, effective={"project_id": 12},
    )
    result = verify_effects(state)
    assert result["verification"] == {
        "required": True, "gate_reason": "effect-tool", "status": "failed", "detail": "not found"
    }
    assert captured["steps"] == state["tool_results"]


def test_verify_effects_runs_for_the_admin_handoff_signal(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.nodes.run_verification",
        lambda **_kwargs: SimpleNamespace(status="unverifiable", reason="no-observable-criterion"),
    )
    state = _tool_state(
        sdb_requested=True,
        tool_results=[{"tool": "assistant.capabilities", "arguments": {}, "result": {"tool_count": 1}}],
        evidence=[],
    )

    result = verify_effects(state)

    assert result["verification"] == {
        "required": True,
        "gate_reason": "handoff",
        "status": "unverifiable",
        "detail": "no-observable-criterion",
    }


@pytest.mark.parametrize("status", ["failed", "unverifiable"])
def test_failed_verification_qualification_is_deterministic_and_streamed(monkeypatch, status):
    calls = []
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls, "Done"))
    state = _tool_state(
        status="completed", verification={"required": True, "status": status, "detail": "not visible"},
        tool_results=[{"tool": "memory.update", "arguments": {}, "result": {"status": "completed"}}],
        on_token=lambda token: calls.append(token),
    )
    result = execute(state)
    assert result["response"].endswith(f"verification: {status} — not visible")
    assert calls[-1] == f"\n\nThe effect ran. verification: {status} — not visible"


def test_confirmed_verification_has_no_qualification():
    result = execute(_tool_state(status="responding", verification={"required": True, "status": "confirmed", "detail": "ok"}))
    assert "verification:" not in result["response"].lower()


def test_opted_in_turn_executes_two_tools_and_narrates_combined_evidence(monkeypatch):
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"Find memory","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name) or {
            "tool": tool_name,
            "status": "completed",
            "result": [{"evidence": tool_name}],
        },
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-tool-loop", on_token=lambda _token: None
    )

    assert handler_calls == ["customers.search", "memory.search"]
    assert len([call for call in calls if not call.get("stream")]) == 2
    assert final["response"] == "Ana is a customer"
    planner_calls = [call for call in calls if not call.get("stream")]
    planner_prompt = planner_calls[-1]["messages"][-1]["content"]
    responder_prompt = calls[-1]["messages"][-1]["content"]
    assert '"customers.search"' in planner_prompt
    assert responder_prompt.count('[{"evidence": "customers.search"}]') == 1
    assert responder_prompt.count('[{"evidence": "memory.search"}]') == 1


def test_chained_turn_publishes_planning_after_first_execution(monkeypatch):
    calls = []
    stages = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"Find memory","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: {
            "tool": tool_name,
            "status": "completed",
            "result": [{"evidence": tool_name}],
        },
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    run_assistant(
        thread_id=7,
        user_id=1,
        content="Find Ana",
        run_id="run-stage-loop",
        on_token=lambda _token: None,
        on_stage=stages.append,
    )

    first_executing = stages.index("executing")
    assert "planning" in stages[first_executing + 1:]


def test_replan_keeps_newest_tool_evidence_within_budget(monkeypatch):
    calls = []
    marker = "NEWEST_RESULT_MARKER"
    plans = ['{"kind":"respond","tool":null,"arguments":{},"summary":"Done","requires_approval":false}']

    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    plan_llm(
        {
            "content": "Find Ana",
            "context": {"items": [], "meta": {}},
            "tool_results": [
                # Oversized on purpose: the property is that the newest result survives the brake and
                # the older one is named as omitted, whatever the ceiling happens to be.
                {"result": [{"evidence": "customers.search", "payload": "x" * (_TOOL_EVIDENCE_LIMIT + 2_000)}]},
                {"result": [{"evidence": "memory.search", "marker": marker}]},
            ],
        }
    )

    evidence = calls[-1]["messages"][-1]["content"].split("Prior tool evidence:\n", 1)[1]
    assert marker in evidence
    assert "1 earlier tool result(s) omitted" in evidence
    assert len(evidence) <= _TOOL_EVIDENCE_LIMIT


def test_replan_marker_never_cuts_the_newest_result(monkeypatch):
    calls = []
    marker = "NEWEST_RESULT_MARKER"
    plans = ['{"kind":"respond","tool":null,"arguments":{},"summary":"Done","requires_approval":false}']

    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    # The middle result fills the budget almost exactly and the oldest is dropped, so the
    # omission marker gets prepended. Budgeting it outside the limit made the final cut
    # remove the newest result instead of older evidence.
    state = {
        "content": "Find Ana",
        "context": {"items": [], "meta": {}},
        "tool_results": [
            {"result": [{"evidence": "kb.retrieve", "pad": "o" * 10_000}]},
            {"result": [{"evidence": "customers.search", "pad": "m" * 3_870}]},
            {"result": [{"evidence": "memory.search", "tail": marker}]},
        ],
    }
    plan_llm(state)

    evidence = calls[-1]["messages"][-1]["content"].split("Prior tool evidence:\n", 1)[1]
    assert marker in evidence
    assert "earlier tool result(s) omitted" in evidence
    # The bound applies to the evidence block itself, not to the prompt text that follows it, so it
    # is measured on the block instead of on the split tail.
    assert len(_render_tool_evidence(state)) <= _TOOL_EVIDENCE_LIMIT


def test_cap_refuses_the_step_after_the_budget(monkeypatch):
    calls = []
    handler_calls = []
    # One follow-up-requesting plan per allowed step, so the chain runs the whole
    # budget and only the step *after* it is refused.
    plans = [
        json.dumps({
            "kind": "tool", "tool": "customers.search", "arguments": {"query": f"Ana {step}"},
            "summary": "Find Ana", "requires_approval": False, "follow_up": True,
        })
        for step in range(MAX_ASSISTANT_TOOL_STEPS)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name)
        or {"tool": tool_name, "status": "completed", "result": [{"evidence": tool_name}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-cap", on_token=lambda _token: None
    )

    assert len(handler_calls) == MAX_ASSISTANT_TOOL_STEPS
    assert final["cap_reached"] is True

    state = _tool_state(tool_steps=MAX_ASSISTANT_TOOL_STEPS, plan={**_tool_state()["plan"], "follow_up": True})

    assert _after_tool_loop(state) == "verify_effects"
    result = tool_loop_head(state)
    assert result["cap_reached"] is True
    assert result["status"] == "completed"


def test_three_step_chain_completes_within_the_budget(monkeypatch):
    """S7/T6: the iteration budget fits a 3-step chain -- it runs all three steps in one
    turn and is not capped."""
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"s1","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"s2","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"s3","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name)
        or {"tool": tool_name, "status": "completed", "result": [{"evidence": tool_name}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-three-step", on_token=lambda _token: None
    )

    assert handler_calls == ["customers.search", "memory.search", "customers.search"]
    assert final["tool_steps"] == 3
    assert final.get("cap_reached", False) is False


def test_five_step_customer_read_chain_completes_without_reaching_the_cap(monkeypatch):
    calls = []
    executed = []
    steps = [
        ("customers.list", {"limit": 20, "offset": offset})
        for offset in (0, 20, 40)
    ] + [
        ("customers.search", {"query": "Marcela Fuentes"}),
        ("customers.operational_history", {"customer_id": 1}),
    ]
    plans = [
        json.dumps({
            "kind": "tool", "tool": tool, "arguments": arguments,
            "summary": f"step {index}", "requires_approval": False,
            "follow_up": index < len(steps) - 1,
        })
        for index, (tool, arguments) in enumerate(steps)
    ]

    def execute_tool(_session, tool, arguments, **_kwargs):
        executed.append((tool, arguments))
        return {"tool": tool, "status": "completed", "result": []}

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="List and search customers", run_id="run-five-steps",
        on_token=lambda _token: None,
    )

    assert executed == steps, (final.get("plan"), final.get("execution_stall"), final.get("tool_steps"), final.get("guardrails"))
    assert final["tool_steps"] == 5
    assert final.get("cap_reached", False) is False


def test_cap_is_recorded_only_when_follow_up_is_still_requested():
    completed_state = _tool_state(
        tool_steps=MAX_ASSISTANT_TOOL_STEPS,
        plan={**_tool_state()["plan"], "follow_up": False},
    )

    result = tool_loop_head(completed_state)

    assert "cap_reached" not in result
    assert result["status"] == "completed"

    capped_state = _tool_state(
        tool_steps=MAX_ASSISTANT_TOOL_STEPS,
        plan={**_tool_state()["plan"], "follow_up": True},
    )

    result = tool_loop_head(capped_state)

    assert result["cap_reached"] is True
    assert result["status"] == "completed"


def test_non_opted_in_turn_keeps_one_planner_call_and_one_execution(monkeypatch):
    calls = []
    handler_calls = []
    plans = ['{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false}']
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name)
        or {"tool": tool_name, "status": "completed", "result": [{"name": "Ana"}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    run_assistant(thread_id=7, user_id=1, content="Find Ana", run_id="run-single", on_token=lambda _token: None)

    assert handler_calls == ["customers.search"]
    assert len([call for call in calls if not call.get("stream")]) == 1


@pytest.mark.parametrize("flipped_mode", ["conservative", "blocked"])
def test_cost_mode_flip_stops_loop_before_second_planner(monkeypatch, flipped_mode):
    calls = []
    handler_calls = []
    cost_calls = 0
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"Find memory","requires_approval":false,"follow_up":true}',
    ]

    def thread_cost(_session, _thread_id):
        nonlocal cost_calls
        cost_calls += 1
        return (0.0, "normal") if cost_calls == 1 else (100.0, flipped_mode)

    monkeypatch.setattr("app.chat.assistant.graph.assemble_context_node", lambda _state: {"context": {"items": [], "meta": {}}})
    monkeypatch.setattr("app.chat.assistant.nodes.internal_thread_cost_state", thread_cost)
    monkeypatch.setattr("app.chat.assistant.nodes.daily_cost_state", lambda _session: (0.0, "normal"))
    monkeypatch.setattr("app.chat.assistant.nodes.maybe_alert_owner", lambda *args, **kwargs: False)
    monkeypatch.setattr("app.chat.assistant.nodes.internal_thread_spend", lambda *args: 0.0)
    monkeypatch.setattr("app.chat.assistant.nodes.daily_spend", lambda *args: 0.0)
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name)
        or {"tool": tool_name, "status": "completed", "result": [{"evidence": "Ana"}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7,
        user_id=1,
        content="Find Ana",
        run_id=f"run-cost-{flipped_mode}",
        session=SimpleNamespace(in_transaction=lambda: False),
        on_token=lambda _token: None,
    )

    assert handler_calls == ["memory.read", "customers.search"]
    assert len([call for call in calls if not call.get("stream")]) == 1
    assert final["response"] == "Ana is a customer"
    assert final["guardrails"]["decision"] == "loop_cost_stopped"


def test_sessionless_normal_cost_mode_keeps_two_step_chain(monkeypatch):
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"Find memory","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, tool_name, *_args, **_kwargs: handler_calls.append(tool_name)
        or {"tool": tool_name, "status": "completed", "result": [{"evidence": tool_name}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    run_assistant(thread_id=7, user_id=1, content="Find Ana", run_id="run-normal", on_token=lambda _token: None)

    assert handler_calls == ["customers.search", "memory.search"]
    assert len([call for call in calls if not call.get("stream")]) == 2


def test_autonomous_write_turn_chains_in_loop(monkeypatch):
    """T2/S3: a class-B write that opted into a follow-up keeps the chain going with no
    approval prompt. U1's read-only-only loop is exactly what T2 reopens."""
    calls = []
    handler_calls = []
    plans = [
        json.dumps(
            {
                "kind": "tool",
                "tool": "memory.write",
                "arguments": {"titulo": "N", "contenido": "Content", "topic_key": "agent:test", "tipo": "discovery"},
                "summary": "Write memory",
                "requires_approval": False,
                "follow_up": True,
            }
        ),
        '{"kind":"tool","tool":"memory.search","arguments":{"query":"Ana"},"summary":"Find memory","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, name, *_args, **_kwargs: handler_calls.append(name)
        or {"tool": name, "status": "completed", "result": [{"name": "Ana"}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    run_assistant(
        thread_id=7, user_id=1, content="Save Ana", run_id="run-write-close", on_token=lambda _token: None
    )

    assert handler_calls == ["memory.write", "memory.search"]
    assert len([call for call in calls if not call.get("stream")]) == 2


def test_read_only_tool_with_follow_up_still_chains():
    state = _tool_state(tool_steps=1, plan={**_tool_state()["plan"], "follow_up": True})

    result = tool_loop_head(state)

    assert result["status"] == "planned"
    assert _after_tool_loop(result) == "plan_llm"


def test_identical_repeated_tool_plan_stops_and_records_stall():
    state = _tool_state(
        tool_steps=1,
        tool_results=[{"tool": "customers.search", "arguments": {"query": "Ana"}, "status": "completed"}],
        plan={**_tool_state()["plan"], "follow_up": True},
    )

    result = guardrails(state)

    assert result["execution_stall"] == "repeated_tool_call"
    assert result["plan"]["kind"] == "respond"
    assert result["status"] == "responding"


def test_repeat_guard_treats_explicit_default_offset_as_the_same_call():
    state = _tool_state(
        tool_steps=1,
        tool_results=[{"tool": "customers.list", "arguments": {"limit": 20}, "status": "completed"}],
        plan={
            "kind": "tool", "tool": "customers.list", "arguments": {"limit": 20, "offset": 0},
            "requires_approval": False, "follow_up": True,
        },
    )

    result = guardrails(state)

    assert result["execution_stall"] == "repeated_tool_call"
    assert result["status"] == "responding"


def test_repeat_guard_allows_a_different_customer_page():
    state = _tool_state(
        tool_steps=1,
        tool_results=[{"tool": "customers.list", "arguments": {"limit": 20}, "status": "completed"}],
        plan={
            "kind": "tool", "tool": "customers.list", "arguments": {"limit": 20, "offset": 20},
            "requires_approval": False, "follow_up": True,
        },
    )

    result = guardrails(state)

    assert result.get("execution_stall") is None
    assert result["status"] == "executing"


def test_advanced_tool_plan_continues_even_with_prior_tool_results():
    state = _tool_state(
        tool_steps=1,
        tool_results=[{"tool": "customers.search", "arguments": {"query": "Ana"}, "status": "completed"}],
        plan={"kind": "tool", "tool": "memory.search", "arguments": {"query": "Ana"}, "follow_up": True},
    )

    assert guardrails(state)["status"] == "executing"
    assert tool_loop_head(state)["status"] == "planned"


@pytest.mark.parametrize("tool_name", ["customers.list", "customers.search"])
def test_customer_search_payload_remains_a_list_of_public_rows(monkeypatch, tool_name):
    from app.chat.assistant.tools.registry import SearchArgs, _search_customers

    matching = [
        SimpleNamespace(id=index, name=f"Customer {index}", state="active", phone_e164="private")
        for index in range(3)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.search_customers",
        lambda _session, _query, limit: matching[:limit],
    )

    rows = _search_customers(None, SearchArgs(limit=2, offset=1))

    assert isinstance(rows, list)
    assert rows == [
        {"id": 1, "name": "Customer 1", "state": "active"},
        {"id": 2, "name": "Customer 2", "state": "active"},
    ]
    assert set(rows[0]) == {"id", "name", "state"}


def test_tool_evidence_headers_name_tool_status_and_arguments():
    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({"tool_results": [{
        "tool": "customers.search", "status": "completed", "arguments": {"query": "Ana"},
        "result": [{"name": "Ana"}],
    }]})

    assert "tool=customers.search" in evidence
    assert "status=completed" in evidence
    assert 'arguments={"query": "Ana"}' in evidence
    assert '[{"name": "Ana"}]' in evidence


def test_single_oversized_tool_payload_announces_dropped_character_count():
    import re

    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({"tool_results": [{
        "tool": "project.find", "status": "completed", "arguments": {},
        "result": {"padding": "x" * (_TOOL_EVIDENCE_LIMIT + 500)},
    }]})

    assert len(evidence) <= _TOOL_EVIDENCE_LIMIT
    match = re.search(r"\[(\d+) characters dropped\]", evidence)
    assert match, "single-payload truncation must announce the number of characters dropped"
    payload = {"padding": "x" * (_TOOL_EVIDENCE_LIMIT + 500)}
    visible_payload = evidence.split("\n", 1)[1].rsplit("[", 1)[0]
    assert int(match.group(1)) == len(json.dumps(payload, ensure_ascii=False)) - len(visible_payload)


def test_tool_evidence_keeps_inventory_for_omitted_payloads():
    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({"tool_results": [
        {"tool": "project.find", "status": "completed", "arguments": {"query": "A"}, "result": {"padding": "x" * (_TOOL_EVIDENCE_LIMIT + 500)} },
        {"tool": "appointments.upcoming", "status": "degraded", "arguments": {"limit": 3}, "result": [{"appointment": 1}]},
        {"tool": "memory.search", "status": "completed", "arguments": {"query": "B"}, "result": [{"memory": 1}]},
    ]})

    assert "project.find" in evidence
    assert "appointments.upcoming" in evidence
    assert "memory.search" in evidence
    assert "status=completed" in evidence
    assert "status=degraded" in evidence
    assert "earlier tool result(s) omitted" in evidence
    assert len(evidence) <= _TOOL_EVIDENCE_LIMIT


def _capability_line(name, description, access="read-only"):
    return f"{name} — {description} ({access})"


def test_capability_evidence_reports_names_without_registry_descriptions():
    """S1/T1: the responder shares one budget across every executed step, and the full inventory text
    at 38 tools left no room for the step beside it. The projection keeps the count, every name and
    its access class; the descriptions stay where they are already read, the planner's catalog."""
    payload = {
        "tool_count": 3,
        "capabilities": "Available in this turn's scope:\n" + "\n".join([
            _capability_line("customers.search", "Search customer records. Use offset to page forward through results."),
            _capability_line("artifact.delete", "Delete an artifact and all of its versions.", "write"),
            _capability_line("settings.update", "Propose a live chatbot settings change for approval.", "write"),
        ]),
    }

    evidence = _render_tool_evidence({"tool_results": [
        {"tool": "assistant.capabilities", "status": "completed", "arguments": {}, "result": payload},
    ]})

    assert '"tool_count": 3' in evidence
    for name in ("customers.search", "artifact.delete", "settings.update"):
        assert name in evidence
    assert "Search customer records" not in evidence
    assert "Propose a live chatbot settings change" not in evidence
    # The access class is what tells the operator whether the assistant can act alone.
    assert evidence.count("(read-only)") == 1
    assert evidence.count("(write)") == 2


def test_capability_evidence_leaves_room_for_the_steps_beside_it():
    """S2/S4/S5: the relation the budget comment used to carry is a test now, and every size comes
    from the real catalog and from _TOOL_EVIDENCE_LIMIT. A catalog that outgrows the budget fails
    here, cheaply, instead of evicting a step in the full suite."""
    from app.chat.assistant.tools.registry import MAX_ITEMS, CapabilitiesArgs, _assistant_capabilities
    from app.services.prompts import load_assistant_config

    whitelist = load_assistant_config().tools_whitelist
    # The inventory is above the generic item bound, so projecting it as a returned list would drop
    # every tool past the twentieth without a word.
    assert len(whitelist) > MAX_ITEMS
    capability = {
        "tool": "assistant.capabilities",
        "status": "completed",
        "arguments": {},
        "result": _assistant_capabilities(None, CapabilitiesArgs(), whitelist=frozenset(whitelist)),
    }

    alone = _render_tool_evidence({"tool_results": [capability]})
    for name in whitelist:
        assert name in alone
    # S5: the inventory may spend at most half the shared budget, so the rest of the turn has room.
    assert len(alone) <= _TOOL_EVIDENCE_LIMIT // 2

    turn = _render_tool_evidence({"tool_results": [
        capability,
        {"tool": "dashboard.summary", "status": "completed", "arguments": {"window_days": 7}, "result": {"contacts": 12}},
        {"tool": "customers.search", "status": "completed", "arguments": {"query": "ana"}, "result": [{"name": "Ana"}]},
    ]})
    assert len(turn) <= _TOOL_EVIDENCE_LIMIT
    # The step the old 4,500 ceiling evicted.
    assert '"contacts"' in turn


def test_stalled_chain_is_explained_with_tools_already_run():
    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({
        "execution_stall": "repeated_tool_call",
        "tool_results": [{"tool": "project.find", "status": "completed", "arguments": {}, "result": [{"id": 1}]}],
    })

    assert "chain stopped" in evidence.lower()
    assert "repeated_tool_call" in evidence
    assert "project.find" in evidence


def test_planner_evidence_explains_full_customer_page_advancement():
    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({
        "tool_results": [{
            "tool": "customers.list",
            "arguments": {"limit": 2},
            "result": [{"id": 1}, {"id": 2}],
        }],
    })

    assert '"id": 1' in evidence
    assert "limit=2" in evidence
    assert "offset=0" in evidence
    assert "returned=2" in evidence
    assert "next offset=2" in evidence
    assert "Repeating the same page advances nothing" in evidence


def test_planner_evidence_does_not_suggest_advancement_for_short_customer_page():
    from app.chat.assistant.nodes import _render_tool_evidence

    evidence = _render_tool_evidence({
        "tool_results": [{
            "tool": "customers.search",
            "arguments": {"query": "Ana", "limit": 2, "offset": 2},
            "result": [{"id": 3}],
        }],
    })

    assert "returned=1" in evidence
    assert "short page" in evidence
    assert "next offset=" not in evidence


def test_step_two_write_plan_gets_its_own_approval(monkeypatch):
    """T2/S2: a class-A write at step 2+ no longer ends the turn; it pauses with a fresh
    approval bound to its own arguments."""
    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"automation.create_rule"})
    state = _tool_state(
        tool_steps=1,
        plan={
            "kind": "tool", "tool": "automation.create_rule",
            "arguments": {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}},
            "summary": "Create rule", "requires_approval": True, "follow_up": False,
        },
    )

    result = guardrails(state)

    assert result["status"] == "approval_pending"
    assert result["guardrails"]["decision"] == "approval_pending"
    assert result["guardrails"]["approval_required"] is True
    assert result["approval"]["status"] == "pending"
    assert result["approval"]["tool"] == "automation.create_rule"


def test_rejecting_a_class_a_write_audits_without_executing(monkeypatch):
    from app.chat.assistant.approval import issue_approval
    from app.services import agent_chat

    plan = {
        "tool": "automation.create_rule",
        "arguments": {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}},
    }
    approval = issue_approval(plan)
    audits = []
    message = SimpleNamespace(status="processed")
    thread = SimpleNamespace(id=9, active_run_id="run", current_plan=plan, assistant_state={"approval": approval})

    class Session:
        def execute(self, *_args, **_kwargs):
            return SimpleNamespace(scalar_one_or_none=lambda: 9)

        def refresh(self, _thread):
            pass

        def scalar(self, _query):
            return message

        def flush(self):
            pass

    monkeypatch.setattr(agent_chat, "record_audit", lambda session, **kwargs: audits.append(kwargs))
    result = agent_chat.approve_plan(Session(), thread, SimpleNamespace(username="admin", role="admin"), "run", approval["token"], reject=True)

    assert result is message
    assert message.status == "rejected"
    assert [item["action"] for item in audits] == ["internal_chat.approval_rejected"]


def test_graph_pauses_step_two_class_a_write_for_its_own_approval(monkeypatch):
    """T2/S1+S2: the chain reaches the second step inside the same turn, and that step's
    class-A write pauses with a fresh approval instead of ending the turn."""
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        json.dumps({
            "kind": "tool",
            "tool": "automation.create_rule",
            "arguments": {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}},
            "summary": "Write",
            "requires_approval": True,
            "follow_up": False,
        }),
    ]
    issued = []
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, name, *_args, **_kwargs: handler_calls.append(name)
        or {"tool": name, "status": "completed", "result": [{"name": "Ana"}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "app.chat.assistant.approval.issue_approval",
        lambda plan: issued.append(plan) or {"status": "pending"},
    )
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-write-chain", on_token=lambda _token: None
    )

    assert handler_calls == ["customers.search"]
    assert final["status"] == "approval_pending"
    assert final["approval"] == {"status": "pending"}
    assert [plan["tool"] for plan in issued] == ["automation.create_rule"]
    assert [call for call in calls if call.get("stream")] == []


def test_graph_runs_step_two_class_b_write_in_loop(monkeypatch):
    """T2/S3: the bounded autonomous class keeps running inside the chain with no
    per-step approval."""
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"Find Ana","requires_approval":false,"follow_up":true}',
        json.dumps({
            "kind": "tool",
            "tool": "memory.write",
            "arguments": {"titulo": "N", "contenido": "Content", "topic_key": "agent:test", "tipo": "discovery"},
            "summary": "Write",
            "requires_approval": False,
            "follow_up": False,
        }),
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, name, *_args, **_kwargs: handler_calls.append(name)
        or {"tool": name, "status": "completed", "result": [{"name": "Ana"}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-write-chain-b", on_token=lambda _token: None
    )

    assert handler_calls == ["customers.search", "memory.write"]
    assert final["status"] == "completed"
    assert final["tool_steps"] == 2
    assert final["tool_results"][-1]["tool"] == "memory.write"


def test_write_with_follow_up_chains_and_spends_its_approval():
    """T2/S1+S2: a write that opted into a follow-up continues the chain, and the approval
    that authorized it does not carry into the next plan."""
    state = _tool_state(
        tool_steps=1,
        plan={**_tool_state()["plan"], "tool": "settings.update", "follow_up": True},
        approval={"status": "consumed"},
    )

    result = tool_loop_head(state)

    assert result["status"] == "planned"
    assert result["approval"] is None
    assert _after_tool_loop(result) == "plan_llm"


def test_write_without_follow_up_still_ends_the_turn():
    """S4 regression: a write that did not opt into a follow-up ends the turn as before."""
    state = _tool_state(
        tool_steps=1,
        plan={**_tool_state()["plan"], "tool": "settings.update", "follow_up": False},
    )

    assert tool_loop_head(state) == {"status": "completed"}


def test_write_chain_stops_at_the_iteration_cap():
    """T2/S7: the cap still terminates a chain that keeps requesting follow-ups."""
    state = _tool_state(
        tool_steps=MAX_ASSISTANT_TOOL_STEPS,
        plan={**_tool_state()["plan"], "tool": "settings.update", "follow_up": True},
    )

    result = tool_loop_head(state)

    assert result["status"] == "completed"
    assert result["cap_reached"] is True


def test_step_two_write_with_a_spent_approval_gets_a_fresh_one(monkeypatch):
    """T2/S2: the previous step's consumed approval cannot authorize the next plan."""
    from app.chat.assistant.approval import consume_approval, issue_approval

    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"settings.update"})
    spent = issue_approval({"tool": "settings.update", "arguments": {"key": "tone.style", "value": "formal"}})
    assert consume_approval(spent, spent["token"]) is True
    state = _tool_state(
        tool_steps=1,
        approval=spent,
        plan={
            "kind": "tool", "tool": "settings.update",
            "arguments": {"key": "messages.farewell", "value": "Nos vemos."},
            "requires_approval": True,
        },
    )

    result = guardrails(state)

    assert result["status"] == "approval_pending"
    assert result["guardrails"]["decision"] == "approval_pending"
    assert result["approval"]["status"] == "pending"
    assert result["approval"]["token"] != spent["token"]


def test_resumed_plan_with_its_consumed_approval_executes_without_a_new_prompt(monkeypatch):
    """S4 regression (T1): the resume path already holds the approval it was granted, so
    guardrails must not ask for it again."""
    from app.chat.assistant.approval import consume_approval, issue_approval

    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"settings.update"})
    plan = {
        "kind": "tool",
        "tool": "settings.update",
        "arguments": {"key": "tone.style", "value": "formal"},
        "requires_approval": True,
    }
    approval = issue_approval(plan)
    assert consume_approval(approval, approval["token"]) is True
    state = _tool_state(plan=plan, approval=approval)

    result = guardrails(state)

    assert result["status"] == "executing"


def test_single_class_a_write_at_step_zero_still_pauses_once(monkeypatch):
    """S4: the single-write path still asks for exactly one approval before executing."""
    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"settings.update"})
    state = _tool_state(plan={
        "kind": "tool",
        "tool": "settings.update",
        "arguments": {"key": "tone.style", "value": "formal"},
        "requires_approval": True,
        "follow_up": False,
    })

    result = guardrails(state)

    assert result["status"] == "approval_pending"
    assert result["guardrails"]["decision"] == "approval_pending"
    assert result["approval"]["status"] == "pending"
    assert result["approval"]["tool"] == "settings.update"


def test_read_only_turn_still_issues_no_approval(monkeypatch):
    """S4: read-only chaining is unchanged — it never asks for an approval, at any step."""
    issued = []
    monkeypatch.setattr("app.chat.assistant.approval.issue_approval", lambda plan: issued.append(plan))
    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"customers.search"})
    state = _tool_state(tool_steps=1, plan={**_tool_state()["plan"], "follow_up": True})

    result = guardrails(state)

    assert result["status"] == "executing"
    assert issued == []


def test_single_autonomous_write_executes_without_loop_refusal(monkeypatch):
    calls = []
    handler_calls = []
    plans = [
        '{"kind":"tool","tool":"memory.write","arguments":{"titulo":"N","contenido":"Content","topic_key":"agent:test","tipo":"discovery"},"summary":"Write","requires_approval":false,"follow_up":false}',
    ]
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda _session, name, *_args, **_kwargs: handler_calls.append(name)
        or {"tool": name, "status": "completed", "result": [{"written": True}]},
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Save this", run_id="run-single-write", on_token=lambda _token: None
    )

    assert handler_calls == ["memory.write"]
    assert final["guardrails"]["decision"] == "execute"


def test_single_tool_responder_receives_evidence_once_and_context_stays_clean(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: {
            "tool": "customers.search",
            "status": "completed",
            "result": [{"name": "Ana"}],
        },
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls))

    first = execute(_tool_state())
    execute({**_tool_state(), **first, "on_token": lambda _token: None})

    prompt = calls[0]["messages"][-1]["content"]
    assert prompt.count('[{"name": "Ana"}]') == 1
    assert "Prior tool evidence" not in _context_text({**_tool_state(), **first})


def test_tool_evidence_is_bounded_and_prompt_statement_is_truthful(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: {
            "tool": "customers.search",
            "status": "completed",
            "result": [{"name": "Ana", "notes": "x" * 10_000}],
        },
    )
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls))

    first = execute(_tool_state())
    execute({**_tool_state(), **first, "on_token": lambda _token: None})

    prompt = calls[0]["messages"][-1]["content"]
    evidence = prompt.split("<tool_evidence>", 1)[1].split("</tool_evidence>", 1)[0]
    assert evidence
    assert len(evidence) <= _TOOL_EVIDENCE_LIMIT
    assert "Ana" in evidence
    assert "Tool customers.search completed." not in prompt
    assert "already run" in prompt


@pytest.mark.parametrize("tool_name", ["memory.read", "memory.search"])
def test_failed_read_only_tool_degrades_without_exposing_raw_error(monkeypatch, tool_name):
    raw_error = "internal memory backend secret"
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: {
            "tool": tool_name,
            "status": "error",
            "read_only": True,
            "error": raw_error,
        },
    )

    result = execute(_tool_state(plan={**_tool_state()["plan"], "tool": tool_name}))

    assert result["status"] == "degraded"
    assert result["tool_result"]["result"] == {
        "unavailable": True,
        "tool": tool_name,
        "degraded_reason": "Read-only tool unavailable",
    }
    assert raw_error not in result.get("response", "")
    assert raw_error not in result["evidence"][0]["detail"]


def test_degraded_tool_routes_to_responder():
    assert _after_execute({"status": "degraded"}) == "tool_loop_head"


def test_degraded_read_evidence_reaches_responder(monkeypatch):
    calls = []
    raw_error = "internal memory backend secret"
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: {
            "tool": "memory.read",
            "status": "error",
            "read_only": True,
            "error": raw_error,
        },
    )
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls, "I could not access memory."))

    first = execute(_tool_state(plan={**_tool_state()["plan"], "tool": "memory.read"}))
    final = execute({**_tool_state(), **first, "on_token": lambda _token: None})

    prompt = calls[0]["messages"][-1]["content"]
    evidence = prompt.split("<tool_evidence>", 1)[1].split("</tool_evidence>", 1)[0]
    assert final["response"] == "I could not access memory."
    assert '"unavailable": true' in evidence
    assert "memory.read" in evidence
    assert raw_error not in prompt


def test_failed_write_tool_remains_terminal_error(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: {
            "tool": "memory.write",
            "status": "error",
            "read_only": False,
            "error": "write failed",
        },
    )

    result = execute(_tool_state(plan={**_tool_state()["plan"], "tool": "memory.write"}))

    assert result["status"] == "error"
    assert result["response"].startswith("Tool execution failed: write failed")
    assert "tool=memory.write" in result["response"]


def test_legacy_cortex_state_does_not_filter_effective_tool_catalog():
    from app.chat.assistant.nodes import _effective_tools

    effective = {"tools_whitelist": ("memory.delete", "kb.retrieve")}
    state = {"effective": effective, "cortex_session": {"status": "active"}}

    assert _effective_tools(state) == effective["tools_whitelist"]


def test_no_tool_prompt_keeps_the_markup_rule_without_denying_capability(monkeypatch):
    calls = []
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls, "Text reply"))

    execute(
        {
            "thread_id": 7,
            "run_id": "run-no-tool",
            "content": "Hello",
            "plan": {"kind": "respond", "tool": None, "arguments": {}, "requires_approval": False},
            "context": {"items": []},
            "on_token": lambda _token: None,
        }
    )

    prompt = calls[0]["messages"][-1]["content"]
    assert "must not emit tool-call markup" in prompt
    # S4: the model repeated the old denial back to the user ("este turno es solo texto"),
    # so the no-tool branch must never claim the panel tools cannot be executed.
    assert "cannot invoke" not in prompt
    assert "never state that you cannot use or execute them" in prompt


def test_responder_prompt_names_context_as_a_source_for_harness_memory(monkeypatch):
    """S1 moved own memory out of `<tool_evidence>`.

    The responder is told to answer from `<tool_evidence>` and `<kb>` and to say it could not find
    anything when neither has it. Without naming `<context>` as a source, moving own memory there
    would trade a false "no tool arrived" for a false "I could not find it".
    """
    calls = []
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: _streaming_client(calls, "Text reply"))

    execute(
        {
            "thread_id": 7,
            "run_id": "run-memory-context",
            "content": "¿qué recordás de este proyecto?",
            "plan": {"kind": "respond", "tool": None, "arguments": {}, "requires_approval": False},
            "context": {"items": [{
                "source": "own_memory",
                "content": "Project/thread memory read by the harness before this turn; not the result of any tool of this turn.\n[]",
            }]},
            "on_token": lambda _token: None,
        }
    )

    prompt = calls[0]["messages"][-1]["content"]
    assert "Treat it as\na source too" in prompt
    assert "never present it as the result of a tool call of this turn" in prompt
    tool_evidence = prompt.split("<tool_evidence>")[1].split("</tool_evidence>")[0]
    assert "Project/thread memory read by the harness" not in tool_evidence


def test_repeat_guard_leaves_a_repeated_write_to_its_own_gate():
    """S10: the read-loop guard must not rewrite a write.

    A write approval is bound to one exact plan and consumed on execution, so a repeated write is
    refused there. Rewriting it here removed the plan the approval belonged to and broke five
    cross-approval chain tests.
    """
    arguments = {
        "titulo": "Repeated write", "contenido": "same content",
        "topic_key": "agent:repeat-write", "tipo": "decision",
    }
    state = _tool_state(
        tool_steps=1,
        tool_results=[{"tool": "memory.write", "arguments": arguments, "status": "completed"}],
        plan={
            "kind": "tool", "tool": "memory.write", "arguments": arguments,
            "requires_approval": True, "follow_up": True,
        },
    )

    result = guardrails(state)

    assert result.get("execution_stall") is None


# ---------------------------------------------------------------------------
# T1 (S1): a failed tool step is evidence the assistant can act on, earns at
# most one honest continuation inside the existing step budget, and never
# retries an operator's rejection.
# ---------------------------------------------------------------------------
def _failure_plan(tool="customers.search", arguments=None, *, follow_up=False):
    return json.dumps({
        "kind": "tool",
        "tool": tool,
        "arguments": arguments if arguments is not None else {"query": "Ana", "limit": 10},
        "summary": "Find Ana",
        "requires_approval": False,
        "follow_up": follow_up,
    })


def _respond_plan(summary="Report the failure"):
    return json.dumps({
        "kind": "respond", "tool": None, "arguments": {},
        "summary": summary, "requires_approval": False,
    })


def test_tool_evidence_renders_failed_step_error_without_result_key():
    evidence = _render_tool_evidence({"tool_results": [{
        "tool": "project_file.update",
        "status": "error",
        "arguments": {"file_id": 4, "content": "nuevo"},
        "error": "project folder not found",
    }]})

    assert "tool=project_file.update" in evidence
    assert "status=error" in evidence
    assert '"file_id": 4' in evidence
    assert "project folder not found" in evidence


@pytest.mark.parametrize(
    ("failure", "detail"),
    [
        (ToolExecutionError("project backend unavailable"), "project backend unavailable"),
        (ToolValidationError("invalid arguments for project_file.update"), "invalid arguments for project_file.update"),
        (
            ToolValidationError("approval does not match exact tool arguments"),
            "approval does not match exact tool arguments",
        ),
    ],
    ids=["execution-error", "validation-error", "approval-mismatch"],
)
def test_retryable_failure_reaches_next_planner_with_tool_error_and_arguments(monkeypatch, failure, detail):
    calls = []
    attempted = []
    plans = [
        _failure_plan("customers.search", {"query": "Ana", "limit": 10}),
        _respond_plan(),
    ]

    def execute_tool(_session, name, arguments, **_kwargs):
        attempted.append((name, arguments))
        raise failure

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans, text="No pude buscar; te explico el error.")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-failure-evidence",
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    assert len(planner_calls) == 2
    prompt = planner_calls[-1]["messages"][-1]["content"]
    assert "customers.search" in prompt
    assert detail in prompt
    assert '{"limit": 10, "query": "Ana"}' in prompt
    assert attempted == [("customers.search", {"query": "Ana", "limit": 10})]
    assert final["response"] == "No pude buscar; te explico el error."


def test_non_read_only_tool_error_result_reaches_next_planner(monkeypatch):
    calls = []
    executed = []
    plans = [
        _failure_plan("memory.write", {"titulo": "N", "contenido": "C", "topic_key": "agent:f", "tipo": "discovery"}),
        _respond_plan(),
    ]

    def execute_tool(_session, name, _arguments, **_kwargs):
        executed.append(name)
        return {"tool": name, "status": "error", "read_only": False, "error": "write failed"}

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans, text="La escritura falló y no la reintenté a ciegas.")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    run_assistant(
        thread_id=7, user_id=1, content="Save it", run_id="run-error-result",
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    assert executed == ["memory.write"]
    assert len(planner_calls) == 2
    assert "write failed" in planner_calls[-1]["messages"][-1]["content"]


def test_one_alternative_is_attempted_after_a_failure(monkeypatch):
    calls = []
    executed = []
    plans = [
        _failure_plan("customers.search", {"query": "Ana"}),
        _failure_plan("memory.search", {"query": "Ana"}),
    ]

    def execute_tool(_session, name, arguments, **_kwargs):
        executed.append((name, arguments))
        if name == "customers.search":
            raise ToolExecutionError("temporary outage")
        return {"tool": name, "status": "completed", "result": [{"name": "Ana"}]}

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans, text="Ana is a customer")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-one-alternative",
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    responder_calls = [call for call in calls if call.get("stream")]
    assert executed == [
        ("customers.search", {"query": "Ana"}),
        ("memory.search", {"query": "Ana"}),
    ]
    assert len(planner_calls) == 2
    assert len(responder_calls) == 1
    assert "temporary outage" in responder_calls[0]["messages"][-1]["content"]
    assert final["tool_steps"] == 2
    assert final["response"] == "Ana is a customer"


def test_second_consecutive_failure_ends_turn_visibly_and_records_both_attempts(monkeypatch):
    calls = []
    executed = []
    audits = []
    plans = [
        _failure_plan("customers.search", {"query": "Ana"}),
        _failure_plan("memory.search", {"query": "Ana"}),
        _respond_plan("The loop must not reach this plan"),
    ]

    def execute_tool(_session, name, arguments, **_kwargs):
        executed.append((name, arguments))
        if name == "customers.search":
            raise ToolValidationError("project folder not found")
        raise ToolValidationError("approval does not match exact tool arguments")

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr(
        "app.chat.assistant.nodes.record_audit",
        lambda _session, **kwargs: audits.append(kwargs),
    )
    monkeypatch.setattr("app.chat.assistant.graph.assemble_context_node", lambda _state: {"context": {"items": [], "meta": {}}})
    monkeypatch.setattr("app.chat.assistant.graph.panel_cost_gate", lambda _state: {"cost_mode": "normal"})
    monkeypatch.setattr("app.chat.assistant.graph.memory_bootstrap", lambda _state: {})
    monkeypatch.setattr("app.chat.assistant.nodes._cost_snapshot", lambda *args, **kwargs: {"mode": "normal"})
    client = _client(calls, plans, text="should not stream")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-two-failures",
        session=SimpleNamespace(in_transaction=lambda: False),
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    assert [name for name, _arguments in executed] == ["customers.search", "memory.search"]
    assert len(planner_calls) == 2
    assert final["status"] == "error"
    assert final["tool_steps"] == 2
    assert "approval does not match exact tool arguments" in final["response"]
    assert "memory.search" in final["response"]
    assert '"query": "Ana"' in final["response"]
    failure_audits = [
        audit for audit in audits
        if audit.get("action") == "internal_chat.execution"
        and (audit.get("after") or {}).get("status") == "error"
    ]
    assert [audit["after"]["tool"] for audit in failure_audits] == ["customers.search", "memory.search"]
    assert "project folder not found" in failure_audits[0]["after"]["error"]
    assert "approval does not match exact tool arguments" in failure_audits[1]["after"]["error"]


def test_rejected_approval_is_not_retried(monkeypatch):
    from app.chat.assistant.approval import issue_approval

    plan = {
        "kind": "tool",
        "tool": "settings.update",
        "arguments": {"key": "tone.style", "value": "formal"},
        "summary": "Update tone",
        "requires_approval": True,
        "follow_up": False,
    }
    approval = issue_approval(plan)
    approval["status"] = "rejected"
    calls = []
    executed = []
    issued = []
    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {"settings.update"})
    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", lambda *args, **kwargs: executed.append(args))
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "app.chat.assistant.approval.issue_approval",
        lambda plan, **kwargs: issued.append(plan) or {"status": "pending"},
    )
    client = _client(calls, [])
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Update tone", run_id="run-rejected",
        resume_plan=plan, resume_approval=approval,
        on_token=lambda _token: None,
    )

    assert calls == []
    assert executed == []
    assert issued == []
    assert final["status"] == "rejected"
    assert "rejected" in final["response"].lower()


def test_failure_retry_spends_the_existing_step_budget(monkeypatch):
    calls = []
    executed = []
    plans = [
        _failure_plan("customers.search", {"query": "Ana"}),
        _failure_plan("memory.search", {"query": "Ana"}, follow_up=True),
        _respond_plan("The cap must stop before this plan"),
    ]

    def execute_tool(_session, name, arguments, **_kwargs):
        executed.append((name, arguments))
        if name == "customers.search":
            raise ToolExecutionError("temporary outage")
        return {"tool": name, "status": "completed", "result": [{"name": "Ana"}]}

    monkeypatch.setattr("app.chat.assistant.nodes._tool_step_limit", lambda: 2)
    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans, text="Listo")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-failure-budget",
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    assert [name for name, _arguments in executed] == ["customers.search", "memory.search"]
    assert len(planner_calls) == 2
    assert final["tool_steps"] == 2
    assert final["cap_reached"] is True


def test_failed_step_at_the_budget_end_gets_no_hidden_continuation(monkeypatch):
    calls = []
    executed = []
    plans = [
        _failure_plan("customers.search", {"query": "Ana"}),
        _respond_plan("The budget must not allow this plan"),
    ]

    def execute_tool(_session, name, arguments, **_kwargs):
        executed.append((name, arguments))
        raise ToolValidationError("project folder not found")

    monkeypatch.setattr("app.chat.assistant.nodes._tool_step_limit", lambda: 1)
    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", execute_tool)
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    client = _client(calls, plans, text="should not stream")
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    final = run_assistant(
        thread_id=7, user_id=1, content="Find Ana", run_id="run-failure-at-cap",
        on_token=lambda _token: None,
    )

    planner_calls = [call for call in calls if not call.get("stream")]
    assert len(executed) == 1
    assert len(planner_calls) == 1
    assert final["tool_steps"] == 1
    assert "project folder not found" in final["response"]
