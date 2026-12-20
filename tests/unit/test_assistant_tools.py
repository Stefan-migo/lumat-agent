from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from app.chat.assistant.tools.registry import (
    APPROVED_WRITE_ALLOWLIST,
    AUTONOMOUS_WRITE_ALLOWLIST,
    MAX_ITEMS,
    CapabilitiesArgs,
    MemoryArgs,
    MemoryDeleteArgs,
    MemorySearchArgs,
    MemoryUpdateArgs,
    MemoryWriteArgs,
    ProjectArchiveArgs,
    ProjectCreateArgs,
    ProjectMergeArgs,
    ProjectListFilesArgs,
    ProjectReadFileArgs,
    ProjectRenameArgs,
    RecipeArgs,
    ToolValidationError,
    TOOL_REGISTRY,
    ToolDefinition,
    _assistant_capabilities,
    execute_tool,
    get_tool,
    tool_schemas,
)
from app.services.prompts import load_assistant_config
from app.chat.assistant.approval import (
    EXECUTION_CONTEXT_PROVIDERS,
    consume_approval,
    execution_context_inputs,
    issue_approval,
    validate_execution,
)
from app.chat.assistant.tools import registry as registry_module
from app.services.projects import ProjectCandidate, ProjectResult
from app.services import tukulpan as memory
from app.chat.assistant.tools.search import BraveSearch, DuckDuckGoSearch, SearchFailure
import httpx
import respx


def _unit_t3_preconditions(tool, arguments):
    if tool == "project.create":
        return {
            "slug": registry_module.projects.normalize_slug(arguments["slug"]),
            "name": arguments["name"].strip(),
            "purpose": registry_module.projects.normalize(arguments["purpose"]),
            "slug_conflict": None,
            "purpose_conflict": None,
            "semantic_candidates": [],
        }
    if tool == "project.rename":
        return {
            "project": {
                "id": 1,
                "slug": registry_module.projects.normalize_slug(arguments["project"]),
                "name": "Gas",
                "status": "active",
            },
            "target_alias": registry_module.projects.normalize(arguments["name"].strip()),
            "project_conflict": None,
            "alias_conflict": None,
        }
    if tool == "project.archive":
        return {
            "project": {
                "id": 1,
                "slug": registry_module.projects.normalize_slug(arguments["project"]),
                "name": "Gas",
                "status": "active",
            }
        }
    if tool == "project.merge":
        source = registry_module.projects.normalize_slug(arguments["source"])
        target = registry_module.projects.normalize_slug(arguments["target"])
        return {
            "source": {"id": 1, "slug": source, "name": "Source", "status": "active"},
            "target": {"id": 2, "slug": target, "name": "Target", "status": "active"},
            "aliases": {"source": [], "target": []},
            "alias_conflict": None,
            "memory_conflicts": [],
            "memory_collisions": [],
            "resolution": {
                "source_slug": source,
                "target_slug": target,
                "source_status": "archived",
                "target_alias": source,
            },
        }
    if tool == "automation.create_rule":
        recipe = registry_module.recipes.get_recipe(arguments["recipe_id"])
        if recipe is None:
            raise ToolValidationError("unknown recipe")
        return {
            "recipe_id": arguments["recipe_id"],
            "parameters": recipe.validate_parameters(arguments.get("parameters") or {}),
            "active_installation_id": None,
            "latest_installation_id": None,
        }
    raise AssertionError(tool)


def _install_unit_t3_provider(monkeypatch, tool):
    def provider(_session, arguments, *, actor=None, scope=None):
        return {
            "preconditions": _unit_t3_preconditions(tool, arguments),
            "effects": {"entity": "unit"},
            "recipient": None,
        }

    monkeypatch.setitem(EXECUTION_CONTEXT_PROVIDERS, tool, provider)


def _unit_context(monkeypatch, tool, arguments):
    _install_unit_t3_provider(monkeypatch, tool)
    return execution_context_inputs(
        SimpleNamespace(), tool, arguments, actor_role="admin", scope={}
    )


def _issue_unit_approval(monkeypatch, plan):
    context = _unit_context(monkeypatch, plan["tool"], plan["arguments"])
    return issue_approval(plan, context=context)


def test_registry_exposes_typed_bounded_tools():
    schemas = tool_schemas()
    assert "customers.search" in schemas
    assert schemas["customers.search"]["type"] == "object"
    assert get_tool("customers.search").read_only is True
    assert get_tool("automation.create_rule").read_only is False


def test_chatbot_metrics_is_a_typed_bounded_read_only_tool():
    schemas = tool_schemas()
    assert "analytics.chatbot_metrics" in schemas
    assert get_tool("analytics.chatbot_metrics").read_only is True
    assert get_tool("analytics.chatbot_metrics").tier == "default"
    assert get_tool("analytics.chatbot_metrics").args_model.model_validate({}).window_days == 7

    with pytest.raises(ValueError):
        get_tool("analytics.chatbot_metrics").args_model.model_validate({"window_days": 32})
    with pytest.raises(ValueError):
        get_tool("analytics.chatbot_metrics").args_model.model_validate({"extra": True})


def test_chatbot_metrics_is_in_assistant_whitelist():
    assert "analytics.chatbot_metrics" in load_assistant_config().tools_whitelist


def test_chatbot_conversations_is_a_typed_bounded_read_only_tool():
    schemas = tool_schemas()
    assert "analytics.chatbot_conversations" in schemas
    tool = get_tool("analytics.chatbot_conversations")
    assert tool.read_only is True
    assert tool.tier == "default"
    parsed = tool.args_model.model_validate({})
    assert (parsed.window_days, parsed.signal, parsed.limit) == (7, "any", 10)

    with pytest.raises(ValueError):
        tool.args_model.model_validate({"signal": "nope"})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"window_days": 32})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"extra": True})


def test_conversation_transcript_is_a_typed_bounded_read_only_tool():
    schemas = tool_schemas()
    assert "conversations.transcript" in schemas
    tool = get_tool("conversations.transcript")
    assert tool.read_only is True
    assert tool.tier == "default"

    with pytest.raises(ValueError):
        tool.args_model.model_validate({})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"conversation_id": 0})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"conversation_id": 5, "extra": True})
    # Ten messages plus their events is what the detail share of the evidence budget holds with
    # readable bodies; the model can still ask for a wider window explicitly.
    assert tool.args_model.model_validate({"conversation_id": 5}).limit == 10


def test_conversation_inspection_tools_are_in_assistant_whitelist():
    whitelist = load_assistant_config().tools_whitelist
    assert "analytics.chatbot_conversations" in whitelist
    assert "conversations.transcript" in whitelist


def test_project_file_writes_run_without_approval_and_validate_exact_arguments():
    """L3/S5: `project_file.*` never asks for an approval — it is a low-risk write, not a gated one."""
    from app.chat.assistant.tools.registry import ApprovalClass, approval_required, is_tool_allowed_for_role

    assert {"project_file.save", "project_file.update"} <= set(load_assistant_config().tools_whitelist)
    for name, valid in (
        ("project_file.save", {"filename": "notes.md", "content": "notes"}),
        ("project_file.update", {"file_id": 1, "content": "notes"}),
    ):
        tool = get_tool(name)
        assert tool.read_only is False
        assert tool.tier == "default"
        assert tool.approval is ApprovalClass.LOW_RISK_WRITE
        assert approval_required(name, thread_id=7) is False
        assert is_tool_allowed_for_role(name, "admin") is True
        assert is_tool_allowed_for_role(name, "operador") is True
        assert is_tool_allowed_for_role(name, "tecnico") is False
        with pytest.raises(ValueError):
            tool.args_model.model_validate({**valid, "extra": True})

    save = get_tool("project_file.save").args_model
    update = get_tool("project_file.update").args_model
    assert save.model_validate({"filename": "a.md", "content": "x"}).content == "x"
    assert len(save.model_validate({"filename": "n" * 251 + ".txt", "content": "x"}).filename) == 255
    assert len(save.model_validate({"filename": "notes.txt", "content": "x" * 200_000}).content) == 200_000
    assert len(update.model_validate({"file_id": 1, "content": "x" * 200_000}).content) == 200_000
    for args in (
        {"filename": "", "content": "x"},
        {"filename": "notes.pdf", "content": "x"},
        {"filename": "n" * 256 + ".txt", "content": "x"},
        {"filename": "notes.txt", "content": ""},
        {"filename": "notes.txt", "content": "x" * 200_001},
        {"filename": "notes.txt", "content": "x", "folder": "f" * 121},
    ):
        with pytest.raises(ValueError):
            save.model_validate(args)
    for args in (
        {"file_id": 0, "content": "x"},
        {"file_id": 1, "content": ""},
        {"file_id": 1, "content": "x" * 200_001},
    ):
        with pytest.raises(ValueError):
            update.model_validate(args)


def _fake_project_file_update(tmp_path, monkeypatch, *, original: bytes, row_id: int = 4, filename: str = "notes.md"):
    import hashlib
    from app.chat.assistant.tools import registry

    stored = tmp_path / filename
    stored.write_bytes(original)
    row = SimpleNamespace(
        id=row_id,
        filename=filename,
        content_type="text/markdown",
        stored_path=str(stored),
        size=len(original),
        sha256=hashlib.sha256(original).hexdigest(),
        source_artifact_root_id=None,
        status="ready",
    )
    project = SimpleNamespace(id=7, slug="gas", status="active")
    thread = SimpleNamespace(id=9)
    backups: list[tuple[str, bytes]] = []
    audits: list[dict] = []

    def fake_save_or_append(_session, _thread, name, content, **_kwargs):
        backups.append((name, content))
        return SimpleNamespace(id=70 + len(backups)), True

    monkeypatch.setattr(
        registry,
        "_resolve_project_file_target",
        lambda *_args, **_kwargs: (project, SimpleNamespace(id=1), thread),
    )
    monkeypatch.setattr(registry.project_files, "get_project_file", lambda *_args, **_kwargs: row)
    monkeypatch.setattr(registry.assistant_artifacts, "save_or_append", fake_save_or_append)
    monkeypatch.setattr("app.services.audit.record_audit", lambda *_args, **kwargs: audits.append(kwargs))
    return stored, row, backups, audits, SimpleNamespace(flush=lambda: None)


def test_project_file_update_accepts_targeted_replacements_alongside_full_content():
    """S7: a change can be expressed as replacements without re-emitting the whole file."""
    update = get_tool("project_file.update").args_model
    schema = get_tool("project_file.update").schema()

    assert "replacements" in schema["properties"]
    assert "content" not in schema.get("required", [])

    parsed = update.model_validate({
        "file_id": 1,
        "replacements": [{"old_text": "old line", "new_text": "new line"}],
    })
    assert parsed.content is None
    assert [(item.old_text, item.new_text) for item in parsed.replacements] == [("old line", "new line")]
    assert update.model_validate({
        "file_id": 1,
        "replacements": [{"old_text": "old line", "new_text": ""}],
    }).replacements[0].new_text == ""
    # The existing full-content form keeps validating exactly as before.
    assert update.model_validate({"file_id": 1, "content": "notes"}).content == "notes"

    for args in (
        {"file_id": 1},
        {"file_id": 1, "content": "notes", "replacements": [{"old_text": "old", "new_text": "new"}]},
        {"file_id": 1, "replacements": []},
        {"file_id": 1, "replacements": [{"old_text": "", "new_text": "new"}]},
        {"file_id": 1, "replacements": [{"old_text": "old"}]},
        {"file_id": 1, "replacements": [{"old_text": "old", "new_text": "new", "extra": 1}]},
    ):
        with pytest.raises(ValueError):
            update.model_validate(args)


def test_project_file_update_applies_targeted_replacements_in_one_call(tmp_path, monkeypatch):
    import hashlib

    original = b"line one\nline two\nline three\n"
    stored, row, backups, audits, session = _fake_project_file_update(tmp_path, monkeypatch, original=original)

    result = execute_tool(
        session,
        "project_file.update",
        {
            "file_id": row.id,
            "replacements": [
                {"old_text": "line two", "new_text": "LINE TWO"},
                {"old_text": "line three", "new_text": "LINE THREE"},
            ],
        },
        owner_id=1,
        trusted_thread_id=9,
        role="admin",
    )

    expected = b"line one\nLINE TWO\nLINE THREE\n"
    assert result["status"] == "completed"
    assert result["result"]["changed"] is True
    assert result["result"]["backup_artifact_id"] == 71
    assert stored.read_bytes() == expected
    assert row.size == len(expected)
    assert row.sha256 == hashlib.sha256(expected).hexdigest()
    assert backups == [("notes.bak.md", original)]
    assert len(audits) == 1
    assert audits[0]["action"] == "project_file.assistant_updated"
    assert audits[0]["after"]["previous_sha256"] == hashlib.sha256(original).hexdigest()
    assert audits[0]["after"]["sha256"] == row.sha256


def test_project_file_update_full_content_path_still_rewrites_the_whole_file(tmp_path, monkeypatch):
    import hashlib

    original = b"before"
    stored, row, backups, audits, session = _fake_project_file_update(tmp_path, monkeypatch, original=original)

    result = execute_tool(
        session,
        "project_file.update",
        {"file_id": row.id, "content": "after"},
        owner_id=1,
        trusted_thread_id=9,
        role="admin",
    )

    assert result["status"] == "completed"
    assert result["result"]["changed"] is True
    assert stored.read_bytes() == b"after"
    assert row.size == 5
    assert row.sha256 == hashlib.sha256(b"after").hexdigest()
    assert backups == [("notes.bak.md", original)]
    assert len(audits) == 1


