"""Unit contracts for KB and settings write execution-context preconditions (T2, S0/S2/S4)."""

import inspect
from types import SimpleNamespace

import pytest

from app.chat.assistant import approval as approval_module
from app.chat.assistant.approval import consume_approval, issue_approval, validate_execution
from app.chat.assistant.tools import registry
from app.mcp.catalog import CATALOG_NAMES
from app.models import Settings, UserRole

KB_SETTINGS_WRITES = (
    "kb.propose_document",
    "settings.update",
    "settings.revert",
)

FORBIDDEN_ARGUMENTS = (
    "actor", "actor_id", "role", "owner_id", "request_id", "operation_id",
    "expected_version", "preconditions", "execution_context", "scope",
)

SAMPLE_ARGUMENTS = {
    "kb.propose_document": {
        "title": "Horarios de atención",
        "content": "Abrimos de lunes a viernes.",
        "visibility": "customer",
    },
    "settings.update": {"key": "tone.style", "value": "formal"},
    "settings.revert": {"key": "tone.style", "version": 1},
}


class _FakeProviderSession:
    def __init__(self, *, documents=(), setting_rows=None, versions=None):
        self.documents = list(documents)
        self.setting_rows = dict(setting_rows or {})
        self.versions = list(versions or [])

    def execute(self, _statement):
        return list(self.documents)

    def scalars(self, _statement):
        return iter(self.versions)

    def get(self, model, key):
        if model is Settings:
            return self.setting_rows.get(key)
        return None


def _setting_row(value):
    return SimpleNamespace(key="tone.style", value=value)


def _audit_version(value):
    return SimpleNamespace(
        created_at=None,
        actor="test",
        after=None if value is None else {"value": value},
    )


def _before(stored, *, effective):
    return {
        "present": stored is not None,
        "value": effective,
        "stored": stored.value if stored is not None else None,
    }


