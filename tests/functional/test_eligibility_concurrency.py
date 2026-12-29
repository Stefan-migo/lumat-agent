"""F3 U4 (S4, K) concurrency proof for assignment vs deactivation/role change.

Real Postgres, separate connections/sessions and threading.Event coordination:

* If deactivation/role change commits first, the assignment blocks on the target
  User FOR UPDATE lock, then revalidates against committed data and rejects an
  ineligible target without persisting anything.
* If assignment locks first, the concurrent user mutation blocks until the
  assignment commits; the serial order is assignment (while eligible) then the
  mutation, and historical attribution is never silently reassigned.
* Every path finishes under the documented Customer -> Case -> User order (and
  Conversation -> User for conversation assignment): no deadlock.
"""

from __future__ import annotations

import threading
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select, text

from app.db import SessionLocal
from app.errors import ErrorCode
from app.models import (
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    User,
    UserRole,
)
from app.services import cases, conversations


def _user(session, *, role: UserRole, active: bool = True) -> User:
    user = User(
        username=f"elig-{uuid4().hex[:12]}",
        password_hash="unused",
        role=role,
        active=active,
    )
    session.add(user)
    session.flush()
    return user


def _customer(session) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().int % 10**8:08d}",
        name="Cliente Elegibilidad",
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_case_race() -> tuple[int, int]:
    with SessionLocal() as session:
        actor = _user(session, role=UserRole.OPERADOR)
        customer = _customer(session)
        technician = _user(session, role=UserRole.TECNICO)
        case = Case(
            customer_id=customer.id,
            service="reparacion",
            status="abierto",
        )
        session.add(case)
        session.flush()
        ids = (actor.id, technician.id, case.id)
        session.commit()
        return ids


def _seed_conversation_race() -> tuple[int, int, int]:
    with SessionLocal() as session:
        actor = _user(session, role=UserRole.ADMIN)
        target = _user(session, role=UserRole.OPERADOR)
        customer = _customer(session)
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=customer.phone_e164,
            state=ConversationState.HUMAN,
            version=0,
        )
        session.add(conversation)
        session.flush()
        ids = (actor.id, target.id, conversation.id)
        session.commit()
        return ids


def _apply_user_mutation(user: User, mutation: str) -> None:
    if mutation == "deactivate":
        user.active = False
    elif mutation == "downgrade_role":
        user.role = UserRole.TECNICO
    else:  # pragma: no cover - guards the parametrization
        raise AssertionError(f"unknown mutation {mutation}")