def test_project_file_update_replacement_failure_names_target_and_place_and_writes_nothing(tmp_path, monkeypatch):
    import hashlib

    original = b"same\nsame\nunique\n"
    stored, row, backups, audits, session = _fake_project_file_update(tmp_path, monkeypatch, original=original)
    original_sha = row.sha256
    cases = (
        ({"old_text": "absent", "new_text": "x"}, ("not found", "absent")),
        ({"old_text": "same", "new_text": "x"}, ("ambiguous", "2 matches", "same")),
    )

    for replacement, expected in cases:
        with pytest.raises(ToolValidationError) as excinfo:
            execute_tool(
                session,
                "project_file.update",
                {"file_id": row.id, "replacements": [replacement]},
                owner_id=1,
                trusted_thread_id=9,
                role="admin",
            )
        message = str(excinfo.value)
        assert "replacement 1" in message
        assert "notes.md" in message
        assert "file_id 4" in message
        for fragment in expected:
            assert fragment in message
        assert stored.read_bytes() == original
        assert row.size == len(original)
        assert row.sha256 == original_sha
        assert backups == []
        assert audits == []


def test_project_file_update_replacement_set_is_atomic_when_a_later_target_fails(tmp_path, monkeypatch):
    import hashlib

    original = b"first\nsecond\n"
    stored, row, backups, audits, session = _fake_project_file_update(tmp_path, monkeypatch, original=original)
    original_sha = row.sha256

    with pytest.raises(ToolValidationError) as excinfo:
        execute_tool(
            session,
            "project_file.update",
            {
                "file_id": row.id,
                "replacements": [
                    {"old_text": "first", "new_text": "FIRST"},
                    {"old_text": "missing", "new_text": "x"},
                ],
            },
            owner_id=1,
            trusted_thread_id=9,
            role="admin",
        )

    message = str(excinfo.value)
    assert "replacement 2" in message
    assert "notes.md" in message
    assert "file_id 4" in message
    assert "not found" in message
    assert stored.read_bytes() == original
    assert row.size == len(original)
    assert row.sha256 == original_sha == hashlib.sha256(original).hexdigest()
    assert backups == []
    assert audits == []


def test_project_file_update_rejects_a_replacement_that_would_empty_the_file(tmp_path, monkeypatch):
    original = b"only line"
    stored, row, backups, audits, session = _fake_project_file_update(tmp_path, monkeypatch, original=original)

    with pytest.raises(ToolValidationError, match="leave the file empty"):
        execute_tool(
            session,
            "project_file.update",
            {"file_id": row.id, "replacements": [{"old_text": "only line", "new_text": ""}]},
            owner_id=1,
            trusted_thread_id=9,
            role="admin",
        )

    assert stored.read_bytes() == original
    assert backups == []
    assert audits == []


def test_settings_update_is_a_typed_bounded_write_tool():
    from app.chat.assistant.tools.registry import (
        APPROVED_WRITE_ALLOWLIST,
        AUTONOMOUS_WRITE_ALLOWLIST,
        is_tool_allowed_for_role,
    )

    assert "settings.update" in tool_schemas()
    tool = get_tool("settings.update")
    assert tool.read_only is False
    assert tool.tier == "default"

    with pytest.raises(ValueError):
        tool.args_model.model_validate({"value": "formal"})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"key": "tone.style"})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"key": "tone.style", "value": "formal", "extra": True})

    assert "settings.update" in APPROVED_WRITE_ALLOWLIST
    assert "settings.update" not in AUTONOMOUS_WRITE_ALLOWLIST
    assert is_tool_allowed_for_role("settings.update", "admin") is True
    assert is_tool_allowed_for_role("settings.update", "operador") is False
    assert is_tool_allowed_for_role("settings.update", "tecnico") is False
    assert "settings.update" in load_assistant_config().tools_whitelist


class _SettingsSession:
    """Minimal stand-in for the settings KV store `settings_service.get_setting` reads."""

    def __init__(self, stored=None):
        self.stored = dict(stored or {})

    def get(self, _model, key):
        if key in self.stored:
            return SimpleNamespace(value=self.stored[key])
        return None


def test_settings_read_is_a_typed_read_only_admin_tool():
    from app.chat.assistant.tools.registry import (
        APPROVED_WRITE_ALLOWLIST,
        AUTONOMOUS_WRITE_ALLOWLIST,
        is_tool_allowed_for_role,
    )

    assert "settings.read" in tool_schemas()
    tool = get_tool("settings.read")
    assert tool.read_only is True
    assert tool.tier == "default"
    assert tool.approval.value == "read_only"
    assert tool.justification == ""

    # Optional `key`, extra fields forbidden.
    assert tool.args_model.model_validate({}).key is None
    assert tool.args_model.model_validate({"key": "tone.style"}).key == "tone.style"
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"key": "tone.style", "extra": True})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"key": ""})

    assert "settings.read" not in APPROVED_WRITE_ALLOWLIST
    assert "settings.read" not in AUTONOMOUS_WRITE_ALLOWLIST
    assert is_tool_allowed_for_role("settings.read", "admin") is True
    assert is_tool_allowed_for_role("settings.read", "operador") is False
    assert is_tool_allowed_for_role("settings.read", "tecnico") is False
    assert "settings.read" in load_assistant_config().tools_whitelist
    # The description tells the model this reads current values and that changes use settings.update.
    assert "settings.update" in tool.description


def _rendered_settings(result):
    """Parse the `key: <json value>` lines `settings.read` renders into a mapping."""
    parsed = {}
    for line in result["result"]["settings"].splitlines():
        key, _, raw = line.partition(": ")
        parsed[key] = json.loads(raw)
    return parsed


def test_settings_read_returns_effective_value_of_every_writable_key():
    from app.services import settings as settings_service

    result = execute_tool(_SettingsSession(), "settings.read", {}, role="admin")

    values = _rendered_settings(result)
    assert result["result"]["count"] == len(settings_service.ASSISTANT_WRITABLE_SETTINGS)
    assert set(values) == set(settings_service.ASSISTANT_WRITABLE_SETTINGS)
    # Keys with a shipped default return it; the four whose effective value is resolved by
    # a getter (conduct, capture questions, reply texts, persona texts) return that, never null.
    assert values["tone.style"] == settings_service.SETTINGS_DEFAULTS["tone.style"]
    assert values["messages.greeting"] == settings_service.SETTINGS_DEFAULTS["messages.greeting"]
    assert values["chat.conduct"] == settings_service.get_conduct(_SettingsSession())
    assert values["capture.questions"] == settings_service.get_capture_questions(_SettingsSession())
    assert values["reply.texts"] == settings_service.get_reply_texts(_SettingsSession())
    assert values["persona.texts"] == settings_service.get_persona_texts(_SettingsSession())
    assert all(value is not None for value in values.values())


def test_settings_read_prefers_the_stored_value_over_the_default():
    from app.services import settings as settings_service

    default = settings_service.SETTINGS_DEFAULTS["tone.style"]
    session = _SettingsSession({"tone.style": "formal"})
    result = execute_tool(session, "settings.read", {"key": "tone.style"}, role="admin")

    assert _rendered_settings(result) == {"tone.style": "formal"}
    assert default != "formal"


def test_settings_read_filters_to_the_requested_key():
    result = execute_tool(_SettingsSession(), "settings.read", {"key": "messages.greeting"}, role="admin")

    assert result["result"]["count"] == 1
    assert set(_rendered_settings(result)) == {"messages.greeting"}


def test_settings_read_refuses_a_key_outside_the_writable_set():
    for key in ("notify.token", "meta_pricing", "openai.api_key", "unknown.key"):
        with pytest.raises(ToolValidationError) as excinfo:
            execute_tool(_SettingsSession(), "settings.read", {"key": key}, role="admin")
        assert key in str(excinfo.value)
        assert "read" in str(excinfo.value)


def test_settings_read_denies_operador_and_tecnico():
    for role in ("operador", "tecnico"):
        with pytest.raises(ToolValidationError, match="not authorized"):
            execute_tool(_SettingsSession(), "settings.read", {}, role=role)


def test_settings_read_response_contains_no_secret_keys():
    from app.services import settings as settings_service

    result = execute_tool(_SettingsSession(), "settings.read", {}, role="admin")
    keys = set(_rendered_settings(result))

    assert keys == set(settings_service.ASSISTANT_WRITABLE_SETTINGS)
    for secret_fragment in ("notify", "meta_pricing", "api_key", "token", "secret", "password"):
        assert not any(secret_fragment in key for key in keys), secret_fragment


def test_skill_propose_is_retired_as_a_user_capability():
    """S15: proposing skills stopped being a user capability.

    The tool is gone from the catalog, from the write allowlists and from every
    role, so neither a fleet of stored configs nor a planner plan can reach it.
    """
    from app.chat.assistant.tools.registry import is_tool_allowed_for_role

    assert "skill.propose" not in tool_schemas()
    assert "skill.propose" not in TOOL_REGISTRY
    assert "skill.propose" not in APPROVED_WRITE_ALLOWLIST
    assert "skill.propose" not in AUTONOMOUS_WRITE_ALLOWLIST
    for role in ("admin", "operador", "tecnico"):
        assert is_tool_allowed_for_role("skill.propose", role) is False
    with pytest.raises(ToolValidationError, match="unknown assistant tool"):
        get_tool("skill.propose")


def test_artifact_save_is_typed_bounded_and_serializes_only_download_metadata(monkeypatch):
    schemas = tool_schemas()
    assert "artifact.save" in schemas
    assert get_tool("artifact.save").read_only is False
    assert schemas["artifact.save"]["type"] == "object"

    for payload in (
        {"filename": "", "content": "x"},
        {"filename": "a.txt", "content": ""},
        {"filename": "a.txt", "content": "x", "extra": True},
    ):
        with pytest.raises(ToolValidationError):
            execute_tool(SimpleNamespace(), "artifact.save", payload, owner_id=1, trusted_thread_id=5, role="admin")

    for kwargs in ({}, {"trusted_thread_id": 5}):
        with pytest.raises(ToolValidationError, match="owner-scoped tool requires the authenticated owner"):
            execute_tool(SimpleNamespace(), "artifact.save", {"filename": "r.md", "content": "abc"}, role="admin", **kwargs)

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: None)
    with pytest.raises(ToolValidationError, match="no accessible chat thread for artifacts"):
        execute_tool(SimpleNamespace(), "artifact.save", {"filename": "r.md", "content": "abc"}, owner_id=1, trusted_thread_id=5, role="admin")

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: SimpleNamespace(id=5))
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.save_or_append",
        lambda *_args, **_kwargs: (
            SimpleNamespace(
                id=9, root_id=9, version=1, thread_id=5, filename="r.md",
                content_type="text/markdown", size=3,
            ),
            True,
        ),
    )
    result = execute_tool(SimpleNamespace(), "artifact.save", {"filename": "r.md", "content": "abc"}, owner_id=1, trusted_thread_id=5, role="admin")
    assert result["result"]["download_path"] == "/panel/api/chat/threads/5/artifacts/9/download"
    serialized = json.dumps(result)
    assert "stored_path" not in serialized
    assert "sha256" not in serialized

@pytest.mark.parametrize("payload", [
    {"artifact_id": 0, "content": "x"},
    {"artifact_id": 4, "content": ""},
    {"artifact_id": 4, "content": "x", "extra": True},
])
def test_artifact_update_is_typed_and_bounded(payload):
    """S6/S8: editing takes an artifact id and content, nothing else."""
    schemas = tool_schemas()
    assert "artifact.update" in schemas
    assert get_tool("artifact.update").read_only is False
    assert schemas["artifact.update"]["required"] == ["artifact_id", "content"]
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "artifact.update", payload, owner_id=1, trusted_thread_id=5, role="admin")


def test_artifact_update_fails_closed_outside_the_owned_thread(monkeypatch):
    """S6: no owned thread and no artifact in the thread are both refusals, not empty edits."""
    for kwargs in ({}, {"trusted_thread_id": 5}):
        with pytest.raises(ToolValidationError, match="owner-scoped tool requires the authenticated owner"):
            execute_tool(SimpleNamespace(), "artifact.update", {"artifact_id": 4, "content": "abc"}, role="admin", **kwargs)

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: None)
    with pytest.raises(ToolValidationError, match="no accessible chat thread for artifacts"):
        execute_tool(SimpleNamespace(), "artifact.update", {"artifact_id": 4, "content": "abc"}, owner_id=1, trusted_thread_id=5, role="admin")

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: SimpleNamespace(id=5))
    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.get_artifact", lambda *_args: None)
    with pytest.raises(ToolValidationError, match="artifact not found"):
        execute_tool(SimpleNamespace(), "artifact.update", {"artifact_id": 4, "content": "abc"}, owner_id=1, trusted_thread_id=5, role="admin")


