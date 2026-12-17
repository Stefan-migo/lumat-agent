import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolDefinition, ToolValidationError
from app.models import UserRole


ROLE_TOOL_EXPECTATIONS = {
    UserRole.ADMIN: set(registry.TOOL_REGISTRY),
    UserRole.OPERADOR: set(registry.TOOL_REGISTRY) - {"automation.create_rule", "settings.update", "settings.read", "settings.revert", "kb.propose_document"},
    UserRole.TECNICO: {
        "assistant.capabilities", "memory.read", "memory.search", "memory.write",
        "memory.update", "memory.delete", "project.list", "project.find",
        "project.create", "project.rename", "project.archive", "project.merge",
        "web.search", "web.fetch", "appointments.upcoming",
        "artifact.save", "artifact.update", "artifact.delete", "artifact.pdf", "kb.retrieve",
    },
}


@pytest.mark.parametrize("role", list(UserRole))
@pytest.mark.parametrize("tool_name", list(registry.TOOL_REGISTRY))
def test_role_tool_matrix_is_enforced(role, tool_name, monkeypatch):
    expected_allowed = tool_name in ROLE_TOOL_EXPECTATIONS[role]
    monkeypatch.setitem(
        registry.TOOL_REGISTRY,
        tool_name,
        ToolDefinition(tool_name, registry.CapabilitiesArgs, True, lambda *_, **__: {"ok": True}, "test", tier="default"),
    )
    call = lambda: registry.execute_tool(
        SimpleNamespace(), tool_name, {}, role=role.value, owner_id=1, trusted_thread_id=1
    )

    if expected_allowed:
        result = call()
        assert result["result"] == {"ok": True}
        assert "error" not in result
    else:
        with pytest.raises(ToolValidationError, match="not authorized"):
            call()


def test_chatbot_simulation_is_allowed_to_admin_and_operator():
    assert registry.ROLE_TOOL_ALLOWLIST["chatbot.simulate"] == frozenset({
        UserRole.ADMIN, UserRole.OPERADOR,
    })
    assert "chatbot.simulate" in ROLE_TOOL_EXPECTATIONS[UserRole.OPERADOR]


def test_chatbot_regression_measurement_is_allowed_to_admin_and_operator():
    assert registry.ROLE_TOOL_ALLOWLIST["chatbot.eval_regression"] == frozenset({
        UserRole.ADMIN, UserRole.OPERADOR,
    })
    assert "chatbot.eval_regression" in ROLE_TOOL_EXPECTATIONS[UserRole.OPERADOR]
    definition = registry.TOOL_REGISTRY["chatbot.eval_regression"]
    assert definition.read_only is False
    assert definition.tier == "default"


def test_settings_revert_is_admin_only_approved_default_write():
    assert registry.ROLE_TOOL_ALLOWLIST["settings.revert"] == frozenset({UserRole.ADMIN})
    assert "settings.revert" not in ROLE_TOOL_EXPECTATIONS[UserRole.OPERADOR]
    definition = registry.TOOL_REGISTRY["settings.revert"]
    assert definition.read_only is False
    assert definition.tier == "default"
    assert "settings.revert" in registry.APPROVED_WRITE_ALLOWLIST
    assert registry.SettingsRevertArgs.model_fields["key"].is_required()
    assert registry.SettingsRevertArgs.model_fields["version"].is_required()


def test_settings_read_is_admin_only_read_only_default_tool():
    assert registry.ROLE_TOOL_ALLOWLIST["settings.read"] == frozenset({UserRole.ADMIN})
    assert "settings.read" not in ROLE_TOOL_EXPECTATIONS[UserRole.OPERADOR]
    assert "settings.read" not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
    definition = registry.TOOL_REGISTRY["settings.read"]
    assert definition.read_only is True
    assert definition.tier == "default"
    assert definition.approval.value == "read_only"
    assert not registry.SettingsReadArgs.model_fields["key"].is_required()


def test_customer_write_tools_are_allowed_to_admin_and_operator_only():
    for name in (
        "customers.create",
        "customers.update",
        "customers.set_state",
        "customers.archive",
        "customers.unarchive",
        "customers.merge",
    ):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
        assert name not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
        definition = registry.TOOL_REGISTRY[name]
        assert definition.tier == "default"
        assert definition.read_only is False
        assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
        assert definition.justification.strip()
        if name == "customers.merge":
            assert "tombstone" in definition.justification.lower()


def test_case_write_tools_are_allowed_to_admin_and_operator_only():
    for name in (
        "cases.create",
        "cases.update",
        "cases.archive",
        "cases.unarchive",
        "cases.ack",
        "cases.start_evaluation",
    ):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
        assert name not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
        assert registry.is_tool_allowed_for_role(name, "tecnico") is False
        definition = registry.TOOL_REGISTRY[name]
        assert definition.tier == "default"
        assert definition.read_only is False
        assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
        assert definition.justification.strip()


