"""Operational limits and audit identity for the MCP surface (lumat-mcp S19, S20).

Two subjects, one module, because both answer the same question — *who did what, and how
much of it may they do* — and the answer has to hold for a surface that executes tools with
no chat thread behind it.

**Audit identity (S19).** `record_audit` stores `actor` as free text and `AuditLog` has no
`user_id` column, so the *shape* of that string is the contract:

* a resolved connection is `mcp:user:{user_id}:conn:{connection_id}` — the stable internal
  connection id, because two connections of the same OAuth client are two different rows and
  the client's display name is metadata, never identity;
* a request without a usable credential is `mcp:unauthenticated`, with the reason and never
  a user it could not prove. An unauthenticated caller is bounded and audited before
  anything is parsed, so no user identity can be attached to it by accident.

`after` carries the tool, the outcome, the rejection reason, the `project_id` and the client
name — plus sizes and counts. It never carries a credential, an authorization code, a refresh
token, an authorization header, a PKCE verifier or a tool result.

**Quotas (S20).** 60 tool calls per rolling minute per connection, counted in PostgreSQL:
the in-process limiter the webhook uses resets on restart and is per worker, which is what
S20 forbids. The check and the counted row are serialized per bucket with a transaction-scoped
advisory lock, so two workers cannot both spend the sixtieth slot.

`limit` above the per-tool ceiling is **refused** (`limit_violation`), never clamped: a clamped
page is a silently different answer, and the refusal names both numbers so the client learns
the ceiling. A tool result is capped by a byte budget that says so in the payload, and the
request body has its own bound. The caller must still be able to tell a partial answer from a
complete one — that is why truncation is a field, not a silently shorter list.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.chat.assistant.tools.registry import TOOL_REGISTRY
from app.models import McpRateEvent
from app.services.audit import record_audit

# ---------------------------------------------------------------------------
# S19 — audit identity
# ---------------------------------------------------------------------------

# The actor of a request that carried no usable credential. Not a user: an unauthenticated
# request has no identity, and inventing one would attribute a refusal to somebody.
UNAUTHENTICATED_ACTOR = "mcp:unauthenticated"

ACTION_TOOL_CALL = "mcp.tool.call"
ACTION_UNAUTHENTICATED = "mcp.request.unauthenticated"

ENTITY_TOOL = "mcp_tool"
ENTITY_REQUEST = "mcp_request"

OUTCOME_OK = "ok"
OUTCOME_DENIED = "denied"
OUTCOME_ERROR = "error"

# The two reasons an unauthenticated request is refused for. Recording which one keeps a
# forged credential distinguishable from an absent one without recording either.
MISSING_CREDENTIAL = "missing_credential"
INVALID_CREDENTIAL = "invalid_credential"

# S19: tools that bill a provider. `cost_allowed` is false for them, and they are outside the
# S11 catalog anyway, so the paid gate is a second door in front of a door that is already
# closed — which is the point: a future catalog change must not be able to enable a paid call
# quietly. `kb.retrieve` is absent on purpose: it parses a local ONNX embedding
# (`registry.py:1401`), so it bills nothing.
PAID_TOOLS = frozenset(
    {
        "chatbot.simulate",
        "chatbot.eval_regression",
        "web.search",
        "web.fetch",
    }
)


def actor_for_connection(connection) -> str:
    """The audit actor of a live connection: user plus the internal connection id (S19)."""
    return f"mcp:user:{connection.user_id}:conn:{connection.id}"


# ---------------------------------------------------------------------------
# S20 — quotas
# ---------------------------------------------------------------------------

TOOL_CALLS_PER_WINDOW = 60
UNAUTHENTICATED_REQUESTS_PER_WINDOW = 60
WINDOW = timedelta(minutes=1)

# Counted rows are garbage collected on the way through. One hour is far longer than the
# window (so the arithmetic never sees a hole) and short enough that an IP bucket belonging
# to a caller who never comes back does not stay in the table forever.
RETENTION = timedelta(hours=1)


def connection_bucket(connection) -> str:
    """The quota bucket of a connection: its own row, never its user or its client."""
    return f"connection:{connection.id}"


def ip_bucket(host: str | None) -> str:
    """The quota bucket of a caller with no credential: its address, and nothing else."""
    return f"ip:{host or 'unknown'}"


@dataclass(frozen=True)
class Quota:
    """One decision of a rolling window: allowed or not, and how long until it frees up."""

    allowed: bool
    used: int
    limit: int
    retry_after: int


def allow(
    session: Session,
    *,
    bucket: str,
    limit: int,
    window: timedelta = WINDOW,
    connection_id: int | None = None,
    now: datetime | None = None,
) -> Quota:
    """Count one request in `bucket`, or refuse because the rolling window is full.

    The count is a query over rows, so it is shared by every worker and survives a restart.
    The advisory lock is transaction-scoped and keyed on the bucket: it serializes the
    read-then-insert across processes, and the caller's commit releases it. `retry_after` is
    the whole seconds until the oldest counted request leaves the window, never zero — a
    `Retry-After: 0` would invite the client to retry immediately into the same refusal.
    """
    moment = now or datetime.now(timezone.utc)
    cutoff = moment - window
    # A caller must not wait forever for the bucket. On 2026-12-14 a session that was abandoned
    # mid-transaction kept this lock for minutes (it stayed `idle in transaction`), every later
    # MCP request stacked behind it, the thread pool drained and the whole API — panel included —
    # answered 504. Bounding the wait turns "the surface stops" into "this request is refused".
    session.execute(text("SET LOCAL lock_timeout = '3s'"))
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:bucket))"), {"bucket": bucket}
    )
    # Retention sweep, not correctness: rows older than the window can never be counted, and
    # one statement keeps the table proportional to one hour of traffic instead of all of it.
    session.execute(delete(McpRateEvent).where(McpRateEvent.occurred_at <= moment - RETENTION))
    in_window = (
        McpRateEvent.bucket == bucket,
        McpRateEvent.occurred_at > cutoff,
    )
    used = session.scalar(
        select(func.count()).select_from(McpRateEvent).where(*in_window)
    ) or 0
    if used >= limit:
        oldest = session.scalar(select(func.min(McpRateEvent.occurred_at)).where(*in_window))
        if oldest is None:
            # No row can be attributed, so the window cannot be described: refuse for one
            # second rather than claiming the call may proceed.
            retry_after = 1
        else:
            retry_after = max(1, math.ceil((oldest + window - moment).total_seconds()))
        return Quota(allowed=False, used=used, limit=limit, retry_after=retry_after)
    session.add(McpRateEvent(bucket=bucket, connection_id=connection_id, occurred_at=moment))
    session.flush()
    return Quota(allowed=True, used=used + 1, limit=limit, retry_after=0)


def allow_tool_call(
    session: Session, connection, *, now: datetime | None = None
) -> Quota:
    """Spend one of the connection's 60 tool calls per rolling minute (S20)."""
    return allow(
        session,
        bucket=connection_bucket(connection),
        limit=TOOL_CALLS_PER_WINDOW,
        connection_id=connection.id,
        now=now,
    )