def test_artifact_update_returns_the_new_version_and_only_download_metadata(monkeypatch):
    """S6/S10: the assistant learns the new version, never a stored path or a digest."""
    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: SimpleNamespace(id=5))
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.get_artifact",
        lambda *_args: SimpleNamespace(id=4, thread_id=5, root_id=4, version=1),
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.append_revision",
        lambda *_args, **_kwargs: (
            SimpleNamespace(id=11, thread_id=5, root_id=4, version=2, filename="r.md", content_type="text/markdown", size=4),
            True,
        ),
    )
    result = execute_tool(SimpleNamespace(), "artifact.update", {"artifact_id": 4, "content": "abcd"}, owner_id=1, trusted_thread_id=5, role="admin")
    assert result["result"] == {
        "artifact_id": 11,
        "root_id": 4,
        "version": 2,
        "filename": "r.md",
        "content_type": "text/markdown",
        "size": 4,
        "changed": True,
        "download_path": "/panel/api/chat/threads/5/artifacts/11/download",
    }
    serialized = json.dumps(result)
    assert "stored_path" not in serialized
    assert "sha256" not in serialized


def test_artifact_delete_is_typed_and_thread_scoped(monkeypatch):
    """S4: deleting is a separate tool, confined to the assistant's artifacts in its own thread."""
    schemas = tool_schemas()
    assert "artifact.delete" in schemas
    assert get_tool("artifact.delete").read_only is False
    assert schemas["artifact.delete"]["required"] == ["artifact_id"]

    for payload in ({"artifact_id": 0}, {"artifact_id": 4, "extra": True}):
        with pytest.raises(ToolValidationError):
            execute_tool(SimpleNamespace(), "artifact.delete", payload, owner_id=1, trusted_thread_id=5, role="admin")

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: None)
    with pytest.raises(ToolValidationError, match="no accessible chat thread for artifacts"):
        execute_tool(SimpleNamespace(), "artifact.delete", {"artifact_id": 4}, owner_id=1, trusted_thread_id=5, role="admin")

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: SimpleNamespace(id=5))
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.delete_artifact",
        lambda *_args, **_kwargs: {"artifact_id": 4, "root_id": 4, "filename": "r.md", "versions_deleted": 2, "deleted": True},
    )
    result = execute_tool(SimpleNamespace(), "artifact.delete", {"artifact_id": 4}, owner_id=1, trusted_thread_id=5, role="admin")
    assert result["result"] == {"artifact_id": 4, "root_id": 4, "filename": "r.md", "versions_deleted": 2, "deleted": True}

    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.delete_artifact", lambda *_args, **_kwargs: None)
    with pytest.raises(ToolValidationError, match="artifact not found"):
        execute_tool(SimpleNamespace(), "artifact.delete", {"artifact_id": 4}, owner_id=1, trusted_thread_id=5, role="admin")


def test_artifact_update_reports_an_unchanged_edit(monkeypatch):
    """S7: pushing the same bytes back is reported, not silently duplicated."""
    monkeypatch.setattr("app.chat.assistant.tools.registry.assistant_artifacts.owned_thread", lambda *_args: SimpleNamespace(id=5))
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.get_artifact",
        lambda *_args: SimpleNamespace(id=4, thread_id=5, root_id=4, version=1),
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.assistant_artifacts.append_revision",
        lambda *_args, **_kwargs: (
            SimpleNamespace(id=4, thread_id=5, root_id=4, version=1, filename="r.md", content_type="text/markdown", size=3),
            False,
        ),
    )
    result = execute_tool(SimpleNamespace(), "artifact.update", {"artifact_id": 4, "content": "abc"}, owner_id=1, trusted_thread_id=5, role="admin")
    assert result["result"]["changed"] is False
    assert result["result"]["version"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"customer_id": 0},
        {"customer_id": 1, "limit": MAX_ITEMS + 1},
        {"customer_id": 1, "unexpected": True},
    ],
)
def test_operational_history_args_reject_invalid_input(payload):
    with pytest.raises(ValueError):
        get_tool("customers.operational_history").args_model.model_validate(payload)


def test_operational_history_projects_bounded_service_results(monkeypatch):
    tool = get_tool("customers.operational_history")

    case_fields = {
        "id": 3, "service": "repair", "priority": "high", "status": "closed",
        "summary": "Completed", "created_at": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "closed_at": None, "amount": Decimal("12.5"),
        "archived_at": datetime(2025, 1, 3, tzinfo=timezone.utc), "responsible_id": 55,
        "customer_id": 99, "internal": "excluded",
    }
    appointment_fields = {
        "id": 4, "service": "inspection", "status": "completed",
        "starts_at": datetime(2025, 1, 2, tzinfo=timezone.utc),
        "ends_at": datetime(2025, 1, 2, 1, tzinfo=timezone.utc),
        "local_start": "2025-01-02T10:00", "timezone": "America/Santiago",
        "customer_id": 99, "message_text": "excluded", "media_url": "excluded",
    }
    case_rows = [SimpleNamespace(**case_fields) for _ in range(3)]
    appointment_rows = [SimpleNamespace(**appointment_fields) for _ in range(3)]
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.cases.list_cases_for_customer",
        lambda session, customer_id, limit: calls.append(("cases", customer_id, limit)) or case_rows,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_customer",
        lambda session, customer_id: calls.append(("appointments", customer_id)) or appointment_rows,
    )

    result = tool.handler(SimpleNamespace(), tool.args_model(customer_id=7, limit=2))

    assert calls == [("cases", 7, 3), ("appointments", 7)]
    assert list(result) == ["cases", "appointments", "has_more"] and len(result["cases"]) == len(result["appointments"]) == 2
    assert result["has_more"] == {"cases": True, "appointments": True}
    assert result["cases"][0] == {
        "id": 3, "service": "repair", "priority": "high", "status": "closed", "summary": "Completed",
        "created_at": "2025-01-01T00:00:00+00:00", "closed_at": None, "amount": 12.5,
        "archived_at": "2025-01-03T00:00:00+00:00", "responsible_id": 55,
    }
    assert result["appointments"][0] == {
        "id": 4, "service": "inspection", "status": "completed", "starts_at": "2025-01-02T00:00:00+00:00",
        "ends_at": "2025-01-02T01:00:00+00:00", "local_start": "2025-01-02T10:00", "timezone": "America/Santiago",
    }
    forbidden = {"customer_id", "name", "phone", "email", "address", "comuna", "consent",
                 "message_text", "media_url", "customer_notes", "internal"}
    serialized = json.dumps(result)
    for field_name in forbidden:
        assert field_name not in serialized


@pytest.mark.parametrize("tool_name", ["customers.search", "customers.list"])
def test_customer_search_tools_project_only_public_fields(monkeypatch, tool_name):
    customer = SimpleNamespace(
        id=7, name="Example", state="nuevo", phone_e164="+56912345678",
        email="private@example.test", address="Private address", comuna="Private comuna",
        consent_status=True, consent_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.search_customers",
        lambda *_args: [customer],
    )

    result = execute_tool(SimpleNamespace(), tool_name, {}, role="admin")["result"]

    assert set(result[0]) == {"id", "name", "state"}
    forbidden = {"phone_e164", "email", "address", "comuna", "consent_status", "consent_at"}
    assert not forbidden.intersection(result[0])


def test_customer_write_tools_are_typed_approved_default_writes():
    from app.chat.assistant.tools.registry import APPROVED_WRITE_ALLOWLIST, ApprovalClass

    expected = {
        "customers.create": {"phone"},
        "customers.update": {"customer_id"},
        "customers.set_state": {"customer_id", "state"},
        "customers.archive": {"customer_id"},
        "customers.unarchive": {"customer_id"},
        "customers.merge": {"customer_id", "other_customer_id"},
    }
    for name, required in expected.items():
        assert name in tool_schemas()
        tool = get_tool(name)
        assert tool.tier == "default"
        assert tool.read_only is False
        assert tool.approval is ApprovalClass.APPROVED_WRITE
        assert tool.justification.strip()
        assert name in APPROVED_WRITE_ALLOWLIST
        assert required <= set(tool.schema()["properties"])
        assert set(tool.schema().get("required", [])) == required


def test_customer_create_args_require_phone_and_forbid_extra_fields():
    tool = get_tool("customers.create")
    with pytest.raises(ValueError):
        tool.args_model.model_validate({})
    with pytest.raises(ValueError):
        tool.args_model.model_validate({"phone": "+56912345678", "extra": True})
    assert tool.args_model.model_validate({"phone": "+56912345678"}).phone == "+56912345678"


def test_customer_update_args_require_customer_id_and_a_profile_field():
    tool = get_tool("customers.update")
    for payload in (
        {"customer_id": 1},
        {"name": "Ana"},
        {"customer_id": 0, "name": "Ana"},
        {"customer_id": 1, "name": "Ana", "extra": True},
    ):
        with pytest.raises(ValueError):
            tool.args_model.model_validate(payload)

    explicit_none = tool.args_model.model_validate({"customer_id": 1, "name": None})
    assert explicit_none.model_fields_set == {"customer_id", "name"}


def test_customer_update_handler_writes_only_provided_fields_and_audits_changes(monkeypatch):
    from app.chat.assistant.tools import registry

    customer = SimpleNamespace(
        id=7,
        name="Ana",
        email="old@example.com",
        comuna="Santiago",
        address="Calle 1",
        phone_e164="+56911112222",
        state="nuevo",
        consent_status=False,
        archived_at=None,
        merged_into_customer_id=None,
    )

    class Session:
        def get(self, _model, key):
            assert key == 7
            return customer

        def flush(self):
            pass

    updates = []
    audits = []

    def fake_update(_session, row, **kwargs):
        updates.append(kwargs)
        for field, value in kwargs.items():
            if value is not None:
                setattr(row, field, value)
        return row

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.update_captured_data",
        fake_update,
    )
    monkeypatch.setattr(
        "app.services.audit.record_audit",
        lambda *args, **kwargs: audits.append(kwargs),
    )

    tool = get_tool("customers.update")
    parsed = tool.args_model.model_validate(
        {"customer_id": 7, "name": "Ana Nueva", "comuna": None}
    )
    result = tool.handler(
        Session(),
        parsed,
        execution_context={
            "preconditions": {"customer": registry._customer_write_snapshot(customer)}
        },
    )

    assert updates == [{"name": "Ana Nueva", "comuna": None}]
    assert audits == [{
        "actor": "assistant",
        "action": "customer.profile_updated",
        "entity": "customer",
        "entity_id": "7",
        "before": {"name": "Ana"},
        "after": {"name": "Ana Nueva"},
    }]
    assert result == {
        "id": 7,
        "name": "Ana Nueva",
        "phone_e164": "+56911112222",
        "state": "nuevo",
        "consent_status": False,
        "email": "old@example.com",
        "comuna": "Santiago",
        "address": "Calle 1",
        "archived_at": None,
    }


def test_customer_create_handler_maps_duplicate_phone_to_a_readable_error(monkeypatch):
    tool = get_tool("customers.create")

    def duplicate(*_args, **_kwargs):
        raise __import__("app.services.customers", fromlist=["PhoneAlreadyExists"]).PhoneAlreadyExists(42)

    monkeypatch.setattr("app.chat.assistant.tools.registry.customers.create_customer", duplicate)

    with pytest.raises(ToolValidationError) as refused:
        tool.handler(
            SimpleNamespace(),
            tool.args_model.model_validate({"phone": "+56911112222"}),
            execution_context={
                "preconditions": {
                    "phone_e164": "+56911112222",
                    "existing_customer_id": None,
                }
            },
        )

    assert str(refused.value) == "preconditions are no longer satisfied"


@pytest.mark.parametrize(
    "state",
    [
        "nuevo", "contactado", "pendiente", "agendado",
        "en_evaluacion", "finalizado", "cancelado", "postventa",
    ],
)
def test_customer_set_state_accepts_every_customer_state(state):
    tool = get_tool("customers.set_state")
    parsed = tool.args_model.model_validate({"customer_id": 1, "state": state})
    assert (parsed.customer_id, parsed.state, parsed.reason) == (1, state, None)


def test_customer_lifecycle_args_are_strict_and_bounded():
    set_tool = get_tool("customers.set_state")
    parsed = set_tool.args_model.model_validate(
        {"customer_id": 7, "state": "agendado", "reason": "visita confirmada"}
    )
    assert (parsed.customer_id, parsed.state, parsed.reason) == (7, "agendado", "visita confirmada")
    for payload in (
        {"customer_id": 1},
        {"customer_id": 1, "state": "desconocido"},
        {"customer_id": 0, "state": "nuevo"},
        {"customer_id": 1, "state": "nuevo", "reason": "x" * 501},
        {"customer_id": 1, "state": "nuevo", "extra": True},
    ):
        with pytest.raises(ValueError):
            set_tool.args_model.model_validate(payload)

    for tool_name in ("customers.archive", "customers.unarchive"):
        tool = get_tool(tool_name)
        assert tool.args_model.model_validate({"customer_id": 1}).customer_id == 1
        for payload in ({}, {"customer_id": 0}, {"customer_id": 1, "extra": True}):
            with pytest.raises(ValueError):
                tool.args_model.model_validate(payload)


