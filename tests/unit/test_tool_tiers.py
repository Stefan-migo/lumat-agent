import pytest

from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import TOOL_REGISTRY


DEFAULT_TOOLS = {
    "assistant.capabilities",
    "customers.search",
    "customers.list",
    "customers.operational_history",
    "customers.create",
    "customers.update",
    "customers.set_state",
    "customers.archive",
    "customers.unarchive",
    "customers.merge_preview",
    "customers.merge",
    "conversations.search",
    "conversations.list",
    "conversations.get",
    "conversations.failed_messages",
    "conversations.set_state",
    "conversations.assign",
    "appointments.upcoming",
    "cases.list",
    "cases.get",
    "cases.create",
    "cases.update",
    "cases.archive",
    "cases.unarchive",
    "cases.ack",
    "cases.start_evaluation",
    "users.assignable",
    "kb.retrieve",
    "kb.propose_document",
    "chatbot.simulate",
    "chatbot.eval_regression",
    "memory.read",
    "memory.search",
    "memory.write",
    "memory.update",
    "memory.delete",
    "dashboard.summary",
    "analytics.chatbot_metrics",
    "analytics.chatbot_conversations",
    "conversations.transcript",
    "settings.update",
    "settings.read",
    "settings.revert",
    "project.list",
    "project.find",
    "list_project_files",
    "read_project_file",
    "project_file.save",
    "project_file.update",
    "view_image",
    "artifact.save",
    "artifact.pdf",
    "artifact.update",
    "artifact.delete",
}

OPT_IN_TOOLS = {
    "web.search",
    "web.fetch",
    "automation.create_rule",
    "conversations.reply",
    "conversations.retry_message",
    "project.create",
    "project.rename",
    "project.archive",
    "project.merge",
}


def test_tool_registry_declares_exact_default_and_opt_in_tiers():
    default_tools = {name for name, tool in TOOL_REGISTRY.items() if tool.tier == "default"}
    opt_in_tools = {name for name, tool in TOOL_REGISTRY.items() if tool.tier == "opt_in"}

    assert all(tool.tier in {"default", "opt_in"} for tool in TOOL_REGISTRY.values())
    assert default_tools == DEFAULT_TOOLS
    assert opt_in_tools == OPT_IN_TOOLS
    assert default_tools.isdisjoint(opt_in_tools)
    assert default_tools | opt_in_tools == set(TOOL_REGISTRY)


