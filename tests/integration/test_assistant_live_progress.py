"""Live assistant progress must not queue behind the turn's thread-row lock."""

import threading

from sqlalchemy import select
from app.db import SessionLocal
from app.models import InternalChatThread, User
from app.services.agent_chat import publish_live
from app.services.users import hash_password


def test_publish_live_skips_locked_thread_then_publishes_after_release(migrated_db, caplog):
    with SessionLocal() as setup:
        owner = User(username="live-progress-lock", password_hash=hash_password("pass"), role="admin")
        setup.add(owner)
        setup.flush()
        thread = InternalChatThread(user_id=owner.id, assistant_state={
            "live": {"run_id": "locked-run", "stage": "before", "status": "running"},
        })
        setup.add(thread)
        setup.flush()
        thread_id = thread.id
        setup.commit()

    locked = SessionLocal()
    locked.execute(
        select(InternalChatThread).where(InternalChatThread.id == thread_id).with_for_update()
    ).scalar_one()
    returned = threading.Event()
    errors = []

    def publish_while_locked():
        try:
            publish_live(SessionLocal, thread_id, "locked-run", stage="blocked")
        except Exception as exc:  # surface failures from the worker thread in the test thread
            errors.append(exc)
        finally:
            returned.set()

    worker = threading.Thread(target=publish_while_locked)
    worker.start()
    try:
        assert returned.wait(5), "publish_live waited behind the turn's row lock"
        assert not errors
        assert "Unable to publish assistant live progress" not in caplog.text
        with SessionLocal() as check:
            assert check.get(InternalChatThread, thread_id).assistant_state["live"]["stage"] == "before"
    finally:
        locked.rollback()
        locked.close()
        worker.join(timeout=5)

    assert not worker.is_alive()
    publish_live(SessionLocal, thread_id, "locked-run", stage="after")
    with SessionLocal() as check:
        assert check.get(InternalChatThread, thread_id).assistant_state["live"]["stage"] == "after"
