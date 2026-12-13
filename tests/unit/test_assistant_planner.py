"""Strict structured planner contracts for the panel assistant."""

import json
import logging
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.chat.assistant.nodes import (
    _PLANNER_FAILURE_EXCERPT_LIMIT,
    _context_text,
    _skill_context,
    _responder_system_prompt,
    bounded_fallback,
    guardrails,
    parse_planner_output,
    plan,
    plan_llm,
)
from app.chat.assistant.state import PlannerOutput


def test_planner_accepts_strict_tool_plan_and_rejects_extra_fields():
    result = PlannerOutput.model_validate(
        {
            "kind": "tool",
            "tool": "customers.search",
            "arguments": {"query": "Ana"},
            "summary": "Find Ana's customer record.",
            "requires_approval": False,
        }
    )
    assert result.kind == "tool"
    assert result.arguments == {"query": "Ana"}

    skills = PlannerOutput.model_validate(
        {"kind": "respond", "summary": "Answer.", "skills": ["a", "b"]}
    )
    assert skills.skills == ["a", "b"]

    with pytest.raises(ValidationError):
        PlannerOutput.model_validate(
            {
                "kind": "respond",
                "arguments": {},
                "summary": "Answer the request.",
                "requires_approval": False,
                "unexpected": "reject me",
            }
        )


def test_tool_plan_requires_tool_but_response_plan_does_not():
    with pytest.raises(ValidationError):
        PlannerOutput.model_validate(
            {
                "kind": "tool",
                "arguments": {},
                "summary": "Missing tool name.",
                "requires_approval": False,
            }
        )

    response, valid, diagnosis = parse_planner_output(
        {
            "kind": "respond",
            "arguments": {},
            "summary": "No tool is needed.",
            "requires_approval": False,
        }
    )
    assert valid is True
    assert diagnosis is None
    assert response.tool is None


def test_parse_planner_output_returns_validity_with_plan():
    plan_result, valid, diagnosis = parse_planner_output(
        {
            "kind": "respond",
            "arguments": {},
            "summary": "No tool is needed.",
            "requires_approval": False,
        }
    )
    assert valid is True
    assert diagnosis is None
    assert plan_result.tool is None

    malformed, valid, diagnosis = parse_planner_output({"kind": "tool"})
    assert valid is False
    assert malformed == bounded_fallback("x")
    assert diagnosis["reason"] == "planner_output_validation_failed"


def test_planner_output_accepts_explicit_null_arguments():
    result, valid, diagnosis = parse_planner_output(
        {
            "kind": "respond",
            "arguments": None,
            "summary": "No tool is needed.",
            "requires_approval": False,
        }
    )

    assert valid is True
    assert diagnosis is None
    assert result.arguments == {}


def test_plan_llm_keeps_respond_plan_with_null_arguments(monkeypatch, caplog):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"kind":"respond","tool":null,"arguments":null,"summary":"Si: tengo acceso a memoria por ambitos (panel, cliente, agente) en modo lectura con memory.read/memory.search, y escritura solo con tu aprobacion. No accedo a memoria fuera del panel autorizado.","requires_approval":false}',
            ))]),
        ))),
    )

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Do you have access to memory?", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert "failure" not in result["planner"]
    assert result["plan"]["arguments"] == {}
    assert result["plan"]["summary"] == (
        "Si: tengo acceso a memoria por ambitos (panel, cliente, agente) en modo lectura con "
        "memory.read/memory.search, y escritura solo con tu aprobacion. No accedo a memoria fuera "
        "del panel autorizado."
    )
    assert not [
        record
        for record in caplog.records
        if record.name == "app.chat.assistant.nodes" and record.levelno >= logging.ERROR
    ]


def test_planner_output_normalizes_null_arguments_for_tool_plans():
    result = PlannerOutput.model_validate(
        {
            "kind": "tool",
            "tool": "memory.read",
            "arguments": None,
            "summary": "Read memory.",
            "requires_approval": False,
        }
    )

    assert result.arguments == {}


