"""Exact-plan approval helpers for the assistant boundary."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable


class ToolValidationError(ValueError):
    """The tool name, arguments, approval or actor authorization was unsafe."""

    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


class ApprovalDecisionError(ValueError):
    """The owner's project decision is missing or is not one this approval offers."""


class ApprovalStaleError(ValueError):
    """The approval's trusted execution context no longer matches the current state."""


class ActorAuthorizationRevoked(ToolValidationError):
    """The actor's authorization changed after a run/approval started (F3 U6, D-2).

    Raised at every sensitive boundary (run start, tool dispatch, approval
    consumption, delivery) when the actor is no longer active or its role no
    longer matches the authorization the run was started with.
    """


EXECUTION_CONTEXT_VERSION = 1
# Foundation hook for later slices: a provider captures domain preconditions, effects, and the
# technical recipient from server state. No existing tool registers one in this slice.
EXECUTION_CONTEXT_PROVIDERS: dict[str, Callable] = {}


def new_operation_id() -> str:
    return secrets.token_hex(16)


def approval_operation_id(approval: dict) -> str:
    operation_id = approval.get("operation_id") if isinstance(approval, dict) else None
    if isinstance(operation_id, str) and operation_id:
        return operation_id
    token_sha256 = approval.get("token_sha256") if isinstance(approval, dict) else None
    if isinstance(token_sha256, str) and token_sha256:
        return "legacy-" + token_sha256[:40]
    return ""


def _role_value(role):
    return getattr(role, "value", role) if role is not None else None


def revalidate_actor_authorization(session, actor, *, expected_role=None, for_update=False):
    """Re-read the actor from current committed state and refuse if authorization changed.

    ``for_update=True`` serializes the transaction with a concurrent deactivation or
    role change through a transaction-scoped advisory lock keyed on the actor id
    (R4-001: never a User row lock, which would invert the documented
    Case -> User row-lock order and deadlock with assignment). A fake actor/session
    used by DB-free unit tests (no ``active`` attribute, not a real SQLAlchemy
    session, or no integer id) keeps its in-memory shape, while any real ``User`` row
    is always re-read with ``populate_existing`` so a stale identity map cannot
    authorize an effect after revocation.
    """
    if actor is None:
        raise ActorAuthorizationRevoked("actor is not authorized")
    actor_id = getattr(actor, "id", None)
    from sqlalchemy.orm import Session as _OrmSession

    if (
        session is not None
        and isinstance(session, _OrmSession)
        and isinstance(actor_id, int)
        and not isinstance(actor_id, bool)
    ):
        from sqlalchemy import select
        from app.models import User

        if for_update:
            from app.services.users import lock_actor_authorization

            lock_actor_authorization(session, actor_id)
        fresh = session.scalar(
            select(User).where(User.id == actor_id).execution_options(populate_existing=True)
        )
        if fresh is None or fresh.active is not True:
            raise ActorAuthorizationRevoked("actor is not authorized")
        fresh_role = _role_value(fresh.role)
        if expected_role is not None and fresh_role != expected_role:
            raise ActorAuthorizationRevoked("actor authorization changed")
        return fresh
    if hasattr(actor, "active") and actor.active is not True:
        raise ActorAuthorizationRevoked("actor is not authorized")
    actor_role = _role_value(getattr(actor, "role", None))
    if expected_role is not None and actor_role is not None and actor_role != expected_role:
        raise ActorAuthorizationRevoked("actor authorization changed")
    return actor


def actor_binding(actor, role=None, *, actor_id=None, username=None) -> dict | None:
    """Normalize a User or actor dict into the identity stored in trusted context."""
    source_id = source_username = source_role = None
    if isinstance(actor, dict):
        source_id = actor.get("id")
        source_username = actor.get("username")
        source_role = actor.get("role")
    elif actor is not None:
        source_id = getattr(actor, "id", None)
        source_username = getattr(actor, "username", None)
        source_role = getattr(actor, "role", None)
    if actor_id is not None:
        source_id = actor_id
    if username is not None:
        source_username = username
    if role is not None:
        source_role = role
    source_role = _role_value(source_role)
    if source_id is None and not source_username:
        return None
    return {"id": source_id, "username": source_username, "role": source_role}


def definition_effects(definition) -> dict:
    if definition is None:
        return {}
    return {
        "read_only": bool(definition.read_only),
        "external_io": bool(definition.external_io),
        "approval_class": definition.approval.value,
    }


