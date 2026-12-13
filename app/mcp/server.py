"""The MCP server: Streamable HTTP + JSON-RPC at `/mcp` (S1, S2, S3, S11, S12, S14).

## Transport choice, and why it is hand-written

The official Python SDK does speak revision 2026-07-28, but only from 2.x: `mcp==2.3.0`
(verified by downloading the wheel and reading `mcp/types/version.py`,
`mcp/shared/inbound.py` and `mcp/server/lowlevel/server.py`) registers `MODERN_PROTOCOL_VERSIONS`
including 2026-07-28, implements `server/discover`, and maps an unsupported requested version to
`UNSUPPORTED_PROTOCOL_VERSION` (-32022). It splits its protocol types into a second distribution
(`mcp-types`) and is not a dependency of this project. The earlier `mcp==1.27.0` — the only
version available in this environment — tops out at `LATEST_PROTOCOL_VERSION = "2025-11-25"`,
has no `server/discover` and no `-32022`. Using the 2.x SDK would mean adding two new runtime
dependencies and installing them into the shared venv, which this unit was not authorized to do.

So the server implements exactly the surface the spec names, by hand: Streamable HTTP (JSON-RPC
over `POST`, JSON response) with `server/discover`, `tools/list`, `tools/call`, the JSON-RPC
error mapping, per-request `_meta` metadata and the `MCP-Protocol-Version` header. It speaks
**one** revision, 2026-07-28. There is deliberately no dual-version support and no legacy
`initialize` branch: S3 says the legacy cycle is added only when A1 demonstrates the client
needs it.

## Authorization is per request, never protocol state

2026-07-28 is stateless: there is no `initialize`, no protocol session and nothing to reuse
between requests. Every request resolves its own bearer credential with
`mcp_connections.resolve_access`, which re-checks the user's current role, flag and active state
and stages a revocation when eligibility was lost. That is why the `401` below is **returned**
instead of raised: `get_db` commits after the handler returns, and raising would roll the
revocation back (S14, L20).

Refusals carry the same RFC 9728 `WWW-Authenticate` challenge the placeholder used, so a client
that has no credential still learns where discovery lives.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.chat.assistant.tools.registry import ToolValidationError
from app.config import get_settings
from app.mcp import MCP_PATH
from app.mcp.adapter import call_tool
from app.mcp.catalog import list_tools_for, tool_names_for
from app.mcp.oauth.metadata import bearer_challenge
from app.models import Project, User, UserRole
from app.panel.deps import get_db
from app.services import mcp_connections
from app.services.project_config import ToolCeilingUnreadable

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])

# S3: the revision this server speaks. Exactly one: a fallback to an older revision would be a
# compatibility claim the spec has not earned (A1/A2 are still pending).
CURRENT_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_PROTOCOL_VERSIONS = (CURRENT_PROTOCOL_VERSION,)

PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"

# JSON-RPC 2.0 codes, plus the MCP ones for a header disagreement and a requested
# revision we do not serve. The values are the 2026-07-28 registry's (`mcp-types` 2.3.0).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022

# Per-request envelope keys (2026-07-28 §basic/index "Per-request protocol fields").
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"


class _UnavailableProjectContext(RuntimeError):
    """The connection's `project_id` no longer resolves to a project its owner can use (S18)."""


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def _challenge() -> JSONResponse:
    """The RFC 9728 `401`, returned (not raised) so a staged revocation still commits."""
    settings = get_settings()
    return JSONResponse(
        {
            "error": "unauthorized",
            "error_description": "A bearer access token issued for this resource is required.",
        },
        status_code=401,
        headers={"WWW-Authenticate": bearer_challenge(settings)},
    )


def _rpc_error(
    rpc_id,
    code: int,
    message: str,
    *,
    data: dict | None = None,
    status_code: int = 200,
) -> JSONResponse:
    error: dict = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rpc_id, "error": error}, status_code=status_code
    )


def _rpc_result(rpc_id, result: dict) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})


def _server_meta() -> dict:
    """The `_meta` server identity the 2026-07-28 result models carry on every response."""
    settings = get_settings()
    return {
        META_SERVER_INFO: {"name": "lumat-mcp", "version": settings.app_version}
    }