def _wait_for_lock_wait_or_completion(pid: int, finished: threading.Event, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if finished.is_set():
            return "completed"
        with SessionLocal() as observer:
            wait_type = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
        if wait_type == "Lock":
            return "blocked"
        time.sleep(0.01)
    raise AssertionError("timed out observing the concurrent transaction lock state")


def _join(thread: threading.Thread) -> None:
    thread.join(timeout=15)
    assert not thread.is_alive(), "concurrent thread did not finish (possible deadlock)"


def test_case_assignment_rejects_target_deactivated_while_waiting_for_user_lock():
    actor_id, technician_id, case_id = _seed_case_race()
    b_locked = threading.Event()
    allow_b_commit = threading.Event()
    b_finished = threading.Event()
    a_started = threading.Event()
    a_finished = threading.Event()
    a_pid: dict[str, int] = {}
    errors: dict[str, BaseException] = {}

    def deactivate_first():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                user = session.scalar(
                    select(User).where(User.id == technician_id).with_for_update()
                )
                _apply_user_mutation(user, "deactivate")
                session.flush()
                b_locked.set()
                if not allow_b_commit.wait(timeout=15):
                    raise RuntimeError("timed out waiting to commit deactivation")
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["b"] = exc
                session.rollback()
            finally:
                b_finished.set()

    def assign_case():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                a_pid["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                a_started.set()
                actor = session.get(User, actor_id)
                case = session.get(Case, case_id)
                cases.update_case(
                    session,
                    case,
                    responsible_id=technician_id,
                    actor=actor.username,
                )
                session.commit()
            except BaseException as exc:
                errors["a"] = exc
                session.rollback()
            finally:
                a_finished.set()

    thread_b = threading.Thread(target=deactivate_first)
    thread_b.start()
    assert b_locked.wait(timeout=10), "deactivation did not hold the user row lock"
    thread_a = threading.Thread(target=assign_case)
    thread_a.start()
    assert a_started.wait(timeout=10), "assignment did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(a_pid["pid"], a_finished, timeout=10)
        assert outcome == "blocked", (
            "assignment did not wait for the in-flight deactivation of the target"
        )
    finally:
        allow_b_commit.set()
        _join(thread_a)
        _join(thread_b)

    assert "b" not in errors, errors.get("b")
    failure = errors.get("a")
    assert isinstance(failure, cases.CaseValidationError), failure
    assert failure.code is ErrorCode.INELIGIBLE_RESPONSIBLE
    with SessionLocal() as reader:
        assert reader.get(Case, case_id).responsible_id is None
        assert reader.get(User, technician_id).active is False
        assert reader.scalars(
            select(AuditLog).where(AuditLog.action == "case.updated")
        ).all() == []


def test_case_assignment_locking_first_serializes_with_deactivation():
    actor_id, technician_id, case_id = _seed_case_race()
    parked = threading.Event()
    allow_commit = threading.Event()
    a_finished = threading.Event()
    b_ready = threading.Event()
    b_finished = threading.Event()
    b_pid: dict[str, int] = {}
    errors: dict[str, BaseException] = {}

    def assign_case():
        with SessionLocal() as session:
            seen = False

            def park_before_case_flush(sess, flush_context, instances):
                nonlocal seen
                if seen:
                    return
                pending_case_write = (
                    any(isinstance(obj, Case) for obj in sess.dirty)
                    or any(isinstance(obj, AuditLog) for obj in sess.new)
                )
                if not pending_case_write:
                    return
                seen = True
                parked.set()
                if not allow_commit.wait(timeout=15):
                    raise RuntimeError("timed out waiting to commit assignment")

            event.listen(session, "before_flush", park_before_case_flush)
            try:
                actor = session.get(User, actor_id)
                case = session.get(Case, case_id)
                cases.update_case(
                    session,
                    case,
                    responsible_id=technician_id,
                    actor=actor.username,
                )
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["a"] = exc
                session.rollback()
            finally:
                event.remove(session, "before_flush", park_before_case_flush)
                a_finished.set()

    def deactivate_after_lock():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                b_pid["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                user = session.get(User, technician_id)
                _apply_user_mutation(user, "deactivate")
                b_ready.set()
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["b"] = exc
                session.rollback()
            finally:
                b_finished.set()

    thread_a = threading.Thread(target=assign_case)
    thread_a.start()
    assert parked.wait(timeout=10), "assignment did not reach its pre-commit pause"
    thread_b = threading.Thread(target=deactivate_after_lock)
    thread_b.start()
    assert b_ready.wait(timeout=10), "deactivation did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(b_pid["pid"], b_finished, timeout=10)
        assert outcome == "blocked", (
            "deactivation completed while assignment held the target user lock"
        )
    finally:
        allow_commit.set()
        _join(thread_a)
        _join(thread_b)

    assert "a" not in errors, errors.get("a")
    assert "b" not in errors, errors.get("b")
    with SessionLocal() as reader:
        assert reader.get(Case, case_id).responsible_id == technician_id
        assert reader.get(User, technician_id).active is False
        audits = reader.scalars(
            select(AuditLog).where(AuditLog.action == "case.updated")
        ).all()
        assert [audit.after["responsible_id"] for audit in audits] == [technician_id]


@pytest.mark.parametrize("mutation", ["deactivate", "downgrade_role"])
def test_conversation_assignment_rejects_target_mutated_before_user_lock(mutation):
    actor_id, target_id, conversation_id = _seed_conversation_race()
    b_locked = threading.Event()
    allow_b_commit = threading.Event()
    b_finished = threading.Event()
    a_started = threading.Event()
    a_finished = threading.Event()
    a_pid: dict[str, int] = {}
    errors: dict[str, BaseException] = {}

    def mutate_first():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                user = session.scalar(
                    select(User).where(User.id == target_id).with_for_update()
                )
                _apply_user_mutation(user, mutation)
                session.flush()
                b_locked.set()
                if not allow_b_commit.wait(timeout=15):
                    raise RuntimeError("timed out waiting to commit target mutation")
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["b"] = exc
                session.rollback()
            finally:
                b_finished.set()

    def assign_conversation():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                a_pid["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                a_started.set()
                actor = session.get(User, actor_id)
                conversations.assign(
                    session,
                    conversation_id,
                    actor,
                    target_id,
                    0,
                    f"race-{mutation}",
                )
                session.commit()
            except BaseException as exc:
                errors["a"] = exc
                session.rollback()
            finally:
                a_finished.set()

    thread_b = threading.Thread(target=mutate_first)
    thread_b.start()
    assert b_locked.wait(timeout=10), "target mutation did not hold the user row lock"
    thread_a = threading.Thread(target=assign_conversation)
    thread_a.start()
    assert a_started.wait(timeout=10), "conversation assignment did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(a_pid["pid"], a_finished, timeout=10)
        assert outcome == "blocked", (
            "conversation assignment did not wait for the target user lock"
        )
    finally:
        allow_b_commit.set()
        _join(thread_a)
        _join(thread_b)

    assert "b" not in errors, errors.get("b")
    failure = errors.get("a")
    assert isinstance(failure, HTTPException), failure
    assert failure.status_code == 422
    assert failure.detail == "assignment target must be an active operator"
    assert getattr(failure, "response_error_code", None) is ErrorCode.INELIGIBLE_RESPONSIBLE
    with SessionLocal() as reader:
        conversation = reader.get(Conversation, conversation_id)
        assert conversation.responsible_id is None
        assert conversation.version == 0
        assert reader.scalars(
            select(AuditLog).where(AuditLog.action == "conversation.assignment_changed")
        ).all() == []


@pytest.mark.parametrize("mutation", ["deactivate", "downgrade_role"])
def test_conversation_assignment_locking_first_serializes_with_target_mutation(mutation):
    actor_id, target_id, conversation_id = _seed_conversation_race()
    parked = threading.Event()
    allow_commit = threading.Event()
    a_finished = threading.Event()
    b_ready = threading.Event()
    b_finished = threading.Event()
    b_pid: dict[str, int] = {}
    errors: dict[str, BaseException] = {}

    def assign_conversation():
        with SessionLocal() as session:
            seen = False

            def park_before_conversation_flush(sess, flush_context, instances):
                nonlocal seen
                if seen:
                    return
                pending_write = (
                    any(isinstance(obj, Conversation) for obj in sess.dirty)
                    or any(isinstance(obj, AuditLog) for obj in sess.new)
                )
                if not pending_write:
                    return
                seen = True
                parked.set()
                if not allow_commit.wait(timeout=15):
                    raise RuntimeError("timed out waiting to commit assignment")

            event.listen(session, "before_flush", park_before_conversation_flush)
            try:
                actor = session.get(User, actor_id)
                conversations.assign(
                    session,
                    conversation_id,
                    actor,
                    target_id,
                    0,
                    f"race-lock-first-{mutation}",
                )
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["a"] = exc
                session.rollback()
            finally:
                event.remove(session, "before_flush", park_before_conversation_flush)
                a_finished.set()

    def mutate_after_lock():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                b_pid["pid"] = session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                user = session.get(User, target_id)
                _apply_user_mutation(user, mutation)
                b_ready.set()
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors["b"] = exc
                session.rollback()
            finally:
                b_finished.set()

    thread_a = threading.Thread(target=assign_conversation)
    thread_a.start()
    assert parked.wait(timeout=10), "conversation assignment did not reach its pre-commit pause"
    thread_b = threading.Thread(target=mutate_after_lock)
    thread_b.start()
    assert b_ready.wait(timeout=10), "target mutation did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(b_pid["pid"], b_finished, timeout=10)
        assert outcome == "blocked", (
            "target mutation completed while assignment held the user lock"
        )
    finally:
        allow_commit.set()
        _join(thread_a)
        _join(thread_b)

    assert "a" not in errors, errors.get("a")
    assert "b" not in errors, errors.get("b")
    with SessionLocal() as reader:
        conversation = reader.get(Conversation, conversation_id)
        assert conversation.responsible_id == target_id
        assert conversation.version == 1
        target = reader.get(User, target_id)
        if mutation == "deactivate":
            assert target.active is False
        else:
            assert target.role is UserRole.TECNICO
        audits = reader.scalars(
            select(AuditLog).where(AuditLog.action == "conversation.assignment_changed")
        ).all()
        assert [audit.after["responsible_id"] for audit in audits] == [target_id]
