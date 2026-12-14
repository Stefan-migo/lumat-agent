"""The project approval decision contract: what is published, answered, and bound."""

from types import SimpleNamespace

import pytest

from app.chat.assistant.approval import (
    ApprovalDecisionError,
    approved_project_binding,
    consume_approval,
    issue_approval,
    validate_execution,
    validate_project_decision,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool

CANDIDATE = {"slug": "gas", "name": "Gas", "similarity": 0.91}
CREATE_ARGUMENTS = {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"}


def _issued(tool="project.create", arguments=None, candidates=None) -> dict:
    return issue_approval({"tool": tool, "arguments": arguments or CREATE_ARGUMENTS}, candidates=candidates)


def _bound_consumed(tool="project.create", arguments=None, candidates=None, decision=None) -> dict:
    """A consumed approval exactly as `approve_plan` leaves it after an answered decision."""
    arguments = arguments or CREATE_ARGUMENTS
    approval = _issued(tool, arguments, candidates)
    assert consume_approval(approval, approval["token"]) is True
    binding = approved_project_binding(approval, decision)
    approval["project_payload"] = binding["payload"]
    approval["project_sha256"] = binding["sha256"]
    return approval


def test_create_approval_offers_only_consent_before_the_tool_ran():
    """S1: before the tool runs there is no conflict to inspect, so the owner is asked to proceed."""
    approval = _issued()

    assert approval["project_decision"] == {
        "operation": "create",
        "options": ["create_distinct"],
        "candidates": [],
    }


def test_create_approval_offers_the_conflict_the_service_found():
    """S4: the informed gate offers exactly the candidate the server found."""
    approval = _issued(candidates=[CANDIDATE])

    assert approval["project_decision"]["options"] == ["selected_slug", "create_anyway"]
    assert approval["project_decision"]["candidates"] == [CANDIDATE]


def test_find_approval_offers_only_the_candidates_it_can_select():
    """S3: a find approval is answerable only with one of its own candidates."""
    approval = _issued("project.find", {"query": "gas service"}, [CANDIDATE])

    assert approval["project_decision"] == {
        "operation": "find",
        "options": ["selected_slug"],
        "candidates": [CANDIDATE],
    }


def test_find_approval_without_candidates_publishes_no_question():
    approval = _issued("project.find", {"query": "gas service"})

    assert "project_decision" not in approval


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("project.rename", {"project": "gas", "name": "Gas Service"}),
        ("project.archive", {"project": "gas"}),
        ("project.merge", {"source": "gas", "target": "ops"}),
        ("settings.update", {"key": "tone.style", "value": "formal"}),
    ],
)
def test_tools_that_take_no_decision_publish_no_question(tool, arguments):
    """S6: the tools that never read a decision are not asked to answer one."""
    assert "project_decision" not in issue_approval({"tool": tool, "arguments": arguments})


def test_unanswered_decision_is_refused_and_nothing_is_consumed():
    """S2: an unanswered approval stays pending and says so in its own words."""
    approval = _issued()

    with pytest.raises(ApprovalDecisionError, match="project decision required"):
        validate_project_decision(approval["project_decision"], None)
    with pytest.raises(ApprovalDecisionError, match="project decision required"):
        validate_project_decision(approval["project_decision"], {})
    assert approval["status"] == "pending"


@pytest.mark.parametrize(
    ("candidates", "decision", "reason"),
    [
        ([], {"create_anyway": True}, "not offered"),
        ([], {"selected_slug": "gas"}, "not offered"),
        ([], {"create_distinct": False}, "not offered"),
        ([CANDIDATE], {"selected_slug": "other"}, "did not offer"),
        ([CANDIDATE], {"create_distinct": True}, "not offered"),
        ([CANDIDATE], {"selected_slug": "gas", "create_anyway": True}, "not offered"),
    ],
)
def test_a_decision_the_approval_did_not_offer_is_refused(candidates, decision, reason):
    """S2, S3: the answer must belong to the question this approval asked."""
    approval = _issued(candidates=candidates)

    with pytest.raises(ApprovalDecisionError, match=reason):
        validate_project_decision(approval["project_decision"], decision)


