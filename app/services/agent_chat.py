"""Persistence boundary for the panel assistant graph."""

from datetime import datetime, timezone
import asyncio
import json
import logging
import time
from typing import NamedTuple
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import release_transaction
from app.chat.assistant.graph import run_assistant
from app.chat.assistant.approval import (
    ActorAuthorizationRevoked,
    ApprovalDecisionError,
    ApprovalStaleError,
    approval_operation_id,
    approved_project_binding,
    build_execution_context,
    consumed_approval_record,
    execution_context_digest,
    execution_context_inputs,
    execution_context_mismatch,
    is_consumed_approval_replay,
    revalidate_actor_authorization,
    validate_approval,
    validate_project_decision,
)
from app.chat.assistant.evidence import make_evidence
from app.chat.assistant.nodes import execute
from app.chat.assistant.tools.registry import (
    BUSINESS_MEMORY_ROLES,
    ToolValidationError,
    is_tool_allowed_for_role,
)
from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.attachments import prepare_attachment_context
from app.chat.assistant.state import estimate_tokens, merge_assistant_state
from app.chat.assistant.recovery import claim_execution, recover_events
from app.config import get_settings
from app.models import AssistantAttachment, InternalChatMessage, InternalChatThread, User
from app.panel.api.routes.realtime import publish_sidebar_change, stage_sidebar_change
from app.services.audit import record_audit
from app.services.realtime import stage_event
from app.services.users import lock_actor_authorization
from app.services import tukulpan
from app.services import projects
from app.services import costs, llm

logger = logging.getLogger(__name__)


class HarnessLimits(NamedTuple):
    """Bounded harness limits, resolved from settings (single source of truth)."""

    injection_budget: int
    session_window: int
    compaction_threshold: int
    compaction_retention: int


def harness_limits() -> HarnessLimits:
    """Resolve the harness limits from settings.

    These were duplicated as module constants in `assistant.state` while the
    settings were never read, so the configuration did nothing. Settings are now
    the only source.
    """
    settings = get_settings()
    return HarnessLimits(
        injection_budget=settings.assistant_context_injection_budget,
        session_window=settings.assistant_session_window_tokens,
        compaction_threshold=settings.assistant_compaction_threshold_tokens,
        compaction_retention=settings.assistant_compaction_retention_tokens,
    )


TITLE_MAX_BYTES = 120
TITLE_TIMEOUT_SECONDS = 5.0
# A panel run is orphaned once its `live` state stops advancing. The SSE poller
# already gives up after 300s, so a run silent for twice that window cannot
# still be executing; failing it closed is what turns an eternal spinner into a
# retryable failure.
STALE_RUN_SECONDS = 600
# Recording a failed run needs a session of its own: the one the turn used is the
# one whose transaction the database just aborted, and writing through it again is
# what deadlocked in production and left the message `processing` forever. The
# local lock timeout keeps a retry from queueing behind the same blocker for the
# pool's whole checkout window, so failing fast is possible.
FAILED_RUN_RECOVERY_ATTEMPTS = 3
FAILED_RUN_RECOVERY_LOCK_TIMEOUT = "2s"
FAILED_RUN_REASON_LIMIT = 240


class _StopRequested(Exception):
    """Internal control flow for a persisted cooperative stop request."""


# Sidebar invalidations (T6, S2). The signal is derived from the tool results the run
# already persisted, never from a hook inside the agent nodes: the graph's writes are
# not committed until the run's own transaction commits, so the run is where the change
# is known to have happened.
_SIDEBAR_FILE_TOOLS = frozenset({"project_file.save", "project_file.update"})
_SIDEBAR_PROJECT_TOOLS = frozenset({"project.create", "project.rename", "project.archive", "project.merge"})


def sidebar_changes(tool_results: object, project_slug: str | None) -> list[tuple[str, str | None]]:
    """Sidebar invalidations a finished step list must announce (T6, S2).

    Only a completed write counts: an errored or paused step changed nothing it can
    announce. Project writes refresh the rail's project list; file writes carry the
    project whose worktree changed so only that tree refetches.
    """
    changes: list[tuple[str, str | None]] = []
    if not isinstance(tool_results, list):
        return changes
    for entry in tool_results:
        if not isinstance(entry, dict) or entry.get("status") != "completed":
            continue
        tool = entry.get("tool")
        if tool in _SIDEBAR_FILE_TOOLS:
            found: list[tuple[str, str | None]] = [("files", project_slug)]
        elif tool == "project.merge":
            arguments = entry.get("arguments")
            arguments = arguments if isinstance(arguments, dict) else {}
            found = [("projects", None)]
            for key in ("source", "target"):
                slug = arguments.get(key)
                if isinstance(slug, str) and slug:
                    found.append(("files", slug))
        elif tool in _SIDEBAR_PROJECT_TOOLS:
            found = [("projects", None)]
        else:
            continue
        for change in found:
            if change not in changes:
                changes.append(change)
    return changes


def _announce_sidebar_changes(changes: list[tuple[str, str | None]], recipient: int) -> None:
    for kind, slug in changes:
        publish_sidebar_change(kind, slug, recipient=recipient)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _public_approval_effects(approval: dict) -> dict:
    effects = None
    context = approval.get("execution_context")
    if isinstance(context, dict) and isinstance(context.get("effects"), dict):
        effects = context["effects"]
    elif isinstance(approval.get("effects"), dict):
        effects = approval["effects"]
    if not isinstance(effects, dict):
        return {}
    # Keep every existing public effect key (e.g. cases.update `fields` and the
    # `reopen` flag) plus the new-cycle keys; never filter tool-specific effects.
    return dict(effects)


def _public_approval(approval):
    if not isinstance(approval, dict):
        return approval
    return {**approval, "effects": _public_approval_effects(approval)}


def _public_event(event):
    if not isinstance(event, dict):
        return event
    if not isinstance(event.get("approval"), dict):
        return event
    return {**event, "approval": _public_approval(event["approval"])}


def _thread_project_authorization(session: Session, thread: InternalChatThread):
    proyecto = thread.proyecto
    return None if not proyecto or proyecto == "default" else projects.agent_context(
        session, proyecto, owner_id=thread.user_id
    )


def thread_dict(thread: InternalChatThread) -> dict:
    from app.panel.api.serializers import to_internal_chat_thread_dict

    data = to_internal_chat_thread_dict(thread)
    state = data.get("assistant_state")
    if isinstance(state, dict):
        state = dict(state)
        if isinstance(state.get("approval"), dict):
            state["approval"] = _public_approval(state["approval"])
        events = state.get("events")
        if isinstance(events, list):
            state["events"] = [_public_event(event) for event in events]
        data["assistant_state"] = state
    return data


