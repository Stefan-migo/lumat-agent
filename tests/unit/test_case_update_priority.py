"""POST /panel/api/cases/{id}/update accepts a priority-only partial update (S6, F3).

The ficha's case card turns `Prioridad` into a chip-dropdown, so the last field the classification
writes becomes editable in the panel. The route's own contract is that every field is optional and an
omitted field keeps what the case already holds (`app/panel/api/routes/cases.py`): a priority-only
request must therefore write the priority and leave status, responsible and amount untouched, and a
request without `priority` must never touch it.

These are handler-level tests: they drive `case_update` with a recording session and a stubbed
service call, so no database is needed for the partial-update contract itself.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.panel.api.routes import cases as cases_route


class _RecordingSession:
    """The minimum a session has to offer to this handler: get, add, flush, commit."""

    def __init__(self, rows: dict[int, SimpleNamespace]) -> None:
        self._rows = rows
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

    def get(self, _model, key):
        return self._rows.get(key)

    def add(self, entry) -> None:
        self.added.append(entry)

    def flush(self) -> None:
        self.flushed += 1

    def commit(self) -> None:
        self.committed += 1


def _case(**overrides) -> SimpleNamespace:
    """A case row with every attribute `to_case_dict` reads."""
    row = {
        "id": 2,
        "conversation_id": 1,
        "customer_id": 7,
        "created_at": None,
        "service": "Reparación de calefón",
        "amount": 125000.0,
        "priority": "alta",
        "status": "abierto",
        "emergency": False,
        "responsible_id": 9,
        "summary": "Motivo: el calefón no enciende.",
        "escalated_at": None,
        "closed_at": None,
        "evaluation_started_at": None,
        "evaluation_started_by": None,
        "archived_at": None,
        "acknowledged_at": None,
        "ack_by": None,
    }
    row.update(overrides)
    return SimpleNamespace(**row)


@pytest.fixture
def operator() -> SimpleNamespace:
    return SimpleNamespace(id=1, username="operador")


@pytest.fixture
def service_calls(monkeypatch):
    """Record `cases_service.update_case` calls instead of touching the database."""
    calls: list[dict] = []

    def fake_update_case(_session, case, **kwargs):
        calls.append(kwargs)
        return case

    monkeypatch.setattr(cases_route.cases_service, "update_case", fake_update_case)
    return calls


def test_priority_only_update_leaves_every_other_field_untouched(service_calls, operator):
    case = _case()
    session = _RecordingSession({2: case})

    result = cases_route.case_update(
        2, cases_route.CaseUpdateBody(priority="urgente"), session=session, current=operator
    )

    # The status/responsible/amount branch never runs, so no stored value can be echoed back.
    assert service_calls == []
    assert (case.status, case.responsible_id, case.amount) == ("abierto", 9, 125000.0)
    assert case.summary == "Motivo: el calefón no enciende."
    assert case.priority == "urgente"
    assert result["ok"] is True
    assert result["case"]["priority"] == "urgente"
    assert session.committed == 1


def test_priority_only_update_records_one_audited_change_with_the_operator(service_calls, operator):
    case = _case(priority="alta")
    session = _RecordingSession({2: case})

    cases_route.case_update(
        2, cases_route.CaseUpdateBody(priority="baja"), session=session, current=operator
    )

    assert len(session.added) == 1
    entry = session.added[0]
    assert (entry.actor, entry.action, entry.entity, entry.entity_id) == (
        "operador",
        "case.updated",
        "case",
        "2",
    )
    assert entry.before == {"priority": "alta"}
    assert entry.after == {"priority": "baja"}


def test_status_and_priority_together_keep_both_partial_updates(service_calls, operator):
    case = _case(status="abierto")
    session = _RecordingSession({2: case})

    cases_route.case_update(
        2, cases_route.CaseUpdateBody(status="cerrado", priority="media"), session=session, current=operator
    )

    # The existing status path still receives the same sentinels, so an omitted field stays
    # omitted, and the priority travels into the same service call (one idempotent gate).
    assert service_calls == [
        {
            "status": "cerrado",
            "responsible_id": cases_route._UNSET,
            "amount": cases_route._UNSET,
            "actor": "operador",
            "actor_id": 1,
            "operation": "panel.cases.update",
            "request_id": None,
            "confirm_new_cycle": False,
            "request_args": {"priority": "media"},
            "priority": "media",
        }
    ]
    # The handler delegates the priority write to the service, inside the same gate.
    assert case.priority == "alta"


def test_a_request_without_priority_keeps_the_stored_priority(service_calls, operator):
    case = _case(priority="alta")
    session = _RecordingSession({2: case})

    cases_route.case_update(
        2, cases_route.CaseUpdateBody(amount=90000), session=session, current=operator
    )

    assert case.priority == "alta"
    assert session.added == []
    assert [call["amount"] for call in service_calls] == [90000]


def test_an_explicit_null_priority_clears_it_like_the_other_nullable_fields(service_calls, operator):
    case = _case(priority="alta")
    session = _RecordingSession({2: case})

    cases_route.case_update(
        2, cases_route.CaseUpdateBody(priority=None), session=session, current=operator
    )

    assert case.priority is None
    assert service_calls == []
    assert session.added[0].after == {"priority": None}


def test_an_unchanged_priority_is_not_audited_again(service_calls, operator):
    case = _case(priority="alta")
    session = _RecordingSession({2: case})

    cases_route.case_update(
        2, cases_route.CaseUpdateBody(priority="alta"), session=session, current=operator
    )

    assert case.priority == "alta"
    assert session.added == []
    assert session.committed == 1


def test_update_without_any_field_is_still_audited(service_calls, operator):
    """AP-5: a body that names no field still records the operator's action.

    The status/responsible/amount service is what writes that audit entry, so it must keep running
    for an empty body — the priority writer audits only its own field.
    """
    case = _case()
    session = _RecordingSession({2: case})

    cases_route.case_update(2, cases_route.CaseUpdateBody(), session=session, current=operator)

    assert len(service_calls) == 1
    assert service_calls[0]["status"] is None
    assert service_calls[0]["responsible_id"] is cases_route._UNSET
    assert service_calls[0]["amount"] is cases_route._UNSET
    assert service_calls[0]["actor"] == "operador"
    assert case.priority == "alta"
    assert session.committed == 1