def _optional_tool_definition(tool):
    if not isinstance(tool, str) or not tool:
        return None
    from app.chat.assistant.tools.registry import get_tool

    try:
        return get_tool(tool)
    except Exception:
        return None


def execution_context_inputs(
    session, tool, arguments, *, actor=None, actor_role=None, scope=None
) -> dict:
    """Capture server-side inputs for the trusted approval execution context."""
    canonical = canonical_arguments(tool, arguments)
    provided: dict = {}
    provider = EXECUTION_CONTEXT_PROVIDERS.get(tool)
    if provider is not None and session is not None:
        provided = provider(session, canonical, actor=actor, scope=scope) or {}
    effects = definition_effects(_optional_tool_definition(tool))
    effects = {**effects, **(provided.get("effects") or {})}
    return {
        "actor": actor_binding(actor, actor_role),
        "scope": dict(scope or {}),
        "preconditions": provided.get("preconditions") or {},
        "effects": effects,
        "recipient": provided.get("recipient"),
    }


def build_execution_context(
    tool,
    arguments,
    *,
    operation_id=None,
    actor=None,
    scope=None,
    preconditions=None,
    effects=None,
    recipient=None,
) -> dict:
    return {
        "version": EXECUTION_CONTEXT_VERSION,
        "tool": tool,
        "arguments": canonical_arguments(tool, arguments),
        "operation_id": operation_id or new_operation_id(),
        "actor": actor_binding(actor) if actor is not None else None,
        "scope": dict(scope or {}),
        "preconditions": preconditions or {},
        "effects": effects or {},
        "recipient": recipient,
    }


def execution_context_digest(context: dict) -> str:
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def execution_context_mismatch(issued: dict, current: dict) -> str | None:
    """Return the first human reason the current context no longer matches the issued one."""
    if issued.get("tool") != current.get("tool"):
        return "tool differs from approved plan"
    if (issued.get("arguments") or {}) != (current.get("arguments") or {}):
        return "arguments differ from approved plan"
    if issued.get("actor") is not None and issued.get("actor") != current.get("actor"):
        return "actor differs from approved context"
    issued_scope = issued.get("scope") or {}
    current_scope = current.get("scope") or {}
    for key, value in issued_scope.items():
        if value is None:
            continue
        if current_scope.get(key) != value:
            return f"scope {key} differs from approved context"
    if (issued.get("preconditions") or {}) != (current.get("preconditions") or {}):
        return "preconditions are no longer satisfied"
    issued_recipient = issued.get("recipient")
    current_recipient = current.get("recipient")
    if issued_recipient is not None or current_recipient is not None:
        if issued_recipient != current_recipient:
            return "recipient differs from approved context"
    return None


def arguments_digest(tool: str | None, arguments: dict, *, order: int | None = None, task_id: str | None = None) -> str:
    payload = {"tool": tool, "arguments": arguments}
    if order is not None or task_id is not None:
        payload = {"order": order, "task_id": task_id, **payload}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _bound_tool_arguments(plan: dict) -> tuple[str | None, dict]:
    return plan.get("tool"), plan.get("arguments") or {}


def canonical_arguments(tool: str | None, arguments: object) -> dict:
    """The exact argument dict the tool handler receives, or refuse the tool.

    Approval issuance and comparison both go through this one function, which validates
    the arguments with the tool's own `args_model` and dumps the parsed model. The digest
    therefore covers the form the handler is actually given -- materialized defaults and
    modeled coercions included -- instead of the planner's raw representation. A tool
    whose name or arguments cannot be validated raises `ToolValidationError`, so it can
    never obtain an approval at all.
    """
    from app.chat.assistant.tools.registry import ToolValidationError, get_tool

    if tool is None:
        # The legacy compatibility pause names no tool, so there is no handler arguments
        # shape to validate; nothing can execute from it.
        return {}
    if not isinstance(tool, str) or not tool:
        raise ToolValidationError(f"unknown assistant tool: {tool}")
    definition = get_tool(tool)
    try:
        parsed = definition.args_model.model_validate(arguments if arguments is not None else {})
    except Exception as exc:
        raise ToolValidationError(f"invalid arguments for {tool}") from exc
    return parsed.model_dump()


