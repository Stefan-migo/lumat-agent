"""A database failure leaves a complete, truthful terminal run record."""

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AuditLog, InternalChatMessage, InternalChatThread, User
from app.services import agent_chat
from app.services.users import hash_password


def test_failed_turn_rolls_back_poisoned_session_and_records_root_db_error(migrated_db, monkeypatch):
    with SessionLocal() as setup:
        owner = User(username="failure-recording", password_hash=hash_password("pass"), role="admin")
        setup.add(owner)
        setup.flush()
        thread = InternalChatThread(user_id=owner.id, assistant_state={
            "live": {"run_id": "failure-run", "status": "running"},
        }, active_run_id="failure-run")
        setup.add(thread)
        setup.flush()
        message = InternalChatMessage(
            thread_id=thread.id, author="admin", content="please process",
            status="processing", assistant_metadata={"run_id": "failure-run"},
        )
        setup.add(message)
        setup.flush()
        thread_id, message_id, owner_id = thread.id, message.id, owner.id
        setup.commit()

    def fail_with_db_error(**kwargs):
        kwargs["session"].execute(text("SELECT * FROM table_that_does_not_exist_for_test"))

    monkeypatch.setattr(agent_chat, "run_assistant", fail_with_db_error)
    agent_chat.run_agent_turn(
        thread_id=thread_id, run_id="failure-run", user_id=owner_id,
        attachment_ids=[], sdb_requested=None,
    )

    with SessionLocal() as check:
        failed_message = check.get(InternalChatMessage, message_id)
        thread = check.get(InternalChatThread, thread_id)
        audits = list(check.scalars(select(AuditLog).where(
            AuditLog.action == "internal_chat.run_failed",
            AuditLog.entity_id == str(thread_id),
        )))

        assert failed_message.status == "failed"
        assert failed_message.error == "El agente no pudo procesar este mensaje. Reinténtalo."
        assert thread.assistant_state["live"]["status"] == "failed"
        reason = thread.assistant_state["live"]["reason"]
        assert reason.startswith("UndefinedTable:")
        assert "table_that_does_not_exist_for_test" in reason
        assert len(audits) == 1
        assert audits[0].after["reason"] == reason
