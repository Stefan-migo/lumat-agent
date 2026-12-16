from contextlib import nullcontext

from app.ops import sweep


def test_sweep_cli_passes_limit_to_bounded_runner(monkeypatch):
    calls = []
    heartbeats = []
    monkeypatch.setattr(sweep, "run", lambda limit=50: calls.append(limit) or 3)
    monkeypatch.setattr(sweep, "session_scope", lambda: nullcontext(None))
    monkeypatch.setattr(
        sweep,
        "record_heartbeat",
        lambda session, process, **kwargs: heartbeats.append((process, kwargs)),
    )
    monkeypatch.setattr(sweep, "alert_stale_processes", lambda session, **kwargs: [])
    assert sweep.main(["--limit", "7"]) == 0
    assert calls == [7]
    assert len(heartbeats) == 1
    process, heartbeat = heartbeats[0]
    assert process == "sweep"
    assert heartbeat["ok"] is True
    assert heartbeat["detail"] == {"delivered": 3, "limit": 7}
