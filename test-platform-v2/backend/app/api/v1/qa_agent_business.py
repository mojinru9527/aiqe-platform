"""Project-scoped intake and reviewed business knowledge."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.qa_agent import onboarding
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["业务关系与持续学习"])
_manage = require_permission("project:manage")
_execute = require_permission("mission:execute")
_read = require_permission("mission:list")
_review = require_permission("knowledge:manage")


@router.post("/onboarding/complete", response_model=R[dict], dependencies=[Depends(_execute)])
def complete_onboarding(
    body: onboarding.IntakeRequest, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)
):
    if body.allow_private:
        require_permission("execution:manage")(current, db)
    return R.ok(onboarding.complete(db, current.project_id or 0, current.user.id, body))