def _tool_text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _tool_failure(message: str) -> dict:
    """A tool failure is a *tool result*, not a JSON-RPC error (S3)."""
    return {
        "_meta": _server_meta(),
        "content": [{"type": "text", "text": message}],
        "isError": True,
        "resultType": "complete",
    }


def _tool_success(payload: dict) -> dict:
    return {
        "_meta": _server_meta(),
        "content": [{"type": "text", "text": _tool_text(payload)}],
        "isError": False,
        "resultType": "complete",
    }


def _project_for_connection(session: Session, connection) -> Project | None:
    """The project the connection works in, or `None` for the legacy `default` namespace.

    S18: the stored `project_id` is a stable FK, and a project that does not resolve or does
    not belong to the connection's owner fails the whole connection closed — no fallback to
    `default`, no re-resolution by name.
    """
    if connection.project_id is None:
        return None
    project = session.get(Project, connection.project_id)
    if project is None or project.owner_id != connection.user_id:
        raise _UnavailableProjectContext(
            f"connection project {connection.project_id} is not available"
        )
    return project


def _role_value(user: User) -> str:
    return user.role.value if isinstance(user.role, UserRole) else str(user.role)


def _discover() -> dict:
    """`server/discover`: versions, capabilities and identity, with no session (S3).

    The wire shape is the 2026-07-28 `DiscoverResult`: `cacheScope`, `resultType`,
    `supportedVersions` and `ttlMs` are required fields of that model, and the server identity
    travels in `_meta` (`io.modelcontextprotocol/serverInfo`). `cacheScope` is `private`
    because the advertised catalog is the connection's (role and ceiling filtered) and
    `ttlMs` is 0 because a role change must take effect on the next request (S14).
    """
    return {
        "_meta": _server_meta(),
        "cacheScope": "private",
        "capabilities": {"tools": {"listChanged": False}},
        "resultType": "complete",
        "supportedVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "ttlMs": 0,
    }


def _requested_version(request: Request, params: object) -> tuple[str | None, str | None]:
    """Validate the 2026-07-28 per-request envelope and return its version.

    Every request carries its own `params._meta` envelope — a `protocolVersion` and a
    `clientCapabilities` key — and the `MCP-Protocol-Version` header must repeat the same
    version: there is no handshake and no session to remember either (S3). The error is a
    message when the envelope is missing or the two disagree; an unsupported *named* version
    is checked by the caller and refused with -32022, never silently downgraded.
    """
    meta = params.get("_meta") if isinstance(params, dict) else None
    if not isinstance(meta, dict):
        return None, (
            "params._meta must be an object carrying the required "
            f"{META_PROTOCOL_VERSION!r} and {META_CLIENT_CAPABILITIES!r} envelope keys"
        )
    missing = [
        key for key in (META_PROTOCOL_VERSION, META_CLIENT_CAPABILITIES) if key not in meta
    ]
    if missing:
        return None, (
            "params._meta is missing the required envelope key(s): " + ", ".join(missing)
        )
    version = meta.get(META_PROTOCOL_VERSION)
    if not isinstance(version, str):
        return None, f"params._meta {META_PROTOCOL_VERSION} must be a string"
    header_version = request.headers.get(PROTOCOL_VERSION_HEADER)
    if header_version is None or header_version != version:
        return version, "header-mismatch"
    return version, None