def test_planner_output_still_rejects_wrong_argument_types_and_extra_keys():
    payload = {
        "kind": "respond",
        "summary": "Answer the request.",
        "requires_approval": False,
    }

    with pytest.raises(ValidationError, match="dict_type"):
        PlannerOutput.model_validate({**payload, "arguments": []})

    with pytest.raises(ValidationError, match="extra_forbidden"):
        PlannerOutput.model_validate({**payload, "arguments": {}, "type": "json_object"})


def test_plan_llm_does_not_treat_fallback_summary_collision_as_invalid(monkeypatch):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(
            prompts={"plan": "{{user_input}}"},
            tools_whitelist=["customers.search"],
            skills=(),
            persona="persona",
        ),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"kind":"tool","tool":"customers.search","arguments":{"query":"Ana"},"summary":"I could not safely plan that request. Please try again.","requires_approval":false}',
            ))]),
        ))),
    )

    result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert result["plan"]["tool"] == "customers.search"
    assert result["plan"]["kind"] == "tool"


def test_plan_llm_includes_whitelisted_tool_catalog_in_prompt(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(
            prompts={"plan": "<available_tools>{{available_tools}}</available_tools>"},
            tools_whitelist=["memory.read", "customers.search"],
            skills=(),
            persona="persona",
        ),
    )

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"respond","arguments":{},"summary":"Done.","requires_approval":false}'))])

    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )

    plan_llm({"content": "Read the conversation memory", "context": {"items": []}})

    prompt = captured["messages"][1]["content"]
    catalog = json.loads(prompt.split("<available_tools>", 1)[1].split("</available_tools>", 1)[0])

    assert [entry["name"] for entry in catalog] == ["memory.read", "customers.search"]
    assert all(set(entry) == {"name", "description", "arguments"} for entry in catalog)
    memory_entry = catalog[0]
    assert memory_entry["description"] == "Read scoped memory."
    assert sorted(memory_entry["arguments"]["discriminator"]["mapping"]) == [
        "customer", "own", "personal"
    ]
    assert "project.archive" not in prompt


def test_plan_llm_includes_effective_skill_index_without_bodies(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(
            prompts={"plan": "<available_skills>{{available_skills}}</available_skills>"},
            tools_whitelist=[], skills=(), persona="persona",
        ),
    )

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"kind":"respond","summary":"Done."}',
        ))])

    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )

    plan_llm({
        "content": "Help",
        "context": {"items": []},
        "effective": {"tools_whitelist": [], "skills_index": [{
            "name": "guide", "description": "Guidance summary", "scope": "project",
            "path": None, "body": "SECRET SKILL BODY",
        }]},
    })

    prompt = captured["messages"][1]["content"]
    index = json.loads(prompt.split("<available_skills>", 1)[1].split("</available_skills>", 1)[0])
    assert index == [{"name": "guide", "description": "Guidance summary"}]
    assert "SECRET SKILL BODY" not in prompt
    assert "SECRET SKILL BODY" not in captured["messages"][0]["content"]


def test_skill_context_injects_only_validated_skill_bodies(monkeypatch):
    from app.services.skills import SkillDefinition

    definitions = {
        "declared": SkillDefinition("declared", "Declared", "project", body="DECLARED BODY"),
        "other": SkillDefinition("other", "Other", "project", body="OTHER BODY"),
    }
    monkeypatch.setattr("app.chat.assistant.nodes._effective_skill_index", lambda state: tuple(definitions.values()))
    state = {"guardrails": {"skills": ["declared"]}}

    assert _skill_context(state) == "### Skill: declared\nDECLARED BODY"
    assert "OTHER BODY" not in _skill_context(state)


def test_skill_context_skips_missing_validated_body(monkeypatch, caplog):
    from app.services.skills import SkillDefinition, SkillError

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (SkillDefinition("missing", "Missing", "global", path="missing.md"),),
    )
    monkeypatch.setattr(
        "app.services.skills.load_skill_body",
        lambda definition: (_ for _ in ()).throw(SkillError("missing body")),
    )

    assert _skill_context({"guardrails": {"skills": ["missing"]}}) == ""
    assert "missing" in caplog.text