def message_dict(message: InternalChatMessage) -> dict:
    from app.panel.api.serializers import to_internal_chat_message_dict

    data = to_internal_chat_message_dict(message)
    metadata = data.get("assistant_metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("approval"), dict):
        data["assistant_metadata"] = {
            **metadata,
            "approval": _public_approval(metadata["approval"]),
        }
    return data


def flush_panel_session(session, thread_id: int, *, source_message_ids: list[int], recap: str,
                        source_tokens: int, truncated: bool) -> dict:
    """Delegate the meaningful Tukulpan recap seam."""
    return assistant_nodes.flush_panel_session(
        session, thread_id, source_message_ids=source_message_ids, recap=recap,
        source_tokens=source_tokens, truncated=truncated,
    )


def compact_session(session, thread_id: int, messages: list) -> dict:
    """Flush and retain the newest bounded history when the session window fills.

    The trigger measures the thread's own window occupancy, computed from the
    DB-authoritative history. It must never be fed the injected context:
    `assemble_context` caps that at the injection budget, so a threshold of the
    same size could never be reached.
    """
    limits = harness_limits()
    retention = limits.compaction_retention
    retained = []
    used = 0
    for message in reversed(messages):
        cost = estimate_tokens(str(message.content))
        if used + cost > retention:
            continue
        retained.append(message)
        used += cost
    retained.reverse()
    truncated = len(retained) != len(messages)
    before_tokens = min(
        sum(estimate_tokens(str(message.content)) for message in messages),
        limits.session_window,
    )
    if before_tokens < limits.compaction_threshold:
        return {
            "window_tokens": limits.session_window,
            "threshold_tokens": limits.compaction_threshold,
            "before_tokens": before_tokens,
            "after_tokens": used,
            "flushed": False,
            "failed": False,
            "rotated": False,
            "retained_message_ids": [message.id for message in retained],
        }
    recap = "\n".join(f"{getattr(message, 'author', 'message')}: {message.content}" for message in retained)
    write = flush_panel_session(
        session, thread_id, source_message_ids=[message.id for message in retained],
        recap=recap, source_tokens=used, truncated=truncated,
    )
    written = bool(write.get("written"))
    if not written:
        return {
            "window_tokens": limits.session_window, "threshold_tokens": limits.compaction_threshold,
            "before_tokens": before_tokens, "after_tokens": used,
            "flushed": False, "rotated": False, "failed": True,
            "retained_message_ids": [message.id for message in retained], "write": write,
        }
    rotated_at = datetime.now(timezone.utc).isoformat()
    return {
        "window_tokens": limits.session_window,
        "threshold_tokens": limits.compaction_threshold,
        "before_tokens": before_tokens,
        "after_tokens": used,
        "flushed": True,
        "failed": False,
        "rotated": True,
        "retained_message_ids": [message.id for message in retained],
        "rotation": {
            "thread_id": thread_id,
            "retention_tokens": retention,
            "rotated_at": rotated_at,
        },
        "write": write,
    }


def assemble_context(session, thread_id: int, *, messages=None, attachments=None, budget: int | None = None) -> dict:
    """Build bounded panel context in stable source order.

    The default ceiling is the configured injection budget; callers may pass a
    smaller one for focused tests and bounded adapters.
    """
    if budget is None:
        budget = harness_limits().injection_budget
    if messages is None:
        messages = list(session.scalars(
            select(InternalChatMessage)
            .where(InternalChatMessage.thread_id == thread_id)
            .order_by(InternalChatMessage.created_at, InternalChatMessage.id)
        ))
    attachments = attachments or []
    items: list[dict] = []
    message_ids: list[int] = []
    attachment_ids: list[int] = []
    used = 0
    truncated = False

    messages = sorted(
        messages,
        key=lambda row: (
            getattr(row, "created_at", None).timestamp()
            if hasattr(getattr(row, "created_at", None), "timestamp")
            else 0,
            row.id,
        ),
    )
    retained_messages: list[dict] = []
    retained_ids: list[int] = []
    for message in reversed(messages):
        content = str(message.content)
        cost = estimate_tokens(content)
        if used + cost > budget:
            truncated = True
            continue
        retained_messages.append({"source": "history", "author": message.author, "content": content, "id": message.id})
        retained_ids.append(message.id)
        used += cost

    # Attachments come before the history. A file the operator just attached is the most specific thing
    # in the turn, and a long thread used to consume the whole injection budget first, dropping the
    # attachment silently: the planner then planned as if nothing had been attached.
    attachment_items: list[dict] = []
    for attachment in attachments:
        content = str(attachment.get("content", "") if isinstance(attachment, dict) else getattr(attachment, "content", ""))
        remaining = max(0, (budget - used) * 4)
        if not remaining:
            truncated = True
            continue
        encoded = content.encode("utf-8")
        attachment_truncated = len(encoded) > remaining
        if attachment_truncated:
            content = encoded[:remaining].decode("utf-8", errors="ignore")
            truncated = True
        if content:
            attachment_id = attachment.get("id") if isinstance(attachment, dict) else getattr(attachment, "id", None)
            filename = attachment.get("filename") if isinstance(attachment, dict) else getattr(attachment, "filename", None)
            # The planner reads this line, so it must say what it is looking at, not only that a file
            # exists: a document it believed complete was planned on as if it were.
            header = f'[adjunto id="{attachment_id}" filename="{filename or "adjunto"}" caracteres={len(content)}'
            header += " truncado]" if attachment_truncated else "]"
            attachment_items.append({"source": "attachment", "content": f"{header}\n{content}", "id": attachment_id})
            attachment_ids.append(attachment_id)
            used += estimate_tokens(content)
    items.extend(attachment_items)
    items.extend(reversed(retained_messages))
    message_ids.extend(reversed(retained_ids))

    return {
        "items": items,
        "meta": {
            "scope": "panel",
            "entity_id": f"thread:{thread_id}",
            "message_ids": message_ids,
            "attachment_ids": attachment_ids,
            "estimated_tokens": used,
            "truncated": truncated,
        },
    }


def create_thread(session: Session, user: User, *, proyecto: str = "default") -> InternalChatThread:
    if proyecto == "default":
        # S14 keeps this guard on purpose. `default` is the business-shared memory, not a
        # folder, and it stays that way now that every user owns a General folder: a
        # technician's General does not replace the business memory, so no role outside
        # BUSINESS_MEMORY_ROLES may bind a thread to it. It looks like dead code and is not.
        if user.role.value not in BUSINESS_MEMORY_ROLES:
            raise ValueError("role is not allowed to bind a thread to business-shared memory")
        bound_project = "default"
    else:
        # Reviving the owner's own General is part of binding a thread to it (S4), so a
        # conversation works without a prior listing. S14's `default` guard above stays as
        # it is, and an archived non-General project still refuses the thread.
        bound_project = projects.thread_context(session, proyecto, owner_id=user.id).slug
    thread = InternalChatThread(user_id=user.id, proyecto=bound_project)
    session.add(thread)
    session.flush()
    record_audit(session, actor=user.username, action="internal_chat.thread_created",
                 entity="internal_chat_thread", entity_id=str(thread.id),
                 after={"proyecto": bound_project})
    return thread


def _bounded_title(value: str) -> str:
    encoded = str(value or "").strip().encode("utf-8")[:TITLE_MAX_BYTES]
    return encoded.decode("utf-8", errors="ignore")


def _opening_message(session: Session, thread_id: int) -> InternalChatMessage | None:
    return session.scalar(
        select(InternalChatMessage)
        .where(InternalChatMessage.thread_id == thread_id, InternalChatMessage.author != "agent")
        .order_by(InternalChatMessage.created_at, InternalChatMessage.id)
    )


def _generate_thread_title(
    session: Session, thread: InternalChatThread, response_message: InternalChatMessage,
) -> None:
    """Set a one-time, bounded title without affecting the response path."""
    if thread.title is not None:
        return
    opening = _opening_message(session, thread.id)
    fallback = _bounded_title(opening.content if opening else "") or "Conversación con el asistente"
    try:
        _, mode = costs.internal_thread_cost_state(session, thread.id)
        if mode != "normal":
            thread.title = fallback
            return
        settings = llm.get_settings()
        provider = getattr(settings, "assistant_chat_provider", None)
        try:
            client = llm.openai_client(provider)
        except TypeError:
            client = llm.openai_client()
        release_transaction(session)
        completion = client.chat.completions.create(
            model=getattr(settings, "assistant_chat_model", llm.CHAT_MODEL),
            messages=[{
                "role": "user",
                "content": "Create a concise title for this opening assistant request. Return title text only.\n\n"
                           + (opening.content if opening else ""),
            }],
            temperature=0,
            max_tokens=24,
            timeout=TITLE_TIMEOUT_SECONDS,
        )
        choices = getattr(completion, "choices", [])
        message = getattr(choices[0], "message", None) if choices else None
        generated = _bounded_title(getattr(message, "content", "") if message else "")
        if not generated:
            thread.title = fallback
            return
        thread.title = generated
        usage = getattr(completion, "usage", None)
        costs.record_llm_cost(
            session,
            target=response_message,
            call_key=f"{response_message.assistant_metadata.get('run_id', '')}:title",
            model=getattr(settings, "assistant_chat_model", llm.CHAT_MODEL),
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            origin="assistant",
            purpose="title",
            provider=provider,
        )
    except Exception:
        thread.title = fallback


def create_run_message(
    session: Session,
    thread: InternalChatThread,
    user: User,
    content: str,
    attachment_ids: list[int] | None = None,
    *,
    sdb_requested: bool | None = None,
) -> InternalChatMessage:
    run_id = uuid4().hex
    message = InternalChatMessage(
        thread_id=thread.id,
        # A User loaded from the database carries the `UserRole` enum, but a
        # caller holding an unrefreshed in-session row (tests construct one)
        # still sees the raw string. Both shapes must land as the plain value.
        author=getattr(user.role, "value", user.role),
        content=content.strip(),
        status="processing",
        assistant_metadata={"run_id": run_id},
    )
    session.add(message)
    session.flush()
    thread.active_run_id = run_id
    thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
        "execution_status": "pending",
        "actor_role": _role_value(getattr(user, "role", None)),
        "live": {
            "run_id": run_id, "stage": "planning", "preview": "", "status": "running",
            "updated_at": _now_iso(),
        },
    })
    return message


