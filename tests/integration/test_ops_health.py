"""Integration coverage for persistent ops heartbeats, health snapshot and stale alerts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    DomainEvent,
    NotificationOperation,
    OpsHeartbeat,
    PanelNotification,
    User,
    UserRole,
)
from app.ops import sweep, worker
from app.services import notifications, ops_health
from app.services.users import hash_password
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_ops_tables(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE ops_heartbeats, panel_notifications, notification_operations, "
            "notification_attempts, push_subscriptions, domain_events, users, audit_log "
            "RESTART IDENTITY CASCADE"
        )
    yield
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE ops_heartbeats RESTART IDENTITY CASCADE")


def _user(username: str, role: UserRole = UserRole.ADMIN) -> int:
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password("pass"),
            role=role,
        )
        session.add(user)
        session.commit()
        return user.id


def _login(client, username: str):
    response = client.post("/panel/api/login", json={"username": username, "password": "pass"})
    assert response.status_code == 200
    return response


def _record(process: str, finished: datetime, *, ok: bool = True, error: str | None = None, detail=None):
    with SessionLocal() as session:
        ops_health.record_heartbeat(
            session,
            process,
            started_at=finished - timedelta(seconds=5),
            finished_at=finished,
            ok=ok,
            error=error,
            detail=detail,
        )
        session.commit()


def test_record_heartbeat_upserts_one_row_and_preserves_last_ok_on_failure():
    t1 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(seconds=30)
    with SessionLocal() as session:
        ops_health.record_heartbeat(
            session, "worker",
            started_at=t1, finished_at=t1 + timedelta(seconds=5), ok=True,
            detail={"processed": 2},
        )
        ops_health.record_heartbeat(
            session, "worker",
            started_at=t2, finished_at=t2 + timedelta(seconds=5), ok=False,
            error="boom", detail={"limit": 5},
        )
        session.commit()

    with SessionLocal() as session:
        rows = session.scalars(select(OpsHeartbeat)).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.process == "worker"
        assert row.last_ok_at == t1 + timedelta(seconds=5)
        assert row.last_started_at == t2
        assert row.last_finished_at == t2 + timedelta(seconds=5)
        assert row.last_error == "boom"
        assert row.last_detail == {"limit": 5}

    t3 = t2 + timedelta(seconds=30)
    with SessionLocal() as session:
        ops_health.record_heartbeat(
            session, "worker",
            started_at=t3, finished_at=t3 + timedelta(seconds=5), ok=True,
        )
        session.commit()

    with SessionLocal() as session:
        row = session.get(OpsHeartbeat, "worker")
        assert row.last_ok_at == t3 + timedelta(seconds=5)
        assert row.last_error is None
        assert row.last_detail == {}


def test_record_heartbeat_concurrent_upserts_do_not_duplicate_or_fail():
    base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def write(index: int) -> None:
        with SessionLocal() as session:
            ops_health.record_heartbeat(
                session, "sweep",
                started_at=base + timedelta(seconds=index),
                finished_at=base + timedelta(seconds=index + 1),
                ok=True,
            )
            session.commit()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(8)))

    with SessionLocal() as session:
        rows = session.scalars(select(OpsHeartbeat).where(OpsHeartbeat.process == "sweep")).all()
        assert len(rows) == 1


def test_health_snapshot_reports_processes_inventory_and_threshold():
    now = datetime(2026, 1, 1, 13, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        ops_health.record_heartbeat(
            session, "worker",
            started_at=now - timedelta(seconds=60),
            finished_at=now - timedelta(seconds=55),
            ok=True,
        )
        ops_health.record_heartbeat(
            session, "sweep",
            started_at=now - timedelta(seconds=1000),
            finished_at=now - timedelta(seconds=995),
            ok=True,
        )
        ops_health.record_heartbeat(
            session, "transcribe",
            started_at=now - timedelta(seconds=10),
            finished_at=now - timedelta(seconds=5),
            ok=True,
        )
        session.add_all(
            [
                DomainEvent(
                    event_type="t", entity_type="e", entity_id="1", payload={},
                    status="pending", dedupe_key="d-pending",
                ),
                DomainEvent(
                    event_type="t", entity_type="e", entity_id="2", payload={},
                    status="failed", dedupe_key="d-failed",
                ),
                DomainEvent(
                    event_type="t", entity_type="e", entity_id="3", payload={},
                    status="processing", dedupe_key="d-leased",
                    leased_until=now + timedelta(seconds=30),
                ),
                DomainEvent(
                    event_type="t", entity_type="e", entity_id="4", payload={},
                    status="processing", dedupe_key="d-expired",
                    leased_until=now - timedelta(seconds=30),
                ),
            ]
        )
        for key, status, next_attempt in (
            ("op-pending", "pending", now - timedelta(seconds=120)),
            ("op-retry", "retryable", now - timedelta(seconds=600)),
            ("op-fail", "permanently_failed", now - timedelta(seconds=9999)),
        ):
            notifications.create_operation(
                session, recipient="x", channel="panel", content="c",
                source_entity="case", source_id=key, idempotency_key=key,
                status=status, next_attempt_at=next_attempt,
            )
        session.commit()

    with SessionLocal() as session:
        snapshot = ops_health.health_snapshot(session, now=now, stale_seconds=600)

    assert snapshot["stale_threshold_seconds"] == 600
    assert set(snapshot["processes"]) >= {"worker", "sweep", "transcribe"}

    worker_state = snapshot["processes"]["worker"]
    assert worker_state["last_ok_at"] == (now - timedelta(seconds=55)).isoformat()
    assert worker_state["last_started_at"] == (now - timedelta(seconds=60)).isoformat()
    assert worker_state["last_finished_at"] == (now - timedelta(seconds=55)).isoformat()
    assert worker_state["last_error"] is None
    assert worker_state["age_seconds"] == 55
    assert worker_state["stale"] is False

    sweep_state = snapshot["processes"]["sweep"]
    assert sweep_state["age_seconds"] == 995
    assert sweep_state["stale"] is True

    assert snapshot["domain_events"] == {
        "pending": 1,
        "failed": 1,
        "processing": 2,
        "leased": 1,
    }
    operations = snapshot["notification_operations"]
    assert operations["pending"] == 1
    assert operations["retryable"] == 1
    assert operations["permanently_failed"] == 1
    assert operations["oldest_pending_age_seconds"] == 600
    assert operations["oldest_pending_next_attempt_at"] == (now - timedelta(seconds=600)).isoformat()


def test_stale_threshold_env_is_used_and_override_wins(monkeypatch):
    monkeypatch.setenv("LUMAT_OPS_STALE_SECONDS", "120")
    now = datetime(2026, 1, 1, 13, 0, tzinfo=timezone.utc)
    _record("worker", now - timedelta(seconds=200))

    with SessionLocal() as session:
        stale_snapshot = ops_health.health_snapshot(session, now=now)
        relaxed_snapshot = ops_health.health_snapshot(session, now=now, stale_seconds=300)

    assert stale_snapshot["stale_threshold_seconds"] == 120
    assert stale_snapshot["processes"]["worker"]["stale"] is True
    assert relaxed_snapshot["stale_threshold_seconds"] == 300
    assert relaxed_snapshot["processes"]["worker"]["stale"] is False


def test_alert_stale_processes_is_idempotent_per_episode_and_repeats_after_recovery():
    admin_id = _user("ops-alert-admin")
    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    _record("sweep", t0 + timedelta(seconds=5))

    stale_now = t0 + timedelta(hours=1)
    with SessionLocal() as session:
        alerted = ops_health.alert_stale_processes(session, now=stale_now)
        session.commit()
    assert "sweep" in alerted

    with SessionLocal() as session:
        ops_health.alert_stale_processes(session, now=stale_now + timedelta(minutes=5))
        session.commit()

    with SessionLocal() as session:
        rows = session.scalars(
            select(PanelNotification).where(PanelNotification.user_id == admin_id)
        ).all()
        assert len(rows) == 1
        assert rows[0].source == "ops"
        assert rows[0].event == "ops.process_stale"
        assert "sweep" in rows[0].title.lower()
        operations = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key.like("panel:ops:stale:sweep:%")
            )
        ).all()
        assert len(operations) == 1

    recovered = stale_now + timedelta(minutes=10)
    _record("sweep", recovered + timedelta(seconds=5))

    with SessionLocal() as session:
        ops_health.alert_stale_processes(session, now=recovered + timedelta(hours=1))
        session.commit()

    with SessionLocal() as session:
        rows = session.scalars(
            select(PanelNotification).where(PanelNotification.user_id == admin_id)
        ).all()
        assert len(rows) == 2
        operations = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key.like("panel:ops:stale:sweep:%")
            )
        ).all()
        assert len(operations) == 2


def test_alert_stale_processes_ignores_fresh_processes_and_covers_other_rows():
    admin_id = _user("fresh-admin")
    now = datetime(2026, 1, 1, 13, 0, tzinfo=timezone.utc)
    _record("worker", now - timedelta(seconds=5))
    _record("transcribe", now - timedelta(hours=2))

    with SessionLocal() as session:
        alerted = ops_health.alert_stale_processes(session, now=now)
        session.commit()

    assert alerted == ["transcribe"]
    with SessionLocal() as session:
        rows = session.scalars(
            select(PanelNotification).where(PanelNotification.user_id == admin_id)
        ).all()
        assert len(rows) == 1
        assert "transcribe" in rows[0].title.lower()


def test_ops_health_endpoint_is_admin_only_and_read_only(client, migrated_db):
    _user("ops-api-admin", UserRole.ADMIN)
    _user("ops-api-operador", UserRole.OPERADOR)
    now = datetime.now(timezone.utc)
    _record("worker", now - timedelta(seconds=5))

    anonymous = client.get("/panel/api/ops/health")
    assert anonymous.status_code == 401

    _login(client, "ops-api-operador")
    assert client.get("/panel/api/ops/health").status_code == 403
    client.post("/panel/api/logout")

    _login(client, "ops-api-admin")
    with SessionLocal() as session:
        before_heartbeats = len(session.scalars(select(OpsHeartbeat)).all())
        before_panel = len(session.scalars(select(PanelNotification)).all())

    response = client.get("/panel/api/ops/health")
    assert response.status_code == 200
    data = response.json()
    assert data["stale_threshold_seconds"] == 900
    assert data["processes"]["worker"]["stale"] is False
    assert "domain_events" in data
    assert "notification_operations" in data
    assert client.post("/panel/api/ops/health").status_code == 405

    with SessionLocal() as session:
        assert len(session.scalars(select(OpsHeartbeat)).all()) == before_heartbeats
        assert len(session.scalars(select(PanelNotification)).all()) == before_panel


def test_worker_main_records_heartbeat_and_alerts_stale_sweep(monkeypatch):
    admin_id = _user("worker-main-admin")
    stale_at = datetime.now(timezone.utc) - timedelta(hours=2)
    _record("sweep", stale_at)
    monkeypatch.setattr(worker, "run_cycle", lambda *, limit, owner: 3)
    monkeypatch.setattr(
        worker, "health_counts", lambda: {"pending": 1, "failed": 0, "leased": 0}
    )

    worker.main()

    with SessionLocal() as session:
        row = session.get(OpsHeartbeat, "worker")
        assert row is not None
        assert row.last_ok_at is not None
        assert row.last_error is None
        assert row.last_detail["processed"] == 3
        rows = session.scalars(
            select(PanelNotification).where(PanelNotification.user_id == admin_id)
        ).all()
        assert len(rows) == 1
        assert "sweep" in rows[0].title.lower()


def test_worker_main_persists_failure_and_exits_nonzero(monkeypatch):
    def explode(*, limit, owner):
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(worker, "run_cycle", explode)

    with pytest.raises(RuntimeError, match="worker exploded"):
        worker.main()

    with SessionLocal() as session:
        row = session.get(OpsHeartbeat, "worker")
        assert row is not None
        assert row.last_ok_at is None
        assert row.last_error == "worker exploded"
        assert row.last_finished_at is not None


def test_sweep_main_records_heartbeat_and_alerts_stale_worker(monkeypatch):
    admin_id = _user("sweep-main-admin")
    stale_at = datetime.now(timezone.utc) - timedelta(hours=2)
    _record("worker", stale_at)
    monkeypatch.setattr(sweep, "run", lambda limit=50: 4)

    assert sweep.main(["--limit", "7"]) == 0

    with SessionLocal() as session:
        row = session.get(OpsHeartbeat, "sweep")
        assert row is not None
        assert row.last_ok_at is not None
        assert row.last_error is None
        assert row.last_detail["delivered"] == 4
        rows = session.scalars(
            select(PanelNotification).where(PanelNotification.user_id == admin_id)
        ).all()
        assert len(rows) == 1
        assert "worker" in rows[0].title.lower()


def test_sweep_main_persists_failure_and_exits_nonzero(monkeypatch):
    def explode(limit=50):
        raise RuntimeError("sweep exploded")

    monkeypatch.setattr(sweep, "run", explode)

    with pytest.raises(RuntimeError, match="sweep exploded"):
        sweep.main([])

    with SessionLocal() as session:
        row = session.get(OpsHeartbeat, "sweep")
        assert row is not None
        assert row.last_ok_at is None
        assert row.last_error == "sweep exploded"
        assert row.last_finished_at is not None


def test_health_snapshot_and_alerts_do_not_purge_history():
    _user("history-admin")
    now = datetime(2026, 1, 1, 13, 0, tzinfo=timezone.utc)
    old = now - timedelta(days=365)
    with SessionLocal() as session:
        event = DomainEvent(
            event_type="old", entity_type="case", entity_id="1", payload={},
            status="completed", dedupe_key="old-completed", processed_at=old,
        )
        session.add(event)
        operation = notifications.create_operation(
            session, recipient="customer", channel="email", content="old",
            source_entity="case", source_id="1", idempotency_key="old-sent",
            status="sent", delivered_at=old, next_attempt_at=old,
        )
        session.flush()
        event_id, operation_id = event.id, operation.id
        session.commit()

    with SessionLocal() as session:
        ops_health.health_snapshot(session, now=now)
        ops_health.alert_stale_processes(session, now=now)
        session.commit()

    with SessionLocal() as session:
        assert session.get(DomainEvent, event_id) is not None
        assert session.get(NotificationOperation, operation_id) is not None