def allow_unauthenticated_request(
    session: Session, host: str | None, *, now: datetime | None = None
) -> Quota:
    """Spend one request of the caller's address bucket, for a request with no credential.

    Its own bucket and its own window on purpose: a caller we could not authenticate must not
    be able to spend a connection's quota, or to borrow one (S19).
    """
    return allow(
        session,
        bucket=ip_bucket(host),
        limit=UNAUTHENTICATED_REQUESTS_PER_WINDOW,
        now=now,
    )


# ---------------------------------------------------------------------------
# S19 — paid tools
# ---------------------------------------------------------------------------


def cost_allowed_for(name: str) -> bool:
    """`cost_allowed` for one tool name: false for every paid provider tool (S19)."""
    return name not in PAID_TOOLS


# ---------------------------------------------------------------------------
# S20 — size limits
# ---------------------------------------------------------------------------

# The MCP surface never asks a tool for a larger page than this, whatever the tool's own
# schema would accept. The per-tool value is the smaller of this and the tool's declared max.
MAX_TOOL_LIMIT = 20

# A tool result's byte budget. `conversations.transcript` and `customers.list` can both grow
# past this, and the caller is told rather than handed a silently shorter page.
MAX_RESULT_BYTES = 32 * 1024

# The request body bound: a JSON-RPC envelope with tool arguments is small, and nginx's
# client_max_body_size is a per-route policy this surface cannot rely on.
MAX_REQUEST_BYTES = 64 * 1024


def _declared_limit_maximum(schema: object) -> int | None:
    """The largest `limit` a tool's own schema accepts, if it declares one.

    Read from the schema instead of a second table of numbers: a tool whose page size is 5 is
    clamped at 5, and a `RootModel` union (`memory.read|search`) is searched through its
    alternatives.
    """
    if not isinstance(schema, dict):
        return None
    found: list[int] = []
    properties = schema.get("properties")
    if isinstance(properties, dict):
        limit = properties.get("limit")
        if isinstance(limit, dict) and isinstance(limit.get("maximum"), int):
            found.append(limit["maximum"])
    for key in ("oneOf", "anyOf"):
        for alternative in schema.get(key) or []:
            nested = _declared_limit_maximum(alternative)
            if nested is not None:
                found.append(nested)
    return min(found) if found else None