def test_customer_set_state_handler_delegates_and_returns_resulting_state(monkeypatch):
    from app.chat.assistant.tools import registry
    from app.models import CustomerState

    customer = SimpleNamespace(
        id=7, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    calls = []

    class Session:
        def get(self, _model, key):
            assert key == 7
            return customer

        def flush(self):
            pass

    def fake_set_state(_session, row, new_state, *, actor, reason):
        calls.append((row.id, new_state, actor, reason))
        row.state = new_state
        return row

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.set_customer_state",
        fake_set_state,
    )
    tool = get_tool("customers.set_state")
    parsed = tool.args_model.model_validate(
        {"customer_id": 7, "state": "contactado", "reason": "llamada"}
    )
    result = tool.handler(
        Session(),
        parsed,
        execution_context={
            "preconditions": {
                "customer": registry._customer_state_snapshot(customer),
                "unresolved_work": {"open_cases": False, "booked_visits": False},
            }
        },
    )

    assert calls == [(7, CustomerState.CONTACTADO, "assistant", "llamada")]
    assert result == {"customer_id": 7, "state": "contactado"}


@pytest.mark.parametrize(
    "error",
    [
        "InvalidStateTransition",
        "ValueError",
    ],
)
def test_customer_set_state_handler_preserves_service_error_message(monkeypatch, error):
    from app.chat.assistant.tools import registry

    customer = SimpleNamespace(
        id=7, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    session = SimpleNamespace(get=lambda _model, _key: customer)
    service_customers = __import__("app.services.customers", fromlist=["InvalidStateTransition"])
    raised = (
        service_customers.InvalidStateTransition("invalid customer transition nuevo -> postventa")
        if error == "InvalidStateTransition"
        else ValueError(
            "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver."
        )
    )
    tool = get_tool("customers.set_state")

    def refuse(*_args, **_kwargs):
        raise raised

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.set_customer_state",
        refuse,
    )
    with pytest.raises(ToolValidationError) as refused:
        tool.handler(
            session,
            tool.args_model.model_validate({"customer_id": 7, "state": "finalizado"}),
            execution_context={
                "preconditions": {
                    "customer": registry._customer_state_snapshot(customer),
                    "unresolved_work": {"open_cases": False, "booked_visits": False},
                }
            },
        )

    assert str(refused.value) == str(raised)


def test_customer_archive_and_unarchive_handlers_delegate_and_return_archived_at(monkeypatch):
    archived_at = datetime(2026, 12, 15, 12, 30, tzinfo=timezone.utc)
    customer = SimpleNamespace(
        id=7,
        name="Ana",
        phone_e164="+56911112222",
        state="nuevo",
        consent_status=False,
        email=None,
        comuna=None,
        address=None,
        archived_at=None,
    )
    calls = []

    class Session:
        def get(self, _model, key):
            assert key == 7
            return customer

        def flush(self):
            pass

    def fake_archive(_session, row, *, actor):
        calls.append(("archive", actor))
        row.archived_at = archived_at
        return row

    def fake_unarchive(_session, row, *, actor):
        calls.append(("unarchive", actor))
        row.archived_at = None
        return row

    monkeypatch.setattr("app.chat.assistant.tools.registry.customers.archive_customer", fake_archive)
    monkeypatch.setattr("app.chat.assistant.tools.registry.customers.unarchive_customer", fake_unarchive)

    archive = get_tool("customers.archive")
    archived = archive.handler(
        Session(),
        archive.args_model.model_validate({"customer_id": 7}),
        execution_context={"preconditions": {"customer": {"id": 7, "archived_at": None}}},
    )
    assert archived == {"customer_id": 7, "archived_at": archived_at.isoformat()}

    unarchive = get_tool("customers.unarchive")
    restored = unarchive.handler(
        Session(),
        unarchive.args_model.model_validate({"customer_id": 7}),
        execution_context={
            "preconditions": {
                "customer": {"id": 7, "archived_at": archived_at.isoformat()}
            }
        },
    )
    assert restored == {"customer_id": 7, "archived_at": None}
    assert calls == [("archive", "assistant"), ("unarchive", "assistant")]


def test_customer_lifecycle_handlers_report_missing_customer(monkeypatch):
    session = SimpleNamespace(get=lambda _model, _key: None)
    preview_tool = get_tool("customers.merge_preview")
    with pytest.raises(ToolValidationError, match="^customer not found$"):
        preview_tool.handler(
            session,
            preview_tool.args_model.model_validate(
                {"customer_id": 999, "other_customer_id": 1000}
            ),
        )

    def write_snapshot(customer_id):
        return {
            "id": customer_id,
            "phone_e164": f"+5690000000{customer_id}",
            "name": "Nadie",
            "email": None,
            "comuna": None,
            "address": None,
            "state": "nuevo",
            "archived_at": None,
            "merged_into_customer_id": None,
        }

    for tool_name, payload, context in (
        (
            "customers.set_state",
            {"customer_id": 999, "state": "contactado"},
            {"preconditions": {
                "customer": {
                    "id": 999, "state": "nuevo", "archived_at": None,
                    "merged_into_customer_id": None,
                },
                "unresolved_work": {"open_cases": False, "booked_visits": False},
            }},
        ),
        (
            "customers.archive",
            {"customer_id": 999},
            {"preconditions": {"customer": {"id": 999, "archived_at": None}}},
        ),
        (
            "customers.unarchive",
            {"customer_id": 999},
            {"preconditions": {"customer": {"id": 999, "archived_at": None}}},
        ),
        (
            "customers.merge",
            {"customer_id": 999, "other_customer_id": 1000},
            {"preconditions": {
                "first": write_snapshot(999),
                "second": write_snapshot(1000),
                "resolution": {"survivor_id": 999, "loser_id": 1000},
            }},
        ),
    ):
        tool = get_tool(tool_name)
        with pytest.raises(ToolValidationError, match="^preconditions are no longer satisfied$"):
            tool.handler(session, tool.args_model.model_validate(payload), execution_context=context)


def test_customer_archive_handlers_preserve_service_errors(monkeypatch):
    customer = SimpleNamespace(id=7, archived_at=None)
    session = SimpleNamespace(get=lambda _model, _key: customer)
    for tool_name, attr in (
        ("customers.archive", "archive_customer"),
        ("customers.unarchive", "unarchive_customer"),
    ):
        tool = get_tool(tool_name)

        def refuse(*_args, **_kwargs):
            raise ValueError("service refused")

        monkeypatch.setattr(f"app.chat.assistant.tools.registry.customers.{attr}", refuse)
        with pytest.raises(ToolValidationError, match="^service refused$"):
            tool.handler(
                session,
                tool.args_model.model_validate({"customer_id": 7}),
                execution_context={
                    "preconditions": {"customer": {"id": 7, "archived_at": None}}
                },
            )


def test_customer_merge_preview_is_typed_read_only_default_tool():
    from app.chat.assistant.tools.registry import APPROVED_WRITE_ALLOWLIST, ApprovalClass

    assert "customers.merge_preview" in tool_schemas()
    tool = get_tool("customers.merge_preview")
    assert tool.tier == "default"
    assert tool.read_only is True
    assert tool.approval is ApprovalClass.READ_ONLY
    assert tool.justification == ""
    assert "customers.merge_preview" not in APPROVED_WRITE_ALLOWLIST
    assert "customers.merge_preview" in load_assistant_config().tools_whitelist
    assert set(tool.schema().get("required", [])) == {"customer_id", "other_customer_id"}
    for payload in (
        {},
        {"customer_id": 1},
        {"customer_id": 0, "other_customer_id": 2},
        {"customer_id": 1, "other_customer_id": 0},
        {"customer_id": 1, "other_customer_id": 2, "extra": True},
    ):
        with pytest.raises(ValueError):
            tool.args_model.model_validate(payload)


def test_customer_merge_args_are_strict_and_allow_equal_pair_for_service_refusal():
    tool = get_tool("customers.merge")
    parsed = tool.args_model.model_validate({"customer_id": 1, "other_customer_id": 2})
    assert (parsed.customer_id, parsed.other_customer_id) == (1, 2)
    # Equal ids are refused by the service with its own message, not as a schema error.
    assert tool.args_model.model_validate({"customer_id": 1, "other_customer_id": 1}).customer_id == 1
    for payload in (
        {},
        {"customer_id": 1},
        {"customer_id": 0, "other_customer_id": 2},
        {"customer_id": 1, "other_customer_id": 0},
        {"customer_id": 1, "other_customer_id": 2, "extra": True},
    ):
        with pytest.raises(ValueError):
            tool.args_model.model_validate(payload)


def test_customer_merge_preview_handler_delegates_and_returns_service_dict(monkeypatch):
    first = SimpleNamespace(id=7)
    second = SimpleNamespace(id=8)
    session = SimpleNamespace(get=lambda _model, key: first if key == 7 else second)
    preview = {
        "survivor_id": 7,
        "loser_id": 8,
        "moved": {
            "conversations": 1,
            "cases": 2,
            "customer_notes": 0,
            "customer_equipment": 0,
            "appointments": 0,
        },
        "memory_conflicts": 1,
        "scalar_conflicts": ["name", "email"],
    }
    calls = []

    def fake_preview(_session, a, b):
        calls.append((a, b))
        return preview

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.preview_customer_merge",
        fake_preview,
    )
    tool = get_tool("customers.merge_preview")
    result = tool.handler(
        session, tool.args_model.model_validate({"customer_id": 7, "other_customer_id": 8})
    )

    assert calls == [(first, second)]
    assert result == preview


def test_customer_merge_handler_previews_then_merges_and_returns_projection_and_moved(monkeypatch):
    from app.chat.assistant.tools import registry

    first = SimpleNamespace(
        id=7, phone_e164="+56911111111", name="Ana", email=None, comuna=None,
        address=None, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    second = SimpleNamespace(
        id=8, phone_e164="+56922222222", name="Otra", email=None, comuna=None,
        address=None, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    survivor = SimpleNamespace(
        id=7,
        name="Ana",
        phone_e164="+56911111111",
        state="nuevo",
        consent_status=False,
        email="ana@example.com",
        comuna="Providencia",
        address="Calle 2",
        archived_at=None,
    )
    moved = {
        "conversations": 1,
        "cases": 2,
        "customer_notes": 3,
        "customer_equipment": 4,
        "appointments": 5,
    }
    session = SimpleNamespace(
        get=lambda _model, key: first if key == 7 else second,
        flush=lambda: None,
    )
    calls = []

    def fake_preview(_session, a, b):
        calls.append(("preview", a, b))
        return {
            "survivor_id": 7,
            "loser_id": 8,
            "moved": moved,
            "memory_conflicts": 0,
            "scalar_conflicts": [],
        }

    def fake_merge(_session, a, b, *, actor, expected_survivor_id=None):
        calls.append(("merge", a, b, actor, expected_survivor_id))
        return survivor

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.preview_customer_merge", fake_preview
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.merge_customers", fake_merge
    )
    tool = get_tool("customers.merge")
    result = tool.handler(
        session,
        tool.args_model.model_validate({"customer_id": 7, "other_customer_id": 8}),
        execution_context={
            "preconditions": {
                "first": registry._customer_write_snapshot(first),
                "second": registry._customer_write_snapshot(second),
                "resolution": {"survivor_id": 7, "loser_id": 8},
            }
        },
    )

    assert calls == [
        ("preview", first, second),
        ("merge", first, second, "assistant", 7),
    ]
    assert result == {
        "survivor": {
            "id": 7,
            "name": "Ana",
            "phone_e164": "+56911111111",
            "state": "nuevo",
            "consent_status": False,
            "email": "ana@example.com",
            "comuna": "Providencia",
            "address": "Calle 2",
            "archived_at": None,
        },
        "moved": moved,
    }


def test_customer_merge_handlers_preserve_service_error_message(monkeypatch):
    from app.chat.assistant.tools import registry

    first = SimpleNamespace(
        id=7, phone_e164="+56911111111", name="Ana", email=None, comuna=None,
        address=None, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    second = SimpleNamespace(
        id=8, phone_e164="+56922222222", name="Otra", email=None, comuna=None,
        address=None, state="nuevo", archived_at=None, merged_into_customer_id=None,
    )
    session = SimpleNamespace(get=lambda _model, key: first if key == 7 else second)

    preview_tool = get_tool("customers.merge_preview")

    def refuse_preview(*_args, **_kwargs):
        raise ValueError("cannot merge a customer into itself")

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.preview_customer_merge",
        refuse_preview,
    )
    with pytest.raises(ToolValidationError, match="^cannot merge a customer into itself$"):
        preview_tool.handler(
            session,
            preview_tool.args_model.model_validate({"customer_id": 7, "other_customer_id": 8}),
        )

    merge_tool = get_tool("customers.merge")
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.preview_customer_merge",
        lambda _session, _a, _b: {
            "survivor_id": 7,
            "loser_id": 8,
            "moved": {},
            "memory_conflicts": 0,
            "scalar_conflicts": [],
        },
    )

    def refuse_merge(*_args, **_kwargs):
        raise ValueError("cannot merge a customer tombstone")

    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.customers.merge_customers", refuse_merge
    )
    with pytest.raises(ToolValidationError, match="^cannot merge a customer tombstone$"):
        merge_tool.handler(
            session,
            merge_tool.args_model.model_validate({"customer_id": 7, "other_customer_id": 8}),
            execution_context={
                "preconditions": {
                    "first": registry._customer_write_snapshot(first),
                    "second": registry._customer_write_snapshot(second),
                    "resolution": {"survivor_id": 7, "loser_id": 8},
                }
            },
        )


def test_registry_exposes_the_single_url_reader_as_a_read_only_tool():
    schemas = tool_schemas()
    assert "web.fetch" in schemas
    assert schemas["web.fetch"]["required"] == ["url"]
    assert get_tool("web.fetch").read_only is True