def _canonical_plan(plan: dict) -> dict | None:
    """Return the plan with its arguments in canonical form, or None when invalid."""
    try:
        arguments = canonical_arguments(plan.get("tool"), plan.get("arguments") or {})
    except Exception:
        return None
    return {**plan, "arguments": arguments}


def canonical_project_payload(payload: dict) -> dict:
    """Select the exact project operation covered by an approval."""
    explicit = payload.get("project_payload")
    if isinstance(explicit, dict):
        if "arguments" not in explicit:
            return explicit
        operation = explicit.get("operation")
        tool = f"project.{operation}" if isinstance(operation, str) and operation else payload.get("tool")
        return {**explicit, "arguments": canonical_arguments(tool, explicit.get("arguments") or {})}
    tool = payload.get("tool") or ""
    return {
        "operation": tool.removeprefix("project.") if tool.startswith("project.") else tool,
        "arguments": canonical_arguments(tool, payload.get("arguments") or {}),
    }


def canonical_project_digest(payload: dict) -> str:
    encoded = json.dumps(
        canonical_project_payload(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _offered_candidates(candidates) -> list[dict]:
    offered: list[dict] = []
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        slug = candidate.get("slug")
        if not isinstance(slug, str) or not slug:
            continue
        offered.append({
            "slug": slug,
            "name": str(candidate.get("name") or slug),
            "similarity": float(candidate.get("similarity") or 0.0),
        })
    return offered


def project_decision_envelope(tool: str | None, candidates=None) -> dict | None:
    """Describe the explicit decision a project approval needs, or None when it needs none.

    Only the two tools whose execution reads `decision` publish an envelope: nobody may be asked to
    answer a question the boundary will not look at. The candidates are the ones the server itself
    returned for this plan, so the client can echo a choice but never introduce one.

    `project.create` asks twice by design. Before the tool runs there is no conflict to inspect, so
    the first envelope offers only the consent to proceed (`create_distinct`); the service raises the
    informed gate when it actually finds a project with the same purpose, and that second envelope
    offers the candidate it found. Reusing a candidate or creating a deliberate duplicate
    (`create_anyway`) is therefore only answerable after the owner has seen what conflicts.
    """
    name = tool or ""
    if name not in {"project.find", "project.create"}:
        return None
    offered = _offered_candidates(candidates)
    if name == "project.find":
        # Without a candidate there is nothing to select, and an unanswerable approval is a trap.
        if not offered:
            return None
        return {"operation": "find", "options": ["selected_slug"], "candidates": offered}
    options = ["selected_slug", "create_anyway"] if offered else ["create_distinct"]
    return {"operation": "create", "options": options, "candidates": offered}


def validate_project_decision(envelope: dict | None, decision: object) -> dict:
    """Bind the owner's decision to the options this exact approval published.

    Returns the canonical decision the boundary accepts. Raises `ApprovalDecisionError` instead of
    guessing: an approval whose question went unanswered must not be consumed.
    """
    if not isinstance(envelope, dict):
        return {}
    options = [option for option in envelope.get("options") or [] if isinstance(option, str)]
    offered = {candidate["slug"] for candidate in _offered_candidates(envelope.get("candidates"))}
    if not isinstance(decision, dict) or not decision:
        raise ApprovalDecisionError("project decision required")
    if set(decision) == {"selected_slug"}:
        selected = decision["selected_slug"]
        if "selected_slug" not in options:
            raise ApprovalDecisionError("project decision is not offered by this approval")
        if not isinstance(selected, str) or selected not in offered:
            raise ApprovalDecisionError("project decision names a project this approval did not offer")
        return {"selected_slug": selected}
    if set(decision) == {"create_anyway"}:
        if "create_anyway" not in options or decision["create_anyway"] is not True:
            raise ApprovalDecisionError("project decision is not offered by this approval")
        return {"create_anyway": True}
    if set(decision) == {"create_distinct"}:
        if "create_distinct" not in options or decision["create_distinct"] is not True:
            raise ApprovalDecisionError("project decision is not offered by this approval")
        return {"create_distinct": True}
    raise ApprovalDecisionError("project decision is not offered by this approval")


def approved_project_binding(approval: dict, decision: dict) -> dict:
    """Bind an answered decision into the project payload the execution will validate.

    The plan's own arguments are already covered by `arguments_sha256`; this adds the decision the
    boundary requires and returns the digest that proves it, so the write that runs is exactly the
    one the owner answered -- never a decision reconstructed at execution time.
    """
    payload = approval.get("project_payload") if isinstance(approval.get("project_payload"), dict) else {}
    bound = {
        "operation": payload.get("operation"),
        "arguments": payload.get("arguments") or {},
        "decision": decision,
    }
    return {"payload": bound, "sha256": canonical_project_digest({"project_payload": bound})}


def issue_approval(
    plan: dict, *, expires_at: datetime | None = None, candidates=None, context: dict | None = None
) -> dict:
    token = secrets.token_urlsafe(24)
    expiry = expires_at or (datetime.now(timezone.utc) + timedelta(minutes=15))
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    tool = plan.get("tool")
    # Validate once here and hash the validated model dump: the approval digest and the
    # arguments the execution path hands the handler are the same canonical bytes.
    arguments = canonical_arguments(tool, plan.get("arguments") or {})
    canonical_plan = {**plan, "arguments": arguments}
    operation_id = new_operation_id()
    if context is None:
        context_actor = None
        context_scope: dict = {}
        context_preconditions: dict = {}
        context_effects = definition_effects(_optional_tool_definition(tool))
        context_recipient = None
    else:
        context_actor = context.get("actor")
        context_scope = context.get("scope") or {}
        context_preconditions = context.get("preconditions") or {}
        context_effects = context.get("effects")
        if context_effects is None:
            context_effects = definition_effects(_optional_tool_definition(tool))
        context_recipient = context.get("recipient")
    execution_context = build_execution_context(
        tool,
        arguments,
        operation_id=operation_id,
        actor=context_actor,
        scope=context_scope,
        preconditions=context_preconditions,
        effects=context_effects,
        recipient=context_recipient,
    )
    approval = {
        "token": token,
        "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
        "tool": tool,
        "arguments": arguments,
        "arguments_sha256": arguments_digest(tool, arguments),
        "expires_at": expiry.isoformat(),
        "status": "pending",
        "operation_id": operation_id,
        "execution_context": execution_context,
        "context_sha256": execution_context_digest(execution_context),
    }
    if str(plan.get("tool", "")).startswith("project."):
        approval["project_payload"] = canonical_project_payload(canonical_plan)
        approval["project_sha256"] = canonical_project_digest(canonical_plan)
        envelope = project_decision_envelope(plan.get("tool"), candidates)
        if envelope is not None:
            # Outside `project_payload` on purpose: the decision is the answer to this envelope, not
            # part of the plan the owner sees approved, so it must not enter the plan's digest.
            approval["project_decision"] = envelope
    return approval


def validate_approval(plan: dict, approval: dict, token: str) -> bool:
    expected = hashlib.sha256(token.encode()).hexdigest()
    try:
        expires_at = datetime.fromisoformat(approval.get("expires_at", ""))
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    canonical_plan = _canonical_plan(plan)
    if canonical_plan is None:
        return False
    tool, arguments = _bound_tool_arguments(canonical_plan)
    valid = (
        approval.get("status") == "pending"
        and datetime.now(timezone.utc) < expires_at
        and secrets.compare_digest(approval.get("token_sha256", ""), expected)
    )
    valid = valid and secrets.compare_digest(
        approval.get("arguments_sha256", ""), arguments_digest(tool, arguments)
    )
    if str(plan.get("tool", "")).startswith("project."):
        try:
            project_sha256 = canonical_project_digest(canonical_plan)
        except Exception:
            return False
        valid = valid and secrets.compare_digest(approval.get("project_sha256", ""), project_sha256)
    context = approval.get("execution_context")
    context_sha256 = approval.get("context_sha256")
    if context is not None or context_sha256 is not None:
        if not isinstance(context, dict) or not isinstance(context_sha256, str):
            return False
        try:
            digest = execution_context_digest(context)
        except Exception:
            return False
        if not secrets.compare_digest(context_sha256, digest):
            return False
        if context.get("tool") != approval.get("tool"):
            return False
        if (context.get("arguments") or {}) != (approval.get("arguments") or {}):
            return False
        operation_id = context.get("operation_id")
        if not isinstance(operation_id, str) or not operation_id:
            return False
        if operation_id != approval_operation_id(approval):
            return False
    return valid


def is_consumed_approval_replay(approval: dict, token: str) -> bool:
    """True when `token` is the exact one already consumed for this approval.

    A duplicate POST after the approval executed must be answered idempotently; the
    token hash proves it is the same recorded approval and the caller checks the run.
    """
    if approval.get("status") != "consumed":
        return False
    expected = hashlib.sha256(token.encode()).hexdigest()
    return secrets.compare_digest(approval.get("token_sha256", ""), expected)


def consumed_approval_record(state: dict, run_id: str, token: str) -> dict | None:
    """Find the durable record of an approval this run already consumed.

    A completed or resumed run rewrites `assistant_state["approval"]` with the graph's
    result, so the spent token lives in its own state key instead. The record matches
    both the run and the exact token hash; anything else is never an idempotent replay.
    """
    expected = hashlib.sha256(token.encode()).hexdigest()
    records = state.get("consumed_approvals")
    if not isinstance(records, list):
        return None
    for record in records:
        if not isinstance(record, dict) or record.get("run_id") != run_id:
            continue
        token_sha256 = record.get("token_sha256")
        if isinstance(token_sha256, str) and secrets.compare_digest(token_sha256, expected):
            return record
    return None


def consume_approval(approval: dict, token: str) -> bool:
    """Consume an approval once after validating its token and exact payload."""
    plan = {"tool": approval.get("tool"), "arguments": approval.get("arguments", {})}
    if isinstance(approval.get("project_payload"), dict):
        plan["project_payload"] = approval["project_payload"]
    if not validate_approval(
        plan,
        approval,
        token,
    ):
        return False
    approval["status"] = "consumed"
    approval["consumed_at"] = datetime.now(timezone.utc).isoformat()
    return True


def _execution_project_payload(plan: dict, approval: dict) -> dict:
    """The project payload this execution covers.

    `execute_tool` builds the payload from the plan and then, for project tools, uses the approval's
    own bound payload. A caller holding only the plan -- the graph's pre-execution check -- must
    resolve the same digest, or an answered decision would look like a tampered plan. The decision
    can never be forged here: it lives inside the approval, which only `approve_plan` mutates, and
    the operation and arguments still have to match the plan's.
    """
    if isinstance(plan.get("project_payload"), dict):
        return plan
    bound = approval.get("project_payload")
    if not isinstance(bound, dict):
        return plan
    tool, arguments = _bound_tool_arguments(plan)
    if bound.get("operation") != str(tool or "").removeprefix("project.") or bound.get("arguments") != arguments:
        return plan
    return {"project_payload": bound}


def validate_execution(plan: dict, approval: dict, *, current_context: dict | None = None) -> bool:
    """Require a consumed approval matching the persisted plan and trusted context exactly."""
    canonical_plan = _canonical_plan(plan)
    if canonical_plan is None:
        return False
    tool, arguments = _bound_tool_arguments(canonical_plan)
    valid = approval.get("status") == "consumed" and _approval_is_unexpired(approval)
    valid = valid and secrets.compare_digest(
        approval.get("arguments_sha256", ""), arguments_digest(tool, arguments)
    )
    if str(tool or "").startswith("project."):
        try:
            project_sha256 = canonical_project_digest(
                _execution_project_payload(canonical_plan, approval)
            )
        except Exception:
            return False
        valid = valid and secrets.compare_digest(approval.get("project_sha256", ""), project_sha256)
    if not valid:
        return False
    context = approval.get("execution_context")
    context_sha256 = approval.get("context_sha256")
    if not isinstance(context, dict) or not isinstance(context_sha256, str):
        return False
    try:
        digest = execution_context_digest(context)
    except Exception:
        return False
    if not secrets.compare_digest(context_sha256, digest):
        return False
    if context.get("tool") != tool:
        return False
    if (context.get("arguments") or {}) != (arguments or {}):
        return False
    operation_id = context.get("operation_id")
    if not isinstance(operation_id, str) or not operation_id:
        return False
    if operation_id != approval_operation_id(approval):
        return False
    if current_context is not None:
        current = {
            "tool": tool,
            "arguments": arguments,
            "actor": current_context.get("actor"),
            "scope": current_context.get("scope") or {},
            "preconditions": current_context.get("preconditions") or {},
            "effects": current_context.get("effects") or {},
            "recipient": current_context.get("recipient"),
        }
        if execution_context_mismatch(context, current) is not None:
            return False
    return True


def _approval_is_unexpired(approval: dict) -> bool:
    try:
        expires_at = datetime.fromisoformat(approval.get("expires_at", ""))
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return datetime.now(timezone.utc) < expires_at
