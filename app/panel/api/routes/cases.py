"""Panel JSON API cases (B3/T3.2; PDW-API, PDW-API-3, D4, D8).

Thin JSON wrappers over `app/services/cases.py` + `app/services/notify.py`:

- GET  /cases            -> {"cases": [...], "users": [{id,username}]}
                           open cases (HH-4, escalated first) with the
                           customer embedded per case (D8)
- POST /cases/{id}/update -> {"ok", "case"} (AP-5 status + nullable
                           responsible + amount + priority, audited with the actor)
- POST /cases/{id}/ack   -> {"ok", "case"} (EM-4 emergency ack, audited)

No new business logic; the mutation audits are the existing service calls
(SH-5). The /update route deliberately passes the `responsible_id` "keep vs
clear" sentinel through: omitting the field keeps the assignment, `null`
explicitly clears it (service `_UNSET` contract). Errors are JSON
{"detail": ...} (PDW-API-3): 401 from the JSON-401 dep (D4, PDW-AUTH-1), 404
for a missing case. No redirects, no CORS (D1).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Customer, User
from app.panel.api.deps import require_operator_json
from app.panel.api.serializers import to_case_dict, to_customer_dict, to_user_dict
from app.panel.deps import get_db
from app.services import cases as cases_service
from app.services.audit import record_audit
from app.services.notify import acknowledge_case

router = APIRouter(tags=["panel-api-cases"])

# Reuse the service's keep-vs-clear sentinel (app/services/cases.py): the body
# field defaults to it so "omitted" keeps the current value, while an
# explicit `null` clears it. Must be the SAME object instance the service
# checks with `is`, not a local copy.
_UNSET = cases_service._UNSET


class CaseUpdateBody(BaseModel):
    status: str | None = None
    responsible_id: int | None | object = _UNSET
    amount: float | None | object = _UNSET
    priority: str | None | object = _UNSET


class ManualCaseBody(BaseModel):
    customer_id: int
    service: str
    summary: str | None = None


def _case_or_404(session: Session, case_id: int) -> cases_service.Case:
    case = session.get(cases_service.Case, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="case not found")
    return case


def _set_priority(session: Session, case: cases_service.Case, priority: str | None, *, actor: str) -> None:
    """Write the case priority under the same audited contract `update_case` uses (SH-5).

    `update_case` owns status/responsible/amount only, and its snapshot would not name a priority
    change, so the field gets its own `case.updated` entry instead of a silent write.
    """
    if case.priority == priority:
        return
    before = case.priority
    case.priority = priority
    record_audit(
        session,
        actor=actor,
        action="case.updated",
        entity="case",
        entity_id=str(case.id),
        before={"priority": before},
        after={"priority": priority},
    )
    session.flush()


@router.get("/cases")
def cases_list(
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Open cases (escalated first) with customer embedded + users (D8)."""
    rows = cases_service.list_open_cases(session)  # list[tuple[Case, Customer]]
    users = session.scalars(select(User).order_by(User.username)).all()
    return {
        "cases": [
            {**to_case_dict(case), "customer": to_customer_dict(customer)}
            for case, customer in rows
        ],
        "users": [to_user_dict(u) for u in users],
    }


@router.post("/cases")
def case_create(
    body: ManualCaseBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Create an open case entered directly by the operator."""
    if session.get(Customer, body.customer_id) is None:
        raise HTTPException(status_code=404, detail="customer not found")
    case = cases_service.create_manual_case(
        session, body.customer_id, body.service, summary=body.summary
    )
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}


@router.post("/cases/{case_id}/update")
def case_update(
    case_id: int,
    body: CaseUpdateBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """AP-5: update case status, responsible, amount or priority; omitted fields keep their value.

    Every field is independent. `status=None` keeps the current status; an omitted
    `responsible_id` / `amount` keeps the stored value while an explicit `null` clears it (the
    service's `_UNSET` sentinel); an omitted `priority` keeps it and an explicit `null` clears it.
    A request that carries one field therefore writes one field and leaves the rest untouched —
    the ficha's in-place controls rely on exactly that.
    """
    case = _case_or_404(session, case_id)
    has_case_fields = (
        body.status is not None or body.responsible_id is not _UNSET or body.amount is not _UNSET
    )
    # AP-5: a request with no field at all still records the operator's action, which is why the
    # status/responsible/amount service keeps running for it. A priority-only request is audited by
    # the priority writer itself, so calling that service there would add a second, empty entry.
    if has_case_fields or body.priority is _UNSET:
        cases_service.update_case(
            session,
            case,
            status=body.status,
            responsible_id=body.responsible_id,
            amount=body.amount,
            actor=current.username,
        )
    if body.priority is not _UNSET:
        _set_priority(session, case, body.priority, actor=current.username)
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}


@router.post("/cases/{case_id}/archive")
def case_archive(
    case_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    case = _case_or_404(session, case_id)
    try:
        cases_service.archive_case(session, case, actor=current.username)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}


@router.post("/cases/{case_id}/unarchive")
def case_unarchive(
    case_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    case = _case_or_404(session, case_id)
    cases_service.unarchive_case(session, case, actor=current.username)
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}


@router.post("/cases/{case_id}/evaluation")
def case_start_evaluation(
    case_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Start case evaluation once, recording its operator and timestamp."""
    case = _case_or_404(session, case_id)
    try:
        cases_service.start_case_evaluation(session, case, actor=current.username)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}


@router.post("/cases/{case_id}/ack")
def case_ack(
    case_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """EM-4: acknowledge an emergency case from the panel (audited)."""
    case = _case_or_404(session, case_id)
    acknowledge_case(session, case, actor=current.username)
    session.commit()
    return {"ok": True, "case": to_case_dict(case)}
