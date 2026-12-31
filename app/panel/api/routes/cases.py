"""Panel JSON API cases (B3/T3.2; PDW-API, PDW-API-3, D4, D8).

Thin JSON wrappers over `app/services/cases.py` + `app/services/notify.py`:

- GET  /cases            -> {"cases": [...], "users": [{id,username}]}
                           open cases (HH-4, escalated first) with the
                           customer embedded per case (D8)
- POST /cases/{id}/update -> {"ok", "case"} (AP-5 status + nullable
                           responsible + amount + priority, audited with the actor)
- POST /cases/{id}/ack   -> {"ok", "acknowledged", "case"} (EM-4 atomic emergency ack)

No new business logic; the mutation audits are the existing service calls
(SH-5). The /update route deliberately passes the `responsible_id` "keep vs
clear" sentinel through: omitting the field keeps the assignment, `null`
explicitly clears it (service `_UNSET` contract). Errors are JSON
{"detail": ...} (PDW-API-3): 401 from the JSON-401 dep (D4, PDW-AUTH-1), 404
for a missing case. No redirects, no CORS (D1).

F3 U1 (P-13, P-07): a case write that leaves the domain vocabulary, the amount
contract or the service text rules answers **HTTP 422** with the U0 `error`
channel (`INVALID_CASE_STATUS`, `INVALID_CASE_PRIORITY`, `INVALID_AMOUNT`,
`INVALID_SERVICE`). It is raised as a `DomainError`, so it carries the channel
without opting any panel prefix into the legacy envelope allow-list, and the
`detail` string is the domain validator's static message.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.errors import CodedDomainError, ErrorCode
from app.models import Customer, User
from app.panel.api.deps import require_operator_json
from app.panel.api.serializers import (
    to_assignable_user_dict,
    to_case_dict,
    to_customer_dict,
)
from app.panel.deps import get_db
from app.services import cases as cases_service
from app.services import customers as customers_service
from app.services import users as users_service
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
    # amount stays untyped on purpose: the domain validator owns the money
    # contract (P-07), so a non-canonical value must reach it and be refused
    # with its own catalog code instead of a generic body error. The old
    # `float` annotation coerced ints and booleans before validation.
    amount: object = _UNSET
    priority: str | None | object = _UNSET
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    confirm_new_cycle: bool = False

    @field_validator("request_id")
    @classmethod
    def _request_id_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("request_id must not be empty")
        return value


class ManualCaseBody(BaseModel):
    customer_id: int
    service: str
    summary: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    confirm_new_cycle: bool = False

    @field_validator("request_id")
    @classmethod
    def _request_id_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("request_id must not be empty")
        return value


def _state_value(state) -> str | None:
    return state.value if hasattr(state, "value") else state


_CASE_FIELD_ERROR_CODES = frozenset({
    ErrorCode.INVALID_CASE_STATUS,
    ErrorCode.INVALID_CASE_PRIORITY,
    ErrorCode.INVALID_AMOUNT,
    ErrorCode.INVALID_SERVICE,
    ErrorCode.INELIGIBLE_RESPONSIBLE,
})


def _case_validation_http(exc: cases_service.CaseValidationError) -> Exception:
    """Translate a case write refusal into this channel's representation.

    The U1 field refusals reach the client as HTTP 422 with the U0 `error`
    channel (raised as a `DomainError`, which always carries it): no prefix is
    added to the envelope allow-list and no unrelated panel route changes.
    """
    if exc.code in _CASE_FIELD_ERROR_CODES:
        return CodedDomainError(exc.code, str(exc))
    return HTTPException(
        status_code=400,
        detail={
            "code": "invalid_case",
            "message": "No se pudo crear el caso con los datos ingresados.",
        },
    )


def _archived_detail(operation: str) -> dict:
    action = {
        "panel.cases.create": "crear un caso nuevo",
        "panel.cases.update": "reabrir el caso",
        "panel.appointments.create": "agendar una nueva visita",
        "panel.customers.merge": "fusionar clientes",
    }.get(operation, "iniciar trabajo nuevo")
    return {
        "code": "customer_archived",
        "message": f"Este cliente está archivado. Desarchívalo explícitamente antes de {action}.",
    }


def _new_cycle_detail(operation: str, exc) -> dict:
    state = _state_value(exc.state) or "cerrado"
    action = {
        "panel.cases.create": "crear un nuevo caso",
        "panel.cases.update": "reabrir este caso",
        "panel.appointments.create": "agendar una nueva visita",
        "panel.customers.merge": "completar la fusión",
    }.get(operation, "realizar la operación")
    if getattr(exc, "stale", False):
        message = (
            "La situación del cliente cambió desde que se mostró la confirmación. "
            f"Para {action} se iniciará un nuevo ciclo de atención sobre su estado actual "
            f"({state}). ¿Desea continuar?"
        )
    elif operation == "panel.customers.merge":
        message = (
            f"El cliente superviviente tiene su ciclo de atención {state} y recibirá "
            f"trabajo abierto. Para {action} se iniciará un nuevo ciclo de atención. "
            "¿Desea continuar?"
        )
    elif operation == "panel.cases.update":
        message = (
            f"Este caso pertenece a un cliente {state}. Al reabrirlo, el cliente volverá "
            "a tener atención activa. Se conservará el historial del caso."
        )
    else:
        message = (
            f"Este cliente tiene su ciclo de atención {state}. Para {action} se iniciará "
            "un nuevo ciclo de atención. ¿Desea continuar?"
        )
    detail = {"code": "new_cycle_confirmation_required", "message": message}
    if state:
        detail["customer_state"] = state
    return detail


def _request_id_reused_detail() -> dict:
    return {
        "code": "request_id_reused",
        "message": (
            "Ya se procesó una solicitud con este identificador pero con datos distintos. "
            "Actualiza los datos e inténtalo nuevamente."
        ),
    }


def _case_or_404(session: Session, case_id: int) -> cases_service.Case:
    case = session.get(cases_service.Case, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="case not found")
    return case


@router.get("/cases")
def cases_list(
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Open cases (escalated first) with customer embedded + assignable users."""
    rows = cases_service.list_open_cases(session)  # list[tuple[Case, Customer]]
    assignable = users_service.list_assignable_users(
        session, domain="cases", actor=current, limit=None
    )
    return {
        "cases": [
            {**to_case_dict(case), "customer": to_customer_dict(customer)}
            for case, customer in rows
        ],
        "users": [to_assignable_user_dict(u) for u in assignable],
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
    operation = "panel.cases.create"
    try:
        case = cases_service.create_manual_case(
            session,
            body.customer_id,
            body.service,
            summary=body.summary,
            actor=current.username,
            actor_id=current.id,
            operation=operation,
            request_id=body.request_id,
            confirm_new_cycle=body.confirm_new_cycle,
        )
    except customers_service.CustomerArchivedError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=_archived_detail(operation)) from exc
    except customers_service.NewCycleConfirmationRequired as exc:
        session.commit()
        raise HTTPException(
            status_code=409, detail=_new_cycle_detail(operation, exc)
        ) from exc
    except customers_service.RequestIdReusedError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail=_request_id_reused_detail()
        ) from exc
    except cases_service.CaseValidationError as exc:
        session.rollback()
        if str(exc) == "customer not found":
            raise HTTPException(status_code=404, detail="customer not found") from exc
        raise _case_validation_http(exc) from exc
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
    operation = "panel.cases.update"
    # AP-5: a request with no field at all still records the operator's action, which is why the
    # status/responsible/amount service keeps running for it. A priority-only request without a
    # request_id is audited by the priority writer itself, so calling that service there would add a
    # second, empty entry. A request_id still has to reach the transactional idempotency gate (S13):
    # replays must not duplicate audits and incompatible reuse must fail with 409 request_id_reused.
    try:
        if has_case_fields or body.priority is _UNSET or body.request_id is not None:
            cases_service.update_case(
                session,
                case,
                status=body.status,
                responsible_id=body.responsible_id,
                amount=body.amount,
                actor=current.username,
                actor_id=current.id,
                operation=operation,
                request_id=body.request_id,
                confirm_new_cycle=body.confirm_new_cycle,
                request_args={
                    "priority": "unchanged" if body.priority is _UNSET else body.priority
                },
                priority=body.priority,
            )
        elif body.priority is not _UNSET:
            # Priority-only request without request_id: the priority writer audits
            # it on its own and update_case stays untouched (one audit, not two).
            cases_service.set_case_priority(
                session, case, body.priority, actor=current.username
            )
    except customers_service.CustomerArchivedError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=_archived_detail(operation)) from exc
    except customers_service.NewCycleConfirmationRequired as exc:
        session.commit()
        raise HTTPException(
            status_code=409, detail=_new_cycle_detail(operation, exc)
        ) from exc
    except customers_service.RequestIdReusedError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail=_request_id_reused_detail()
        ) from exc
    except cases_service.CaseValidationError as exc:
        session.rollback()
        raise _case_validation_http(exc) from exc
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
    """EM-4: atomically acknowledge an emergency case from the panel (audited)."""
    case = _case_or_404(session, case_id)
    try:
        acknowledged = acknowledge_case(session, case, actor=current.username)
    except cases_service.CaseValidationError as exc:
        session.rollback()
        raise CodedDomainError(exc.code, str(exc)) from exc
    session.refresh(case)
    session.commit()
    return {"ok": True, "acknowledged": acknowledged, "case": to_case_dict(case)}
