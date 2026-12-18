"""The project approval decision contract: what is published, answered, and bound."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import (
    ApprovalDecisionError,
    approved_project_binding,
    consume_approval,
    execution_context_inputs,
    issue_approval,
    validate_execution,
    validate_project_decision,
)
from app.chat.assistant.nodes import guardrails
from app.chat.assistant.tools.registry import (
    TOOL_REGISTRY,
    ApprovalClass,
    ToolValidationError,
    execute_tool,
)
from app.services import agent_chat

CANDIDATE = {"slug": "gas", "name": "Gas", "similarity": 0.91}
CREATE_ARGUMENTS = {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"}


def _issued(tool="project.create", arguments=None, candidates=None, *, context=None) -> dict:
    return issue_approval(
        {"tool": tool, "arguments": arguments or CREATE_ARGUMENTS},
        candidates=candidates,
        context=context,
    )


def _bound_consumed(
    tool="project.create", arguments=None, candidates=None, decision=None, *, context=None
) -> dict:
    """A consumed approval exactly as `approve_plan` leaves it after an answered decision."""
    arguments = arguments or CREATE_ARGUMENTS
    approval = _issued(tool, arguments, candidates, context=context)
    assert consume_approval(approval, approval["token"]) is True
    binding = approved_project_binding(approval, decision)
    approval["project_payload"] = binding["payload"]
    approval["project_sha256"] = binding["sha256"]
    return approval


def _project_t3_provider(monkeypatch, tool, preconditions):
    def provider(_session, arguments, *, actor=None, scope=None):
        return {
            "preconditions": preconditions(arguments),
            "effects": {"entity": "unit"},
            "recipient": None,
        }

    monkeypatch.setitem(approval_module.EXECUTION_CONTEXT_PROVIDERS, tool, provider)
    return execution_context_inputs(
        SimpleNamespace(), tool, CREATE_ARGUMENTS if tool == "project.create" else {"query": "gas"},
        actor_role="admin", scope={},
    )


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
    from app.chat.assistant.tools import registry as registry_module

    def provider(_session, arguments, *, actor=None, scope=None):
        return {
            "preconditions": {
                "slug": registry_module.projects.normalize_slug(arguments["slug"]),
                "name": arguments["name"].strip(),
                "purpose": registry_module.projects.normalize(arguments["purpose"]),
                "slug_conflict": None,
                "purpose_conflict": None,
                "semantic_candidates": [],
            },
            "effects": {"entity": "unit"},
            "recipient": None,
        }

    monkeypatch.setitem(approval_module.EXECUTION_CONTEXT_PROVIDERS, "project.create", provider)
    context = execution_context_inputs(
        SimpleNamespace(), "project.create", CREATE_ARGUMENTS,
        actor_role="admin", scope={},
    )
    approval = _bound_consumed(decision={"create_distinct": True}, context=context)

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


# ---------------------------------------------------------------------------
# T2 (S1, digest half): the approval digest covers the canonical arguments the
# handler actually receives, never the planner's raw representation.
# ---------------------------------------------------------------------------
def test_approval_digest_is_computed_over_the_arguments_the_handler_receives(monkeypatch):
    """S1: a default materialized by args_model no longer breaks the granted approval."""
    from app.chat.assistant.tools import registry as registry_module
    from app.services.recipes import RecipeDefinition, RecipeParameter

    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(id=3),
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.installation_snapshot",
        lambda row: {"id": row.id, "enabled": True},
    )
    monkeypatch.setitem(
        registry_module.recipes.RECIPES,
        "appointment_confirmation",
        RecipeDefinition(
            recipe_id="appointment_confirmation",
            name="Synthetic",
            description="",
            category="reservas",
            trigger_kind="event",
            event_type="appointment.booked",
            channel_allowed=frozenset({"whatsapp"}),
            parameters=(RecipeParameter("channel", "Canal", "channel", False, "whatsapp"),),
            recipient_target="customer",
            content="",
        ),
    )
    def provider(_session, arguments, *, actor=None, scope=None):
        recipe = registry_module.recipes.get_recipe(arguments["recipe_id"])
        return {
            "preconditions": {
                "recipe_id": arguments["recipe_id"],
                "parameters": recipe.validate_parameters(arguments.get("parameters") or {}),
                "active_installation_id": None,
                "latest_installation_id": None,
            },
            "effects": {"entity": "unit"},
            "recipient": None,
        }

    monkeypatch.setitem(
        approval_module.EXECUTION_CONTEXT_PROVIDERS, "automation.create_rule", provider
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_tools", lambda _state: {"automation.create_rule"}
    )
    plan = {
        "kind": "tool",
        "tool": "automation.create_rule",
        # RecipeArgs materializes `parameters: {}` -- the validated form differs from raw.
        "arguments": {"recipe_id": "appointment_confirmation"},
        "summary": "rule",
    }

    pending = guardrails({
        "thread_id": 7, "plan": plan, "planner": {"valid": True}, "session": SimpleNamespace(),
    })
    approval = pending["approval"]

    assert pending["status"] == "approval_pending"
    assert approval["arguments"] == {"recipe_id": "appointment_confirmation", "parameters": {}}
    assert consume_approval(approval, approval["token"]) is True

    result = execute_tool(
        SimpleNamespace(), "automation.create_rule", plan["arguments"], approval=approval, role="admin"
    )

    assert result["status"] == "completed"
    assert calls[0][0][1:] == ("appointment_confirmation", {})


def test_approval_digest_accepts_an_argument_the_model_coerces(monkeypatch):
    """S1: `version: "0"` validates to int 0 and the granted approval still executes."""
    monkeypatch.setattr("app.services.settings.setting_version_content", lambda *args, **kwargs: "formal")
    monkeypatch.setattr("app.services.settings.validate_assistant_setting", lambda *args, **kwargs: "formal")
    monkeypatch.setattr("app.services.settings.set_setting", lambda *args, **kwargs: None)
    plan = {"tool": "settings.revert", "arguments": {"key": "tone.style", "version": "0"}}
    session = SimpleNamespace(get=lambda *_args, **_kwargs: None)
    context = execution_context_inputs(
        session, "settings.revert", plan["arguments"], actor_role="admin",
    )

    approval = issue_approval(plan, context=context)

    assert approval["arguments"] == {"key": "tone.style", "version": 0}
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True
    result = execute_tool(
        session, "settings.revert", plan["arguments"], approval=approval, role="admin"
    )
    assert result["status"] == "completed"
    assert result["result"]["version"] == 0


def test_approval_for_one_argument_set_is_refused_for_a_different_one(monkeypatch):
    """S1: canonicalization must never let a granted approval cover different arguments."""
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: pytest.fail("a different argument set must not execute"),
    )
    plan = {
        "tool": "automation.create_rule",
        "arguments": {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}},
    }
    approval = issue_approval(plan)
    assert consume_approval(approval, approval["token"]) is True
    other = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "email"}}

    assert validate_execution({"tool": plan["tool"], "arguments": other}, approval) is False
    with pytest.raises(ToolValidationError, match="approval does not match exact tool arguments"):
        execute_tool(SimpleNamespace(), plan["tool"], other, approval=approval, role="admin")


def test_approval_is_still_single_use_and_expires():
    """S1: canonical arguments must not make an approval replayable or immortal."""
    plan = {"tool": "automation.create_rule", "arguments": {"recipe_id": "appointment_confirmation"}}
    approval = issue_approval(plan)
    canonical_plan = {"tool": plan["tool"], "arguments": approval["arguments"]}

    assert validate_execution(canonical_plan, approval) is False
    assert consume_approval(approval, approval["token"]) is True
    assert consume_approval(approval, approval["token"]) is False
    assert validate_execution(canonical_plan, approval) is True

    expired = issue_approval(plan, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    assert consume_approval(expired, expired["token"]) is False
    assert expired["status"] == "pending"

    consumed_then_expired = issue_approval(plan)
    assert consume_approval(consumed_then_expired, consumed_then_expired["token"]) is True
    consumed_then_expired["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    ).isoformat()
    assert validate_execution(plan, consumed_then_expired) is False


def test_approval_is_still_bound_to_the_run_it_was_issued_for():
    """S1: an approval cannot be answered from a different run or with a different token."""
    plan = {"tool": "automation.create_rule", "arguments": {"recipe_id": "appointment_confirmation"}}
    approval = issue_approval(plan)
    user = SimpleNamespace(username="admin", role="admin")

    class Session:
        def execute(self, *_args, **_kwargs):
            pytest.fail("a mismatched run or token must not touch persisted state")

    thread = SimpleNamespace(
        id=9,
        active_run_id="run-a",
        current_plan=plan,
        assistant_state={"approval": approval},
    )

    assert agent_chat.approve_plan(Session(), thread, user, "run-b", approval["token"]) is None
    assert agent_chat.approve_plan(Session(), thread, user, "run-a", "wrong-token") is None
    assert approval["status"] == "pending"


def test_tampered_approval_digest_is_still_refused(monkeypatch):
    """S1: a tampered digest cannot authorize execution."""
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: pytest.fail("a tampered digest must not execute"),
    )
    plan = {"tool": "automation.create_rule", "arguments": {"recipe_id": "appointment_confirmation"}}
    approval = issue_approval(plan)
    assert consume_approval(approval, approval["token"]) is True
    tampered = {**approval, "arguments_sha256": "0" * 64}

    assert validate_execution(plan, tampered) is False
    with pytest.raises(ToolValidationError, match="approval does not match exact tool arguments"):
        execute_tool(SimpleNamespace(), plan["tool"], plan["arguments"], approval=tampered, role="admin")


def test_a_tool_whose_arguments_cannot_be_validated_never_obtains_an_approval(monkeypatch):
    """S1: validation happens where the approval is issued, so invalid arguments never get one."""
    with pytest.raises(ToolValidationError, match="invalid arguments for automation.create_rule"):
        issue_approval({"tool": "automation.create_rule", "arguments": {"name": "notify"}})
    with pytest.raises(ToolValidationError, match="unknown assistant tool"):
        issue_approval({"tool": "tool.does_not_exist", "arguments": {}})

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_tools", lambda _state: {"automation.create_rule"}
    )
    result = guardrails({
        "thread_id": 7,
        "plan": {
            "kind": "tool",
            "tool": "automation.create_rule",
            "arguments": {"name": "notify"},
            "summary": "rule",
        },
        "planner": {"valid": True},
    })
    assert result["status"] == "responding"
    assert "approval" not in result


_CANONICAL_ARGUMENT_SAMPLES = {
    "kb.propose_document": {"title": "Horarios", "content": "Abrimos a las 9.", "visibility": "internal"},
    "chatbot.simulate": {"messages": ["hola"]},
    "chatbot.eval_regression": {"scenarios": ["hola"], "baseline_run_tag": "base"},
    "memory.write": {"titulo": "F", "contenido": "C", "topic_key": "agent:f", "tipo": "discovery"},
    "memory.update": {"id": 1, "titulo": "F"},
    "memory.delete": {"id": 1},
    "settings.update": {"key": "tone.style", "value": "formal"},
    "settings.revert": {"key": "tone.style", "version": 0},
    "automation.create_rule": {"recipe_id": "appointment_confirmation"},
    "project_file.save": {"filename": "notes.md", "content": "x"},
    "project_file.update": {"file_id": 1, "content": "x"},
    "artifact.save": {"filename": "notes.md", "content": "x"},
    "artifact.pdf": {"filename": "a.pdf", "title": "T", "sections": [{"heading": "H"}]},
    "artifact.update": {"artifact_id": 1, "content": "x"},
    "artifact.delete": {"artifact_id": 1},
    "project.create": {"slug": "s", "name": "N", "purpose": "P"},
    "project.rename": {"project": "s", "name": "N"},
    "project.archive": {"project": "s"},
    "project.merge": {"source": "s", "target": "t"},
    "customers.create": {"phone": "+56912345678"},
    "customers.update": {"customer_id": 1, "name": "Ana"},
    "customers.set_state": {"customer_id": 1, "state": "contactado", "reason": "manual"},
    "customers.archive": {"customer_id": 1},
    "customers.unarchive": {"customer_id": 1},
    "customers.merge": {"customer_id": 1, "other_customer_id": 2},
    "cases.create": {"customer_id": 1, "service": "reparacion", "summary": "Probe"},
    "cases.update": {"case_id": 1, "status": "en_evaluacion"},
    "cases.archive": {"case_id": 1},
    "cases.unarchive": {"case_id": 1},
    "cases.ack": {"case_id": 1},
    "cases.start_evaluation": {"case_id": 1},
    "conversations.set_state": {"conversation_id": 1, "state": "human"},
    "conversations.assign": {"conversation_id": 1, "responsible_id": 1},
    "conversations.reply": {"conversation_id": 1, "text": "Hola, te escribo del taller."},
    "conversations.retry_message": {"conversation_id": 1, "message_id": 1},
}


def _is_stable_json(value) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_stable_json(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_is_stable_json(item) for item in value)
    return False


def _reverse_dict_keys(value):
    if isinstance(value, dict):
        return {key: _reverse_dict_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reverse_dict_keys(item) for item in value]
    return value


def test_canonical_digest_is_stable_and_covers_every_approvable_tool():
    """S1: canonical arguments are JSON-stable primitives and dict order never changes the digest."""
    approvable = {
        name for name, definition in TOOL_REGISTRY.items()
        if definition.approval is not ApprovalClass.READ_ONLY
    }
    assert set(_CANONICAL_ARGUMENT_SAMPLES) == approvable

    for name, arguments in _CANONICAL_ARGUMENT_SAMPLES.items():
        approval = issue_approval({"tool": name, "arguments": arguments})
        canonical = approval["arguments"]
        assert _is_stable_json(canonical), (name, canonical)
        reordered = issue_approval({"tool": name, "arguments": _reverse_dict_keys(arguments)})
        assert reordered["arguments"] == canonical
        assert reordered["arguments_sha256"] == approval["arguments_sha256"]