def limit_ceiling(name: str) -> int:
    """The ceiling this surface applies to `name`'s `limit` argument (S20)."""
    declared = _declared_limit_maximum(TOOL_REGISTRY[name].schema())
    return MAX_TOOL_LIMIT if declared is None else min(declared, MAX_TOOL_LIMIT)


def limit_violation(name: str, arguments: object) -> str | None:
    """The refusal reason when `limit` is above this surface's ceiling, else `None`.

    Refused rather than clamped, and refused *here* rather than left to the tool's own schema:
    the two numbers do not have to agree, so a tool that accepts a thousand rows must still
    hear this surface's ceiling by name instead of returning an error that names a schema
    bound nobody published. A `limit` the caller never sent is never invented either — the
    shared schemas forbid unexpected arguments, so adding one would be a second bug.
    """
    if not isinstance(arguments, dict):
        return None
    requested = arguments.get("limit")
    if isinstance(requested, bool) or not isinstance(requested, int):
        return None
    ceiling = limit_ceiling(name)
    if requested <= ceiling:
        return None
    return (
        f"invalid arguments for {name}: limit {requested} exceeds the MCP ceiling of "
        f"{ceiling} rows"
    )


def render_payload(payload: object) -> str:
    """The one rendering of a tool result: the byte budget and the wire share it."""
    return json.dumps(payload, ensure_ascii=False, default=str)


def payload_bytes(payload: object) -> int:
    return len(render_payload(payload).encode())


def _marked(payload: dict, rows: list, marker: dict, available: int) -> dict:
    return {
        **payload,
        "result": rows,
        **marker,
        "available": available,
        "returned": len(rows),
    }


def _truncation_only(payload: dict, marker: dict) -> dict:
    """The oversized result cannot be sent in any part: send the marker and nothing else."""
    trimmed = {key: value for key, value in payload.items() if key != "result"}
    trimmed.update(marker)
    trimmed["result"] = None
    trimmed["returned"] = 0
    trimmed["note"] = (
        "The complete result exceeds the MCP response budget, and no part of it fits."
    )
    return trimmed


def _marked_dict(payload: dict, result: dict, marker: dict, returned: int, available: int) -> dict:
    """Top-level marker for a dict result, matching the list path's marker keys."""
    return {
        **payload,
        "result": result,
        **marker,
        "available": available,
        "returned": returned,
    }


def _cap_rows_dict(
    payload: dict, result: dict, marker: dict, max_bytes: int
) -> tuple[dict, bool]:
    """Trim complete nested rows from the end of a `{fields, rows, ...}` result.

    This is an explicit shape contract, not a recursive truncator: the row list is the only
    variable-size collection, and every sibling (`timezone`, `fields`, `has_more`, ...) is
    carried unchanged. When rows are dropped, a boolean `has_more` stays truthful by becoming
    true; a zero-row fit still returns the dict shape so the caller can tell it apart from an
    untruncated empty result through the top-level marker.
    """
    rows = result["rows"]
    available = len(rows)
    kept: list = []
    for row in rows:
        kept.append(row)
        candidate = {**result, "rows": kept}
        if len(kept) < available and isinstance(result.get("has_more"), bool):
            candidate["has_more"] = True
        if payload_bytes(_marked_dict(payload, candidate, marker, len(kept), available)) > max_bytes:
            kept.pop()
            break
    dropped = len(kept) < available
    trimmed_result = {**result, "rows": kept}
    if dropped and isinstance(result.get("has_more"), bool):
        trimmed_result["has_more"] = True
    trimmed = _marked_dict(payload, trimmed_result, marker, len(kept), available)
    if payload_bytes(trimmed) > max_bytes:
        return _truncation_only(payload, marker), True
    return trimmed, True