def test_conversation_write_tools_are_allowed_to_admin_and_operator_only():
    for name in ("conversations.set_state", "conversations.assign"):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
        assert name not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
        assert registry.is_tool_allowed_for_role(name, "tecnico") is False
        definition = registry.TOOL_REGISTRY[name]
        assert definition.tier == "default"
        assert definition.read_only is False
        assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
        assert definition.justification.strip()


def test_conversation_messaging_tools_are_opt_in_external_io_for_admin_and_operator_only():
    for name in ("conversations.reply", "conversations.retry_message"):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})
        assert name not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
        assert registry.is_tool_allowed_for_role(name, "tecnico") is False
        definition = registry.TOOL_REGISTRY[name]
        assert definition.tier == "opt_in"
        assert definition.external_io is True
        assert definition.read_only is False
        assert definition.approval is registry.ApprovalClass.APPROVED_WRITE
        assert definition.justification.strip()


def test_customer_merge_preview_is_read_only_and_allowed_to_admin_and_operator_only():
    assert registry.ROLE_TOOL_ALLOWLIST["customers.merge_preview"] == frozenset(
        {UserRole.ADMIN, UserRole.OPERADOR}
    )
    assert "customers.merge_preview" not in ROLE_TOOL_EXPECTATIONS[UserRole.TECNICO]
    definition = registry.TOOL_REGISTRY["customers.merge_preview"]
    assert definition.tier == "default"
    assert definition.read_only is True
    assert definition.approval is registry.ApprovalClass.READ_ONLY
    assert definition.justification == ""
    assert "customers.merge_preview" not in registry.APPROVED_WRITE_ALLOWLIST


def test_project_file_write_tools_are_allowed_to_admin_and_operator_only():
    for name in ("project_file.save", "project_file.update"):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({UserRole.ADMIN, UserRole.OPERADOR})


def test_artifact_pdf_is_allowed_to_every_role():
    assert registry.ROLE_TOOL_ALLOWLIST["artifact.pdf"] == frozenset(UserRole)


def test_business_memory_roles_match_business_tool_permissions():
    assert registry.BUSINESS_MEMORY_ROLES == {"admin", "operador"}
    assert UserRole.TECNICO not in registry.ROLE_TOOL_ALLOWLIST["customers.search"]
    assert {UserRole.ADMIN, UserRole.OPERADOR} <= registry.ROLE_TOOL_ALLOWLIST["customers.search"]


def test_chatbot_metrics_is_allowed_to_admin_and_operator_only():
    assert registry.ROLE_TOOL_ALLOWLIST["analytics.chatbot_metrics"] == frozenset({
        UserRole.ADMIN, UserRole.OPERADOR,
    })


def test_conversation_inspection_tools_are_allowed_to_admin_and_operator_only():
    for name in ("analytics.chatbot_conversations", "conversations.transcript"):
        assert registry.ROLE_TOOL_ALLOWLIST[name] == frozenset({
            UserRole.ADMIN, UserRole.OPERADOR,
        })


def test_conversation_inspection_tools_deny_tecnico():
    for name in ("analytics.chatbot_conversations", "conversations.transcript"):
        assert registry.is_tool_allowed_for_role(name, UserRole.TECNICO.value) is False


def test_role_tool_map_is_complete_and_covers_every_role():
    assert set(registry.ROLE_TOOL_ALLOWLIST) == set(registry.TOOL_REGISTRY)
    assert set(ROLE_TOOL_EXPECTATIONS) == set(UserRole)
    for tool_name in registry.TOOL_REGISTRY:
        assert isinstance(registry.ROLE_TOOL_ALLOWLIST[tool_name], frozenset)
        for role in UserRole:
            assert (role in registry.ROLE_TOOL_ALLOWLIST[tool_name]) == (
                tool_name in ROLE_TOOL_EXPECTATIONS[role]
            )


@pytest.mark.parametrize("role", [None, 7, "unknown"])
def test_invalid_role_denies_every_tool(role):
    for tool_name in registry.TOOL_REGISTRY:
        with pytest.raises(ToolValidationError):
            registry.execute_tool(SimpleNamespace(), tool_name, {}, role=role, owner_id=1)


def test_missing_role_denies_every_tool():
    for tool_name in registry.TOOL_REGISTRY:
        with pytest.raises(ToolValidationError):
            registry.execute_tool(SimpleNamespace(), tool_name, {}, owner_id=1)


def test_all_execution_call_sites_pass_actor_role():
    expected = {
        "app/chat/assistant/nodes.py": {"execute"},
    }
    root = Path(__file__).resolve().parents[2]
    for filename, function_names in expected.items():
        tree = ast.parse((root / filename).read_text())
        functions = {node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        calls = []
        for function_name in function_names:
            calls.extend(
                node for node in ast.walk(functions[function_name])
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "execute_tool"
            )
        assert calls
        assert all(any(keyword.arg == "role" for keyword in call.keywords) for call in calls)


