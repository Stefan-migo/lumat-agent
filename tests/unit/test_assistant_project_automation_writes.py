"""Unit contracts for project and automation write execution-context preconditions (T3, S0/S3/S4)."""

import inspect
from types import SimpleNamespace

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import consume_approval, issue_approval, validate_execution
from app.chat.assistant.tools import registry
from app.mcp.catalog import CATALOG_NAMES
from app.models import UserRole

PROJECT_AUTOMATION_WRITES = (
    "project.create",
    "project.rename",
    "project.archive",
    "project.merge",
    "automation.create_rule",
)

FEATURE_WRITES = {
    "customers.create", "customers.update", "customers.set_state",
    "customers.archive", "customers.unarchive", "customers.merge",
    "kb.propose_document", "settings.update", "settings.revert",
    "project.create", "project.rename", "project.archive", "project.merge",
    "automation.create_rule",
}
EXISTING_PROVIDERS = {
    "conversations.set_state", "conversations.assign", "conversations.reply",
    "conversations.retry_message", "cases.create", "cases.update", "cases.archive",
    "cases.unarchive", "cases.ack", "cases.start_evaluation",
}

FORBIDDEN_ARGUMENTS = (
    "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
    "expected_version", "preconditions", "execution_context", "scope",
)

SAMPLE_ARGUMENTS = {
    "project.create": {"slug": "gas-new", "name": "Gas New", "purpose": "gas service"},
    "project.rename": {"project": "gas", "name": "Gas Service"},
    "project.archive": {"project": "gas"},
    "project.merge": {"source": "gas-old", "target": "gas"},
    "automation.create_rule": {
        "recipe_id": "appointment_confirmation",
        "parameters": {"channel": "whatsapp"},
    },
}


def _project_snapshot(project_id=1, slug="gas", name="Gas", status="active"):
    return {"id": project_id, "slug": slug, "name": name, "status": status}


def _create_preconditions():
    return {
        "slug": "gas-new",
        "name": "Gas New",
        "purpose": "gas service",
        "slug_conflict": None,
        "purpose_conflict": None,
        "semantic_candidates": [],
    }


def _rename_preconditions():
    return {
        "project": _project_snapshot(),
        "target_alias": "gas service",
        "project_conflict": None,
        "alias_conflict": None,
    }


def _archive_preconditions():
    return {"project": _project_snapshot()}


def _merge_preconditions():
    return {
        "source": _project_snapshot(1, "gas-old", "Gas Old"),
        "target": _project_snapshot(2, "gas", "Gas"),
        "aliases": {"source": [], "target": []},
        "alias_conflict": None,
        "memory_conflicts": [],
        "memory_collisions": [],
        "resolution": {
            "source_slug": "gas-old",
            "target_slug": "gas",
            "source_status": "archived",
            "target_alias": "gas-old",
        },
    }


def _automation_preconditions():
    return {
        "recipe_id": "appointment_confirmation",
        "parameters": {"channel": "whatsapp"},
        "active_installation_id": None,
        "latest_installation_id": None,
    }


class _FakeSession:
    def __init__(self):
        self.value = 1

    def get(self, _model, _key):
        return None