def _cap_operational_history(
    payload: dict, result: dict, marker: dict, max_bytes: int
) -> tuple[dict, bool]:
    """Trim `{cases, appointments, has_more}` deterministically to fit the budget.

    Explicit shape handling for `customers.operational_history`. Rows are dropped from the
    end in a documented order: appointments first, then cases. Each section's `has_more`
    stays truthful: true when its original value was true or any of its rows were dropped.
    `returned` and `available` count rows across both sections.
    """
    cases = result["cases"]
    appointments = result["appointments"]
    available = len(cases) + len(appointments)
    kept_cases = list(cases)
    kept_appointments = list(appointments)

    def build() -> dict:
        trimmed_result = {
            **result,
            "cases": kept_cases,
            "appointments": kept_appointments,
        }
        has_more = result.get("has_more")
        if isinstance(has_more, dict):
            updated = dict(has_more)
            if len(kept_cases) < len(cases):
                updated["cases"] = True
            if len(kept_appointments) < len(appointments):
                updated["appointments"] = True
            trimmed_result["has_more"] = updated
        returned = len(kept_cases) + len(kept_appointments)
        return _marked_dict(payload, trimmed_result, marker, returned, available)

    while True:
        trimmed = build()
        if payload_bytes(trimmed) <= max_bytes:
            return trimmed, True
        if kept_appointments:
            kept_appointments.pop()
        elif kept_cases:
            kept_cases.pop()
        else:
            return _truncation_only(payload, marker), True


def cap_payload(payload: dict, *, max_bytes: int = MAX_RESULT_BYTES) -> tuple[dict, bool]:
    """Bound a tool result to `max_bytes`, advertising the cut inside the payload (S20).

    The marker travels in the payload rather than in the protocol envelope because the client
    parses the payload: `truncated`, `byte_limit`, `original_bytes`, `returned` and
    `available` together say "this is a page, not the whole answer". A row larger than the
    whole budget is replaced by the marker alone — a half row is not a result.

    List results have always been trimmed row by row. Dict results only get explicit,
    shape-aware handling for the known nested-row shapes (`{fields, rows, ...}` and
    operational history `{cases, appointments, has_more}`); any other dict keeps the safe
    truncation-only fallback instead of a generic recursive truncator guessing semantics.
    """
    size = payload_bytes(payload)
    if size <= max_bytes:
        return payload, False
    marker = {"truncated": True, "byte_limit": max_bytes, "original_bytes": size}
    rows = payload.get("result")
    if isinstance(rows, list):
        kept: list = []
        for row in rows:
            candidate = _marked(payload, kept + [row], marker, len(rows))
            if payload_bytes(candidate) > max_bytes:
                break
            kept.append(row)
        trimmed = _marked(payload, kept, marker, len(rows))
        if not kept or payload_bytes(trimmed) > max_bytes:
            return _truncation_only(payload, marker), True
        return trimmed, True
    if isinstance(rows, dict):
        if isinstance(rows.get("rows"), list) and isinstance(rows.get("fields"), list):
            return _cap_rows_dict(payload, rows, marker, max_bytes)
        if (
            isinstance(rows.get("cases"), list)
            and isinstance(rows.get("appointments"), list)
            and isinstance(rows.get("has_more"), dict)
        ):
            return _cap_operational_history(payload, rows, marker, max_bytes)
    return _truncation_only(payload, marker), True


# ---------------------------------------------------------------------------
# S19 — audit rows
# ---------------------------------------------------------------------------


def audit_tool_call(
    session: Session,
    *,
    connection,
    tool: str,
    outcome: str,
    reason: str | None = None,
    project_id: int | None = None,
    result_bytes: int | None = None,
    truncated: bool | None = None,
    limit: int | None = None,
    quota_limit: int | None = None,
    retry_after: int | None = None,
) -> None:
    """Record one `tools/call` outcome for a resolved connection (S19).

    The actor is the connection, the `after` snapshot is metadata only: the tool, the
    outcome, the reason, the project, the client's display name, and sizes or counts. No
    argument, no result, no credential — an audit row is read by operators, and it must never
    become a second copy of the data it describes.
    """
    after: dict = {
        "tool": tool,
        "outcome": outcome,
        "reason": reason,
        "project_id": project_id,
        "client_name": getattr(connection, "client_name", None),
    }
    if result_bytes is not None:
        after["bytes"] = result_bytes
    if truncated is not None:
        after["truncated"] = truncated
    if limit is not None:
        after["limit"] = limit
    if quota_limit is not None:
        after["quota_limit"] = quota_limit
        after["quota_window_seconds"] = int(WINDOW.total_seconds())
    if retry_after is not None:
        after["retry_after"] = retry_after
    record_audit(
        session,
        actor=actor_for_connection(connection),
        action=ACTION_TOOL_CALL,
        entity=ENTITY_TOOL,
        entity_id=tool,
        after=after,
    )


def audit_unauthenticated(session: Session, *, reason: str) -> None:
    """Record a request refused for its credential, without inventing a user (S19)."""
    record_audit(
        session,
        actor=UNAUTHENTICATED_ACTOR,
        action=ACTION_UNAUTHENTICATED,
        entity=ENTITY_REQUEST,
        after={"outcome": OUTCOME_DENIED, "reason": reason},
    )