def _authorize_thread_owner(session, thread):
    """Fail closed when the thread owner is missing or no longer authorized.

    Legacy/unit callers may pass thread doubles without a positive user_id; real
    InternalChatThread rows always carry one and are re-read from current state.
    """
    owner_id = getattr(thread, "user_id", None)
    if isinstance(owner_id, bool) or not isinstance(owner_id, int) or owner_id <= 0:
        return None
    getter = getattr(session, "get", None)
    if not callable(getter):
        return None
    owner = getter(User, owner_id)
    if owner is None:
        raise ActorAuthorizationRevoked("actor is not authorized")
    state = getattr(thread, "assistant_state", None) or {}
    expected_role = state.get("actor_role") if isinstance(state, dict) else None
    if not isinstance(expected_role, str) or not expected_role:
        expected_role = None
    return revalidate_actor_authorization(
        session, owner, expected_role=expected_role, for_update=False
    )


def publish_live(session_factory, thread_id: int, run_id: str, *, stage=None, preview=None, status=None) -> None:
    """Best-effort short transaction for progress visible to SSE clients."""
    session = session_factory()
    try:
        thread = session.get(
            InternalChatThread, thread_id, with_for_update={"nowait": True}
        )
        if thread is None:
            return
        state = dict(thread.assistant_state or {})
        live = dict(state.get("live") or {})
        if live.get("run_id") != run_id:
            return
        # A10: revalidate at the persistence/delivery boundary so a revocation
        # between the caller's check and this transaction never stores preview.
        _authorize_thread_owner(session, thread)
        live["run_id"] = run_id
        live["updated_at"] = _now_iso()
        for key, value in (("stage", stage), ("preview", preview), ("status", status)):
            if value is not None:
                live[key] = value
        thread.assistant_state = {**state, "live": live}
        session.commit()
    except ActorAuthorizationRevoked:
        session.rollback()
        raise
    except OperationalError as exc:
        session.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) != "55P03":
            logger.exception("Unable to publish assistant live progress")
        # Progress is best-effort: a turn holding this row must not wait for it.
    except Exception:
        session.rollback()
        logger.exception("Unable to publish assistant live progress")
    finally:
        session.close()


def _role_value(role):
    return getattr(role, "value", role) if role is not None else None


def _approval_expected_role(approval: dict, thread: InternalChatThread, fallback=None):
    context = approval.get("execution_context") if isinstance(approval, dict) else None
    actor = context.get("actor") if isinstance(context, dict) else None
    role = actor.get("role") if isinstance(actor, dict) else None
    if isinstance(role, str) and role:
        return role
    state_role = (thread.assistant_state or {}).get("actor_role") if thread is not None else None
    if isinstance(state_role, str) and state_role:
        return state_role
    return fallback


def _run_agent_turn_session(
    session: Session, thread: InternalChatThread, user: User, message: InternalChatMessage,
    attachment_ids: list[int], sdb_requested: bool | None,
) -> list[tuple[str, str | None]]:
    run_id = message.assistant_metadata["run_id"]
    changes: list[tuple[str, str | None]] = []
    try:
        actor_role = _role_value(user.role)
        # The operator message records the role snapshot of the run; a role change
        # between scheduling and start must stop the run instead of inheriting new
        # or stale privileges (D-2).
        message_role = getattr(message, "author", None)
        expected_role = message_role if message_role in {"admin", "operador", "tecnico"} else actor_role
        user = revalidate_actor_authorization(
            session, user, expected_role=expected_role, for_update=False
        )
        project_authorization = _thread_project_authorization(session, thread)
        preview: list[str] = []
        token_count = 0
        last_flush = time.monotonic()

        def publish_token(token: str) -> None:
            nonlocal token_count, last_flush
            preview.append(token)
            token_count += 1
            now = time.monotonic()
            if token_count >= 40 or now - last_flush >= 0.25:
                revalidate_actor_authorization(
                    session, user, expected_role=expected_role, for_update=False
                )
                publish_live(_session_factory(), thread.id, run_id, preview="".join(preview))
                token_count = 0
                last_flush = now

        attachments = list(session.scalars(select(AssistantAttachment).where(AssistantAttachment.thread_id == thread.id, AssistantAttachment.id.in_(attachment_ids), AssistantAttachment.deleted_at.is_(None)))) if attachment_ids else []
        context_attachments = prepare_attachment_context(attachments) if attachments else []
        context = assemble_context(session, thread.id, attachments=context_attachments)
        compaction = compact_session(
            session, thread.id, list(session.scalars(
                select(InternalChatMessage)
                .where(InternalChatMessage.thread_id == thread.id)
                .order_by(InternalChatMessage.created_at, InternalChatMessage.id)
            ))
        )
        result = run_assistant(
            thread_id=thread.id,
            user_id=user.id,
            content=message.content,
            run_id=run_id,
            request_message_id=message.id,
            on_token=publish_token,
            session=session,
            actor=user.username,
            actor_role=user.role.value,
            sdb_requested=sdb_requested,
            attachments=attachments,
            context=context,
            compaction=compaction,
            project_authorization=project_authorization,
            on_stage=lambda stage: _publish_stage_or_stop(thread.id, run_id, stage),
        )
        # D-2: revalidate and serialize authorization immediately before delivering or
        # persisting the run's result. The actor lock is a transaction-scoped advisory
        # lock (never a User row lock): it serializes with deactivation/role change while
        # keeping the documented Customer -> Case -> User -> Appointment row order (R4-001).
        user = revalidate_actor_authorization(
            session, user, expected_role=expected_role, for_update=True
        )
        # Derived before this transaction commits; `run_agent_turn` announces them after
        # its commit lands, so the sidebar never refetches a state older than the write.
        changes = sidebar_changes(result.get("tool_results"), thread.proyecto)
        publish_live(_session_factory(), thread.id, run_id, preview="".join(preview))
        stop_state = session.execute(
            text("SELECT assistant_state -> 'stop_request' FROM internal_chat_threads WHERE id = :tid FOR UPDATE"),
            {"tid": thread.id},
        ).scalar()
        if isinstance(stop_state, dict) and stop_state.get("run_id") == run_id:
            raise _StopRequested
        thread.active_run_id = run_id
        thread.current_plan = result.get("plan")
        thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
            "stage": result.get("status", "completed"),
            "recoverable": True,
            "approval": result.get("approval"),
            "execution_status": "pending" if result.get("status") == "approval_pending" else "completed",
            "live": {"run_id": run_id, "preview": "".join(preview), "status": "approval_pending" if result.get("status") == "approval_pending" else "completed"},
            "events": _events_for(result, thread.id, run_id),
            "context_meta": context["meta"],
            "guardrails": result.get("guardrails", {}),
            "cost_mode": result.get("cost_mode", "normal"),
            "cost_directive": result.get("cost_directive", ""),
            "tool_results": result.get("tool_results") or [],
            "tool_steps": result.get("tool_steps", 0),
            "cap_reached": result.get("cap_reached", False),
            "execution_stall": result.get("execution_stall") or (result.get("guardrails") or {}).get("execution_stall"),
            "compaction": compaction,
            **({"verification": result["verification"]} if result.get("verification") else {}),
        })
        # The planner snapshot belongs to this turn. Merging it kept an earlier turn's failure
        # diagnostic and arguments alive in a later successful turn, because `plan_llm` omits
        # `failure` on success and `arguments` is a nested dict the merge recursed into.
        thread.assistant_state["planner"] = result.get("planner", {})
        message.assistant_metadata = {
            **(message.assistant_metadata or {}),
            "run_id": run_id, "approval": result.get("approval"),
            "attachment_ids": [row.id for row in attachments],
            "cost_mode": result.get("cost_mode", "normal"),
        }
        if result.get("status") == "approval_pending":
            message.status = "approval_pending"
        else:
            message.status = "processed"
            message.completed_at = datetime.now(timezone.utc)
            response_message = InternalChatMessage(
                thread_id=thread.id,
                author="agent",
                content=result.get("response") or "No pude generar una respuesta. Inténtalo nuevamente.",
                status="processed",
                completed_at=datetime.now(timezone.utc),
                assistant_metadata={"run_id": run_id},
            )
            session.add(response_message)
            session.flush()
            _generate_thread_title(session, thread, response_message)
            stage_event(
                session,
                type="message",
                conversation_id=thread.id,
                data=message_dict(response_message),
            )
    except ActorAuthorizationRevoked:
        # D-2: authorization changed mid-run. Stop without delivering a sensitive
        # result; already-confirmed effects and audit rows are left untouched.
        message.status = "failed"
        message.error = "El agente no pudo procesar este mensaje. Reinténtalo."
        message.completed_at = datetime.now(timezone.utc)
        message.assistant_metadata = {
            **(message.assistant_metadata or {}),
            "run_id": run_id,
            "authorization_revoked": True,
        }
        thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
            "stage": "failed",
            "execution_status": "failed",
            "live": {
                "run_id": run_id, "stage": "failed", "status": "failed",
                "preview": "", "reason": "authorization revoked", "updated_at": _now_iso(),
            },
            "recoverable": True,
            "events": [{
                "type": "error",
                "thread_id": thread.id,
                "run_id": run_id,
                "sequence": 0,
                "error": "authorization revoked",
                "evidence": [],
            }],
        })
        thread.active_run_id = run_id
        _record_run_failed_audit(session, thread.id, run_id, "authorization revoked")
    except _StopRequested:
        message.status = "cancelled"
        message.error = "This assistant run was cancelled by the user."
        message.completed_at = datetime.now(timezone.utc)
        message.assistant_metadata = {
            **(message.assistant_metadata or {}), "run_id": run_id,
            "cancellation": {"status": "cancelled", "requested_by": "owner"},
        }
        state = dict(thread.assistant_state or {})
        state.pop("stop_request", None)
        thread.assistant_state = merge_assistant_state(state, {
            "stage": "cancelled", "execution_status": "cancelled", "recoverable": True,
            "live": {"run_id": run_id, "stage": "cancelled", "status": "cancelled",
                     "updated_at": _now_iso()},
            "events": [*(state.get("events") or []), {
                "type": "status", "thread_id": thread.id, "run_id": run_id,
                "sequence": len(state.get("events") or []), "status": "cancelled",
            }],
        })
        thread.active_run_id = run_id
    except Exception as exc:
        # A turn whose database work died cannot record the failure it is here to record: the write
        # itself raises again and only the masked wrapper survives (production, 2026-11-28: the idle
        # guard killed the connection, so `run_failed` kept `PendingRollbackError` and nothing else).
        # Roll back only that case — a provider failure leaves the session healthy, and rolling it back
        # would discard the usage the turn already measured, which this message keeps because the
        # request failed (`test_stream_disconnect_keeps_known_usage_and_failed_request`). A raw
        # `execute()` error aborts the server transaction without marking the session, so the exception
        # type is what names it; `is_active` covers the failed-flush case.
        if isinstance(exc, SQLAlchemyError) or not getattr(session, "is_active", True):
            session.rollback()
        message.status = "failed"
        message.error = "El agente no pudo procesar este mensaje. Reinténtalo."
        message.completed_at = datetime.now(timezone.utc)
        message.assistant_metadata = {**(message.assistant_metadata or {}), "run_id": run_id}
        failure_reason = _failed_run_reason(exc, message.content)
        thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
            "stage": "failed",
            "execution_status": "failed",
            "live": {"run_id": run_id, "stage": "failed", "status": "failed",
                     "reason": failure_reason, "updated_at": _now_iso()},
            "recoverable": True,
            "events": [{
                "type": "error",
                "thread_id": thread.id,
                "run_id": run_id,
                "sequence": 0,
                "error": str(exc),
                "evidence": getattr(exc, "evidence", []),
            }],
        })
        thread.active_run_id = run_id
        _record_run_failed_audit(session, thread.id, run_id, failure_reason)
        logger.exception("Assistant run failed", exc_info=exc)
    record_audit(session, actor=user.username, action="internal_chat.message_sent",
                 entity="internal_chat_message", entity_id=str(message.id),
                 after={"status": message.status})
    session.flush()
    return changes


