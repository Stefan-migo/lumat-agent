"""Persistent ops heartbeats, health snapshots and stale-process alerts (Feature 0 T2)."""

from __future__ import annotations

from datetime import datetime, timezone
import os

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import DomainEvent, NotificationOperation, OpsHeartbeat
from app.services.notifications import notify_admins

DEFAULT_STALE_SECONDS = 900
STALE_SECONDS_ENV = "LUMAT_OPS_STALE_SECONDS"
KNOWN_PROCESSES = ("worker", "sweep")
ALERT_SOURCE = "ops"
ALERT_EVENT = "ops.process_stale"


def stale_threshold_seconds(override: int | float | None = None) -> int | float:
    """Resolve the stale threshold: explicit override, then env, then 900 s."""
    if override is not None:
        return override
    raw = os.getenv(STALE_SECONDS_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_STALE_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_STALE_SECONDS
    return value if value > 0 else DEFAULT_STALE_SECONDS


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def record_heartbeat(
    session: Session,
    process: str,
    *,
    started_at: datetime,
    finished_at: datetime,
    ok: bool,
    error: str | None = None,
    detail: dict | None = None,
) -> OpsHeartbeat:
    """Upsert one process heartbeat row atomically (`ON CONFLICT (process)`).

    A failed cycle updates the last run and persists `last_error`, but preserves the previous
    `last_ok_at` so a successful recovery stays distinguishable from a long outage.
    """
    stored_error = None if ok else (str(error)[:2000] if error is not None else None)
    values = {
        "process": process,
        "last_started_at": started_at,
        "last_finished_at": finished_at,
        "last_ok_at": finished_at if ok else None,
        "last_error": stored_error,
        "last_detail": detail if detail is not None else {},
        "updated_at": datetime.now(timezone.utc),
    }
    statement = pg_insert(OpsHeartbeat).values(**values)
    updates = {
        "last_started_at": statement.excluded.last_started_at,
        "last_finished_at": statement.excluded.last_finished_at,
        "last_error": statement.excluded.last_error,
        "last_detail": statement.excluded.last_detail,
        "updated_at": statement.excluded.updated_at,
    }
    if ok:
        updates["last_ok_at"] = statement.excluded.last_ok_at
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[OpsHeartbeat.process],
            set_=updates,
        )
    )
    row = session.scalar(
        select(OpsHeartbeat)
        .where(OpsHeartbeat.process == process)
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


def health_snapshot(
    session: Session,
    now: datetime | None = None,
    stale_seconds: int | float | None = None,
) -> dict:
    """Return per-process heartbeat state plus the global ops inventory."""
    now = now or datetime.now(timezone.utc)
    threshold = stale_threshold_seconds(stale_seconds)
    rows = {row.process: row for row in session.scalars(select(OpsHeartbeat)).all()}

    processes: dict[str, dict] = {}
    for process in sorted(set(KNOWN_PROCESSES) | set(rows)):
        row = rows.get(process)
        if row is None:
            processes[process] = {
                "last_ok_at": None,
                "last_started_at": None,
                "last_finished_at": None,
                "last_error": None,
                "age_seconds": None,
                "stale": False,
            }
            continue
        activity = row.last_finished_at or row.last_started_at
        age = max(0.0, (now - activity).total_seconds()) if activity is not None else None
        processes[process] = {
            "last_ok_at": _iso(row.last_ok_at),
            "last_started_at": _iso(row.last_started_at),
            "last_finished_at": _iso(row.last_finished_at),
            "last_error": row.last_error,
            "age_seconds": age,
            "stale": age is not None and age >= threshold,
        }

    def count_events(*conditions) -> int:
        return session.scalar(
            select(func.count()).select_from(DomainEvent).where(*conditions)
        ) or 0

    domain_events = {
        "pending": count_events(DomainEvent.status == "pending"),
        "failed": count_events(DomainEvent.status == "failed"),
        "processing": count_events(DomainEvent.status == "processing"),
        "leased": count_events(
            DomainEvent.status == "processing",
            DomainEvent.leased_until > now,
        ),
    }

    def count_operations(status: str) -> int:
        return session.scalar(
            select(func.count()).select_from(NotificationOperation).where(
                NotificationOperation.status == status
            )
        ) or 0

    oldest_pending = session.scalar(
        select(func.min(NotificationOperation.next_attempt_at)).where(
            NotificationOperation.status.in_(("pending", "retryable"))
        )
    )
    notification_operations = {
        "pending": count_operations("pending"),
        "retryable": count_operations("retryable"),
        "permanently_failed": count_operations("permanently_failed"),
        "oldest_pending_next_attempt_at": _iso(oldest_pending),
        "oldest_pending_age_seconds": (
            max(0.0, (now - oldest_pending).total_seconds())
            if oldest_pending is not None
            else None
        ),
    }

    return {
        "generated_at": _iso(now),
        "stale_threshold_seconds": threshold,
        "processes": processes,
        "domain_events": domain_events,
        "notification_operations": notification_operations,
    }


def alert_stale_processes(
    session: Session,
    now: datetime | None = None,
    stale_seconds: int | float | None = None,
) -> list[str]:
    """Create one admin panel alert per stale process episode.

    The dedupe key includes the process's last successful finish, so repeated checks during the
    same outage reuse the existing operation, while a recovery (new `last_ok_at`) followed by a
    new outage produces a new key and alerts again.
    """
    snapshot = health_snapshot(session, now=now, stale_seconds=stale_seconds)
    alerted: list[str] = []
    for process, state in snapshot["processes"].items():
        if not state["stale"]:
            continue
        alerted.append(process)
        marker = state["last_ok_at"] or "never"
        dedupe_key = f"ops:stale:{process}:{marker}"
        existing_operation = session.scalar(
            select(NotificationOperation.id).where(
                NotificationOperation.idempotency_key == f"panel:{dedupe_key}"
            )
        )
        if existing_operation is not None:
            continue
        age = int(state["age_seconds"] or 0)
        notify_admins(
            session,
            title=f"Proceso {process} detenido",
            content=(
                f"El proceso {process} no reporta actividad desde hace {age} segundos "
                f"(umbral {snapshot['stale_threshold_seconds']} s). "
                f"Último error: {state['last_error'] or 'ninguno'}."
            ),
            source=ALERT_SOURCE,
            event=ALERT_EVENT,
            source_id=process,
            dedupe_key=dedupe_key,
        )
    return alerted
