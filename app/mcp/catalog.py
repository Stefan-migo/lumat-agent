"""The MCP catalog: a closed, read-only projection of the assistant tool registry (S11, S12).

Two functions, two audiences, one source of truth:

* `list_tools()` is the zero-argument closed catalog — the seventeen tools S11 names plus the
  four read tools the Slice 6 four-axis review admitted (21 total), with `readOnlyHint: true`
  and a `title`. It is derived from `TOOL_REGISTRY` instead of a second table of names, and
  it refuses to publish a definition that stopped being read-only or left the default tier,
  so the MCP surface cannot drift from the layer it adapts.
* `list_tools_for()` is the per-connection view the server advertises. It intersects that
  closed catalog with the caller's role and the project's tool ceiling, read through the same
  structural reader the assistant uses (`read_tool_ceiling`). A tool the caller cannot execute
  is never advertised (S12), and a ceiling that cannot be read refuses the request rather than
  widening it.

The ceiling is read even though every catalog tool is `tier="default"` and therefore
unaffected by an `opt_in` ceiling: reading it here is what keeps a future opt-in tool from
depending on someone remembering to wire it into the MCP later. The catalog remains
exclusively read-only: every write stays out.
"""

from __future__ import annotations

from app.chat.assistant.tools.registry import (
    TOOL_REGISTRY,
    ToolDefinition,
    is_tool_allowed_for_role,
)
from app.services.project_config import read_tool_ceiling
from app.services.prompts import load_assistant_config

# S11's closed catalog of v1 (seventeen names) plus the four Slice 6 reviewed reads.
CATALOG_NAMES = (
    "assistant.capabilities",
    "customers.search",
    "customers.list",
    "customers.operational_history",
    "conversations.search",
    "conversations.list",
    "conversations.get",
    "conversations.failed_messages",
    "conversations.transcript",
    "appointments.upcoming",
    "cases.list",
    "cases.get",
    "kb.retrieve",
    "dashboard.summary",
    "analytics.chatbot_metrics",
    "analytics.chatbot_conversations",
    "memory.read",
    "memory.search",
    "project.list",
    "project.find",
    "users.assignable",
)


def _definition(name: str) -> ToolDefinition:
    """The registry definition of a catalog tool, with the catalog's invariants enforced."""
    definition = TOOL_REGISTRY[name]
    if not definition.read_only or definition.tier != "default":
        # A catalog that silently published a write or an opt-in tool would turn the MCP
        # surface into something the spec never approved. Failing loudly here is the point.
        raise RuntimeError(
            f"MCP catalog tool is not a read-only default tool: {name}"
        )
    return definition


def _entry(name: str) -> dict:
    definition = _definition(name)
    schema = definition.schema()
    if schema.get("type") != "object":
        # 2026-07-28: a tool's `inputSchema` must be a JSON object schema. A `RootModel`
        # union (`memory.read|search`) describes its alternatives at the root without
        # repeating `type`; adding it keeps the wire shape valid without changing which
        # arguments the shared layer accepts.
        schema = {**schema, "type": "object"}
    return {
        "name": definition.name,
        "description": definition.description,
        "inputSchema": schema,
        # S3: without `readOnlyHint` the client treats a read-only tool as a write and asks for
        # confirmation on every call, so the annotation is part of the contract.
        "annotations": {
            "title": name.replace(".", " ").replace("_", " ").title(),
            "readOnlyHint": True,
        },
    }


def list_tools() -> list[dict]:
    """The closed catalog of S11, as `tools/list` advertises it for a full role."""
    return [_entry(name) for name in CATALOG_NAMES]


def list_tools_for(session, *, role: str, project=None) -> list[dict]:
    """The per-connection catalog: closed catalog ∩ role ∩ project ceiling (S11, S12).

    `project` is the project row the connection points at, already resolved and checked
    against the connection's owner by the caller; `None` is the legacy `default` namespace,
    which has no project row and therefore no ceiling of its own.

    An unreadable ceiling raises `ToolCeilingUnreadable` from the shared reader. It is not
    caught here on purpose: a request that cannot resolve its ceiling must fail closed, not
    fall back to the full catalog.
    """
    return [_entry(name) for name in tool_names_for(session, role=role, project=project)]


def tool_names_for(session, *, role: str, project=None) -> tuple[str, ...]:
    """The names of the per-connection catalog, without building every input schema."""
    ceiling = read_tool_ceiling(
        None if project is None else project.config,
        level="project",
        subject=f"project:{None if project is None else project.id}",
    )
    # The same base `resolve_effective_config` starts from: the role's agent catalog, bounded
    # by the role gate. Without a thread there is no thread ceiling to intersect.
    agent_tools = set(load_assistant_config(role=role).tools_whitelist)
    names = []
    for name in CATALOG_NAMES:
        if name not in agent_tools or not is_tool_allowed_for_role(name, role):
            continue
        if TOOL_REGISTRY[name].tier != "default" and ceiling is not None and name not in ceiling:
            continue
        names.append(name)
    return tuple(names)