# ---------------------------------------------------------------------------
# T3 (S3, S5): the explicit tool -> approval table.
#
# One class per tool, carried by its definition: a read-only tool and a low-risk write never
# ask for an approval, an approved write always does. This mapping is the table itself; flipping
# any tool's class, or trading its justification for a blank string, fails here first.
# ---------------------------------------------------------------------------
EXPECTED_APPROVAL_TABLE = {
    "assistant.capabilities": {"class": "read_only", "justification": ""},
    "customers.search": {"class": "read_only", "justification": ""},
    "customers.list": {"class": "read_only", "justification": ""},
    "conversations.search": {"class": "read_only", "justification": ""},
    "conversations.list": {"class": "read_only", "justification": ""},
    "conversations.get": {"class": "read_only", "justification": ""},
    "conversations.failed_messages": {"class": "read_only", "justification": ""},
    "conversations.set_state": {
        "class": "approved_write",
        "justification": "Changes the state of a customer conversation every operator can see.",
    },
    "conversations.assign": {
        "class": "approved_write",
        "justification": "Assigns a customer conversation every operator can see to an operator.",
    },
    "conversations.reply": {
        "class": "approved_write",
        "justification": "Sends a real WhatsApp text message to a customer from the operator inbox.",
    },
    "conversations.retry_message": {
        "class": "approved_write",
        "justification": "Resends a real WhatsApp message to a customer from the operator inbox.",
    },
    "appointments.upcoming": {"class": "read_only", "justification": ""},
    "customers.operational_history": {"class": "read_only", "justification": ""},
    "customers.create": {
        "class": "approved_write",
        "justification": "Creates a customer record every operator can see.",
    },
    "customers.update": {
        "class": "approved_write",
        "justification": "Changes the profile of a customer every operator can see.",
    },
    "customers.set_state": {
        "class": "approved_write",
        "justification": "Changes the lifecycle state of a customer every operator can see.",
    },
    "customers.archive": {
        "class": "approved_write",
        "justification": "Archives a customer record every operator can see.",
    },
    "customers.unarchive": {
        "class": "approved_write",
        "justification": "Restores an archived customer record every operator can see.",
    },
    "customers.merge_preview": {"class": "read_only", "justification": ""},
    "customers.merge": {
        "class": "approved_write",
        "justification": "Merges one customer into another: the loser becomes a tombstone and leaves every list.",
    },
    "cases.list": {"class": "read_only", "justification": ""},
    "cases.get": {"class": "read_only", "justification": ""},
    "cases.create": {
        "class": "approved_write",
        "justification": "Creates a case every operator can see.",
    },
    "cases.update": {
        "class": "approved_write",
        "justification": "Changes a case every operator can see.",
    },
    "cases.archive": {
        "class": "approved_write",
        "justification": "Archives a closed case every operator can see.",
    },
    "cases.unarchive": {
        "class": "approved_write",
        "justification": "Restores an archived case every operator can see.",
    },
    "cases.ack": {
        "class": "approved_write",
        "justification": "Acknowledges an emergency case every operator can see.",
    },
    "cases.start_evaluation": {
        "class": "approved_write",
        "justification": "Starts a case evaluation every operator can see and recalculates the customer state.",
    },
    "users.assignable": {"class": "read_only", "justification": ""},
    "kb.retrieve": {"class": "read_only", "justification": ""},
    "kb.propose_document": {
        "class": "approved_write",
        "justification": "Adds a document the WhatsApp bot answers customers from, so the next inbound turn changes.",
    },
    "chatbot.simulate": {
        "class": "approved_write",
        "justification": "Runs customer turns through the real chatbot brain and spends the provider budget.",
    },
    "chatbot.eval_regression": {
        "class": "approved_write",
        "justification": "Runs the judge and leaves measured conversations in the operator inbox.",
    },
    "memory.read": {"class": "read_only", "justification": ""},
    "memory.search": {"class": "read_only", "justification": ""},
    "memory.write": {
        "class": "low_risk_write",
        "justification": "Creates an agent-authored memory row the same turn can read back and correct.",
    },
    "memory.update": {
        "class": "low_risk_write",
        "justification": "Rewrites only a row this assistant authored inside its own scope.",
    },
    "memory.delete": {
        "class": "low_risk_write",
        "justification": "Deletes only a row this assistant authored inside its own scope.",
    },
    "dashboard.summary": {"class": "read_only", "justification": ""},
    "analytics.chatbot_metrics": {"class": "read_only", "justification": ""},
    "analytics.chatbot_conversations": {"class": "read_only", "justification": ""},
    "conversations.transcript": {"class": "read_only", "justification": ""},
    "settings.update": {
        "class": "approved_write",
        "justification": "Changes the live WhatsApp bot's answers for every customer conversation.",
    },
    "settings.read": {"class": "read_only", "justification": ""},
    "settings.revert": {
        "class": "approved_write",
        "justification": "Changes the live WhatsApp bot's settings for every customer conversation.",
    },
    "web.search": {"class": "read_only", "justification": ""},
    "web.fetch": {"class": "read_only", "justification": ""},
    "automation.create_rule": {
        "class": "approved_write",
        "justification": "Installs an inactive automation configuration; the panel activates it explicitly.",
    },
    "project.list": {"class": "read_only", "justification": ""},
    "project.find": {"class": "read_only", "justification": ""},
    "list_project_files": {"class": "read_only", "justification": ""},
    "read_project_file": {"class": "read_only", "justification": ""},
    "project_file.save": {
        "class": "low_risk_write",
        "justification": "Creates a text file in the operator's own project, which the panel can delete.",
    },
    "project_file.update": {
        "class": "low_risk_write",
        "justification": "Rewrites a file in the operator's own project after backing it up as a .bak sibling.",
    },
    "view_image": {"class": "read_only", "justification": ""},
    "artifact.save": {
        "class": "low_risk_write",
        "justification": "Adds a downloadable file inside this conversation's own thread.",
    },
    "artifact.pdf": {
        "class": "low_risk_write",
        "justification": "Renders a report into this conversation's own thread.",
    },
    "artifact.update": {
        "class": "low_risk_write",
        "justification": "Appends a new revision of an artifact this thread produced and keeps the previous one.",
    },
    "artifact.delete": {
        "class": "low_risk_write",
        "justification": "Deletes only an artifact this conversation produced.",
    },
    "project.create": {
        "class": "approved_write",
        "justification": "Creates a namespace the rest of the fleet can address.",
    },
    "project.rename": {
        "class": "approved_write",
        "justification": "Changes the slug other operators and stored links address.",
    },
    "project.archive": {
        "class": "approved_write",
        "justification": "Makes a project read-only for every writer.",
    },
    "project.merge": {
        "class": "approved_write",
        "justification": "Tombstones one project and moves its files into another.",
    },
}

UNPAUSED_WRITES = {
    "project_file.save",
    "project_file.update",
    "memory.write",
    "memory.update",
    "memory.delete",
    "artifact.save",
    "artifact.pdf",
    "artifact.update",
    "artifact.delete",
}


def test_the_approval_table_is_exactly_the_declared_classes():
    assert registry.approval_table() == EXPECTED_APPROVAL_TABLE


def test_every_tool_carries_one_of_three_classes_and_a_write_names_why():
    for name, definition in TOOL_REGISTRY.items():
        assert definition.approval in set(registry.ApprovalClass), name
        assert (definition.approval is registry.ApprovalClass.READ_ONLY) is definition.read_only, name
        if definition.read_only:
            assert definition.justification == "", name
        else:
            assert definition.justification.strip(), name


def test_the_unpaused_writes_are_exactly_the_declared_low_risk_ones():
    assert {
        name for name, definition in TOOL_REGISTRY.items()
        if definition.approval is registry.ApprovalClass.LOW_RISK_WRITE
    } == UNPAUSED_WRITES


@pytest.mark.parametrize("name", sorted(UNPAUSED_WRITES))
def test_a_low_risk_write_never_asks_for_an_approval(name):
    assert registry.approval_required(name, thread_id=7) is False


def test_a_low_risk_write_that_is_self_scoped_keeps_its_pause_without_a_thread():
    """The thread is the scope a memory or artifact row carries; without one there is nothing
    to bound the write to, so the pause stays."""
    for name in ("memory.write", "memory.update", "memory.delete", "artifact.save", "artifact.delete"):
        assert registry.approval_required(name, thread_id=None) is True
        assert registry.approval_required(name, thread_id=0) is True
    for name in ("project_file.save", "project_file.update"):
        assert registry.approval_required(name, thread_id=None) is False


@pytest.mark.parametrize("name", sorted(set(EXPECTED_APPROVAL_TABLE) - UNPAUSED_WRITES))
def test_a_read_or_approved_tool_keeps_the_class_gate(name):
    expected = name in registry.APPROVED_WRITE_ALLOWLIST
    assert registry.approval_required(name, thread_id=7) is expected