# ---------------------------------------------------------------------------
# S0/S4 — registration, global feature assertion and argument isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", PROJECT_AUTOMATION_WRITES)
def test_project_automation_write_tools_register_execution_context_provider(name):
    definition = registry.get_tool(name)
    assert definition.read_only is False
    assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
    assert definition.justification.strip()
    assert name not in CATALOG_NAMES
    expected_roles = (
        frozenset({UserRole.ADMIN})
        if name == "automation.create_rule"
        else frozenset(UserRole)
    )
    assert registry.ROLE_TOOL_ALLOWLIST[name] == expected_roles
    provider = approval_module.EXECUTION_CONTEXT_PROVIDERS.get(name)
    assert provider is not None
    signature = inspect.signature(provider)
    assert list(signature.parameters)[:2] == ["session", "arguments"]
    assert signature.parameters["actor"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["actor"].default is None
    assert signature.parameters["scope"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["scope"].default is None


def test_all_fourteen_feature_write_tools_have_execution_context_providers():
    assert FEATURE_WRITES <= set(approval_module.EXECUTION_CONTEXT_PROVIDERS)
    assert EXISTING_PROVIDERS <= set(approval_module.EXECUTION_CONTEXT_PROVIDERS)
    assert set(approval_module.EXECUTION_CONTEXT_PROVIDERS) == (
        EXISTING_PROVIDERS | FEATURE_WRITES
    )
    assert len(approval_module.EXECUTION_CONTEXT_PROVIDERS) == 24


@pytest.mark.parametrize("name", PROJECT_AUTOMATION_WRITES)
def test_project_automation_write_args_models_forbid_identity_and_context_fields(name):
    model = registry.TOOL_REGISTRY[name].args_model
    for forbidden in FORBIDDEN_ARGUMENTS:
        assert forbidden not in model.model_fields, (name, forbidden)
        with pytest.raises(ValueError):
            model.model_validate({**SAMPLE_ARGUMENTS[name], forbidden: "x"})


@pytest.mark.parametrize("name", PROJECT_AUTOMATION_WRITES)
def test_project_automation_preconditions_are_deterministic_and_server_derived(
    name, monkeypatch
):
    state = _FakeSession()
    if name == "project.create":
        monkeypatch.setattr(
            registry.projects,
            "create_conflict_snapshot",
            lambda *_a, **_k: _create_preconditions(),
        )
    elif name == "project.rename":
        monkeypatch.setattr(
            registry, "_provider_project_by_slug",
            lambda *_a, **_k: SimpleNamespace(id=1),
        )
        monkeypatch.setattr(
            registry.projects,
            "rename_preconditions_snapshot",
            lambda *_a, **_k: _rename_preconditions(),
        )
    elif name == "project.archive":
        monkeypatch.setattr(
            registry, "_provider_project_by_slug",
            lambda *_a, **_k: SimpleNamespace(id=1, slug="gas"),
        )
        monkeypatch.setattr(
            registry.projects,
            "archive_preconditions_snapshot",
            lambda *_a, **_k: _archive_preconditions(),
        )
    elif name == "project.merge":
        monkeypatch.setattr(
            registry, "_provider_project_by_slug",
            lambda _session, slug, _owner: SimpleNamespace(
                id=1 if slug == "gas-old" else 2, slug=slug
            ),
        )
        monkeypatch.setattr(
            registry.projects,
            "merge_preconditions_snapshot",
            lambda *_a, **_k: _merge_preconditions(),
        )
    else:
        monkeypatch.setattr(
            registry.automation_installations,
            "install_preconditions_snapshot",
            lambda *_a, **_k: _automation_preconditions(),
        )
    actor = SimpleNamespace(id=7, username="admin", role=UserRole.ADMIN)
    arguments = SAMPLE_ARGUMENTS[name]
    first = approval_module.execution_context_inputs(
        state, name, arguments, actor=actor, actor_role="admin",
        scope={"thread_id": 1, "proyecto": "default"},
    )
    second = approval_module.execution_context_inputs(
        state, name, arguments, actor=actor, actor_role="admin",
        scope={"thread_id": 1, "proyecto": "default"},
    )
    assert first["preconditions"]
    assert first["preconditions"] == second["preconditions"]
    assert first["effects"] == second["effects"]
    assert first["recipient"] is None
    assert "preconditions" not in registry.TOOL_REGISTRY[name].args_model.model_fields
    expected_operations = {
        "project.create": ("project", "create"),
        "project.rename": ("project", "rename"),
        "project.archive": ("project", "archive"),
        "project.merge": ("project", "merge"),
        "automation.create_rule": ("automation_installation", "create_rule"),
    }
    assert (
        first["effects"].get("entity"), first["effects"].get("operation")
    ) == expected_operations[name]


def test_project_create_provider_normalizes_slug_name_and_purpose(monkeypatch):
    seen = {}

    def snapshot(_session, slug, name, purpose, *, owner_id):
        seen.update(slug=slug, name=name, purpose=purpose, owner_id=owner_id)
        return _create_preconditions()

    monkeypatch.setattr(registry.projects, "create_conflict_snapshot", snapshot)
    session = _FakeSession()
    approval_module.execution_context_inputs(
        session,
        "project.create",
        {"slug": "  Gas   New ", "name": "  Gas New  ", "purpose": "  Gas   Service "},
        actor=SimpleNamespace(id=12, username="admin", role=UserRole.ADMIN),
        actor_role="admin",
        scope={"thread_id": 1, "proyecto": "default"},
    )
    assert seen == {
        "slug": "  Gas   New ",
        "name": "  Gas New  ",
        "purpose": "  Gas   Service ",
        "owner_id": 12,
    }


def test_project_automation_approval_context_round_trip_uses_preconditions(monkeypatch):
    monkeypatch.setattr(
        registry.projects,
        "archive_preconditions_snapshot",
        lambda *_a, **_k: _archive_preconditions(),
    )
    monkeypatch.setattr(
        registry, "_provider_project_by_slug",
        lambda *_a, **_k: SimpleNamespace(id=1, slug="gas"),
    )
    session = _FakeSession()
    arguments = {"project": "gas"}
    inputs = approval_module.execution_context_inputs(
        session,
        "project.archive",
        arguments,
        actor=SimpleNamespace(id=1, username="admin", role=UserRole.ADMIN),
        actor_role="admin",
        scope={"thread_id": 1, "proyecto": "default"},
    )
    plan = {"tool": "project.archive", "arguments": arguments}
    approval = issue_approval(plan, context=inputs)
    assert approval["execution_context"]["preconditions"] == _archive_preconditions()
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True


# ---------------------------------------------------------------------------
# S0/S4 — contract table: missing or malformed snapshots are refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("handler_name", "args_model", "arguments", "execution_context"),
    [
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], None),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {}),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {"preconditions": {}}),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {"preconditions": {"slug": "gas-new"}}),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {"preconditions": {**_create_preconditions(), "slug": "  "}}),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {"preconditions": {**_create_preconditions(), "slug_conflict": {"id": 1, "slug": "gas-new", "name": "Gas", "status": "active"}}}),
        ("_project_create", registry.ProjectCreateArgs, SAMPLE_ARGUMENTS["project.create"], {"preconditions": {**_create_preconditions(), "semantic_candidates": [{"slug": "x"}]}}),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], None),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], {}),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], {"preconditions": {}}),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], {"preconditions": {"project": _project_snapshot(), "target_alias": "gas service"}}),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], {"preconditions": {**_rename_preconditions(), "project": {"id": "1", "slug": "gas", "name": "Gas", "status": "active"}}}),
        ("_project_rename", registry.ProjectRenameArgs, SAMPLE_ARGUMENTS["project.rename"], {"preconditions": {**_rename_preconditions(), "alias_conflict": 4}}),
        ("_project_archive", registry.ProjectArchiveArgs, SAMPLE_ARGUMENTS["project.archive"], None),
        ("_project_archive", registry.ProjectArchiveArgs, SAMPLE_ARGUMENTS["project.archive"], {}),
        ("_project_archive", registry.ProjectArchiveArgs, SAMPLE_ARGUMENTS["project.archive"], {"preconditions": {}}),
        ("_project_archive", registry.ProjectArchiveArgs, SAMPLE_ARGUMENTS["project.archive"], {"preconditions": {"project": {"id": 1}}}),
        ("_project_archive", registry.ProjectArchiveArgs, SAMPLE_ARGUMENTS["project.archive"], {"preconditions": {"project": {**_project_snapshot(), "status": 2}}}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], None),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {"preconditions": {}}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {"preconditions": {"source": _project_snapshot(), "target": _project_snapshot(2, "gas")}}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {"preconditions": {**_merge_preconditions(), "aliases": {"source": []}}}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {"preconditions": {**_merge_preconditions(), "resolution": {"source_slug": "gas-old"}}}),
        ("_project_merge", registry.ProjectMergeArgs, SAMPLE_ARGUMENTS["project.merge"], {"preconditions": {**_merge_preconditions(), "memory_conflicts": [{"slug": "x"}]}}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], None),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {"preconditions": {}}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {"preconditions": {"recipe_id": "appointment_confirmation"}}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {"preconditions": {**_automation_preconditions(), "active_installation_id": 3}}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {"preconditions": {**_automation_preconditions(), "latest_installation_id": "3"}}),
        ("_create_rule", registry.RecipeArgs, SAMPLE_ARGUMENTS["automation.create_rule"], {"preconditions": {**_automation_preconditions(), "parameters": []}}),
    ],
)
def test_project_automation_write_handlers_require_approved_preconditions(
    handler_name, args_model, arguments, execution_context
):
    handler = getattr(registry, handler_name)
    with pytest.raises(
        registry.ToolValidationError, match="^approval preconditions are required$"
    ):
        handler(
            None,
            args_model.model_validate(arguments),
            actor={"username": "admin"},
            execution_context=execution_context,
        )
