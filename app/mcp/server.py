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

## Quota, audit and size limits (S19, S20)

This router is also where the surface is *bounded and recorded*, and both live in
`app.mcp.limits`:

* every `tools/call` leaves one audit row whose actor is the connection
  (`mcp:user:{user_id}:conn:{connection_id}`) and whose `after` carries the tool, the outcome,
  the reason, the project and the client name — sizes and counts, never a credential or a
  result;
* a request without a usable credential is bounded by its own IP bucket and audited as
  `mcp:unauthenticated` before anything is parsed, so it can never be attributed to a user;
* 60 tool calls per rolling minute per connection, counted in the database, answered with
  `429` + `Retry-After` and *no execution*; `tools/list` and `server/discover` are not tool
  calls and do not spend the quota;
* the per-tool `limit` ceiling is refused by name (never silently clamped), the result is
  capped by a byte budget that advertises itself as `truncated` in the payload, and the
  request body has its own bound.

Every refusal on this path is **returned**, never raised: `get_db` commits after the handler
returns, and the quota answer must commit whatever `resolve_access` staged just as the `401`
does (S14/L20).
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.chat.assistant.tools.registry import ToolValidationError
from app.config import get_settings
from app.mcp import MCP_PATH, limits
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


def _client_host(request: Request) -> str | None:
    """The caller's address, for the bucket a request without a credential is counted in.

    No `X-Forwarded-For` parsing: the header is client-controlled unless a trusted proxy
    rewrites it, and a spoofable bucket is not a bucket. Behind nginx the deployment sets
    uvicorn's proxy headers, which is where `request.client` becomes the real peer.
    """
    return request.client.host if request.client is not None else None


def _refuse_unauthenticated(session: Session, request: Request, *, reason: str) -> Response:
    """Bound, audit and challenge a request that carried no usable credential (S19, S20).

    Returned rather than raised for the same reason the challenge is: `get_db` commits after
    the handler returns, and a staged revocation in `resolve_access` must survive the
    refusal (S14/L20).

    The bucket refusal writes nothing at all: the 60 refusals that filled the bucket are
    already audited, and letting a saturated bucket keep writing rows would hand an
    unauthenticated caller a way to fill the audit log.
    """
    quota = limits.allow_unauthenticated_request(session, _client_host(request))
    if not quota.allowed:
        return _too_many(quota)
    limits.audit_unauthenticated(session, reason=reason)
    return _challenge()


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


def _too_many(quota: limits.Quota) -> JSONResponse:
    """`429` with `Retry-After`, returned (not raised) so the caller's commit still runs."""
    return JSONResponse(
        {
            "error": "too_many_requests",
            "error_description": "The MCP request quota for this caller is exhausted.",
            "limit": quota.limit,
            "window_seconds": int(limits.WINDOW.total_seconds()),
            "retry_after": quota.retry_after,
        },
        status_code=429,
        headers={"Retry-After": str(quota.retry_after)},
    )


def _body_too_large() -> JSONResponse:
    return _rpc_error(
        None,
        INVALID_REQUEST,
        "Request body exceeds the MCP limit",
        data={"byte_limit": limits.MAX_REQUEST_BYTES},
        status_code=413,
    )


def _server_meta() -> dict:
    """The `_meta` server identity the 2026-07-28 result models carry on every response."""
    settings = get_settings()
    return {
        META_SERVER_INFO: {"name": "lumat-mcp", "version": settings.app_version}
    }