def _session_factory():
    from app.db import SessionLocal
    return SessionLocal


def _publish_stage_or_stop(thread_id: int, run_id: str, stage: str) -> None:
    publish_live(_session_factory(), thread_id, run_id, stage=stage)
    session = _session_factory()()
    try:
        thread = session.get(InternalChatThread, thread_id)
        if thread is not None:
            user = session.get(User, thread.user_id)
            state_role = (thread.assistant_state or {}).get("actor_role")
            if user is None or user.active is not True or (
                isinstance(state_role, str)
                and _role_value(user.role) != state_role
            ):
                raise ActorAuthorizationRevoked("actor is not authorized")
        stop = (thread.assistant_state or {}).get("stop_request") if thread else None
        if stop and stop.get("run_id") == run_id:
            raise _StopRequested
    finally:
        session.close()


def run_agent_turn(*, thread_id: int, run_id: str, user_id: int,
                   attachment_ids: list[int], sdb_requested: bool | None) -> None:
    """Background entry point; owns and closes its database session."""
    session = _session_factory()()
    try:
        thread = session.get(InternalChatThread, thread_id)
        user = session.get(User, user_id)
        message = session.scalar(select(InternalChatMessage).where(
            InternalChatMessage.thread_id == thread_id,
            InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
        ).order_by(InternalChatMessage.id.desc()))
        if thread is None or user is None or message is None:
            return
        # `_run_agent_turn_session` records `message_sent` itself, unconditionally
        # and with the final status — recording it again here duplicated the row.
        changes = _run_agent_turn_session(session, thread, user, message, attachment_ids, sdb_requested)
        operator_id = getattr(thread, "user_id", user.id)
        session.commit()
        _announce_sidebar_changes(changes, operator_id)
        try:
            publish_live(_session_factory(), thread_id, run_id,
                         status=(thread.assistant_state or {}).get("live", {}).get("status"),
                         preview=(thread.assistant_state or {}).get("live", {}).get("preview"))
        except ActorAuthorizationRevoked:
            # The run already committed its result before a later revocation;
            # preserve that fact and let the stream's own revalidation withhold it.
            pass
    except Exception as exc:
        session.rollback()
        logger.exception("Unable to complete background assistant run")
        failed_message = locals().get("message")
        _record_failed_run(
            thread_id, run_id, error=exc,
            operator_content=getattr(failed_message, "content", None),
        )
    finally:
        session.close()


def submit_message(
    session: Session, thread: InternalChatThread, user: User, content: str,
    attachment_ids: list[int] | None = None, *, sdb_requested: bool | None = None,
) -> InternalChatMessage:
    """Compatibility wrapper retaining the historical synchronous service API."""
    message = create_run_message(session, thread, user, content, attachment_ids, sdb_requested=sdb_requested)
    changes = _run_agent_turn_session(session, thread, user, message, attachment_ids or [], sdb_requested)
    # This wrapper leaves the commit to its caller: staging keeps the announcement behind
    # that commit, exactly like the other request-scoped writers.
    operator_id = thread.user_id
    for kind, slug in changes:
        stage_sidebar_change(session, kind, slug, recipient=operator_id)
    return message


def _events_for(result: dict, thread_id: int, run_id: str, sequence: int = 0) -> list[dict]:
    events = [
        {"type": "plan", "thread_id": thread_id, "run_id": run_id, "sequence": sequence, "plan": result.get("plan", {})},
        {"type": "approval", "thread_id": thread_id, "run_id": run_id, "sequence": sequence + 1, "approval": _public_approval(result.get("approval")), "status": result.get("status")},
    ]
    if result.get("status") != "approval_pending":
        events.extend(_execution_events(result, thread_id, run_id, sequence + len(events)))
    return events


def _step_evidence(entry: dict) -> dict:
    """Bounded activity record for one already-executed chain step."""
    status = entry.get("status", "completed")
    detail = "Tool execution completed" if status == "completed" else (
        entry.get("error") or entry.get("degraded_reason") or "Tool did not complete"
    )
    return make_evidence(tool=entry.get("tool"), status=status, detail=detail)