def test_capabilities_args_forbids_fields():
    with pytest.raises(ValueError):
        CapabilitiesArgs.model_validate({"unexpected": True})


def test_assistant_capabilities_reports_every_whitelisted_tool_without_truncation(monkeypatch):
    whitelist = [*load_assistant_config().tools_whitelist, "assistant.test-extra"]
    monkeypatch.setitem(
        TOOL_REGISTRY,
        "assistant.test-extra",
        ToolDefinition(
            "assistant.test-extra",
            CapabilitiesArgs,
            True,
            lambda _session, _args: {},
            "Test-only capability.",
            tier="default",
        ),
    )
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(tools_whitelist=whitelist),
    )
    result = _assistant_capabilities(SimpleNamespace(), CapabilitiesArgs())
    names = [
        line.split(" — ", 1)[0]
        for line in result["capabilities"].splitlines()
        if " — " in line
    ]

    assert result["tool_count"] == len(whitelist)
    assert result["tool_count"] > MAX_ITEMS
    assert names == whitelist
    assert len(names) == len(whitelist)


def test_assistant_capabilities_excludes_non_whitelisted_registry_entry(monkeypatch):
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(tools_whitelist=["customers.search"]),
    )

    result = _assistant_capabilities(SimpleNamespace(), CapabilitiesArgs())

    assert result["tool_count"] == 1
    assert "customers.search" in result["capabilities"]
    assert "project.list" not in result["capabilities"]


def test_assistant_capabilities_omits_opt_in_tools_outside_effective_whitelist():
    result = execute_tool(
        SimpleNamespace(), "assistant.capabilities", {},
        whitelist={"assistant.capabilities", "customers.search"}, role="admin",
    )

    assert result["status"] == "completed"
    assert result["result"]["tool_count"] == 2
    assert "web.search" not in result["result"]["capabilities"]
    assert "project.create" not in result["result"]["capabilities"]
    assert "Available in this turn's scope" in result["result"]["capabilities"]


def test_assistant_capabilities_lists_enabled_opt_in_tool():
    result = execute_tool(
        SimpleNamespace(), "assistant.capabilities", {},
        whitelist={"assistant.capabilities", "customers.search", "web.search"}, role="admin",
    )

    assert result["status"] == "completed"
    assert result["result"]["tool_count"] == 3
    assert "web.search" in result["result"]["capabilities"]


def test_assistant_capabilities_without_whitelist_keeps_global_catalog_shape(monkeypatch):
    assert get_tool("assistant.capabilities").tier == "default"
    assert get_tool("assistant.capabilities").read_only is True
    whitelist = load_assistant_config().tools_whitelist
    monkeypatch.setattr(
        "app.services.prompts.load_assistant_config",
        lambda **_kwargs: SimpleNamespace(tools_whitelist=whitelist),
    )

    result = _assistant_capabilities(SimpleNamespace(), CapabilitiesArgs())

    assert set(result) == {"tool_count", "capabilities"}
    assert result["tool_count"] == len(whitelist)
    assert "web.search" in result["capabilities"]
    # A caller with no turn context reports the global catalog, so it must not claim
    # the list is scoped to this turn: that header would be a lie in exactly the case
    # where the list is widest.
    assert "turn's scope" not in result["capabilities"]


def test_memory_kpis_is_not_a_registered_tool():
    assert "memory.kpis" not in TOOL_REGISTRY
    assert "dashboard.summary" in TOOL_REGISTRY


def test_appointments_list_is_not_a_registered_tool():
    assert "appointments.list" not in TOOL_REGISTRY
    assert "appointments.upcoming" in TOOL_REGISTRY


def test_no_handler_is_shared_across_tool_domains():
    handler_domains = {}
    for name, definition in TOOL_REGISTRY.items():
        handler_domains.setdefault(definition.handler, set()).add(name.split(".", 1)[0])

    assert all(len(domains) == 1 for domains in handler_domains.values())


def test_memory_args_reject_unknown_scope_and_expose_canonical_scope_schema():
    with pytest.raises(ValueError):
        MemoryArgs.model_validate({"scope": "banana", "entity_id": "whatever"})

    assert sorted(MemoryArgs.model_json_schema()["discriminator"]["mapping"]) == [
        "customer", "own", "personal"
    ]


def test_memory_scope_entity_is_conditional_and_legacy_axes_are_forbidden():
    assert MemoryArgs.model_validate({"scope": "own"}).root.entity_id is None

    with pytest.raises(ValueError):
        MemoryArgs.model_validate({"scope": "own", "entity_id": "thread:7"})
    with pytest.raises(ValueError):
        MemoryArgs.model_validate({"scope": "customer"})
    with pytest.raises(ValueError):
        MemoryArgs.model_validate({"scope": "agent"})
    with pytest.raises(ValueError):
        MemoryArgs.model_validate({"scope": "panel"})


def test_project_tools_are_typed_bounded_and_classified():
    expected = {
        "project.list": True,
        "project.find": True,
        "project.create": False,
        "project.rename": False,
        "project.archive": False,
        "project.merge": False,
    }
    for name, read_only in expected.items():
        assert name in tool_schemas()
        assert get_tool(name).read_only is read_only
        assert get_tool(name).schema()["type"] == "object"

    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.find", {"query": "x" * 201}, owner_id=1, role="admin")
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.merge", {"source": "a", "target": "b", "extra": "no"}, owner_id=1, role="admin")


def test_project_file_tools_are_typed_read_only_and_validate_arguments():
    schemas = tool_schemas()
    for name in ("list_project_files", "read_project_file"):
        assert name in schemas
        assert get_tool(name).read_only is True
        assert schemas[name]["type"] == "object"
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "read_project_file", {"file_id": 0}, owner_id=1, role="admin")
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "list_project_files", {"limit": 0}, owner_id=1, role="admin")
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "list_project_files", {"extra": True}, owner_id=1, role="admin")


@pytest.mark.parametrize("name", ["list_project_files", "read_project_file"])
def test_project_file_tools_require_authenticated_owner(monkeypatch, name):
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.owned_project", lambda *args, **kwargs: None)
    with pytest.raises(ToolValidationError, match="owner-scoped tool requires the authenticated owner"):
        execute_tool(SimpleNamespace(), name, {}, role="admin")
    with pytest.raises(ToolValidationError, match="owner-scoped tool requires the authenticated owner"):
        execute_tool(SimpleNamespace(), name, {}, trusted_thread_id=9, role="admin")


def test_list_project_files_returns_safe_project_file_metadata(monkeypatch):
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.owned_project", lambda *args, **kwargs: SimpleNamespace(id=7, slug="gas"))
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.project_files.list_project_files",
        lambda *_args: [SimpleNamespace(id=1, filename="a.pdf", content_type="application/pdf", size=10, status="ready", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), stored_path="secret", sha256="secret")],
    )
    result = execute_tool(SimpleNamespace(), "list_project_files", {}, owner_id=1, role="admin")
    assert result["status"] == "completed"
    assert result["result"]["project"] == "gas"
    assert result["result"]["files"][0]["filename"] == "a.pdf"
    assert result["result"]["files"][0]["created_at"] == "2026-01-01T00:00:00+00:00"
    serialized = json.dumps(result)
    assert "stored_path" not in serialized
    assert "sha256" not in serialized


def test_read_project_file_page_is_clamped_and_keeps_cursor_before_text(monkeypatch):
    from app.chat.assistant.tools.registry import ProjectReadFileArgs, _project_read_file_page_limit, get_tool

    page_limit = _project_read_file_page_limit()
    # The ceiling the planner has to respect is published in the schema it reads, not only enforced
    # by a validator it cannot see: an invisible bound is a bound the model cannot honour.
    published = get_tool("read_project_file").schema()["properties"]["limit"]
    assert published["maximum"] == page_limit
    assert published["default"] == page_limit
    assert ProjectReadFileArgs(file_id=3).limit == page_limit
    assert ProjectReadFileArgs(file_id=3, limit=page_limit + 1).limit == page_limit

    seen: list[dict] = []
    row = SimpleNamespace(id=3, filename="a.txt")
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.owned_project", lambda *args, **kwargs: SimpleNamespace(id=7, slug="gas"))
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.get_project_file", lambda *_args: row)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.project_files.read_file_text",
        lambda _row, **kwargs: seen.append(kwargs) or {
            "kind": "text", "chars": 10000, "offset": kwargs["offset"],
            "next_offset": kwargs["offset"] + kwargs["limit"], "truncated": True, "text": "page",
        },
    )

    result = execute_tool(SimpleNamespace(), "read_project_file", {"file_id": 3, "limit": page_limit * 4}, owner_id=1, role="admin")["result"]

    # Four times the ceiling is asked for; the reader gets one page and the turn survives.
    assert seen == [{"offset": 0, "limit": page_limit}]
    assert result["next_offset"] == page_limit
    keys = list(result)
    assert max(keys.index(key) for key in ("kind", "chars", "offset", "next_offset", "truncated")) < keys.index("text")


def test_read_project_file_returns_exact_text_and_honest_image_state(monkeypatch):
    row = SimpleNamespace(id=3, filename="a.pdf")
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.owned_project", lambda *args, **kwargs: SimpleNamespace(id=7, slug="gas"))
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.get_project_file", lambda *_args: row)
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.read_file_text", lambda _row, **kwargs: {"kind": "pdf", "text": "hello", "truncated": False, "chars": 5})
    result = execute_tool(SimpleNamespace(), "read_project_file", {"file_id": 3}, owner_id=1, role="admin")
    assert result["result"]["file_id"] == 3
    assert result["result"]["filename"] == "a.pdf"
    assert result["result"]["text"] == "hello"

    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.read_file_text", lambda _row, **kwargs: {"kind": "image", "text": "", "truncated": False, "chars": 0})
    image = execute_tool(SimpleNamespace(), "read_project_file", {"file_id": 3}, owner_id=1, role="admin")
    assert image["result"]["text"] == ""


def test_read_project_file_rejects_missing_file(monkeypatch):
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.owned_project", lambda *args, **kwargs: SimpleNamespace(id=7, slug="gas"))
    monkeypatch.setattr("app.chat.assistant.tools.registry.project_files.get_project_file", lambda *_args: None)
    with pytest.raises(ToolValidationError, match="project file not found"):
        execute_tool(SimpleNamespace(), "read_project_file", {"file_id": 3}, owner_id=1, role="admin")


@pytest.mark.parametrize("name", ["list_project_files", "read_project_file"])
def test_project_file_tools_deny_technician_role(name):
    with pytest.raises(ToolValidationError, match="not authorized"):
        execute_tool(SimpleNamespace(), name, {}, owner_id=1, role="tecnico")


def test_project_list_and_find_return_explicit_project_projections(monkeypatch):
    project = SimpleNamespace(
        id=7, slug="gas", name="Gas service", purpose="P" * 500,
        created_at=datetime(2026, 1, 2, tzinfo=timezone.utc), owner_id=1,
        purpose_embedding=[0.1, 0.2], config={"private": "must not leak"},
    )
    monkeypatch.setattr("app.chat.assistant.tools.registry.projects.list", lambda *_args, **_kwargs: [project])
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *_args, **_kwargs: ProjectResult(project, []),
    )

    listed = execute_tool(SimpleNamespace(), "project.list", {}, owner_id=1, role="admin")["result"]
    found = execute_tool(SimpleNamespace(), "project.find", {"query": "gas"}, owner_id=1, role="admin")["result"]

    expected_keys = {"id", "slug", "name", "purpose", "created_at"}
    assert set(listed[0]) == expected_keys
    assert set(found["project"]) == expected_keys
    assert listed[0]["purpose"] == found["project"]["purpose"]
    assert len(listed[0]["purpose"]) <= 120
    assert listed[0]["purpose"].endswith("…")
    assert listed[0]["created_at"] == "2026-01-02T00:00:00+00:00"
    assert "owner_id" not in json.dumps([listed, found])
    assert "purpose_embedding" not in json.dumps([listed, found])
    assert "must not leak" not in json.dumps([listed, found])


def test_project_tools_fail_closed_without_authenticated_owner(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.list",
        lambda *args, **kwargs: [],
    )
    with pytest.raises(
        ToolValidationError, match="owner-scoped tool requires the authenticated owner"
    ):
        execute_tool(SimpleNamespace(), "project.list", {}, role="admin")

    # A trusted thread does not substitute for the authenticated owner.
    with pytest.raises(
        ToolValidationError, match="owner-scoped tool requires the authenticated owner"
    ):
        execute_tool(SimpleNamespace(), "project.list", {}, trusted_thread_id=9, role="admin")

    result = execute_tool(SimpleNamespace(), "project.list", {}, owner_id=1, role="admin")
    assert result["status"] == "completed"


def test_project_whitelist_is_checked_at_execution_boundary(monkeypatch):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.list",
        lambda *args, **kwargs: called.append(True),
    )

    with pytest.raises(ToolValidationError, match="not whitelisted"):
        execute_tool(SimpleNamespace(), "project.list", {}, whitelist={"customers.list"}, role="admin")
    assert called == []


