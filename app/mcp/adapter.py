"""The MCP adapter: protocol arguments in, `execute_tool` out, and nothing else (S1, S16, S18).

The whole module exists to keep the MCP surface from becoming a second permission layer. It
does four things and refuses to do a fifth:

* refuses any name outside the closed S11 catalog — **before** the shared layer is reached, so
  the refusal names the tool and no handler can run for a name the catalog does not contain;
* refuses caller-supplied identity. `owner_id`, `user_id`, `owner`, `role` and `project_id`
  are connection facts, not request fields (S14), and `entity_id` is forbidden inside the
  personal memory scope because that scope derives its entity from the authenticated owner
  (S16). The shared handler still enforces the personal-scope rule; this is the outer refusal
  that keeps the argument from even reaching it;
* passes `owner_id`, `role`, `proyecto`, `project_id` and the connection's `whitelist` from the
  authenticated connection;
* returns `execute_tool`'s dict untouched.

There is no allowlist, ceiling, approval or audit logic here. All of that lives in the shared
layer (`app/chat/assistant/tools/registry.py`), which is the only execution path.
"""

from __future__ import annotations

import app.chat.assistant.tools.registry as _registry
from app.chat.assistant.tools.registry import ToolValidationError
from app.mcp.catalog import CATALOG_NAMES
from app.mcp.limits import cost_allowed_for

CLOSED_CATALOG = frozenset(CATALOG_NAMES)

# Arguments that look like a connection identity. None of them exists in any catalog tool
# schema; refusing them explicitly means "ignored" can never be mistaken for "accepted".
IDENTITY_ARGUMENTS = ("owner_id", "user_id", "owner", "role", "project_id")

_PERSONAL_MEMORY_TOOLS = frozenset({"memory.read", "memory.search"})


def _refuse_caller_identity(name: str, arguments: object) -> None:
    if not isinstance(arguments, dict):
        # Let the shared layer's schema validation report a non-object argument; this gate is
        # only about identity-shaped fields.
        return
    for argument in IDENTITY_ARGUMENTS:
        if argument in arguments:
            raise ToolValidationError(
                f"tool {name} does not accept caller-supplied identity argument: {argument}"
            )
    if (
        name in _PERSONAL_MEMORY_TOOLS
        and arguments.get("scope") == "personal"
        and "entity_id" in arguments
    ):
        raise ToolValidationError(
            f"personal memory {name} does not accept entity_id: the identity comes from the authenticated connection"
        )


def call_tool(
    session,
    name: str,
    arguments: dict,
    *,
    owner_id: int,
    role: str,
    proyecto: str = "default",
    project_id: int | None = None,
    whitelist: set[str] | frozenset[str] | None = None,
) -> dict:
    """Execute one catalog tool for an authenticated connection.

    Every keyword that carries identity or context comes from the caller's connection, never
    from `arguments`. The result is `execute_tool`'s dict unchanged: the server, not the
    adapter, decides how to render it on the wire.
    """
    if name not in CLOSED_CATALOG:
        raise ToolValidationError(f"tool is not part of the MCP catalog: {name}")
    _refuse_caller_identity(name, arguments)
    # Resolved through the module (not bound at import) so the shared entry point stays the
    # single, observable execution path.
    return _registry.execute_tool(
        session,
        name,
        arguments,
        owner_id=owner_id,
        role=role,
        proyecto=proyecto,
        project_id=project_id,
        # S2: the connection's advertised catalog travels to the shared layer as its whitelist,
        # so `assistant.capabilities` reports the connection's tools instead of the role's
        # global list. `execute_tool` owns enforcement; this is a pass-through, not a second
        # permission layer.
        whitelist=None if whitelist is None else frozenset(whitelist),
        # S19: `execute_tool` defaults `cost_allowed` to True, so the paid-tool decision has to
        # travel with the call. The server also refuses a paid name at its own boundary; this
        # line is what makes the guarantee hold at the shared layer instead of only in front of it.
        cost_allowed=cost_allowed_for(name),
    )