def test_skill_context_injects_always_on_memory_skill_without_declared_skills(monkeypatch):
    from app.services.skills import SkillDefinition

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (SkillDefinition("memoria-tukulpan", "Memory", "global", body="MEMORY BODY"),),
    )

    assert _skill_context({"guardrails": {"skills": []}}) == "### Skill: memoria-tukulpan\nMEMORY BODY"


def test_skill_context_injects_always_on_memory_skill_alongside_declared(monkeypatch):
    from app.services.skills import SkillDefinition

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (
            SkillDefinition("memoria-tukulpan", "Memory", "global", body="MEMORY BODY"),
            SkillDefinition("guide", "Guidance", "project", body="GUIDE BODY"),
        ),
    )

    context = _skill_context({"guardrails": {"skills": ["guide"]}})

    assert "### Skill: memoria-tukulpan\nMEMORY BODY" in context
    assert "### Skill: guide\nGUIDE BODY" in context


def test_skill_context_skips_always_on_skill_absent_from_effective_index(monkeypatch):
    from app.services.skills import SkillDefinition

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (SkillDefinition("guide", "Guidance", "project", body="GUIDE BODY"),),
    )

    context = _skill_context({"guardrails": {"skills": ["guide"]}})

    assert "memoria-tukulpan" not in context
    assert context == "### Skill: guide\nGUIDE BODY"


def test_planner_index_carries_only_name_and_description_never_the_always_on_body(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "<available_skills>{{available_skills}}</available_skills>"},
                                tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: (captured.update(kwargs) or SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"respond","summary":"Done."}'))]
            )),
        ))),
    )
    from app.services.skills import SkillDefinition

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (SkillDefinition("memoria-tukulpan", "Memory summary", "global", body="ALWAYS ON SECRET BODY"),),
    )

    plan_llm({"content": "Help", "context": {"items": []},
              "effective": {"tools_whitelist": [], "skills_index": []}})

    prompt = captured["messages"][1]["content"]
    index = json.loads(prompt.split("<available_skills>", 1)[1].split("</available_skills>", 1)[0])
    assert index == [{"name": "memoria-tukulpan", "description": "Memory summary"}]
    assert "ALWAYS ON SECRET BODY" not in prompt
    assert "ALWAYS ON SECRET BODY" not in captured["messages"][0]["content"]


def test_responder_system_prompt_includes_validated_body_but_planner_does_not(monkeypatch):
    from app.services.skills import SkillDefinition

    monkeypatch.setattr(
        "app.chat.assistant.nodes._effective_skill_index",
        lambda state: (SkillDefinition("guide", "Guidance", "project", body="RESPONDER ONLY BODY"),),
    )
    state = {"guardrails": {"skills": ["guide"]}}
    config = SimpleNamespace(persona="persona")

    assert "RESPONDER ONLY BODY" in _responder_system_prompt(state, config)
    assert "RESPONDER ONLY BODY" not in config.persona


def test_plan_llm_substitutes_empty_effective_skill_index(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "<available_skills>{{available_skills}}</available_skills>"},
                                tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: (captured.update(kwargs) or SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"respond","summary":"Done."}'))]
            )),
        ))),
    )
    plan_llm({"content": "Help", "context": {"items": []},
              "effective": {"tools_whitelist": [], "skills_index": []}})

    assert "<available_skills>[]</available_skills>" in captured["messages"][1]["content"]


def test_plan_llm_keeps_malformed_output_invalid(monkeypatch):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"tool"}'))]),
        ))),
    )

    result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    assert result["planner"]["valid"] is False
    assert result["plan"]["summary"] == bounded_fallback("x").summary


