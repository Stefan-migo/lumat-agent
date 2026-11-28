"""Failure diagnostics retain the first line of the underlying DBAPI cause."""

from types import SimpleNamespace

from sqlalchemy.exc import OperationalError

from app.services.agent_chat import _failed_run_reason


def test_failed_run_reason_uses_root_dbapi_cause_without_leaking_sql_or_parameters():
    cause_type = type("IdleInTransactionSessionTimeout", (Exception,), {})
    original = cause_type("terminating connection due to idle-in-transaction timeout\nDETAIL: sensitive")
    wrapped = OperationalError(
        "SELECT private_data FROM accounts WHERE token = %s", {"token": "secret-value"}, original
    )
    wrapped.orig = original

    reason = _failed_run_reason(wrapped, "private operator message")

    assert reason == (
        "IdleInTransactionSessionTimeout: terminating connection due to idle-in-transaction timeout"
    )
    assert "SELECT" not in reason
    assert "secret-value" not in reason
    assert "private operator message" not in reason