def _paused_step_events(result: dict, thread_id: int, run_id: str, sequence: int, *, reported: int) -> list[dict]:
    """Emit the steps a resumed approval executed before the chain paused again.

    A chain shares one run id, and the panel renders a run's activity from every
    `evidence` event it can see, so the steps the operator just approved must be visible
    before the next approval card. The graph replaces `evidence` per run instead of
    accumulating it, so the activity is derived from the accumulated `tool_results`, and
    only the steps this resume executed are emitted -- re-emitting an earlier pause's
    step would duplicate it in the activity block.
    """
    executed = list(result.get("tool_results") or [])[reported:]
    if not executed:
        return []
    events = [
        {
            "type": "tool",
            "thread_id": thread_id,
            "run_id": run_id,
            "sequence": sequence + index,
            "tool": entry.get("tool"),
            "status": entry.get("status", "completed"),
        }
        for index, entry in enumerate(executed)
    ]
    events.append({
        "type": "evidence",
        "thread_id": thread_id,
        "run_id": run_id,
        "sequence": sequence + len(events),
        "evidence": [_step_evidence(entry) for entry in executed],
    })
    return events


def _execution_events(
    result: dict, thread_id: int, run_id: str, sequence: int, *, reported: int = 0,
) -> list[dict]:
    tool_results = result.get("tool_results") or []
    if tool_results:
        tool_results = tool_results[reported:]
    else:
        tool_results = [result.get("tool_result") or {}]
    events = [
        {
            "type": "tool", "thread_id": thread_id, "run_id": run_id,
            "sequence": sequence + index, "tool": entry.get("tool"),
            "status": entry.get("status", result.get("status", "completed")),
        }
        for index, entry in enumerate(tool_results)
    ]
    sequence += len(events)
    events.extend([
        {"type": "evidence", "thread_id": thread_id, "run_id": run_id, "sequence": sequence, "evidence": result.get("evidence", [])},
        {"type": "status", "thread_id": thread_id, "run_id": run_id, "sequence": sequence + 1, "status": result.get("status", "completed")},
        {"type": "response", "thread_id": thread_id, "run_id": run_id, "sequence": sequence + 2, "content": result.get("response", "")},
    ])
    return events

_TERMINAL_RUN_STATUSES = {"completed", "failed", "approval_pending", "cancelled", "rejected"}


class _EventCursor:
    """Turns successive polls into a single de-duplicated view of one run.

    Persisted events are authoritative and emitted once each; the live stage and
    preview are emitted only when they change. Keeping this state in one place is
    what stops the sync and async polls from drifting apart.
    """

    def __init__(self) -> None:
        self._seen: set[tuple] = set()
        self._stage: object = object()
        self._preview: object = object()
        self.sequence = 0

    def feed(self, events: list[dict], live: dict, thread_id: int, run_id: str) -> tuple[list[dict], bool]:
        """Return the events to emit now and whether the run reached a terminal status."""
        fresh: list[dict] = []
        for event in events:
            identity = (event.get("run_id"), event.get("sequence"), event.get("type"), event.get("task_id"), event.get("tool"))
            if identity not in self._seen:
                self._seen.add(identity)
                fresh.append(event)
                self.sequence = max(self.sequence, int(event.get("sequence", 0)) + 1)
        if live.get("run_id") != run_id:
            return fresh, False
        if live.get("stage") != self._stage:
            self._stage = live.get("stage")
            fresh.append({"type": "status", "thread_id": thread_id, "run_id": run_id, "sequence": self.sequence, "status": self._stage})
            self.sequence += 1
        if live.get("preview") != self._preview:
            self._preview = live.get("preview")
            fresh.append({"type": "response", "thread_id": thread_id, "run_id": run_id, "sequence": self.sequence, "content": self._preview})
            self.sequence += 1
        return fresh, live.get("status") in _TERMINAL_RUN_STATUSES


def _poll_once(session_factory, thread_id: int, run_id: str) -> tuple[list[dict], dict] | None:
    """Read one snapshot in a short transaction; None when the thread is gone."""
    session = session_factory()
    try:
        thread = session.get(InternalChatThread, thread_id)
        if thread is None:
            return None
        try:
            _authorize_thread_owner(session, thread)
        except ActorAuthorizationRevoked:
            # A10: stop delivery once the owner is revoked/missing; any bytes
            # already sent over the network cannot be recalled.
            return None
        events = [_public_event(event) for event in recover_events(thread, run_id)]
        return events, dict((thread.assistant_state or {}).get("live") or {})
    finally:
        session.close()


def stream_events(session_factory, thread_id: int, run_id: str, *, timeout=300.0, interval=0.25):
    """Poll short transactions so persisted events and live progress are observable."""
    # Keep the pre-live service helper callable for older integrations; the SSE
    # endpoint uses `stream_events_async` instead (see `assistant-sse-resource-hold`).
    if not isinstance(thread_id, int):
        return recover_events(thread_id, run_id)
    if not run_id:
        return iter(())

    def poll():
        """Yield each event once while the run remains observable."""
        started = time.monotonic()
        cursor = _EventCursor()
        while time.monotonic() - started < timeout:
            snapshot = _poll_once(session_factory, thread_id, run_id)
            if snapshot is None:
                return
            fresh, done = cursor.feed(*snapshot, thread_id, run_id)
            yield from fresh
            if done:
                return
            time.sleep(interval)
        # Falling out of the loop means the deadline elapsed with the run still
        # unsettled: the stream is ending, the run is not. This transport-only
        # marker lets clients distinguish the deadline from a finished turn.
        yield {"type": "timeout", "thread_id": thread_id, "run_id": run_id}

    return poll()


async def stream_events_async(session_factory, thread_id: int, run_id: str, *, timeout=300.0, interval=0.25):
    """Poll without holding a worker thread while a stream waits.

    Only the database read hops to a thread; the wait between polls is an
    `asyncio.sleep` on the event loop. A sync generator here would be consumed
    through the process-wide AnyIO pool (40 workers), so an open stream would
    keep one of those workers busy for its whole 300 s life.
    """
    if not isinstance(thread_id, int):
        for event in recover_events(thread_id, run_id):
            yield event
        return
    if not run_id:
        return
    started = time.monotonic()
    cursor = _EventCursor()
    while time.monotonic() - started < timeout:
        snapshot = await asyncio.to_thread(_poll_once, session_factory, thread_id, run_id)
        if snapshot is None:
            return
        fresh, done = cursor.feed(*snapshot, thread_id, run_id)
        for event in fresh:
            yield event
        if done:
            return
        await asyncio.sleep(interval)
    # Falling out of the loop means the deadline elapsed with the run still
    # unsettled: the stream is ending, the run is not. This transport-only
    # marker lets clients distinguish the deadline from a finished turn.
    yield {"type": "timeout", "thread_id": thread_id, "run_id": run_id}


def _run_approved_plan(session: Session, thread: InternalChatThread, user: User, message: InternalChatMessage, run_id: str, plan: dict, actor_role: str) -> dict:
    """Execute an approved plan.

    A plan that names a tool re-enters the assistant graph, so the write executes in
    place and the turn continues through verification and narration (T1). A tool-less
    pre-planner approval keeps the original single-node execution.
    """
    approval = (thread.assistant_state or {}).get("approval")
    # Revalidate and serialize the actor before the approved plan executes; the lock is
    # the transaction-scoped advisory actor lock (R4-001: no User row lock ahead of the
    # handlers' Case/Conversation locks).
    user = revalidate_actor_authorization(
        session, user, expected_role=actor_role, for_update=True
    )
    if plan.get("tool"):
        result = run_assistant(
            thread_id=thread.id,
            user_id=user.id,
            content=message.content,
            run_id=run_id,
            request_message_id=message.id,
            # The responder narrates the executed write; this synchronous route has no live
            # stream to publish to, so its tokens are discarded rather than streamed.
            on_token=lambda _token: None,
            session=session,
            actor=user.username,
            actor_role=actor_role,
            project_authorization=_thread_project_authorization(session, thread),
            resume_plan=plan,
            resume_approval=approval,
            # The chain's accumulated evidence rides through the pause: the continuation
            # step plans from what the earlier steps already produced.
            resume_tool_results=(thread.assistant_state or {}).get("tool_results") or [],
            resume_tool_steps=(thread.assistant_state or {}).get("tool_steps") or 0,
        )
    else:
        result = execute({
            "thread_id": thread.id,
            "run_id": run_id,
            "content": message.content,
            "plan": plan,
            "approval": approval,
            "session": session,
            "actor": user.username,
            "actor_role": actor_role,
            "request_message_id": message.id,
        })
    # A3: an external-I/O write handler can commit mid-plan and release the
    # transaction (and its advisory actor lock). Revalidate fresh and re-acquire
    # the lock immediately after the plan returns, before the caller persists or
    # delivers any response; committed facts stay, sensitive output does not.
    revalidate_actor_authorization(
        session, user, expected_role=actor_role, for_update=True
    )
    return result


