"""Bounded operational sweep entry point."""

import argparse
from datetime import datetime, timezone

from app.db import session_scope
from app.services.notifications import sweep_due_operations
from app.services.ops_health import alert_stale_processes, record_heartbeat


def run(limit: int = 50) -> int:
    return sweep_due_operations(limit=limit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deliver due notification operations")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive")
    started_at = datetime.now(timezone.utc)
    try:
        delivered = run(args.limit)
    except Exception as exc:
        finished_at = datetime.now(timezone.utc)
        with session_scope() as session:
            record_heartbeat(
                session,
                "sweep",
                started_at=started_at,
                finished_at=finished_at,
                ok=False,
                error=str(exc),
                detail={"limit": args.limit},
            )
        raise
    finished_at = datetime.now(timezone.utc)
    with session_scope() as session:
        record_heartbeat(
            session,
            "sweep",
            started_at=started_at,
            finished_at=finished_at,
            ok=True,
            detail={"delivered": delivered, "limit": args.limit},
        )
        alert_stale_processes(session, now=finished_at)
    print(f"Delivered {delivered} notification operation(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