def test_only_the_bound_decision_passes_execution_validation():
    """S1: the digest proves the write that runs is the one the owner answered."""
    approval = _issued()
    assert consume_approval(approval, approval["token"]) is True
    plan = {"tool": "project.create", "arguments": CREATE_ARGUMENTS}

    # Consumed but unanswered: the plan still validates, and the boundary refuses it separately.
    assert validate_execution(plan, approval) is True

    binding = approved_project_binding(approval, {"create_distinct": True})
    approval["project_payload"] = binding["payload"]
    approval["project_sha256"] = binding["sha256"]

    assert validate_execution({**plan, "project_payload": binding["payload"]}, approval) is True
    # The bound digest is what binds the decision: a different one is a different write.
    assert validate_execution(
        {**plan, "project_payload": {**binding["payload"], "decision": {"create_anyway": True}}}, approval
    ) is False


def test_execute_refuses_a_plan_whose_digest_does_not_match(monkeypatch):
    """S1: an approval cannot authorize arguments or a decision it was not issued for."""
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: pytest.fail("the service must not run"),
    )
    approval = _bound_consumed(decision={"create_distinct": True})

    with pytest.raises(ToolValidationError, match="approval does not match exact tool arguments"):
        execute_tool(
            SimpleNamespace(),
            "project.create",
            CREATE_ARGUMENTS,
            approval={**approval, "project_sha256": "0" * 64},
            owner_id=1,
            role="admin",
        )


def test_execute_project_create_refuses_an_unanswered_approval(monkeypatch):
    """S1, S2: the reported production failure, reproduced at the boundary."""
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: pytest.fail("the service must not run"),
    )
    approval = _issued()
    assert consume_approval(approval, approval["token"]) is True

    with pytest.raises(ToolValidationError, match="missing an explicit decision"):
        execute_tool(
            SimpleNamespace(), "project.create", CREATE_ARGUMENTS, approval=approval, owner_id=1, role="admin"
        )


def test_execute_project_create_uses_the_bound_decision(monkeypatch):
    """S1: the answered decision travels to the service unchanged."""
    seen = []

    def create(session, slug, name, purpose, *, owner_id=None, _approval=None):
        seen.append(_approval)
        return SimpleNamespace(slug=slug)

    monkeypatch.setattr("app.chat.assistant.tools.registry.projects.create", create)
    approval = _bound_consumed(decision={"create_distinct": True})

    result = execute_tool(
        SimpleNamespace(), "project.create", CREATE_ARGUMENTS, approval=approval, owner_id=1, role="admin"
    )

    assert result["status"] == "completed"
    assert seen[0].operation == "create"
    assert seen[0].decision == {"create_distinct": True}


def test_execute_project_find_refuses_a_decision_that_is_not_a_selection(monkeypatch):
    """S3: find only reads a namespace the owner selected."""
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *args, **kwargs: pytest.fail("the service must not run"),
    )
    approval = _bound_consumed("project.find", {"query": "gas service"}, [CANDIDATE], {"create_distinct": True})

    with pytest.raises(ToolValidationError, match="missing an explicit decision"):
        execute_tool(
            SimpleNamespace(),
            "project.find",
            {"query": "gas service"},
            approval=approval,
            owner_id=1,
            role="admin",
        )


def test_execute_project_find_selects_the_offered_candidate(monkeypatch):
    """S3: the selected slug is the one the service receives."""
    from app.services.projects import ProjectCandidate, ProjectResult

    seen = []

    def find(session, query, *, owner_id=None, _approval=None):
        seen.append(_approval)
        if _approval is None:
            return ProjectResult(None, [ProjectCandidate("gas", "Gas", 0.91)], requires_approval=True)
        return ProjectResult("gas", [ProjectCandidate("gas", "Gas", 0.91)])

    monkeypatch.setattr("app.chat.assistant.tools.registry.projects.find", find)
    approval = _bound_consumed("project.find", {"query": "gas service"}, [CANDIDATE], {"selected_slug": "gas"})

    result = execute_tool(
        SimpleNamespace(),
        "project.find",
        {"query": "gas service"},
        approval=approval,
        owner_id=1,
        role="admin",
    )

    assert result["status"] == "completed"
    assert result["result"]["project"] == "gas"
    assert seen[0].decision == {"selected_slug": "gas"}