def _persist_resumed_result(thread: InternalChatThread, result: dict, run_id: str) -> str:
    """Persist what a resumed turn produced, including a second pause of a chain.

    A resumed turn can pause again on the next write, so it must persist exactly what
    `_run_agent_turn_session` persists for a fresh turn: the fresh approval, the plan that
    approval binds to, and the evidence accumulated so far. The approval is assigned after
    the merge on purpose -- merging a new token over a spent one would leave the spent
    token's fields on it.
    """
    status = result.get("status")
    paused = status == "approval_pending"
    thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
        "stage": status,
        "recoverable": True,
        "execution_status": "pending" if paused else status,
        "live": {"run_id": run_id, "status": "approval_pending" if paused else "completed"},
        "tool_results": result.get("tool_results") or [],
        "tool_steps": result.get("tool_steps", 0),
        "cap_reached": result.get("cap_reached", False),
        "execution_stall": result.get("execution_stall") or (result.get("guardrails") or {}).get("execution_stall"),
        "guardrails": result.get("guardrails", {}),
        "verification": result.get("verification"),
    })
    thread.assistant_state["approval"] = result.get("approval")
    thread.current_plan = result.get("plan") or thread.current_plan
    return status


def _park_chain_on_next_approval(
    session: Session, thread: InternalChatThread, message: InternalChatMessage, result: dict, run_id: str, *, reported: int = 0,
) -> InternalChatMessage:
    """Park a resumed turn that paused again on the next write of a chain.

    The graph returned at a safe boundary with a fresh approval and no reply, exactly as a
    first pause does: the operator message stays pending so the panel can offer that
    approval, and the plan/approval events keep the stream in step. Sequences continue from
    the events already persisted, because a chain shares one run id and a repeated
    sequence would be de-duplicated away. The steps this resume executed are emitted first,
    so the panel shows the write the operator just approved before it offers the next one.
    """
    message.status = "approval_pending"
    message.assistant_metadata = {**(message.assistant_metadata or {}), "approval": result.get("approval")}
    events = thread.assistant_state.get("events") or []
    step_events = _paused_step_events(result, thread.id, run_id, len(events), reported=reported)
    thread.assistant_state = {
        **thread.assistant_state,
        "events": [*events, *step_events, *_events_for(result, thread.id, run_id, len(events) + len(step_events))],
    }
    session.flush()
    return message


def _approval_request_message(session: Session, thread_id: int, run_id: str) -> InternalChatMessage | None:
    """The operator message that owns `run_id`, never the agent reply.

    An idempotent approval replay returns the same row the first call returned; once a
    run completed, the agent's reply shares its run id.
    """
    return session.scalar(
        select(InternalChatMessage).where(
            InternalChatMessage.thread_id == thread_id,
            InternalChatMessage.author != "agent",
            InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
        ).order_by(InternalChatMessage.id.desc())
    )


def _record_consumed_approval(thread: InternalChatThread, run_id: str, approval: dict, message_id: int) -> None:
    """Persist the spent approval under a key the resumed-result merge never overwrites."""
    state = thread.assistant_state or {}
    records = [record for record in (state.get("consumed_approvals") or []) if isinstance(record, dict)]
    token_sha256 = approval.get("token_sha256")
    if not any(record.get("run_id") == run_id and record.get("token_sha256") == token_sha256 for record in records):
        records.append({
            "run_id": run_id,
            "token_sha256": token_sha256,
            "operation_id": approval_operation_id(approval),
            "message_id": message_id,
            "consumed_at": _now_iso(),
        })
    thread.assistant_state = {**state, "consumed_approvals": records}


def _consumed_replay_message(
    session: Session, thread: InternalChatThread, run_id: str, token: str,
) -> tuple[InternalChatMessage | None, bool]:
    """Return the original message for an exact consumed replay, if this is one."""
    state = thread.assistant_state or {}
    if (state.get("approval") or {}).get("status") == "pending":
        # The thread is parked on a fresh pending decision: a spent token from an
        # earlier step of the same run must not answer it as a replay.
        return None, False
    record = consumed_approval_record(state, run_id, token)
    if record is not None:
        message_id = record.get("message_id")
        if isinstance(message_id, int):
            message = session.scalar(
                select(InternalChatMessage).where(
                    InternalChatMessage.id == message_id,
                    InternalChatMessage.thread_id == thread.id,
                    InternalChatMessage.author != "agent",
                    InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
                )
            )
            if message is not None:
                return message, True
        return _approval_request_message(session, thread.id, run_id), True
    if is_consumed_approval_replay(state.get("approval") or {}, token):
        return _approval_request_message(session, thread.id, run_id), True
    return None, False