@pytest.mark.parametrize(
    ("client", "reason", "stage", "exception_type", "raw_text"),
    [
        (
            SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(create=lambda **kwargs: (_ for _ in ()).throw(ConnectionError("down")))
                )
            ),
            "provider_call_failed",
            "provider",
            "ConnectionError",
            "",
        ),
        (
            SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(
                        create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=" "))])
                    )
                )
            ),
            "empty_completion",
            "completion",
            "ValueError",
            "",
        ),
        (
            SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(
                        create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not json"))])
                    )
                )
            ),
            "invalid_json",
            "parse",
            "JSONDecodeError",
            "not json",
        ),
        (
            SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(
                        create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"tool"}'))])
                    )
                )
            ),
            "planner_output_validation_failed",
            "validation",
            "ValidationError",
            '{"kind":"tool"}',
        ),
    ],
)
def test_plan_llm_records_distinct_failure_diagnostics(monkeypatch, caplog, client, reason, stage, exception_type, raw_text):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    diagnosis = result["planner"]["failure"]
    assert diagnosis["reason"] == reason
    assert diagnosis["stage"] == stage
    assert diagnosis["exception_type"] == exception_type
    assert diagnosis["raw_excerpt"] == raw_text
    assert caplog.records[-1].diagnosis == diagnosis
    rendered = caplog.records[-1].getMessage()
    assert reason in rendered
    assert stage in rendered
    assert exception_type in rendered


def test_plan_llm_bounds_usage_recording_failure(monkeypatch, caplog):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"kind":"respond","arguments":{},"summary":"Done","requires_approval":false}'
            ))]),
        ))),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._record_usage",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("ledger down")),
    )

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    diagnosis = result["planner"]["failure"]
    assert diagnosis["reason"] == "usage_recording_failed"
    assert diagnosis["stage"] == "instrumentation"
    assert diagnosis["exception_type"] == "RuntimeError"
    assert result["planner"]["valid"] is False
    assert result["plan"] == bounded_fallback("x").model_dump()
    assert caplog.records[-1].diagnosis == diagnosis
    rendered = caplog.records[-1].getMessage()
    assert "usage_recording_failed" in rendered
    assert "instrumentation" in rendered
    assert "RuntimeError" in rendered


def test_plan_llm_bounds_completion_extraction_failure(monkeypatch, caplog):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"kind":"respond","arguments":{},"summary":"Done","requires_approval":false}'
            ))]),
        ))),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._completion_text",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("malformed response")),
    )

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    diagnosis = result["planner"]["failure"]
    assert diagnosis["reason"] == "completion_extraction_failed"
    assert diagnosis["stage"] == "extraction"
    assert diagnosis["exception_type"] == "RuntimeError"
    assert result["planner"]["valid"] is False
    assert result["plan"] == bounded_fallback("x").model_dump()
    assert caplog.records[-1].diagnosis == diagnosis
    rendered = caplog.records[-1].getMessage()
    assert "completion_extraction_failed" in rendered
    assert "extraction" in rendered
    assert "RuntimeError" in rendered


def test_plan_llm_records_no_failure_for_valid_plan(monkeypatch, caplog):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content='{"kind":"respond","arguments":{},"summary":"Done","requires_approval":false}'
            ))]),
        ))),
    )

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert "failure" not in result["planner"]
    assert not caplog.records


def test_invalid_plan_keeps_degraded_user_visible_output():
    state = plan({"content": "unsafe request", "planner_output": {"kind": "tool"}})

    assert state["response"] == "No pude planificar esa solicitud de forma segura. Inténtalo nuevamente."


def test_plan_invalid_output_and_guardrail_unsafe_plan_have_distinct_diagnostics(caplog):
    invalid = plan({"content": "unsafe request", "planner_output": {"kind": "tool"}})
    unsafe = guardrails(
        {
            "planner": {"valid": True},
            "plan": {"kind": "tool", "tool": "not-whitelisted", "arguments": {}, "requires_approval": False},
        }
    )

    assert invalid["planner"]["failure"]["reason"] == "planner_output_validation_failed"
    assert unsafe["planner"]["failure"]["reason"] == "unsafe_plan"


@pytest.mark.parametrize(
    ("declared", "index", "expected"),
    [
        (["guide"], ["guide"], ["guide"]),
        (["unknown"], ["guide"], []),
        ([], ["guide"], []),
        (["second", "first", "second", 4], ["first", "second"], ["second", "first"]),
        (["guide"], [], []),
    ],
)
def test_guardrails_keeps_only_ordered_unique_effective_skills(declared, index, expected):
    state = {
        "planner": {"valid": True},
        "plan": {"kind": "respond", "skills": declared},
        "content": "Explain this",
        "effective": {"skills_index": [
            {"name": name, "description": "Description", "scope": "project", "path": None, "body": "Body"}
            for name in index
        ]},
    }

    result = guardrails(state)

    assert result["guardrails"]["skills"] == expected