def test_ambiguous_project_find_requires_approval_without_selecting_namespace(monkeypatch):
    candidate = ProjectCandidate("gas", "Gas", 0.91)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *args, **kwargs: ProjectResult(None, [candidate], requires_approval=True),
    )

    result = execute_tool(SimpleNamespace(), "project.find", {"query": "gas service"}, owner_id=1, role="admin")

    assert result["status"] == "approval_pending"
    assert result["result"]["project"] is None
    assert result["result"]["candidates"][0]["slug"] == "gas"
    assert result["approval"]["project_payload"]["operation"] == "find"


def _approved_project_plan(tool, arguments, decision):
    return {
        "tool": tool,
        "arguments": arguments,
        "project_payload": {
            "operation": tool.removeprefix("project."),
            "arguments": arguments,
            "decision": decision,
        },
    }


def test_approved_project_find_selects_candidate(monkeypatch):
    candidate = ProjectCandidate("gas", "Gas", 0.91)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *args, **kwargs: ProjectResult(
            project=None, candidates=[candidate], requires_approval=True
        ) if kwargs.get("_approval") is None else ProjectResult(
            project="gas", candidates=[candidate], requires_approval=False
        ),
    )
    plan = _approved_project_plan("project.find", {"query": "gas service"}, {"selected_slug": "gas"})
    approval = issue_approval(plan)
    assert consume_approval(approval, approval["token"]) is True

    result = execute_tool(SimpleNamespace(), "project.find", plan["arguments"], approval=approval, owner_id=1, role="admin")

    assert result["status"] == "completed"
    assert result["result"]["project"] == "gas"
    assert result["result"]["requires_approval"] is False


def test_approved_project_create_reuses_candidate(monkeypatch):
    candidate = ProjectCandidate("gas", "Gas", 0.91)
    existing = SimpleNamespace(slug="gas")
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: existing if kwargs.get("_approval") else ProjectResult(None, [candidate], True),
    )
    plan = _approved_project_plan(
        "project.create",
        {"slug": "gas-new", "name": "Gas", "purpose": "gas service"},
        {"selected_slug": "gas"},
    )
    approval = _issue_unit_approval(monkeypatch, plan)
    assert consume_approval(approval, approval["token"]) is True

    result = execute_tool(SimpleNamespace(), "project.create", plan["arguments"], approval=approval, owner_id=1, role="admin")

    assert result["status"] == "completed"
    assert result["result"]["slug"] == "gas"


def test_approved_project_create_creates_distinct_project(monkeypatch):
    created = SimpleNamespace(slug="gas-new")
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: created if kwargs.get("_approval") else ProjectResult(
            None, [ProjectCandidate("gas", "Gas", 0.91)], True
        ),
    )
    plan = _approved_project_plan(
        "project.create",
        {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"},
        {"create_distinct": True},
    )
    approval = _issue_unit_approval(monkeypatch, plan)
    assert consume_approval(approval, approval["token"]) is True

    result = execute_tool(SimpleNamespace(), "project.create", plan["arguments"], approval=approval, owner_id=1, role="admin")

    assert result["status"] == "completed"
    assert result["result"]["slug"] == "gas-new"


def test_project_approval_decision_is_required_and_replay_or_changes_select_nothing(monkeypatch):
    calls = []
    candidate = ProjectCandidate("gas", "Gas", 0.91)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.find",
        lambda *args, **kwargs: calls.append(kwargs.get("_approval")) or ProjectResult(
            project=None, candidates=[candidate], requires_approval=kwargs.get("_approval") is None
        ),
    )
    arguments = {"query": "gas service"}
    plan = _approved_project_plan("project.find", arguments, {"selected_slug": "gas"})
    approval = issue_approval(plan)

    pending = execute_tool(SimpleNamespace(), "project.find", arguments, owner_id=1, role="admin")
    assert pending["status"] == "approval_pending"
    assert pending["result"]["project"] is None
    assert calls == [None]

    assert consume_approval(approval, approval["token"]) is True
    execute_tool(SimpleNamespace(), "project.find", arguments, approval=approval, owner_id=1, role="admin")
    assert calls[-1] is not None
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.find", {"query": "changed"}, approval=approval, owner_id=1, role="admin")
    assert len(calls) == 2
    assert consume_approval(approval, approval["token"]) is False

    expired = issue_approval(plan, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.find", arguments, approval=expired, owner_id=1, role="admin")


def test_project_mutation_requires_consumed_exact_non_expired_approval(monkeypatch):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.rename",
        lambda *args, **kwargs: called.append(True),
    )
    arguments = {"project": "gas", "name": "Gas Service"}
    plan = {"tool": "project.rename", "arguments": arguments}
    approval = _issue_unit_approval(monkeypatch, plan)

    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.rename", arguments, approval=approval, owner_id=1, role="admin")
    assert called == []

    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True
    execute_tool(SimpleNamespace(), "project.rename", arguments, approval=approval, owner_id=1, role="admin")
    assert called == [True]

    changed = {"project": "gas", "name": "Changed"}
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.rename", changed, approval=approval, owner_id=1, role="admin")
    assert called == [True]


def test_unknown_and_invalid_tools_are_rejected_before_execution():
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "not-a-tool", {}, role="admin")
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "customers.search", {"limit": 1000}, role="admin")


def test_write_requires_consumed_exact_approval(monkeypatch):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: called.append((args, kwargs)),
    )
    args = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "automation.create_rule", args, role="admin")
    assert called == []
    approval = {
        "status": "consumed",
        "arguments_sha256": "wrong",
    }
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "automation.create_rule", args, approval=approval, role="admin")
    assert called == []


def _approved_project(monkeypatch, tool, arguments, decision=None):
    plan = {"tool": tool, "arguments": arguments}
    if tool == "project.create":
        plan["project_payload"] = {
            "operation": "create", "arguments": arguments, "decision": decision,
        }
    approval = _issue_unit_approval(monkeypatch, plan)
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True
    return approval


def test_project_create_uses_approved_decision_and_real_execute_path(monkeypatch):
    called = []
    created = SimpleNamespace(slug="gas-new")
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: called.append(kwargs.get("_approval")) or created,
    )
    arguments = {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"}
    approval = _approved_project(monkeypatch, "project.create", arguments, {"create_distinct": True})

    result = execute_tool(
        SimpleNamespace(), "project.create", arguments, approval=approval, owner_id=1, role="admin"
    )

    assert result["status"] == "completed"
    assert result["result"]["slug"] == "gas-new"
    assert called
    assert approval["project_payload"]["decision"] == {"create_distinct": True}


@pytest.mark.parametrize("decision", [None, {"unexpected": True}, {"create_distinct": False}])
def test_project_create_rejects_missing_or_invalid_approved_decision_without_mutation(monkeypatch, decision):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: called.append(True),
    )
    arguments = {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"}
    approval = _approved_project(monkeypatch, "project.create", arguments, decision)

    with pytest.raises(ToolValidationError, match="decision"):
        execute_tool(SimpleNamespace(), "project.create", arguments, approval=approval, owner_id=1, role="admin")
    assert called == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("project.rename", {"project": "gas", "name": "Gas Service"}),
        ("project.archive", {"project": "gas"}),
        ("project.merge", {"source": "gas-old", "target": "gas"}),
    ],
)
def test_approved_project_mutations_use_real_execute_path(monkeypatch, tool, arguments):
    called = []
    monkeypatch.setattr(
        f"app.chat.assistant.tools.registry.projects.{tool.removeprefix('project.')}",
        lambda *args, **kwargs: called.append(True) or SimpleNamespace(slug="gas"),
    )
    approval = _approved_project(monkeypatch, tool, arguments)

    result = execute_tool(SimpleNamespace(), tool, arguments, approval=approval, owner_id=1, role="admin")

    assert result["status"] == "completed"
    assert called == [True]


@pytest.mark.parametrize("field,value", [("arguments_sha256", "wrong"), ("project_sha256", "wrong")])
def test_project_approval_tampering_is_rejected_before_mutation(monkeypatch, field, value):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.rename",
        lambda *args, **kwargs: called.append(True),
    )
    arguments = {"project": "gas", "name": "Gas Service"}
    approval = _approved_project(monkeypatch, "project.rename", arguments)
    approval[field] = value

    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "project.rename", arguments, approval=approval, owner_id=1, role="admin")
    assert called == []


def test_write_argument_schemas_forbid_missing_and_extra_fields():
    with pytest.raises(ValueError):
        ProjectCreateArgs.model_validate({"slug": "s", "name": "N"})
    with pytest.raises(ValueError):
        ProjectRenameArgs.model_validate({"project": "s", "name": "N", "extra": 1})
    with pytest.raises(ValueError):
        ProjectArchiveArgs.model_validate({"project": "s", "extra": 1})
    with pytest.raises(ValueError):
        ProjectMergeArgs.model_validate({"source": "s", "target": "t", "extra": 1})
    with pytest.raises(ValueError):
        RecipeArgs.model_validate({"parameters": {"channel": "whatsapp"}})
    with pytest.raises(ValueError):
        RecipeArgs.model_validate({"recipe_id": "appointment_confirmation", "extra": True})


def test_project_create_requires_exact_decision_payload(monkeypatch):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.projects.create",
        lambda *args, **kwargs: called.append(True),
    )
    args = {"slug": "s", "name": "N", "purpose": "P"}
    approval = _issue_unit_approval(monkeypatch, {
        "tool": "project.create",
        "arguments": args,
        "project_payload": {"operation": "create", "arguments": args, "decision": {"create_distinct": True}},
    })
    assert consume_approval(approval, approval["token"])
    execute_tool(SimpleNamespace(), "project.create", args, approval=approval, owner_id=1, role="admin")
    assert called == [True]

    bad = _issue_unit_approval(monkeypatch, {
        "tool": "project.create",
        "arguments": args,
        "project_payload": {"operation": "create", "arguments": args, "decision": {"unexpected": True}},
    })
    assert consume_approval(bad, bad["token"])
    with pytest.raises(ToolValidationError, match="decision"):
        execute_tool(SimpleNamespace(), "project.create", args, approval=bad, owner_id=1, role="admin")
    assert called == [True]


def test_write_handler_failure_is_preserved_as_error_evidence(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    args = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}
    approval = _issue_unit_approval(monkeypatch, {"tool": "automation.create_rule", "arguments": args})
    assert consume_approval(approval, approval["token"])
    result = execute_tool(SimpleNamespace(), "automation.create_rule", args, approval=approval, role="admin")
    assert result["status"] == "error"
    assert result["evidence"]["status"] == "error"


def test_handler_database_error_rolls_back_savepoint_and_hides_driver_text(monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    class Savepoint:
        def __init__(self):
            self.exited_with = None

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, _tb):
            self.exited_with = exc_type
            return False

    savepoint = Savepoint()
    session = SimpleNamespace(begin_nested=lambda: savepoint)
    driver_text = "duplicate key value violates unique constraint uq_projects_owner_normalized_slug"
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            SQLAlchemyError("INSERT INTO projects ... " + driver_text)
        ),
    )
    args = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}
    approval = _issue_unit_approval(monkeypatch, {"tool": "automation.create_rule", "arguments": args})
    assert consume_approval(approval, approval["token"])

    result = execute_tool(session, "automation.create_rule", args, approval=approval, role="admin")

    assert savepoint.exited_with is SQLAlchemyError
    assert result["status"] == "error"
    assert result["error"] == "database operation failed; no changes were applied"
    assert result["evidence"]["reason"] == result["error"]
    assert "uq_projects" not in result["error"]
    assert "duplicate key" not in result["error"]


def test_approved_recipe_install_configures_inactive_through_installer(monkeypatch):
    calls = []
    session = SimpleNamespace()
    installation = SimpleNamespace(id=3)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *args, **kwargs: calls.append((args, kwargs)) or installation,
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.installation_snapshot",
        lambda row: {"id": row.id, "enabled": False, "activated_at": None},
    )
    arguments = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}
    approval = _issue_unit_approval(monkeypatch, {"tool": "automation.create_rule", "arguments": arguments})
    assert consume_approval(approval, approval["token"])

    result = execute_tool(session, "automation.create_rule", arguments, approval=approval, role="admin")

    assert result["status"] == "completed"
    assert calls == [((session, "appointment_confirmation", {"channel": "whatsapp"}), {"actor": "assistant", "executor_origin": True})]
    assert result["result"] == {"id": 3, "enabled": False, "activated_at": None}


def test_unknown_recipe_install_returns_error_evidence(monkeypatch):
    called = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.automation_installations.install",
        lambda *_args, **_kwargs: called.append(True),
    )
    arguments = {"recipe_id": "not-a-recipe", "parameters": {}}
    approval = issue_approval(
        {"tool": "automation.create_rule", "arguments": arguments},
        context={
            "preconditions": {
                "recipe_id": "not-a-recipe",
                "parameters": {},
                "active_installation_id": None,
                "latest_installation_id": None,
            },
        },
    )
    assert consume_approval(approval, approval["token"])

    with pytest.raises(ToolValidationError, match="unknown recipe"):
        execute_tool(
            SimpleNamespace(get=lambda *_args: None),
            "automation.create_rule", arguments,
            approval=approval, role="admin",
        )
    assert called == []