def approve_plan(session: Session, thread: InternalChatThread, user: User, run_id: str, token: str, *, reject: bool = False, decision: dict | None = None) -> InternalChatMessage | None:
    """Atomically consume or reject the approval stored on the thread.

    A project approval that published a decision envelope is answered, not inferred: the owner's
    choice is validated against the options and candidates the server itself published, then bound
    into the approved payload together with the digest that proves it. The whole thing lands in the
    same UPDATE that flips the status, so an approval can never be consumed unanswered.
    """
    # A9 lock order: actor advisory lock -> User rows -> InternalChatThread rows.
    lock_actor_authorization(session, getattr(user, "id", None))
    plan = thread.current_plan or {}
    state = thread.assistant_state or {}
    approval = state.get("approval") or {}
    if state.get("stage") == "cancelled" or (state.get("live") or {}).get("status") == "cancelled":
        return None
    if thread.active_run_id != run_id:
        return None
    if not reject:
        replay_message, replayed = _consumed_replay_message(session, thread, run_id, token)
        if replayed:
            return replay_message
    if not validate_approval(plan, approval, token):
        return None
    if not reject:
        expected_role = _approval_expected_role(
            approval, thread, fallback=_role_value(getattr(user, "role", None))
        )
        try:
            user = revalidate_actor_authorization(
                session, user, expected_role=expected_role, for_update=True
            )
        except ActorAuthorizationRevoked as exc:
            raise ApprovalStaleError("actor authorization changed") from exc
        context_tool = approval.get("tool") or plan.get("tool")
        if context_tool and not is_tool_allowed_for_role(context_tool, expected_role):
            raise ApprovalStaleError("actor is no longer authorized for this tool")
    binding = None
    consumed_context = None
    consumed_context_sha256 = None
    if not reject:
        envelope = approval.get("project_decision")
        if decision is not None and not isinstance(envelope, dict):
            raise ApprovalDecisionError("this approval takes no project decision")
        resolved = validate_project_decision(envelope, decision)
        if resolved:
            binding = approved_project_binding(approval, resolved)
        context_tool = approval.get("tool") or plan.get("tool")
        context_arguments = approval.get("arguments") or plan.get("arguments") or {}
        if approval.get("execution_context") is None and context_tool in {
            "cases.create", "cases.update", "customers.merge",
        }:
            raise ApprovalStaleError("preconditions are no longer satisfied")
        try:
            inputs = execution_context_inputs(
                session,
                context_tool,
                context_arguments,
                actor=user,
                scope={"thread_id": thread.id, "proyecto": thread.proyecto or "default"},
            )
        except ToolValidationError as exc:
            if approval.get("execution_context") is not None:
                if context_tool in {"cases.create", "cases.update", "customers.merge"}:
                    raise ApprovalStaleError("preconditions are no longer satisfied") from exc
                raise ApprovalStaleError(str(exc)) from exc
            raise
        consumed_context = build_execution_context(
            context_tool,
            context_arguments,
            operation_id=approval_operation_id(approval),
            actor=inputs["actor"],
            scope=inputs["scope"],
            preconditions=inputs["preconditions"],
            effects=inputs["effects"],
            recipient=inputs["recipient"],
        )
        if approval.get("execution_context") is not None:
            reason = execution_context_mismatch(approval["execution_context"], consumed_context)
            if reason is not None:
                raise ApprovalStaleError(reason)
        consumed_context_sha256 = execution_context_digest(consumed_context)
    status = "rejected" if reject else "consumed"
    statement = "jsonb_set(assistant_state, '{approval,status}', CAST(:status AS jsonb))"
    params: dict = {"status": json.dumps(status), "thread_id": thread.id, "run_id": run_id}
    if binding is not None:
        statement = (
            "jsonb_set(jsonb_set(" + statement
            + ", '{approval,project_payload}', CAST(:project_payload AS jsonb))"
            + ", '{approval,project_sha256}', CAST(:project_sha256 AS jsonb))"
        )
        params["project_payload"] = json.dumps(binding["payload"])
        params["project_sha256"] = json.dumps(binding["sha256"])
    if not reject:
        statement = (
            "jsonb_set(jsonb_set(jsonb_set(" + statement
            + ", '{approval,execution_context}', CAST(:execution_context AS jsonb))"
            + ", '{approval,context_sha256}', CAST(:context_sha256 AS jsonb))"
            + ", '{approval,operation_id}', CAST(:operation_id AS jsonb))"
        )
        params["execution_context"] = json.dumps(consumed_context)
        params["context_sha256"] = json.dumps(consumed_context_sha256)
        params["operation_id"] = json.dumps(approval_operation_id(approval))
    updated = session.execute(
        text(f"""
            UPDATE internal_chat_threads
            SET assistant_state = {statement}
            WHERE id = :thread_id
              AND active_run_id = :run_id
              AND assistant_state #>> '{{approval,status}}' = 'pending'
            RETURNING id
        """),
        params,
    ).scalar_one_or_none()
    if updated is None:
        session.refresh(thread)
        if thread.active_run_id == run_id and not reject:
            replay_message, replayed = _consumed_replay_message(session, thread, run_id, token)
            if replayed:
                return replay_message
        return None
    session.refresh(thread)
    message = session.scalar(
        select(InternalChatMessage).where(
            InternalChatMessage.thread_id == thread.id,
            InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
        ).order_by(InternalChatMessage.id.desc())
    )
    if message is None:
        return None
    if reject:
        message.status = "rejected"
        message.completed_at = datetime.now(timezone.utc)
        # A rejected write is terminal for the whole chain: no later step is dispatched,
        # the approval can never be reused, and nothing is left pending to resume or reap.
        # The status event keeps the persisted stream in step with the live stage, and the
        # audit records the operator's decision regardless of which tool was rejected.
        settled = thread.assistant_state or {}
        thread.assistant_state = merge_assistant_state(settled, {
            "stage": "rejected",
            "execution_status": "rejected",
            "recoverable": True,
            "live": {"run_id": run_id, "stage": "rejected", "status": "rejected"},
            "events": [*(settled.get("events") or []), {
                "type": "status", "thread_id": thread.id, "run_id": run_id,
                "sequence": len(settled.get("events") or []), "status": "rejected",
            }],
        })
        record_audit(
            session, actor=user.username, action="internal_chat.approval_rejected",
            entity="internal_chat_thread", entity_id=str(thread.id),
            after={"run_id": run_id, "tool": plan.get("tool"), "reason": "operator_rejected",
                   "step": settled.get("tool_steps", 0)},
        )
        session.flush()
        return message
    _record_consumed_approval(thread, run_id, approval, message.id)
    actor_role = getattr(user.role, "value", user.role)
    thread.assistant_state = {
        **thread.assistant_state,
        "stage": "executing",
        "execution_status": "pending",
        "actor_role": actor_role,
    }
    session.flush()
    if not claim_execution(session, thread):
        return None
    already_reported = len((thread.assistant_state or {}).get("tool_results") or [])
    try:
        result = _run_approved_plan(session, thread, user, message, run_id, plan, actor_role)
    except ActorAuthorizationRevoked as exc:
        raise ApprovalStaleError("actor authorization changed") from exc
    status = _persist_resumed_result(thread, result, run_id)
    if status == "approval_pending":
        return _park_chain_on_next_approval(session, thread, message, result, run_id, reported=already_reported)
    # Only the steps this approval executed can have changed files or projects; the
    # request commits later, so they are staged for the post-commit dispatch.
    approved_changes = sidebar_changes((result.get("tool_results") or [])[already_reported:], thread.proyecto)
    message.status = "processed" if status == "completed" else "failed"
    message.completed_at = datetime.now(timezone.utc)
    response_message = InternalChatMessage(
        thread_id=thread.id, author="agent", content=result["response"], status="processed",
        completed_at=datetime.now(timezone.utc), assistant_metadata={"run_id": run_id},
    )
    session.add(response_message)
    session.flush()
    thread.assistant_state = {
        **thread.assistant_state,
        "events": [
            *(thread.assistant_state.get("events") or []),
            *_execution_events(
                result, thread.id, run_id, len(thread.assistant_state.get("events") or []),
                reported=already_reported,
            ),
        ],
    }
    session.flush()
    operator_id = thread.user_id
    for kind, slug in approved_changes:
        stage_sidebar_change(session, kind, slug, recipient=operator_id)
    return message


def _failed_run_reason(error: Exception | None, operator_content: str | None = None) -> str:
    """Keep a bounded diagnostic while excluding operator text and structured payloads."""
    if error is None:
        return "OrphanedRun: no exception available"

    # SQLAlchemy wrappers often expose the useful DBAPI failure only through
    # `.orig`; prefer the deepest causal exception over wrapper diagnostics.
    pending = [error]
    seen: set[int] = set()
    root = error
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        root = current
        nested = [
            cause for cause in (
                getattr(current, "__cause__", None),
                getattr(current, "__context__", None),
                getattr(current, "orig", None),
            )
            if isinstance(cause, BaseException) and id(cause) not in seen
        ]
        pending.extend(nested)
    message = str(root).splitlines()[0].strip()
    if operator_content:
        variants = {operator_content, repr(operator_content), json.dumps(operator_content)}
        variants.add(operator_content.encode("unicode_escape").decode("ascii", "ignore"))
        for variant in sorted(variants, key=len, reverse=True):
            if variant and variant in message:
                message = message.replace(variant, "[operator content redacted]")
    if "{" in message or "}" in message or "[" in message or "]" in message:
        message = "[details redacted]"
    message = " ".join(message.split())[:FAILED_RUN_REASON_LIMIT]
    return f"{type(root).__name__}: {message}"[:FAILED_RUN_REASON_LIMIT]


def _record_run_failed_audit(session: Session, thread_id: int, run_id: str | None, reason: str) -> None:
    """Record why a run failed without letting the bookkeeping break the failure path.

    A savepoint keeps a rejected row from poisoning the transaction that still has to
    terminalise the operator's message (pool-safety S4).
    """
    try:
        with session.begin_nested():
            record_audit(
                session, actor="assistant", action="internal_chat.run_failed",
                entity="internal_chat_thread", entity_id=str(thread_id),
                after={"run_id": run_id, "reason": reason, "stage": "failed"},
            )
    except Exception:
        logger.warning("Unable to record the failure reason for run %s", run_id, exc_info=True)


def _fail_orphaned_run(
    session: Session, thread: InternalChatThread, *, now: datetime, run_id: str | None = None,
    reason: str | None = None,
) -> bool:
    """Fail a run nothing can still be working on, which re-enables the Retry action.

    Callers own the evidence that the run is orphaned; this only writes the
    terminal state and the operator-facing copy a crashed run produces.
    """
    run_id = run_id or (thread.assistant_state or {}).get("live", {}).get("run_id") or thread.active_run_id
    message = session.scalar(
        select(InternalChatMessage).where(
            InternalChatMessage.thread_id == thread.id,
            InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
            InternalChatMessage.status == "processing",
        ).order_by(InternalChatMessage.id.desc())
    )
    if message is not None:
        message.status = "failed"
        message.error = "El agente no pudo procesar este mensaje. Reinténtalo."
        message.completed_at = now
    failure_reason = reason or _failed_run_reason(None)
    thread.assistant_state = merge_assistant_state(thread.assistant_state or {}, {
        "stage": "failed",
        "execution_status": "failed",
        "recoverable": True,
        "live": {
            "run_id": run_id, "stage": "failed", "status": "failed", "reason": failure_reason,
            "updated_at": now.isoformat(),
        },
    })
    # The reason is bookkeeping on top of a failure path that must survive a database that is
    # already refusing writes (pool-safety S4). A savepoint keeps a rejected audit row from
    # poisoning the transaction that still has to record the operator-facing failure.
    _record_run_failed_audit(session, thread.id, run_id, failure_reason)
    logger.warning("Reaped an orphaned assistant run for thread %s", thread.id)
    session.flush()
    return True