def test_planner_failure_excerpt_is_bounded_and_guardrail_logs_diagnosis(caplog):
    raw_text = "x" * (_PLANNER_FAILURE_EXCERPT_LIMIT + 100)
    plan_state = {
        "planner": {"valid": True},
        "plan": {
            "kind": "tool",
            "tool": "not-whitelisted",
            "arguments": {"payload": raw_text},
            "requires_approval": False,
        },
    }

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = guardrails(plan_state)

    diagnosis = result["planner"]["failure"]
    assert len(diagnosis["raw_excerpt"]) <= _PLANNER_FAILURE_EXCERPT_LIMIT
    assert caplog.records[-1].diagnosis == diagnosis
    assert diagnosis["raw_excerpt"]


def test_complex_plan_exposes_metadata_only_hook():
    result, valid, diagnosis = parse_planner_output(
        {
            "kind": "complex",
            "arguments": {"steps": ["research", "summarize"]},
            "summary": "This needs a future extension hook.",
            "requires_approval": False,
        }
    )
    assert valid is True
    assert diagnosis is None
    assert result.kind == "complex"
    assert result.tool is None
    state = plan({"content": "complex request", "planner_output": result.model_dump()})
    assert state["extension_hooks"] == {"panel_subagents": "retired"}
    assert state["status"] == "planned"


def test_overlong_summary_keeps_tool_plan_instead_of_falling_back():
    state = plan(
        {
            "content": "Find Ana's customer record.",
            "planner_output": {
                "kind": "tool",
                "tool": "customers.search",
                "arguments": {"query": "Ana"},
                "summary": "x" * 250,
                "requires_approval": False,
            },
        }
    )

    assert state["planner"]["valid"] is True
    assert state["plan"]["kind"] == "tool"
    assert state["plan"]["tool"] == "customers.search"
    assert len(state["plan"]["summary"]) == 200


def test_summary_at_limit_passes_through_unchanged():
    summary = "x" * 200

    result, valid, diagnosis = parse_planner_output(
        {
            "kind": "respond",
            "arguments": {},
            "summary": summary,
            "requires_approval": False,
        }
    )

    assert valid is True
    assert diagnosis is None
    assert result.summary == summary


def test_non_string_summary_still_becomes_invalid_planner_fallback():
    state = plan(
        {
            "content": "Respond to the request.",
            "planner_output": {
                "kind": "respond",
                "arguments": {},
                "summary": 200,
                "requires_approval": False,
            },
        }
    )

    assert state["planner"]["valid"] is False
    assert state["plan"]["kind"] == "respond"
    assert state["error"] == "Invalid planner output."


def test_invalid_planner_output_becomes_bounded_response_fallback():
    fallback = bounded_fallback("malformed planner output")
    assert fallback.kind == "respond"
    assert fallback.requires_approval is False
    assert len(fallback.summary) <= 200

    state = plan(
        {
            "content": "unsafe request",
            "planner_output": {"kind": "tool", "arguments": {"secret": "no"}},
        }
    )
    assert state["planner"]["valid"] is False
    assert state["planner"]["kind"] == "respond"
    assert state["error"] == "Invalid planner output."


def test_normal_planner_flow_remains_unmodified():
    state = plan({
        "content": "What is the current status?",
        "planner_output": {
            "kind": "respond",
            "arguments": {},
            "summary": "The system is operational.",
            "requires_approval": False,
        },
    })

    assert state["status"] == "planned"
    assert state["plan"]["summary"] == "The system is operational."
    assert state["plan"]["requires_approval"] is False


