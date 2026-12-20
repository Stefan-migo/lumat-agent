"""Unit tests for the F2 customer domain contract (no database required)."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace

import pytest

from app.models import CustomerState
from app.services import customers, idempotency


def _locked_customer(state: CustomerState, *, customer_id: int = 7, archived: bool = False):
    return SimpleNamespace(
        id=customer_id,
        state=state,
        archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc) if archived else None,
    )


def _auth(**overrides):
    values = {
        "expected_state": CustomerState.FINALIZADO,
        "actor": "operator1",
        "channel": "panel",
        "reason": "new_cycle_confirmed",
        "operation": "cases.create",
        "approved_customer_id": 7,
        "relation": {"case_id": 99},
    }
    values.update(overrides)
    return customers.NewCycleAuthorization(**values)


def test_new_cycle_authorization_is_frozen_and_keeps_contract_fields():
    auth = customers.NewCycleAuthorization(
        CustomerState.FINALIZADO,
        "operator1",
        "panel",
        "new_cycle_confirmed",
        "cases.create",
    )
    assert auth.expected_state is CustomerState.FINALIZADO
    assert auth.actor == "operator1"
    assert auth.channel == "panel"
    assert auth.reason == "new_cycle_confirmed"
    assert auth.operation == "cases.create"
    assert auth.approved_customer_id is None
    assert auth.relation is None
    with pytest.raises(Exception):
        auth.actor = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    "state",
    [CustomerState.NUEVO, CustomerState.CONTACTADO, CustomerState.PENDIENTE,
     CustomerState.AGENDADO, CustomerState.EN_EVALUACION],
)
def test_authorize_closed_customer_work_returns_none_for_active_customer(state):
    customer = _locked_customer(state)
    assert customers.authorize_closed_customer_work(
        customer, operation="cases.create", authorization=None
    ) is None


@pytest.mark.parametrize(
    "state",
    [CustomerState.FINALIZADO, CustomerState.POSTVENTA, CustomerState.CANCELADO],
)
def test_authorize_closed_customer_work_requires_explicit_authorization(state):
    customer = _locked_customer(state)
    with pytest.raises(customers.NewCycleConfirmationRequired) as raised:
        customers.authorize_closed_customer_work(
            customer, operation="appointments.book", authorization=None
        )
    error = raised.value
    assert isinstance(error, ValueError)
    assert error.customer_id == 7
    assert error.state is state
    assert error.operation == "appointments.book"
    assert error.code == "new_cycle_confirmation_required"


def test_authorize_closed_customer_work_blocks_archived_even_with_authorization():
    customer = _locked_customer(CustomerState.FINALIZADO, archived=True)
    with pytest.raises(customers.CustomerArchivedError) as raised:
        customers.authorize_closed_customer_work(
            customer, operation="cases.create", authorization=_auth()
        )
    error = raised.value
    assert isinstance(error, ValueError)
    assert error.customer_id == 7
    assert error.state is CustomerState.FINALIZADO
    assert error.operation == "cases.create"
    assert error.code == "customer_archived"


def test_authorize_closed_customer_work_validates_state_customer_and_operation():
    customer = _locked_customer(CustomerState.FINALIZADO)
    auth = _auth()
    assert customers.authorize_closed_customer_work(
        customer, operation="cases.create", authorization=auth
    ) is auth

    with pytest.raises(customers.NewCycleAuthorizationInvalid) as stale:
        customers.authorize_closed_customer_work(
            customer,
            operation="cases.create",
            authorization=_auth(expected_state=CustomerState.CANCELADO),
        )
    assert stale.value.code == "new_cycle_authorization_invalid"
    assert stale.value.customer_id == 7
    assert stale.value.state is CustomerState.FINALIZADO

    with pytest.raises(customers.NewCycleAuthorizationInvalid):
        customers.authorize_closed_customer_work(
            customer,
            operation="cases.create",
            authorization=_auth(operation="appointments.book"),
        )

    with pytest.raises(customers.NewCycleAuthorizationInvalid):
        customers.authorize_closed_customer_work(
            customer,
            operation="cases.create",
            authorization=_auth(approved_customer_id=8),
        )


def test_request_id_reused_error_is_shared_and_exposes_attrs():
    assert idempotency.RequestIdReusedError is customers.RequestIdReusedError
    error = customers.RequestIdReusedError(
        "request_id reused",
        actor_id="5",
        operation="cases.create",
        request_id="req-1",
    )
    assert isinstance(error, ValueError)
    assert error.code == "request_id_reused"
    assert (error.actor_id, error.operation, error.request_id) == (
        "5", "cases.create", "req-1"
    )


class _Color(str, Enum):
    RED = "red"


def test_args_digest_is_canonical_and_excludes_request_and_confirm():
    base = {
        "customer_id": 4,
        "service": "reparacion",
        "amount": Decimal("1000"),
        "local_date": date(2026, 7, 15),
        "local_time": time(10, 30),
        "state": _Color.RED,
        "nested": {"b": 2, "a": 1},
    }
    reordered = {
        "nested": {"a": 1, "b": 2},
        "state": _Color.RED,
        "local_time": time(10, 30),
        "local_date": date(2026, 7, 15),
        "amount": Decimal("1000"),
        "service": "reparacion",
        "customer_id": 4,
    }
    assert idempotency.success_args_digest(base) == idempotency.success_args_digest(reordered)
    assert idempotency.challenge_args_digest(base) == idempotency.challenge_args_digest(reordered)

    with_request = {**base, "request_id": "req-1"}
    with_request_other = {**base, "request_id": "req-2"}
    assert idempotency.success_args_digest(with_request) == idempotency.success_args_digest(base)
    assert idempotency.challenge_args_digest(with_request_other) == idempotency.challenge_args_digest(base)

    confirmed = {**base, "confirm_new_cycle": True}
    unconfirmed = {**base, "confirm_new_cycle": False}
    assert idempotency.success_args_digest(confirmed) != idempotency.success_args_digest(unconfirmed)
    assert idempotency.challenge_args_digest(confirmed) == idempotency.challenge_args_digest(unconfirmed)

    # Changing a real base argument changes both digests.
    changed = {**base, "amount": Decimal("2000")}
    assert idempotency.challenge_args_digest(changed) != idempotency.challenge_args_digest(base)
