"""Two-session concurrency coverage for KB and settings approved writes (T2/S2/S4)."""

import threading
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError
from app.db import SessionLocal
from app.models import AuditLog, DocumentFormat, KbDocument, KbVisibility, Settings
from app.services import kb
from app.services import settings as settings_service

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"
KB_ARGS = {
    "title": "Horarios de atención",
    "content": "Abrimos de lunes a viernes de 9 a 18.",
    "visibility": "customer",
}


def _approve(session, tool, arguments) -> dict:
    context = execution_context_inputs(
        session, tool, arguments, actor=None, actor_role="admin", scope=SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _run_together(calls):
    """Run one handler per independent session behind a real thread barrier."""
    barrier = threading.Barrier(len(calls))
    outcomes = [None] * len(calls)

    def worker(index, call):
        with SessionLocal() as session:
            try:
                barrier.wait(timeout=10)
                call(session)
                session.commit()
                outcomes[index] = ("completed", None)
            except ToolValidationError as exc:
                session.rollback()
                outcomes[index] = ("stale", str(exc))
            except Exception as exc:  # pragma: no cover - surfaced by assertion below
                session.rollback()
                outcomes[index] = ("error", repr(exc))

    threads = [
        threading.Thread(target=worker, args=(index, call), daemon=True)
        for index, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def _stale_handler_calls(handler, args_model, arguments, approvals):
    parsed = args_model.model_validate(arguments)

    def make(approval):
        def call(session):
            handler(
                session,
                parsed,
                actor=None,
                execution_context=approval["execution_context"],
            )
        return call

    return [make(approval) for approval in approvals]


def test_kb_propose_document_rejects_duplicate_title_race_without_second_insert(
    migrated_db, fake_embedder
):
    with SessionLocal() as session:
        arguments = dict(KB_ARGS)
        approvals = [
            _approve(session, "kb.propose_document", arguments),
            _approve(session, "kb.propose_document", arguments),
        ]

    outcomes = _run_together(_stale_handler_calls(
        registry._propose_kb_document,
        registry.KbProposeDocumentArgs,
        arguments,
        approvals,
    ))

    assert sorted(status for status, _ in outcomes) == ["completed", "stale"]
    stale_message = next(message for status, message in outcomes if status == "stale")
    assert stale_message == "preconditions are no longer satisfied"

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(KbDocument.id))) == 1
        audits = _audits(reader, "kb.document_ingest")
        assert len(audits) == 1
        assert audits[0].actor == "assistant"


def test_settings_update_rejects_concurrent_value_change_without_second_write(migrated_db):
    with SessionLocal() as session:
        settings_service.set_setting(session, "tone.style", "cercano", actor="test")
        session.commit()
        approvals = [
            _approve(session, "settings.update", {"key": "tone.style", "value": "formal"}),
            _approve(session, "settings.update", {"key": "tone.style", "value": "directo"}),
        ]

    outcomes = []
    barrier = threading.Barrier(2)

    def update(value, approval):
        with SessionLocal() as session:
            try:
                barrier.wait(timeout=10)
                registry._update_setting(
                    session,
                    registry.SettingsUpdateArgs.model_validate(
                        {"key": "tone.style", "value": value}
                    ),
                    actor=None,
                    execution_context=approval["execution_context"],
                )
                session.commit()
                outcomes.append(("completed", None))
            except ToolValidationError as exc:
                session.rollback()
                outcomes.append(("stale", str(exc)))

    threads = [
        threading.Thread(target=update, args=("formal", approvals[0])),
        threading.Thread(target=update, args=("directo", approvals[1])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert all(not thread.is_alive() for thread in threads)

    assert sorted(status for status, _ in outcomes) == ["completed", "stale"]
    assert next(message for status, message in outcomes if status == "stale") == (
        "preconditions are no longer satisfied"
    )

    with SessionLocal() as reader:
        assert settings_service.get_setting(reader, "tone.style") in {"formal", "directo"}
        audits = _audits(reader, "settings.change", "tone.style")
        assert [audit.actor for audit in audits] == ["test", "assistant"]
        assert reader.scalar(select(func.count(Settings.key))) >= 1


def test_settings_revert_rejects_concurrent_value_change_without_second_write(migrated_db):
    with SessionLocal() as session:
        settings_service.set_setting(session, "tone.style", "formal", actor="test")
        settings_service.set_setting(session, "tone.style", "directo", actor="test")
        session.commit()
        arguments = {"key": "tone.style", "version": 1}
        approvals = [
            _approve(session, "settings.revert", arguments),
            _approve(session, "settings.revert", arguments),
        ]

    outcomes = _run_together(_stale_handler_calls(
        registry._revert_setting,
        registry.SettingsRevertArgs,
        arguments,
        approvals,
    ))

    assert sorted(status for status, _ in outcomes) == ["completed", "stale"]
    assert next(message for status, message in outcomes if status == "stale") == (
        "preconditions are no longer satisfied"
    )

    with SessionLocal() as reader:
        assert settings_service.get_setting(reader, "tone.style") == "formal"
        audits = _audits(reader, "settings.change", "tone.style")
        assert [audit.actor for audit in audits] == ["test", "test", "assistant"]
        assert _audits(reader, "settings.reset", "tone.style") == []
