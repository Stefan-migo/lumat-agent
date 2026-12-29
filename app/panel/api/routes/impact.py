"""Panel JSON API shared impact query (F3 U3; P-05).

    GET /panel/api/impact?entity=customer|user|conversation&id=<id>

Read-only and side-effect free: returns the aggregated operational commitments
for one authorized entity. The response is informational only — it never blocks
an operation, never cancels or reassigns anything, and never replaces the
validation each operation performs when it executes.

Authorization follows the panel surface it supports: an authenticated panel user
is required, technicians get 403 for every entity, and ``entity=user`` (user
lifecycle operations) is admin-only. Unknown entity kinds are 422 and missing
resources are 404 with the U0 error channel; the authorization check runs before
any lookup, so an unauthorized actor never learns whether a resource exists.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.errors import CodedDomainError, ErrorCode
from app.models import User
from app.panel.api.deps import require_user_json
from app.panel.deps import get_db
from app.services import impact

router = APIRouter(tags=["panel-api-impact"])


@router.get("/impact")
def get_impact(
    entity: str = Query(...),
    id: int = Query(...),
    session: Session = Depends(get_db),
    current: User = Depends(require_user_json),
) -> dict:
    """Return the informational impact counts for one entity (read-only)."""
    if current.role.value not in {"admin", "operador"}:
        raise CodedDomainError(ErrorCode.FORBIDDEN, "panel role required")
    normalized = impact.validate_impact_entity(entity)
    if normalized == "user" and current.role.value != "admin":
        raise CodedDomainError(ErrorCode.FORBIDDEN, "admin role required")
    return impact.impact_for(session, normalized, id)