# ---------------------------------------------------------------------------
# T3 (S3, S5): the approval decision reads the tool's declared class, never the
# planner's own `requires_approval` field, which is model output.
# ---------------------------------------------------------------------------
def _plan(tool, arguments, *, requires_approval):
    return {
        "kind": "tool",
        "tool": tool,
        "arguments": arguments,
        "summary": "plan",
        "requires_approval": requires_approval,
        "follow_up": False,
    }


def _state(plan, *, thread_id=7, approach=None):
    return {
        "thread_id": thread_id,
        "run_id": "run-t3",
        "content": "hacelo",
        "plan": plan,
        "approval": approach,
        "evidence": [],
        "guardrails": {"cost_allowed": True},
    }


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("project_file.save", {"filename": "notas.md", "content": "notas"}),
        ("project_file.update", {"file_id": 1, "content": "notas"}),
        ("artifact.save", {"filename": "notas.md", "content": "notas"}),
        ("memory.write", {"titulo": "F", "contenido": "C", "topic_key": "agent:f", "tipo": "discovery"}),
    ],
)
def test_a_low_risk_write_plans_no_pause_even_when_the_planner_asked_for_one(monkeypatch, tool, arguments):
    """S3, S5: `requires_approval: true` is a model opinion, not authority."""
    from app.chat.assistant.nodes import guardrails

    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {tool})

    result = guardrails(_state(_plan(tool, arguments, requires_approval=True)))

    assert result["status"] == "executing"
    assert result["guardrails"]["decision"] == "execute"
    assert "approval" not in result


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("settings.update", {"key": "tone.style", "value": "formal"}),
        ("settings.revert", {"key": "tone.style", "version": 0}),
        ("kb.propose_document", {"title": "Horarios", "content": "Abrimos a las 9.", "visibility": "internal"}),
        ("project.create", {"slug": "gas", "name": "Gas", "purpose": "gas"}),
        ("project.archive", {"project": "gas"}),
    ],
)
def test_an_approved_write_still_pauses_when_the_planner_asked_for_none(monkeypatch, tool, arguments):
    """S3: the class decides; a plan cannot talk its way past the approval boundary."""
    from app.chat.assistant.nodes import guardrails

    monkeypatch.setattr("app.chat.assistant.nodes._effective_tools", lambda _state: {tool})

    result = guardrails(_state(_plan(tool, arguments, requires_approval=False)))

    assert result["status"] == "approval_pending"
    assert result["guardrails"]["decision"] == "approval_pending"
    assert result["approval"]["tool"] == tool


def test_execute_refuses_an_approved_write_the_planner_marked_approval_free(monkeypatch):
    """S3: execution reads the class too, so the plan's own flag can never authorize a write."""
    from app.chat.assistant.nodes import execute

    state = _state(_plan("settings.update", {"key": "tone.style", "value": "formal"}, requires_approval=False))
    state["session"] = SimpleNamespace()
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "app.chat.assistant.nodes.execute_tool",
        lambda *args, **kwargs: pytest.fail("an unapproved approved-write must never dispatch"),
    )

    with pytest.raises(PermissionError, match="approval"):
        execute(state)


def test_execute_dispatches_a_low_risk_write_the_planner_marked_as_needing_approval(monkeypatch):
    """S3, S5: the same plan that used to pause now runs, because the class says it may."""
    from app.chat.assistant.nodes import execute

    state = _state(_plan("memory.write", {
        "titulo": "F", "contenido": "C", "topic_key": "agent:f", "tipo": "discovery",
    }, requires_approval=True))
    state["session"] = None
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    calls = []

    def fake_execute_tool(session, name, arguments, **kwargs):
        calls.append(name)
        return {"tool": name, "status": "completed", "read_only": False, "result": {"id": 1}}

    monkeypatch.setattr("app.chat.assistant.nodes.execute_tool", fake_execute_tool)

    execute(state)

    assert calls == ["memory.write"]
