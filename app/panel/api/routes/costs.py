"""Panel JSON API cost history (F4.2 T2 — S14).

Admin-only read-only endpoint:

- GET /costs/history?range=day|week|month|year|custom[&from=YYYY-MM-DD&to=YYYY-MM-DD]
  -> historical estimated spend from the measurement ledger + read-only legacy
  reconstruction + Meta message costs.

Role enforcement server-side (PDW-API-4): `require_admin_json` -> operador 403
JSON; unauthenticated 401 {"detail":"unauthorized"} no redirect (D4,
PDW-AUTH-1). Invalid range/dates return 422.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.models import User
from app.panel.api.deps import require_admin_json
from app.panel.deps import get_db
from app.services import cost_history

router = APIRouter(tags=["panel-api-costs"])


@router.get("/costs/history")
def costs_history_route(
    range_name: str = Query(..., alias="range"),
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    session: Session = Depends(get_db),
    _user: User = Depends(require_admin_json),
) -> dict:
    """Estimated historical spend for the selected period (admin only)."""
    try:
        return cost_history.get_cost_history(
            session,
            range_name=range_name,
            from_date=from_date,
            to_date=to_date,
        )
    except cost_history.CostHistoryValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
