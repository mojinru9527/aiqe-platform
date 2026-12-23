"""VNext.15 Onboarding Discovery, One-Click Preflight & Release Version Governance API.

Zero ORM imports and < 12KB to satisfy test_route_layer_orm_ban.py.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.qa_agent import governance_store
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["Senior QA Agent 项目接入与版本治理"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class OnboardingDiscoverIn(BaseModel):
    target_url: str = Field(min_length=4, max_length=500)
    api_url: str = Field(default="", max_length=500)
    admin_url: str = Field(default="", max_length=500)
    max_routes: int = Field(default=20, ge=1, le=50)


class OnboardingPreflightIn(BaseModel):
    pack_slug: str = Field(default="", max_length=80)
    environment: str = Field(default="test", max_length=32)
    urls: dict[str, str] = Field(default_factory=dict)
    auth_slots: list[str] = Field(default_factory=list)
    denied_paths: list[str] = Field(default_factory=list)


class ReleaseVersionCreateIn(BaseModel):
    version_code: str = Field(min_length=1, max_length=64)
    title: str = Field(default="", max_length=240)
    pack_slug: str = Field(min_length=1, max_length=80)


class ReleaseVersionSignoffIn(BaseModel):
    status: Literal["GO", "CONDITIONAL_GO", "NO_GO"]
    sign_note: str = Field(default="", max_length=2000)
    waiver: dict[str, Any] = Field(default_factory=dict)


@router.post("/onboarding/discover", response_model=R[dict])
def discover_onboarding(body: OnboardingDiscoverIn, current: CurrentUser = Depends(_execute)):
    _ = current
    res = governance_store.discover_onboarding_site(
        target_url=body.target_url,
        api_url=body.api_url,
        admin_url=body.admin_url,
        max_routes=body.max_routes,
    )
    return R.ok(res)


@router.post("/onboarding/preflight", response_model=R[dict])
def preflight_onboarding(
    body: OnboardingPreflightIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = governance_store.run_onboarding_preflight(
        db,
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        environment=body.environment,
        urls=body.urls,
        auth_slots=body.auth_slots,
        denied_paths=body.denied_paths,
    )
    return R.ok(res)


@router.get("/versions", response_model=R[dict])
def list_versions(
    pack_slug: str | None = Query(default=None, max_length=80),
    status: Literal["TESTING", "GO", "CONDITIONAL_GO", "NO_GO"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = governance_store.list_release_versions(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        status=status,
        limit=limit,
    )
    return R.ok(res)


@router.post("/versions", response_model=R[dict])
def create_version(
    body: ReleaseVersionCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = governance_store.create_release_version(
        db,
        project_id=current.project_id or 0,
        version_code=body.version_code,
        title=body.title,
        pack_slug=body.pack_slug,
    )
    return R.ok(res)


@router.post("/versions/{version_id}/signoff", response_model=R[dict])
def signoff_version(
    version_id: str,
    body: ReleaseVersionSignoffIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    signer = (
        getattr(current, "username", "")
        or getattr(current, "email", "")
        or f"user:{getattr(current, 'user_id', 0)}"
    )
    res = governance_store.signoff_release_version(
        db,
        project_id=current.project_id or 0,
        version_id=version_id,
        status=body.status,
        signed_by=str(signer),
        sign_note=body.sign_note,
        waiver=body.waiver,
    )
    return R.ok(res)