@router.api_route(MCP_PATH, methods=["GET", "POST"], include_in_schema=False)
async def mcp_endpoint(request: Request, session: Session = Depends(get_db)):
    """One stateless MCP exchange: authorize, parse, dispatch, answer."""
    # Authorization first: nothing is parsed, listed or executed for a request without a live
    # credential, and a revocation staged by `resolve_access` is committed by `get_db`.
    raw_token = _bearer(request)
    if raw_token is None:
        return _challenge()
    connection = mcp_connections.resolve_access(session, raw_token)
    if connection is None:
        return _challenge()
    user = session.get(User, connection.user_id)
    if user is None:
        return _challenge()

    if request.method != "POST":
        # The stateless revision answers JSON-RPC over POST with a JSON body. An SSE stream
        # would be a second transport to keep correct; it is not part of this surface.
        return JSONResponse(
            {
                "error": "method_not_allowed",
                "error_description": "The MCP transport accepts JSON-RPC over POST.",
            },
            status_code=405,
            headers={"Allow": "POST"},
        )

    try:
        body = await request.json()
    except Exception:
        return _rpc_error(None, PARSE_ERROR, "Parse error")

    if not isinstance(body, dict):
        return _rpc_error(None, INVALID_REQUEST, "Invalid Request")
    if body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return _rpc_error(body.get("id"), INVALID_REQUEST, "Invalid Request")

    rpc_id = body.get("id")
    method = body["method"]
    params = body.get("params")

    version, envelope_error = _requested_version(request, params)
    if envelope_error == "header-mismatch":
        # 2026-07-28 §basic/index: the two values must agree, or the request is a 400.
        return _rpc_error(
            rpc_id,
            HEADER_MISMATCH,
            f"{PROTOCOL_VERSION_HEADER} header does not match the request envelope's protocol version",
            status_code=400,
        )
    if envelope_error is not None:
        return _rpc_error(rpc_id, INVALID_PARAMS, envelope_error, status_code=400)
    if version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _rpc_error(
            rpc_id,
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            data={"supported": list(SUPPORTED_PROTOCOL_VERSIONS), "requested": version},
            status_code=400,
        )

    # A JSON-RPC notification has no id and gets no response body.
    if "id" not in body:
        return Response(status_code=202)

    if method == "server/discover":
        return _rpc_result(rpc_id, _discover())

    try:
        project = _project_for_connection(session, connection)
        role = _role_value(user)
        if method == "tools/list":
            return _rpc_result(
                rpc_id,
                {
                    "_meta": _server_meta(),
                    # Per-connection catalog: never shared across authorization contexts, and
                    # immediately stale so a role/ceiling change needs no cache invalidation.
                    "cacheScope": "private",
                    "resultType": "complete",
                    "tools": list_tools_for(session, role=role, project=project),
                    "ttlMs": 0,
                },
            )
        if method == "tools/call":
            return _tools_call(session, rpc_id, params, connection, user, project, role)
    except _UnavailableProjectContext:
        # S18: the connection's project is gone or foreign, so the connection fails closed as a
        # whole instead of falling back to the business namespace.
        logger.warning("MCP connection %s has an unusable project context", connection.id)
        return _rpc_error(
            rpc_id,
            INTERNAL_ERROR,
            "The connection's project context is not available.",
        )
    except ToolCeilingUnreadable:
        # S12: an unreadable ceiling refuses the run; it never widens to the full catalog.
        logger.exception("MCP tool ceiling is unreadable for connection %s", connection.id)
        return _rpc_error(
            rpc_id, INTERNAL_ERROR, "The tool configuration for this connection is unreadable."
        )

    return _rpc_error(rpc_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _tools_call(
    session: Session,
    rpc_id,
    params: object,
    connection,
    user: User,
    project: Project | None,
    role: str,
) -> JSONResponse:
    """`tools/call`: per-connection catalog gate, then the adapter, then `isError` mapping."""
    if not isinstance(params, dict):
        return _rpc_error(rpc_id, INVALID_PARAMS, "tools/call requires an object params")
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return _rpc_error(
            rpc_id, INVALID_PARAMS, "tools/call requires a tool name and an object arguments"
        )

    allowed = set(tool_names_for(session, role=role, project=project))
    if name not in allowed:
        # S11/S12: a name outside this connection's catalog is not executable by direct name,
        # whether it is outside S11 entirely or removed by the role/ceiling.
        return _rpc_result(
            rpc_id,
            _tool_failure(f"tool is not available to this connection: {name}"),
        )

    try:
        payload = call_tool(
            session,
            name,
            arguments,
            owner_id=connection.user_id,
            role=role,
            proyecto="default" if project is None else project.slug,
            project_id=None if project is None else project.id,
        )
    except ToolValidationError as exc:
        # A refusal or an invalid argument is the tool's answer, not a protocol failure, and
        # the message is the shared layer's reason — never a traceback.
        return _rpc_result(rpc_id, _tool_failure(str(exc)))
    except Exception:
        # No stack trace, no driver detail, no row reaches the client.
        logger.exception("MCP tool %s failed for connection %s", name, connection.id)
        return _rpc_result(rpc_id, _tool_failure(f"tool {name} failed"))

    if isinstance(payload, dict) and payload.get("status") == "error":
        reason = payload.get("error") or f"tool {name} failed"
        return _rpc_result(rpc_id, _tool_failure(str(reason)))
    return _rpc_result(rpc_id, _tool_success(payload))