def _record_failed_run(
    thread_id: int, run_id: str, *, error: Exception | None = None, operator_content: str | None = None,
) -> bool:
    """Record the terminal failed state in a fresh session, surviving a conflict."""
    for attempt in range(1, FAILED_RUN_RECOVERY_ATTEMPTS + 1):
        session = _session_factory()()
        try:
            session.execute(text(f"SET LOCAL lock_timeout = '{FAILED_RUN_RECOVERY_LOCK_TIMEOUT}'"))
            thread = session.get(InternalChatThread, thread_id)
            if thread is None:
                logger.error("Unable to record failed assistant run %s: thread %s is missing", run_id, thread_id)
                return False
            _fail_orphaned_run(
                session, thread, now=datetime.now(timezone.utc), run_id=run_id,
                reason=_failed_run_reason(error, operator_content),
            )
            session.commit()
            return True
        except OperationalError:
            try:
                session.rollback()
            except Exception:
                logger.warning("Unable to rollback failed-run recovery attempt %s", attempt, exc_info=True)
            logger.warning("Failed-run recovery attempt %s/%s failed", attempt, FAILED_RUN_RECOVERY_ATTEMPTS,
                           exc_info=True)
        finally:
            session.close()
        if attempt < FAILED_RUN_RECOVERY_ATTEMPTS:
            time.sleep(0.2 * attempt)
    logger.error("Failed-run recovery exhausted %s attempts for run %s", FAILED_RUN_RECOVERY_ATTEMPTS, run_id)
    return False


def reap_stale_run(session: Session, thread: InternalChatThread) -> bool:
    """Fail closed on a panel run whose background task never ran, or died.

    `create_run_message` commits the operator's message as `processing` and the
    HTTP handler hands the turn to an in-process FastAPI background task, so a
    crash or redeploy between those two points leaves the row spinning forever.
    Nothing can still be working on a run whose `live` state stopped advancing
    for `STALE_RUN_SECONDS`, so mark it failed with the same copy a crashed run
    produces — which is what re-enables the operator's Retry action.

    A run the durable `resume_thread` path can still reclaim is left alone:
    recovering a persisted execution beats failing it. Rows written before
    `live.updated_at` existed are reaped on sight, which is correct because the
    deploy that introduced this field is exactly what orphaned them.
    """
    state = thread.assistant_state or {}
    if state.get("stage") == "executing" and state.get("execution_status") == "pending":
        return False
    live = state.get("live") or {}
    if live.get("status") != "running":
        return False
    try:
        updated_at = datetime.fromisoformat(live.get("updated_at") or "")
    except (TypeError, ValueError):
        updated_at = None
    now = datetime.now(timezone.utc)
    if updated_at is not None and (now - updated_at).total_seconds() < STALE_RUN_SECONDS:
        return False
    return _fail_orphaned_run(session, thread, now=now, run_id=live.get("run_id") or thread.active_run_id)


def reap_orphaned_runs(session_factory, *, limit: int = 50) -> int:
    """Fail every assistant run this fresh process cannot own; called once at boot.

    A single process owns no background task before it serves a request, so a
    `running` live state at startup is proof the run was orphaned by a crash or a
    redeploy — no silence timer needed. Waiting for `STALE_RUN_SECONDS` instead
    leaves the operator with a live spinner and no Retry action for ten minutes
    after every deploy that lands mid-turn.

    Resumable executions are skipped: `resume_thread` can still reclaim those,
    and failing them would discard persisted work.
    """
    session = session_factory()
    reaped = 0
    try:
        threads = session.scalars(
            select(InternalChatThread)
            .where(InternalChatThread.assistant_state["live"]["status"].as_string() == "running")
            .order_by(InternalChatThread.id)
            .limit(limit)
        ).all()
        now = datetime.now(timezone.utc)
        for thread in threads:
            state = thread.assistant_state or {}
            if state.get("stage") == "executing" and state.get("execution_status") == "pending":
                continue
            _fail_orphaned_run(session, thread, now=now)
            reaped += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    if reaped:
        logger.warning("Reaped %s orphaned assistant runs at startup", reaped)
    return reaped


def resume_thread(session: Session, thread: InternalChatThread, user: User) -> bool:
    """Resume a persisted execution after interruption, with an atomic claim."""
    # A9 lock order: actor advisory lock -> User rows -> InternalChatThread rows.
    lock_actor_authorization(session, getattr(user, "id", None))
    state = thread.assistant_state or {}
    if state.get("stage") != "executing":
        return False
    actor_role = getattr(user.role, "value", user.role)
    approval = (thread.assistant_state or {}).get("approval") or {}
    expected_role = _approval_expected_role(approval, thread, fallback=actor_role)
    try:
        user = revalidate_actor_authorization(
            session, user, expected_role=expected_role, for_update=True
        )
    except ActorAuthorizationRevoked:
        return False
    if not claim_execution(session, thread, active_run_id=thread.active_run_id):
        return False
    run_id = thread.active_run_id
    if not run_id:
        return False
    message = session.scalar(
        select(InternalChatMessage).where(
            InternalChatMessage.thread_id == thread.id,
            InternalChatMessage.assistant_metadata["run_id"].as_string() == run_id,
            InternalChatMessage.status == "processing",
        ).order_by(InternalChatMessage.id.desc())
    )
    if message is None:
        return False
    thread.assistant_state = {**(thread.assistant_state or {}), "actor_role": actor_role}
    already_reported = len((thread.assistant_state or {}).get("tool_results") or [])
    try:
        result = _run_approved_plan(session, thread, user, message, run_id, thread.current_plan or {}, actor_role)
    except ActorAuthorizationRevoked:
        # A3: do not leave post-commit plan writes (or a sensitive result) for
        # the caller's request commit after authorization was revoked.
        session.rollback()
        return False
    status = _persist_resumed_result(thread, result, run_id)
    resumed_changes = sidebar_changes((result.get("tool_results") or [])[already_reported:], thread.proyecto)
    if status == "approval_pending":
        _park_chain_on_next_approval(session, thread, message, result, run_id, reported=already_reported)
        return True
    message.status = "processed" if status == "completed" else "failed"
    message.completed_at = datetime.now(timezone.utc)
    session.add(InternalChatMessage(
        thread_id=thread.id, author="agent", content=result["response"], status="processed",
        completed_at=datetime.now(timezone.utc), assistant_metadata={"run_id": run_id},
    ))
    thread.assistant_state = {
        **thread.assistant_state,
        "events": [
            *(thread.assistant_state.get("events") or []),
            *_execution_events(
                result, thread.id, run_id, len(thread.assistant_state.get("events") or []),
                reported=already_reported,
            ),
        ],
    }
    session.flush()
    operator_id = thread.user_id
    for kind, slug in resumed_changes:
        stage_sidebar_change(session, kind, slug, recipient=operator_id)
    return True


def get_thread(session: Session, thread_id: int, user_id: int) -> tuple[InternalChatThread, list[InternalChatMessage]] | None:
    thread = session.scalar(select(InternalChatThread).where(InternalChatThread.id == thread_id, InternalChatThread.user_id == user_id))
    if thread is None:
        return None
    messages = list(session.scalars(select(InternalChatMessage).where(InternalChatMessage.thread_id == thread.id).order_by(InternalChatMessage.created_at, InternalChatMessage.id)))
    return thread, messages


def read_owned_thread_run(session_factory, thread_id: int, user_id: int) -> tuple[str | None] | None:
    """Ownership check and `active_run_id` for the assistant stream route.

    Callers run this through `asyncio.to_thread`, so it opens its own short
    session instead of receiving one: a `Session` is not thread-safe and must
    not cross threads — the same shape `_poll_once` gives the stream's polling.
    The one-tuple keeps "not this user's thread" (`None`) distinct from a thread
    that simply has no active run.
    """
    session = session_factory()
    try:
        thread = session.scalar(select(InternalChatThread).where(InternalChatThread.id == thread_id, InternalChatThread.user_id == user_id))
        return None if thread is None else (thread.active_run_id,)
    finally:
        session.close()