def test_context_text_includes_conversation_identity_when_available():
    state = {
        "context": {
            "items": [{"content": "Pinned fact"}, {"content": "Recent message"}],
            "meta": {"scope": "panel", "entity_id": "thread:42"},
        }
    }

    assert _context_text(state) == (
        "Pinned fact\nRecent message\nConversation identity: scope=panel "
        "(the panel memory read target is derived server-side)"
    )
    assert "entity_id=thread:42" not in _context_text(state)


def test_context_text_omits_conversation_identity_without_complete_meta():
    state = {"context": {"items": [{"content": "Recent message"}], "meta": {}}}

    assert _context_text(state) == "Recent message"


def test_context_text_announces_saved_recap_after_rotation():
    state = {
        "context": {"items": [{"content": "Recent message"}], "meta": {"scope": "panel", "entity_id": "thread:42"}},
        "compaction": {"rotated": True, "failed": False},
    }

    text = _context_text(state)

    assert "recap saved" in text.lower()
    assert "memory.read with scope=own and no entity_id" in text
    assert "conversation identity above" not in text
    assert "unavailable" not in text.lower()


def test_context_text_marks_failed_recap_as_unavailable():
    state = {
        "context": {"items": [{"content": "Recent message"}], "meta": {}},
        "compaction": {"rotated": False, "failed": True},
    }

    text = _context_text(state)

    assert "unavailable" in text.lower()
    assert "memory.read" not in text


def test_context_text_omits_recap_cue_when_compaction_did_not_rotate():
    state = {
        "context": {"items": [{"content": "Recent message"}], "meta": {}},
        "compaction": {"rotated": False, "failed": False},
    }

    assert _context_text(state) == "Recent message"


# --- Real payloads that lost a turn (threads 79 and 80 of the local main-worktree stack) ---

# A prose answer inside an invented `response` field, with real newlines: `json.loads` rejected it
# with "Invalid control character at: line 1 column 541 (char 540)".
_THREAD_79_PAYLOAD = (
    '{"kind":"respond","tool":null,"arguments":null,'
    '"summary":"Sí: métricas, conversaciones con señal de falla y transcripciones.",'
    '"requires_approval":false,"follow_up":false,"skills":[],'
    '"response":"Sí, tengo con qué hacerla en serio: analytics.chatbot_metrics.\n\n'
    'Y ya hay algo que mirar: últimos 30 días, 12 conversaciones."}'
)

# A valid object followed by prose: 'Extra data: line 3 column 1 (char 168)'.
_THREAD_80_PAYLOAD = (
    '{"kind":"respond","summary":"Confirmo que estamos en sesión de planificación.",'
    '"requires_approval":false,"skills":["planning"]}\n\n'
    "Sí, estamos en una sesión de planificación."
)

_STRICT_PLAN = '{"kind":"respond","arguments":{},"summary":"Listo","requires_approval":false}'


def _sequenced_planner_client(contents):
    """A fake provider answering `contents` in order and recording every call."""
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        content = contents[min(len(calls) - 1, len(contents) - 1)]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), calls


def _planner_config(monkeypatch):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )


