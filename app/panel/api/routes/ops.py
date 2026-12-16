"""Read-only ops health endpoint (Feature 0 T2, S3-S5)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.models import User
from app.panel.api.deps import require_admin_json
from app.panel.deps import get_db
from app.services.ops_health import health_snapshot

router = APIRouter(tags=["panel-api-ops"])


@router.get("/ops/health")
def ops_health(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    return health_snapshot(session)