@respx.mock
def test_web_search_returns_bounded_provider_neutral_evidence():
    route = respx.get("https://api.search.brave.com/res/v1/web/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "T" * 2_000,
                            "url": "https://example.test/result",
                            "description": "S" * 2_000,
                        }
                        for _ in range(8)
                    ]
                }
            },
        )
    )

    results = BraveSearch(api_key="test-key").search("safe query", limit=99)

    assert route.called
    assert len(results) == 5
    assert set(results[0]) == {"title", "url", "snippet"}
    assert len(results[0]["title"]) <= 100
    assert len(results[0]["snippet"]) <= 200
    assert len(json.dumps(results)) < 4_000


@respx.mock
def test_web_search_sanitizes_html_and_entities_in_text_fields():
    respx.get("https://api.search.brave.com/res/v1/web/search").respond(
        200,
        json={
            "web": {
                "results": [
                    {
                        "title": "<em>Calefont</em> &amp; Chile",
                        "url": "https://example.test/result",
                        "description": "<strong>entre $90.000 y $280.000</strong> &amp; más",
                    }
                ]
            }
        },
    )

    result = BraveSearch(api_key="test-key").search("safe query")[0]

    assert "<" not in result["title"]
    assert ">" not in result["title"]
    assert "<" not in result["snippet"]
    assert ">" not in result["snippet"]
    assert result["title"] == "Calefont & Chile"
    assert result["snippet"] == "entre $90.000 y $280.000 & más"


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
@respx.mock
def test_web_search_provider_failures_are_explicit(status, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    respx.get("https://api.search.brave.com/res/v1/web/search").respond(status)

    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")


def _search_hit() -> dict:
    return {
        "web": {
            "results": [
                {
                    "title": "Calefont",
                    "url": "https://example.test/result",
                    "description": "un resultado",
                }
            ]
        }
    }


@respx.mock
def test_web_search_rate_limit_waits_and_retries_once(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    route = respx.get("https://api.search.brave.com/res/v1/web/search")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(200, json=_search_hit()),
    ]

    results = BraveSearch(api_key="test-key").search("safe query")

    assert len(route.calls) == 2
    assert slept == [1.0]
    assert results[0]["url"] == "https://example.test/result"


@respx.mock
def test_web_search_rate_limit_wait_is_capped(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    route = respx.get("https://api.search.brave.com/res/v1/web/search")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "99"}),
        httpx.Response(200, json=_search_hit()),
    ]

    BraveSearch(api_key="test-key").search("safe query")

    assert len(route.calls) == 2
    assert slept == [2.0]


@respx.mock
def test_web_search_rate_limit_without_header_uses_the_default_wait(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    route = respx.get("https://api.search.brave.com/res/v1/web/search")
    route.side_effect = [
        httpx.Response(429),
        httpx.Response(200, json=_search_hit()),
    ]

    BraveSearch(api_key="test-key").search("safe query")

    assert len(route.calls) == 2
    assert slept == [1.0]


@respx.mock
def test_web_search_rate_limit_that_persists_fails_after_one_retry(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    route = respx.get("https://api.search.brave.com/res/v1/web/search")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(429, headers={"Retry-After": "1"}),
    ]

    with pytest.raises(SearchFailure, match="rate-limited"):
        BraveSearch(api_key="test-key").search("safe query")

    assert len(route.calls) == 2
    assert slept == [1.0]


@respx.mock
def test_web_search_non_rate_limit_failure_does_not_retry(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    route = respx.get("https://api.search.brave.com/res/v1/web/search").respond(500)

    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")

    assert len(route.calls) == 1
    assert slept == []


@respx.mock
def test_web_search_challenge_timeout_and_malformed_payload_are_failures():
    respx.get("https://api.search.brave.com/res/v1/web/search").respond(
        202, content=b"<html><body>challenge</body></html>"
    )
    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")

    respx.get("https://api.search.brave.com/res/v1/web/search").respond(
        200, content=b"not json"
    )
    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")

    respx.get("https://api.search.brave.com/res/v1/web/search").respond(200, json={"web": {}})
    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")


@respx.mock
def test_web_search_timeout_is_explicit():
    respx.get("https://api.search.brave.com/res/v1/web/search").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )

    with pytest.raises(SearchFailure):
        BraveSearch(api_key="test-key").search("safe query")


@respx.mock
def test_web_search_empty_results_are_the_only_empty_success():
    route = respx.get("https://api.search.brave.com/res/v1/web/search").respond(
        200, json={"web": {"results": []}}
    )

    assert BraveSearch(api_key="test-key").search("safe query") == []
    assert route.calls[0].request.headers["X-Subscription-Token"] == "test-key"


def test_web_search_missing_api_key_fails_fast(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.search.get_settings",
        lambda **_kwargs: SimpleNamespace(brave_search_api_key=" "),
    )

    with pytest.raises(SearchFailure, match="BRAVE_SEARCH_API_KEY"):
        BraveSearch().search("safe query")


@pytest.mark.parametrize("tool_name", ["conversations.list", "conversations.search"])
def test_conversation_tools_project_public_fields_and_preserve_paging(monkeypatch, tool_name):
    conversation = SimpleNamespace(
        id=1, wa_phone="+56912345678", state=SimpleNamespace(value="bot"),
        summary="S" * 500, last_message_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        responsible_id=40, version=7,
        captured_data={"private": "excluded"},
    )
    rows = [
        (SimpleNamespace(
            id=index, wa_phone=f"+5690000000{index}", state=SimpleNamespace(value="bot"),
            summary=None, last_message_at=None, responsible_id=10 + index, version=index,
        ), f"Customer {index}")
        for index in range(2)
    ] + [(conversation, "Ana Example")]
    calls = []
    open_calls = []
    monkeypatch.setattr(
        "app.services.conversations.list_conversations",
        lambda session, query, limit: calls.append((query, limit)) or rows,
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window_open_by_conversation",
        lambda session, ids: open_calls.append(list(ids)) or {conversation_id: True for conversation_id in ids},
    )

    arguments = {"limit": 1, "offset": 2}
    if tool_name == "conversations.search":
        arguments["query"] = "Ana"
    result = execute_tool(SimpleNamespace(), tool_name, arguments, role="admin")["result"]

    assert calls == [("Ana" if tool_name == "conversations.search" else None, 3)]
    assert open_calls == [[1]]
    assert result["fields"] == [
        "id", "customer_name", "phone", "state", "summary", "last_message_at",
        "responsible_id", "version", "reply_window_open",
    ]
    assert len(result["rows"]) == 1
    assert result["rows"][0] == [
        1, "Ana Example", "+56912345678", "bot", "S" * 49 + "…",
        "2026-01-01T00:00", 40, 7, True,
    ]
    assert "captured_data" not in json.dumps(result)


def test_conversations_and_appointments_use_service_seams(monkeypatch):
    conversation = SimpleNamespace(
        id=1, wa_phone="+56912345678", state=SimpleNamespace(value="bot"),
        summary="summary", last_message_at=None, responsible_id=40, version=2,
    )
    appointment = SimpleNamespace(id=2, starts_at=datetime.now(timezone.utc) + timedelta(days=1))
    monkeypatch.setattr(
        "app.services.conversations.list_conversations",
        lambda session, query, limit: [(conversation, "Ana")],
    )
    monkeypatch.setattr(
        "app.services.conversations.reply_window_open_by_conversation",
        lambda session, ids: {conversation_id: True for conversation_id in ids},
    )
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_range",
        lambda *args, **kwargs: [(appointment, None, None, None, None)],
    )
    assert execute_tool(SimpleNamespace(), "conversations.search", {"query": "a"}, role="admin")["result"] == {
        "fields": [
            "id", "customer_name", "phone", "state", "summary", "last_message_at",
            "responsible_id", "version", "reply_window_open",
        ],
        "rows": [[1, "Ana", "+56912345678", "bot", "summary", None, 40, 2, True]],
    }
    assert execute_tool(SimpleNamespace(), "appointments.upcoming", {}, role="admin")["result"][0]["id"] == 2


def test_upcoming_appointments_use_the_technician_seam_only_for_tecnico(monkeypatch):
    own = SimpleNamespace(id=2, starts_at=datetime.now(timezone.utc) + timedelta(days=1))
    calls = []

    def _for_technician(session, technician_id):
        calls.append(("technician", technician_id))
        return [(own, None, None)]

    def _for_range(session, from_date, to_date, timezone_name):
        calls.append(("range", None))
        return [(own, None, None, None, None)]

    monkeypatch.setattr("app.chat.assistant.tools.registry.scheduling.list_for_technician", _for_technician)
    monkeypatch.setattr("app.chat.assistant.tools.registry.scheduling.list_for_range", _for_range)

    technician = execute_tool(SimpleNamespace(), "appointments.upcoming", {}, role="tecnico", owner_id=42)
    assert calls == [("technician", 42)]
    assert [item["id"] for item in technician["result"]] == [2]

    calls.clear()
    for role in ("admin", "operador"):
        assert execute_tool(
            SimpleNamespace(), "appointments.upcoming", {}, role=role, owner_id=42
        )["result"][0]["id"] == 2
    assert calls == [("range", None), ("range", None)]


def test_upcoming_appointments_fail_closed_for_tecnico_without_an_authenticated_owner(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.scheduling.list_for_technician",
        lambda *args, **kwargs: pytest.fail("must not query the agenda without an owner"),
    )

    with pytest.raises(ToolValidationError, match="authenticated owner"):
        execute_tool(SimpleNamespace(), "appointments.upcoming", {}, role="tecnico")


def test_memory_read_is_bounded_and_uses_memory_service(monkeypatch):
    memories = [
        SimpleNamespace(
            id=index,
            topic_key="topic",
            scope="customer",
            entity_id="42",
            titulo="t",
            tipo="preference",
            contenido="c",
            pin=False,
            review_after=None,
            created_at=None,
            updated_at=None,
        )
        for index in range(30)
    ]
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.list_for_entity",
        lambda *args, **kwargs: memories,
    )
    result = execute_tool(
        SimpleNamespace(),
        "memory.read",
        {"scope": "customer", "entity_id": "42", "topic": "topic", "limit": 5},
        role="admin",
    )
    assert result["status"] == "completed"
    assert len(result["result"]) == 5


def test_own_memory_read_uses_trusted_thread_and_agent_axes_and_fails_closed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.list_for_entity",
        lambda *args, **kwargs: calls.append(kwargs) or [],
    )

    result = execute_tool(
        SimpleNamespace(), "memory.read", {"scope": "own"}, trusted_thread_id=7, owner_id=7, role="admin"
    )
    assert result["status"] == "completed"
    assert calls == [
        {"scope": "panel", "entity_id": "thread:7", "proyecto": "default", "owner_id": None},
        {"scope": "agent", "entity_id": "agent:default", "proyecto": "default", "owner_id": None},
        {"scope": "user", "entity_id": "user:7", "proyecto": "default", "owner_id": 7},
    ]

    with pytest.raises(ToolValidationError, match="positive trusted thread id"):
        execute_tool(SimpleNamespace(), "memory.read", {"scope": "own"}, role="admin")
    with pytest.raises(ToolValidationError, match="authenticated owner"):
        execute_tool(SimpleNamespace(), "memory.read", {"scope": "own"}, trusted_thread_id=7, role="admin")
    with pytest.raises(ToolValidationError, match="positive trusted thread id"):
        execute_tool(
            SimpleNamespace(), "memory.search", {"scope": "own", "query": "launch"}
            , role="admin"
        )


def test_memory_search_uses_own_axes_and_bounds_content(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.hybrid_search",
        lambda *args, **kwargs: calls.append((args, kwargs)) or [{
            "id": 1,
            "scope": "panel",
            "entity_id": "thread:7",
            "contenido": "x" * 5000,
        }],
    )

    result = execute_tool(
        SimpleNamespace(),
        "memory.search", {"query": "launch", "scope": "own", "limit": 1},
        trusted_thread_id=7, owner_id=7,
        role="admin",
    )

    assert result["status"] == "completed"
    assert len(result["result"][0]["contenido"]) == 2_000
    assert [kwargs for _args, kwargs in calls] == [
        {"scope": "panel", "entity_id": "thread:7", "proyecto": "default", "owner_id": None, "top_k": 1},
        {"scope": "agent", "entity_id": "agent:default", "proyecto": "default", "owner_id": None, "top_k": 1},
        {"scope": "user", "entity_id": "user:7", "proyecto": "default", "owner_id": 7, "top_k": 2},
    ]
    with pytest.raises(ToolValidationError):
        execute_tool(SimpleNamespace(), "memory.search", {"query": "x", "scope": "own", "entity_id": "customer:7"}, role="admin")