def test_plan_llm_reads_a_raw_newline_inside_a_string(monkeypatch):
    """S7: one stray newline must not cost the turn its plan."""
    _planner_config(monkeypatch)
    client, calls = _sequenced_planner_client(
        ['{"kind":"respond","arguments":{},"summary":"Línea uno\nLínea dos","requires_approval":false}']
    )
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    result = plan_llm({"content": "Analiza el chatbot", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert result["plan"]["summary"] == "Línea uno\nLínea dos"
    assert result["response"] is None
    assert len(calls) == 1


def test_plan_llm_reads_the_object_when_prose_follows(monkeypatch):
    """S8: a trailing prose paragraph must not cost the turn its plan."""
    _planner_config(monkeypatch)
    client, calls = _sequenced_planner_client([_THREAD_80_PAYLOAD])
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    result = plan_llm({"content": "Analiza el chatbot", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert result["plan"]["summary"] == "Confirmo que estamos en sesión de planificación."
    assert len(calls) == 1


def test_plan_llm_repairs_one_invalid_plan_with_a_bounded_retry(monkeypatch):
    """S9: the exact thread-79 payload fails validation on its invented field, then one retry fixes it."""
    _planner_config(monkeypatch)
    client, calls = _sequenced_planner_client([_THREAD_79_PAYLOAD, _STRICT_PLAN])
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    result = plan_llm({"content": "Analiza el chatbot", "context": {"items": []}})

    assert result["planner"]["valid"] is True
    assert result["plan"]["summary"] == "Listo"
    assert len(calls) == 2
    retry_messages = calls[1]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": _THREAD_79_PAYLOAD}
    assert "JSON" in retry_messages[-1]["content"]
    assert calls[1]["response_format"] == {"type": "json_object"}


def test_plan_llm_gives_up_after_one_repair_and_keeps_the_bounded_message(monkeypatch, caplog):
    """S10: two bad answers degrade the turn, keep its exact message, and cost at most two calls."""
    _planner_config(monkeypatch)
    client, calls = _sequenced_planner_client([_THREAD_79_PAYLOAD, _THREAD_79_PAYLOAD])
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    with caplog.at_level(logging.ERROR, logger="app.chat.assistant.nodes"):
        result = plan_llm({"content": "Analiza el chatbot", "context": {"items": []}})

    assert len(calls) == 2
    assert result["planner"]["valid"] is False
    assert result["planner"]["failure"]["reason"] == "planner_output_validation_failed"
    assert result["plan"]["summary"] == "No pude planificar esa solicitud de forma segura. Inténtalo nuevamente."
    assert caplog.records[-1].diagnosis == result["planner"]["failure"]


def test_plan_llm_does_not_retry_a_provider_failure(monkeypatch):
    """A provider outage is not the model's output; it must not double the paid calls."""
    _planner_config(monkeypatch)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        raise ConnectionError("down")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("app.chat.assistant.nodes._assistant_client", lambda: client)

    result = plan_llm({"content": "Find Ana", "context": {"items": []}})

    assert len(calls) == 1
    assert result["planner"]["failure"]["reason"] == "provider_call_failed"


def test_planner_boundary_rejects_the_retired_delegate_kind():
    """S2: the assistant delegation layer is retired; the trust boundary must not accept it again."""
    with pytest.raises(ValidationError):
        PlannerOutput.model_validate(
            {
                "kind": "delegate",
                "sub_agent": "customer_records",
                "arguments": {},
                "summary": "Delegate the read to the customer-records worker.",
            }
        )


def test_planner_output_has_no_sub_agent_selector():
    assert "sub_agent" not in PlannerOutput.model_fields


def test_assistant_graph_has_no_delegation_span_node():
    from app.chat.assistant.graph import build_assistant_graph

    assert "delegation_span" not in build_assistant_graph().get_graph().nodes


def test_planner_prompt_does_not_advertise_delegation():
    from pathlib import Path

    prompt = Path("agent/prompts/assistant_plan.md").read_text(encoding="utf-8")

    assert "delegate" not in prompt.casefold()


def test_assistant_delegation_module_is_gone():
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.chat.assistant.delegation")


def test_planner_prompt_lists_thread_attachments_with_resolvable_ids(monkeypatch):
    """A tool call needs the attachment id, and only the prompt can carry it."""
    captured = {}

    def fake_create(**kwargs):
        captured["messages"] = kwargs["messages"]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"kind":"tool","tool":"view_image","arguments":{"source":"thread","id":7},'
                    '"summary":"Mirar el adjunto.","requires_approval":false}',
        ))])

    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(prompts={"plan": "{{user_input}}\n{{context}}"}, tools_whitelist=[], skills=(), persona="persona"),
    )
    monkeypatch.setattr(
        "app.chat.assistant.nodes._assistant_client",
        lambda **_kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))),
    )
    attachment = SimpleNamespace(id=7, filename="_.jpeg", kind="image", size=53303, content_type="image/jpeg")

    plan_llm({"content": "puedes ver esta imagen?", "context": {"items": []}, "attachments": [attachment]})

    prompt = captured["messages"][1]["content"]
    assert 'id="7"' in prompt
    assert "_.jpeg" in prompt
    assert 'kind="image"' in prompt
