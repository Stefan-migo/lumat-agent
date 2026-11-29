"""Streaming assistant graph timing across node boundaries."""

import logging
import re
import time

from app.chat.assistant.graph import run_assistant


def test_streaming_warns_when_a_super_step_is_slow(monkeypatch, caplog):
    class StubGraph:
        def stream(self, state, *, stream_mode):
            assert stream_mode == ["values", "updates"]
            yield "updates", {"execute_tool": {}}
            time.sleep(0.03)
            yield "updates", {"respond_stream": {}}

    monkeypatch.setattr("app.chat.assistant.graph.build_assistant_graph", lambda **_kwargs: StubGraph())
    monkeypatch.setattr("app.chat.assistant.graph.SLOW_ASSISTANT_NODE_SECONDS", 0.01)

    with caplog.at_level(logging.WARNING, logger="app.chat.assistant.graph"):
        run_assistant(
            thread_id=1,
            user_id=1,
            content="Find Ana",
            run_id="run-slow-step",
            on_stage=lambda _stage: None,
        )

    warnings = [record.getMessage() for record in caplog.records if "Slow assistant step" in record.getMessage()]
    assert len(warnings) == 1
    assert re.fullmatch(r"Slow assistant step execute_tool took \d+ ms", warnings[0])
    assert int(warnings[0].rsplit(" ", 2)[1]) >= 25