def test_memory_write_derives_visibility_target_and_keeps_thread_override(monkeypatch):
    assert AUTONOMOUS_WRITE_ALLOWLIST == frozenset(
        {"memory.write", "memory.update", "memory.delete", "artifact.save", "artifact.update", "artifact.delete", "artifact.pdf"}
    )
    assert "scope" not in MemoryWriteArgs.model_json_schema()["properties"]
    assert "entity_id" not in MemoryWriteArgs.model_json_schema()["properties"]
    handoff_schema = MemoryWriteArgs.model_json_schema()["properties"]["handoff"]
    assert handoff_schema["type"] == "boolean"
    assert "when" in handoff_schema["description"].lower() or "true when" in handoff_schema["description"].lower()
    with pytest.raises(ValueError):
        MemoryWriteArgs.model_validate({"titulo": "x", "contenido": "y", "topic_key": "system:row"})

    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    session = SimpleNamespace(begin_nested=lambda: Savepoint())
    row = SimpleNamespace(id=4)
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.upsert",
        lambda session, **kwargs: calls.append(kwargs) or row,
    )
    monkeypatch.setattr("app.chat.assistant.tools.registry.relations.judge_memory_relations", lambda *args: [])
    args = {
        "titulo": "Decision",
        "contenido": "Use the panel",
        "topic_key": "agent:decision",
        "tipo": "decision",
    }

    first = execute_tool(session, "memory.write", args, trusted_thread_id=7, owner_id=7, role="admin")
    second = execute_tool(session, "memory.write", args, trusted_thread_id=7, owner_id=7, role="admin")

    assert first["result"] == {"written": True, "id": 4, "topic_key": "agent:decision"}
    assert second["result"] == first["result"]
    assert all(call["scope"] == "agent" and call["entity_id"] == "agent:default" for call in calls)

    execute_tool(
        session,
        "memory.write",
        {**args, "visibility": "thread"},
        trusted_thread_id=7,
        owner_id=7,
        role="admin",
    )
    assert calls[-1]["scope"] == "panel"
    assert calls[-1]["entity_id"] == "thread:7"


def test_memory_correction_args_are_bounded_and_require_a_patch():
    assert MemoryUpdateArgs.model_json_schema()["properties"].keys() == {
        "id", "titulo", "contenido", "tipo"
    }
    assert MemoryDeleteArgs.model_json_schema()["properties"].keys() == {"id"}
    with pytest.raises(ValueError):
        MemoryUpdateArgs.model_validate({"id": 1})
    with pytest.raises(ValueError):
        MemoryUpdateArgs.model_validate({"id": 1, "scope": "agent", "titulo": "x"})
    with pytest.raises(ValueError):
        MemoryDeleteArgs.model_validate({"id": 0})
    with pytest.raises(ValueError):
        MemoryDeleteArgs.model_validate({"id": 1, "topic_key": "agent:x"})


@pytest.mark.parametrize(
    "row_kwargs",
    [
        {"proyecto": "default", "producer": memory.MemoryProducer.AGENT, "topic_key": "agent:x", "scope": "panel", "entity_id": "thread:8"},
        {"proyecto": "default", "producer": memory.MemoryProducer.AGENT, "topic_key": "agent:x", "scope": "agent", "entity_id": "agent:default"},
    ],
)
def test_memory_correction_owned_axes_are_accepted(monkeypatch, row_kwargs):
    from app.chat.assistant.tools.registry import _owned_agent_memory_or_raise

    row = SimpleNamespace(id=4, owner_id=None, **row_kwargs)
    session = SimpleNamespace(get=lambda _model, _id: row)
    assert _owned_agent_memory_or_raise(session, 4, trusted_thread_id=8, proyecto="default", memory_owner=None) is row


@pytest.mark.parametrize(
    "row_kwargs",
    [
        {"proyecto": "default", "producer": memory.MemoryProducer.USER, "topic_key": "agent:x", "scope": "agent", "entity_id": "agent:default"},
        {"proyecto": "default", "producer": memory.MemoryProducer.SYSTEM, "topic_key": "system:x", "scope": "agent", "entity_id": "agent:default"},
        {"proyecto": "default", "producer": memory.MemoryProducer.AGENT, "topic_key": "agent:x", "scope": "panel", "entity_id": "thread:9"},
        {"proyecto": "other", "producer": memory.MemoryProducer.AGENT, "topic_key": "agent:x", "scope": "agent", "entity_id": "agent:other"},
    ],
)
def test_memory_correction_rejects_rows_outside_agent_ownership(row_kwargs):
    from app.chat.assistant.tools.registry import _owned_agent_memory_or_raise

    row = SimpleNamespace(id=4, owner_id=None, **row_kwargs)
    session = SimpleNamespace(get=lambda _model, _id: row)
    with pytest.raises(ToolValidationError):
        _owned_agent_memory_or_raise(session, 4, trusted_thread_id=8, proyecto="default", memory_owner=None)


def test_memory_correction_update_and_delete_are_autonomous(monkeypatch):
    assert AUTONOMOUS_WRITE_ALLOWLIST == frozenset(
        {"memory.write", "memory.update", "memory.delete", "artifact.save", "artifact.update", "artifact.delete", "artifact.pdf"}
    )
    row = SimpleNamespace(id=4, owner_id=None, proyecto="default", producer=memory.MemoryProducer.AGENT, topic_key="agent:x", scope="agent", entity_id="agent:default")

    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    session = SimpleNamespace(begin_nested=lambda: Savepoint(), get=lambda _model, _id: row)
    monkeypatch.setattr("app.chat.assistant.tools.registry.memory.update", lambda *_args, **_kwargs: row)
    monkeypatch.setattr("app.chat.assistant.tools.registry.memory.delete", lambda *_args, **_kwargs: row)
    assert execute_tool(session, "memory.update", {"id": 4, "titulo": "Fixed"}, trusted_thread_id=8, owner_id=8, role="admin")["result"] == {"updated": True, "id": 4}
    assert execute_tool(session, "memory.delete", {"id": 4}, trusted_thread_id=8, owner_id=8, role="admin")["result"] == {"deleted": True, "id": 4}


def test_memory_service_update_reembeds_only_changed_content(monkeypatch):
    row = SimpleNamespace(
        contenido="Old", titulo="Old title", tipo=memory.MemoryType.DECISION,
        embedding=[0.0], normalized_hash="old", review_after=None,
    )
    session = SimpleNamespace(get=lambda _model, _id: row, flush=lambda: None)
    embedded = []
    monkeypatch.setattr("app.services.tukulpan._embed", lambda texts: embedded.append(texts) or [[1.0]])

    memory.update(session, 1, titulo="New title")
    assert embedded == []
    memory.update(session, 1, contenido="New content")
    assert embedded == [["New content"]]
    assert row.embedding == [1.0]
    assert row.normalized_hash == memory._normalized_hash("New content")


def test_memory_service_update_rejects_missing_id():
    session = SimpleNamespace(get=lambda _model, _id: None)

    with pytest.raises(ValueError, match="memory 1 not found"):
        memory.update(session, 1, titulo="Missing")


def test_memory_service_update_propagates_embedding_failure(monkeypatch):
    row = SimpleNamespace(
        contenido="Old", titulo="Old title", tipo=memory.MemoryType.DECISION,
        embedding=[0.0], normalized_hash="old", review_after=None,
    )
    session = SimpleNamespace(get=lambda _model, _id: row, flush=lambda: None)
    monkeypatch.setattr(
        "app.services.tukulpan._embed",
        lambda _texts: (_ for _ in ()).throw(RuntimeError("embedder unavailable")),
    )

    with pytest.raises(RuntimeError, match="embedder unavailable"):
        memory.update(session, 1, contenido="New content")


def test_memory_service_update_recomputes_review_after_when_tipo_becomes_decaying():
    row = SimpleNamespace(
        contenido="Content", titulo="Title", tipo=memory.MemoryType.DECISION,
        embedding=[0.0], normalized_hash="hash", review_after=None,
    )
    session = SimpleNamespace(get=lambda _model, _id: row, flush=lambda: None)

    memory.update(session, 1, tipo=memory.MemoryType.SUMMARY)

    assert row.review_after is not None


def test_memory_service_update_clears_review_after_when_tipo_becomes_non_decaying():
    row = SimpleNamespace(
        contenido="Content", titulo="Title", tipo=memory.MemoryType.SUMMARY,
        embedding=[0.0], normalized_hash="hash", review_after=memory._review_after(memory.MemoryType.SUMMARY),
    )
    session = SimpleNamespace(get=lambda _model, _id: row, flush=lambda: None)

    memory.update(session, 1, tipo=memory.MemoryType.DECISION)

    assert row.review_after is None


def test_memory_service_update_title_only_keeps_review_after():
    review_after = memory._review_after(memory.MemoryType.SUMMARY)
    row = SimpleNamespace(
        contenido="Content", titulo="Title", tipo=memory.MemoryType.SUMMARY,
        embedding=[0.0], normalized_hash="hash", review_after=review_after,
    )
    session = SimpleNamespace(get=lambda _model, _id: row, flush=lambda: None)

    memory.update(session, 1, titulo="New title")

    assert row.review_after == review_after


def test_memory_write_global_visibility_uses_canonical_agent_axis(monkeypatch):
    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    session = SimpleNamespace(begin_nested=lambda: Savepoint())
    row = SimpleNamespace(id=5)
    calls = []
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.upsert",
        lambda session, **kwargs: calls.append(kwargs) or row,
    )
    monkeypatch.setattr("app.chat.assistant.tools.registry.relations.judge_memory_relations", lambda *args: [])

    result = execute_tool(
        session,
        "memory.write",
        {
            "titulo": "Project fact",
            "contenido": "Reuse this",
            "topic_key": "agent:fact",
            "tipo": "decision",
            "visibility": "global",
        },
        trusted_thread_id=8,
        owner_id=8,
        role="admin",
    )

    assert result["result"] == {"written": True, "id": 5, "topic_key": "agent:fact"}
    assert calls[0]["scope"] == "agent"
    assert calls[0]["entity_id"] == "agent:default"
    assert calls[0]["proyecto"] == "default"
    assert calls[0]["producer"].value == "agent"
    assert calls[0]["origin_thread_id"] == "8"


def test_memory_write_degrades_and_fails_closed_without_trusted_thread(monkeypatch):
    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    session = SimpleNamespace(begin_nested=lambda: Savepoint())
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.upsert",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("embedding unavailable")),
    )
    args = {
        "titulo": "Discovery",
        "contenido": "Fact",
        "topic_key": "agent:fact",
        "tipo": "discovery",
    }
    with pytest.raises(ToolValidationError):
        execute_tool(session, "memory.write", args, role="admin")

    result = execute_tool(session, "memory.write", args, trusted_thread_id=7, owner_id=7, role="admin")
    assert result["result"]["written"] is False
    assert result["result"]["degraded_reason"] == "Memory write unavailable"
    assert "embedding unavailable" not in result["result"]["degraded_reason"]


def test_memory_update_degradation_does_not_leak_raw_exception(monkeypatch):
    from app.chat.assistant.tools.registry import _update_memory

    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    raw_error = "private update backend details"
    row = SimpleNamespace(
        id=4, owner_id=None, proyecto="default", producer=memory.MemoryProducer.AGENT,
        topic_key="agent:fact", scope="agent", entity_id="agent:default",
    )
    session = SimpleNamespace(begin_nested=lambda: Savepoint(), get=lambda _model, _id: row)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.update",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError(raw_error)),
    )

    result = _update_memory(
        session,
        MemoryUpdateArgs(id=4, titulo="Updated"),
        trusted_thread_id=7,
        owner_id=7,
    )

    assert result == {"updated": False, "degraded_reason": "Memory update unavailable"}
    assert raw_error not in result["degraded_reason"]


def test_memory_delete_degradation_does_not_leak_raw_exception(monkeypatch):
    from app.chat.assistant.tools.registry import _delete_memory

    class Savepoint:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    raw_error = "private delete backend details"
    row = SimpleNamespace(
        id=4, owner_id=None, proyecto="default", producer=memory.MemoryProducer.AGENT,
        topic_key="agent:fact", scope="agent", entity_id="agent:default",
    )
    session = SimpleNamespace(begin_nested=lambda: Savepoint(), get=lambda _model, _id: row)
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.memory.delete",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError(raw_error)),
    )

    result = _delete_memory(
        session,
        MemoryDeleteArgs(id=4),
        trusted_thread_id=7,
        owner_id=7,
    )

    assert result == {"deleted": False, "degraded_reason": "Memory delete unavailable"}
    assert raw_error not in result["degraded_reason"]


def test_websearch_failure_is_error_evidence(monkeypatch):
    monkeypatch.setattr(
        "app.chat.assistant.tools.registry.websearch.search",
        lambda *args, **kwargs: (_ for _ in ()).throw(SearchFailure("timeout")),
    )
    result = execute_tool(SimpleNamespace(), "web.search", {"query": "status"}, role="admin")
    assert result["status"] == "error"
    assert result["evidence"]["status"] == "error"
    assert result["evidence"]["reason"] == "timeout"


def test_websearch_malformed_response_is_failure():
    class Client:
        def get(self, _url):
            return type(
                "Response",
                (),
                {
                    "text": "<html><body><a class='result__a' href='javascript:alert(1)'>unsafe</a></body></html>",
                    "raise_for_status": lambda self: None,
                },
            )()

    with pytest.raises(SearchFailure, match="unsafe"):
        DuckDuckGoSearch(Client()).search("unsafe")


def test_approval_failure_records_error_evidence_before_raising(monkeypatch):
    from app.chat.assistant.nodes import execute

    state = {
        "thread_id": 4,
        "run_id": "run-4",
        "plan": {"tool": "automation.create_rule", "arguments": {}, "requires_approval": True},
        "approval": None,
        "evidence": [],
        "session": SimpleNamespace(),
    }
    monkeypatch.setattr("app.chat.assistant.nodes.record_audit", lambda *args, **kwargs: None)
    with pytest.raises(PermissionError, match="approval") as caught:
        execute(state)
    assert state["evidence"][0]["status"] == "error"
    assert "approval" in state["evidence"][0]["detail"]
    assert caught.value.evidence[0]["status"] == "error"
