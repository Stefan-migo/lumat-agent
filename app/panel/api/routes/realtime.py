"""Authenticated panel WebSocket stream (CRT-1, CRT-2, CRT-3)."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ConversationEvent, User
from app.panel.api.deps import get_current_user_json
from app.panel.api.routes.conversations import _queue_response
from app.panel.deps import get_db
from app.services.realtime import (
    ACTIVITY_EVENTS,
    RealtimeEnvelope,
    publisher,
    stage_event,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["panel-realtime"])

SIDEBAR_CHANGE = "sidebar"
# `memories` carries the project slug whose project axis changed, or no slug for the
# person's own axis. It is the same envelope the rail already listens to (T6, S2), so
# the Memoria section refetches without a reload instead of opening a second channel.
SIDEBAR_CHANGE_KINDS = frozenset({"files", "projects", "memories"})


def _sidebar_payload(kind: str, project_slug: str | None) -> dict[str, str]:
    if kind not in SIDEBAR_CHANGE_KINDS:
        raise ValueError(f"unsupported sidebar change kind: {kind}")
    return {"kind": kind, **({"slug": project_slug} if project_slug else {})}


def _sidebar_envelope(
    kind: str, project_slug: str | None, recipient: int
) -> RealtimeEnvelope:
    """The validated sidebar invalidation envelope (T6, S2).

    ``conversation_id`` stays ``None``: every panel client owns its own sidebar, and
    the payload names what changed (``kind`` and, for files or project memories, the
    project ``slug``) so a client refetches only what that change touched. The
    recipient is delivery-only and never serialized: it keeps another operator's
    connection from observing the change.
    """
    return RealtimeEnvelope(
        type=SIDEBAR_CHANGE,
        conversation_id=None,
        data=_sidebar_payload(kind, project_slug),
        recipient=recipient,
    )


def publish_sidebar_change(
    kind: str, project_slug: str | None = None, *, recipient: int
) -> None:
    """Announce a sidebar change the caller has already committed.

    Best-effort by design: a missing subscriber must never fail the mutation that
    already landed. Called after ``session.commit()`` so a client that refetches
    on the signal never reads a state older than the change it announces. The
    announcement is delivered only to the owning operator's connections.
    """
    envelope = _sidebar_envelope(kind, project_slug, recipient)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    try:
        if loop is not None:
            loop.create_task(publisher.publish(envelope))
        else:
            asyncio.run(publisher.publish(envelope))
    except Exception:
        logger.exception("sidebar change publication failed")


def stage_sidebar_change(
    session: Session, kind: str, project_slug: str | None = None, *, recipient: int
) -> None:
    """Queue a sidebar change for publication after this session commits.

    The request dependency dispatches staged events only after its commit lands,
    which is what keeps paths whose commit is the request's own (an approved plan
    resuming a run) from announcing a write the transaction could still roll back.
    The recipient rides the staged envelope exactly like the payload.
    """
    stage_event(
        session,
        type=SIDEBAR_CHANGE,
        data=_sidebar_payload(kind, project_slug),
        recipient=recipient,
    )


async def _peer_disconnected(websocket: WebSocket) -> None:
    """Return once the client is gone.

    This stream only ever writes, so without reading the socket the handler
    cannot learn that the peer left: it would stay parked on the subscriber
    queue, holding its ASGI task open long after the connection ended. A task
    like that is what makes `uvicorn --reload` wait forever at shutdown.
    """
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


def realtime_user(current: User = Depends(get_current_user_json)) -> User:
    """Allow only roles that are authorized to use the panel stream."""
    if current.role.value not in {"admin", "operador"}:
        raise HTTPException(status_code=403, detail="panel role required")
    return current


def _snapshot(session: Session) -> dict:
    queue = _queue_response(session, limit=100)
    events = session.scalars(
        select(ConversationEvent)
        .where(ConversationEvent.event.in_(ACTIVITY_EVENTS))
        .order_by(ConversationEvent.created_at, ConversationEvent.id)
    ).all()
    return {
        **queue,
        "activity": [
            {
                "id": event.id,
                "conversation_id": event.conversation_id,
                "event": event.event,
                "cause": event.cause,
                "actor": event.actor,
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ],
    }


@router.websocket("/ws")
async def panel_websocket(
    websocket: WebSocket,
    session: Session = Depends(get_db),
    current: User = Depends(realtime_user),
) -> None:
    """Send a current snapshot, then stream best-effort process-local events.

    The next published envelope and the client's disconnect are awaited
    together: whichever arrives first ends the wait, and the disconnect ends
    the stream.
    """
    await websocket.accept()
    subscriber = None
    disconnect: asyncio.Task[None] | None = None
    try:
        await websocket.send_json(
            {"type": "snapshot", "conversation_id": None, "data": _snapshot(session)}
        )
        subscriber = await publisher.subscribe(
            operator_id=getattr(current, "id", None)
        )
        disconnect = asyncio.create_task(_peer_disconnected(websocket))
        while True:
            envelope = asyncio.ensure_future(subscriber.__anext__())
            done, _ = await asyncio.wait(
                {disconnect, envelope}, return_when=asyncio.FIRST_COMPLETED
            )
            if envelope not in done:
                envelope.cancel()
                break
            try:
                event = envelope.result()
            except StopAsyncIteration:  # the publisher dropped this subscriber
                break
            await websocket.send_json(event.model_dump(mode="json"))
    except WebSocketDisconnect:
        pass
    finally:
        if disconnect is not None:
            disconnect.cancel()
        if subscriber is not None:
            await subscriber.close()