# ---------------------------------------------------------------------------
# S0/S4 — registration, contract and argument isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", KB_SETTINGS_WRITES)
def test_kb_settings_write_tools_register_execution_context_provider(name):
    definition = registry.get_tool(name)
    assert definition.read_only is False
    assert definition.tier == "default"
    assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
    assert definition.justification.strip()
    assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN})
    assert name not in CATALOG_NAMES
    provider = approval_module.EXECUTION_CONTEXT_PROVIDERS.get(name)
    assert provider is not None
    signature = inspect.signature(provider)
    assert list(signature.parameters)[:2] == ["session", "arguments"]
    assert signature.parameters["actor"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["actor"].default is None
    assert signature.parameters["scope"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["scope"].default is None


def test_existing_case_conversation_and_customer_providers_remain_registered():
    existing = {
        "conversations.set_state", "conversations.assign", "conversations.reply",
        "conversations.retry_message", "cases.create", "cases.update", "cases.archive",
        "cases.unarchive", "cases.ack", "cases.start_evaluation",
        "customers.create", "customers.update", "customers.set_state",
        "customers.archive", "customers.unarchive", "customers.merge",
    }
    assert existing <= set(approval_module.EXECUTION_CONTEXT_PROVIDERS)
    assert set(KB_SETTINGS_WRITES).isdisjoint(existing)


@pytest.mark.parametrize("name", KB_SETTINGS_WRITES)
def test_kb_settings_write_args_models_forbid_identity_and_context_fields(name):
    model = registry.TOOL_REGISTRY[name].args_model
    for forbidden in FORBIDDEN_ARGUMENTS:
        assert forbidden not in model.model_fields, (name, forbidden)
        with pytest.raises(ValueError):
            model.model_validate({**SAMPLE_ARGUMENTS[name], forbidden: "x"})


@pytest.mark.parametrize("name", KB_SETTINGS_WRITES)
def test_kb_settings_write_preconditions_are_deterministic_and_server_derived(name):
    session = _FakeProviderSession(
        documents=[(3, "Otro documento")],
        setting_rows={"tone.style": _setting_row("formal")},
        versions=[_audit_version("formal"), _audit_version("directo")],
    )
    actor = SimpleNamespace(id=7, username="admin", role=UserRole.ADMIN)
    first = approval_module.execution_context_inputs(
        session, name, SAMPLE_ARGUMENTS[name], actor=actor,
        actor_role="admin", scope={"thread_id": 1, "proyecto": "default"},
    )
    second = approval_module.execution_context_inputs(
        session, name, SAMPLE_ARGUMENTS[name], actor=actor,
        actor_role="admin", scope={"thread_id": 1, "proyecto": "default"},
    )
    assert first["preconditions"]
    assert first["preconditions"] == second["preconditions"]
    assert first["effects"] == second["effects"]
    assert first["recipient"] is None
    assert first["effects"]["entity"] in {"kb_document", "settings"}
    assert "preconditions" not in registry.TOOL_REGISTRY[name].args_model.model_fields


def test_kb_provider_folds_title_and_refuses_an_existing_active_duplicate():
    session = _FakeProviderSession(documents=[(3, "Calefont  en DEPARTAMENTO")])
    with pytest.raises(registry.ToolValidationError, match="already exists: id 3"):
        approval_module.execution_context_inputs(
            session,
            "kb.propose_document",
            {"title": " calefont en departamento ", "content": "texto", "visibility": "internal"},
        )

    free = _FakeProviderSession(documents=[(9, "Otra cosa")])
    raw = approval_module.execution_context_inputs(
        free,
        "kb.propose_document",
        {"title": "  Horarios   de ATENCIÓN ", "content": "uno", "visibility": "customer"},
    )
    folded = approval_module.execution_context_inputs(
        free,
        "kb.propose_document",
        {"title": "horarios de atención", "content": "dos", "visibility": "internal"},
    )
    assert raw["preconditions"] == {
        "title_key": "horarios de atención",
        "existing_document_id": None,
    }
    assert raw["preconditions"] == folded["preconditions"]
    assert raw["effects"]["entity"] == "kb_document"
    assert raw["effects"]["operation"] == "propose_document"


def test_settings_update_provider_validates_and_snapshots_current_value_not_proposed_value():
    absent = _FakeProviderSession()
    first = approval_module.execution_context_inputs(
        absent, "settings.update", {"key": "tone.style", "value": "formal"},
    )
    second = approval_module.execution_context_inputs(
        absent, "settings.update", {"key": "tone.style", "value": "directo"},
    )
    assert first["preconditions"] == {
        "key": "tone.style",
        "before": _before(None, effective="cercano"),
    }
    assert first["preconditions"] == second["preconditions"]
    for field, value in {
        "entity": "settings", "operation": "update", "key": "tone.style"
    }.items():
        assert first["effects"][field] == value

    stored = _FakeProviderSession(setting_rows={"tone.style": _setting_row("formal")})
    present = approval_module.execution_context_inputs(
        stored, "settings.update", {"key": "tone.style", "value": "directo"},
    )
    assert present["preconditions"] == {
        "key": "tone.style",
        "before": _before(_setting_row("formal"), effective="formal"),
    }

    with pytest.raises(registry.ToolValidationError, match="not assistant-writable"):
        approval_module.execution_context_inputs(
            absent, "settings.update", {"key": "notify.smtp_host", "value": "x"},
        )
    with pytest.raises(registry.ToolValidationError, match="hours.timezone"):
        approval_module.execution_context_inputs(
            absent, "settings.update", {"key": "hours.timezone", "value": "Marte/Crater"},
        )


def test_settings_revert_provider_captures_version_target_and_current_value():
    session = _FakeProviderSession(
        setting_rows={"tone.style": _setting_row("directo")},
        versions=[_audit_version("cercano"), _audit_version("formal"), _audit_version("directo")],
    )
    captured = approval_module.execution_context_inputs(
        session, "settings.revert", {"key": "tone.style", "version": 2},
    )
    assert captured["preconditions"] == {
        "key": "tone.style",
        "version": 2,
        "target": "formal",
        "before": _before(_setting_row("directo"), effective="directo"),
    }
    for field, value in {
        "entity": "settings", "operation": "revert", "key": "tone.style", "version": 2,
    }.items():
        assert captured["effects"][field] == value
    assert captured["recipient"] is None

    with pytest.raises(registry.ToolValidationError, match="not assistant-writable"):
        approval_module.execution_context_inputs(
            session, "settings.revert", {"key": "notify.smtp_host", "version": 1},
        )
    with pytest.raises(registry.ToolValidationError, match="was not recorded"):
        approval_module.execution_context_inputs(
            session, "settings.revert", {"key": "tone.style", "version": 99},
        )


def test_kb_settings_approval_context_round_trip_uses_preconditions():
    session = _FakeProviderSession(setting_rows={"tone.style": _setting_row("cercano")})
    arguments = {"key": "tone.style", "value": "formal"}
    inputs = approval_module.execution_context_inputs(
        session, "settings.update", arguments,
        actor=SimpleNamespace(id=1, username="admin", role=UserRole.ADMIN),
        actor_role="admin", scope={"thread_id": 1, "proyecto": "default"},
    )
    plan = {"tool": "settings.update", "arguments": arguments}
    approval = issue_approval(plan, context=inputs)
    assert approval["execution_context"]["preconditions"] == inputs["preconditions"]
    assert consume_approval(approval, approval["token"]) is True
    assert validate_execution(plan, approval) is True


# ---------------------------------------------------------------------------
# S0/S4 — contract table: missing or malformed snapshots are refused
# ---------------------------------------------------------------------------


_VALID_BEFORE = _before(_setting_row("formal"), effective="formal")


@pytest.mark.parametrize(
    ("handler_name", "args_model", "arguments", "execution_context"),
    [
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], None),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {}),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {"preconditions": {}}),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {"preconditions": {"title_key": "horarios de atención"}}),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {"preconditions": {"title_key": "horarios de atención", "existing_document_id": 3}}),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {"preconditions": {"title_key": "  ", "existing_document_id": None}}),
        ("_propose_kb_document", registry.KbProposeDocumentArgs, SAMPLE_ARGUMENTS["kb.propose_document"], {"preconditions": {"title_key": 7, "existing_document_id": None}}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], None),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {"preconditions": {}}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {"preconditions": {"key": "tone.style"}}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {"preconditions": {"key": "tone.style", "before": {"present": "no", "value": None, "stored": None}}}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {"preconditions": {"key": "tone.style", "before": {"present": False, "value": "cercano", "stored": "x"}}}),
        ("_update_setting", registry.SettingsUpdateArgs, SAMPLE_ARGUMENTS["settings.update"], {"preconditions": {"key": "tone.style", "before": {"present": False, "value": object(), "stored": None}}}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], None),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {"preconditions": {}}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {"preconditions": {"key": "tone.style", "version": 1, "before": _VALID_BEFORE}}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {"preconditions": {"key": "tone.style", "version": True, "target": "formal", "before": _VALID_BEFORE}}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {"preconditions": {"key": "tone.style", "version": 1, "target": "formal", "before": {"present": True}}}),
        ("_revert_setting", registry.SettingsRevertArgs, SAMPLE_ARGUMENTS["settings.revert"], {"preconditions": {"key": "tone.style", "version": -1, "target": "formal", "before": _VALID_BEFORE}}),
    ],
)
def test_kb_settings_write_handlers_require_approved_preconditions(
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