def _tool_text(payload: dict) -> str:
    # One rendering, shared with the size cap: a payload measured by `limits.payload_bytes`
    # and rendered any other way could exceed the budget it was checked against.
    return limits.render_payload(payload)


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
    # credential, and a revocation staged by `resolve_access` is committed by `get_db`. A
    # request that carries no usable credential is bounded by its own IP bucket and audited
    # without a user identity (S19, S20).
    raw_token = _bearer(request)
    if raw_token is None:
        return _refuse_unauthenticated(
            session, request, reason=limits.MISSING_CREDENTIAL
        )
    connection = mcp_connections.resolve_access(session, raw_token)
    if connection is None:
        return _refuse_unauthenticated(
            session, request, reason=limits.INVALID_CREDENTIAL
        )
    user = session.get(User, connection.user_id)
    if user is None:
        return _refuse_unauthenticated(
            session, request, reason=limits.INVALID_CREDENTIAL
        )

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

    # S20: the body has its own bound, checked from the declared length and again from the
    # bytes that actually arrived, so a lying `Content-Length` is not a way in.
    declared_length = request.headers.get("content-length")
    if declared_length is not None and declared_length.isdigit():
        if int(declared_length) > limits.MAX_REQUEST_BYTES:
            return _body_too_large()
    raw_body = await request.body()
    if len(raw_body) > limits.MAX_REQUEST_BYTES:
        return _body_too_large()

    try:
        body = json.loads(raw_body)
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
    """`tools/call`: quota, paid gate, catalog gate, the adapter, then `isError` mapping.

    Every branch here is audited against the connection (S19): a refusal is as recordable as
    a success, and the row says which one it was. Nothing is executed before the quota and
    both gates have allowed the call.
    """
    if not isinstance(params, dict):
        return _rpc_error(rpc_id, INVALID_PARAMS, "tools/call requires an object params")
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return _rpc_error(
            rpc_id, INVALID_PARAMS, "tools/call requires a tool name and an object arguments"
        )
    project_id = None if project is None else project.id

    # S20: 60 tool calls per rolling minute per connection. A refused call is not a 61st
    # counted call: the counter does not move when the window is full.
    quota = limits.allow_tool_call(session, connection)
    if not quota.allowed:
        limits.audit_tool_call(
            session,
            connection=connection,
            tool=name,
            outcome=limits.OUTCOME_DENIED,
            reason="rate_limited",
            project_id=project_id,
            quota_limit=quota.limit,
            retry_after=quota.retry_after,
        )
        return _too_many(quota)

    # S19: `cost_allowed` is false for every paid provider tool. They are outside the S11
    # catalog anyway, so this is the second door in front of a closed one — the point is
    # that a future catalog edit cannot open the first one on its own.
    if not limits.cost_allowed_for(name):
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=(
                f"tool {name} is billed by a provider and cost_allowed is false for the "
                "MCP surface"
            ),
        )

    allowed = set(tool_names_for(session, role=role, project=project))
    if name not in allowed:
        # S11/S12: a name outside this connection's catalog is not executable by direct name,
        # whether it is outside S11 entirely or removed by the role/ceiling.
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=f"tool is not available to this connection: {name}",
        )

    # S20: the per-tool `limit` ceiling. Refused, and named, before the tool is reached.
    violation = limits.limit_violation(name, arguments)
    if violation is not None:
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=violation,
            limit=limits.limit_ceiling(name),
        )

    try:
        payload = call_tool(
            session,
            name,
            arguments,
            owner_id=connection.user_id,
            role=role,
            proyecto="default" if project is None else project.slug,
            project_id=project_id,
            # S2: the shared layer scopes `assistant.capabilities` to this connection's
            # advertised catalog, never the role's global whitelist.
            whitelist=frozenset(allowed),
        )
    except ToolValidationError as exc:
        # A refusal or an invalid argument is the tool's answer, not a protocol failure, and
        # the message is the shared layer's reason — never a traceback.
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=str(exc),
            outcome=limits.OUTCOME_ERROR,
        )
    except Exception:
        # No stack trace, no driver detail, no row reaches the client.
        logger.exception("MCP tool %s failed for connection %s", name, connection.id)
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=f"tool {name} failed",
            outcome=limits.OUTCOME_ERROR,
        )

    if isinstance(payload, dict) and payload.get("status") == "error":
        reason = payload.get("error") or f"tool {name} failed"
        return _deny_tool(
            session,
            rpc_id,
            connection,
            name,
            project_id,
            reason=str(reason),
            outcome=limits.OUTCOME_ERROR,
        )

    # S20: the byte budget bounds the result, and the payload says when it was cut.
    capped, truncated = limits.cap_payload(payload if isinstance(payload, dict) else {})
    limits.audit_tool_call(
        session,
        connection=connection,
        tool=name,
        outcome=limits.OUTCOME_OK,
        project_id=project_id,
        result_bytes=limits.payload_bytes(capped),
        truncated=truncated,
    )
    return _rpc_result(rpc_id, _tool_success(capped))


def _deny_tool(
    session: Session,
    rpc_id,
    connection,
    name: str,
    project_id: int | None,
    *,
    reason: str,
    outcome: str = limits.OUTCOME_DENIED,
    limit: int | None = None,
) -> JSONResponse:
    """Refuse one `tools/call` with the shared layer's reason, and audit that refusal (S19)."""
    limits.audit_tool_call(
        session,
        connection=connection,
        tool=name,
        outcome=outcome,
        reason=reason,
        project_id=project_id,
        limit=limit,
    )
    return _rpc_result(rpc_id, _tool_failure(reason))
