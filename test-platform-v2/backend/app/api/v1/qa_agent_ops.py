"""Companion QA Agent Ops API: Preflight, Explore, Self-Heal, Sources, Account Pool, Schedules.

Kept strictly < 10KB with zero ORM imports to comply with test_route_layer_orm_ban.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser, get_db, require_permission
from app.qa_agent import account_pool, scheduler, service
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["资深测试 AI Agent 运维与探索"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")
_manage = require_permission("execution:manage")


class PreflightIn(BaseModel):
    environment: str = "test"


class ExploreIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    start_url: str | None = None
    environment: str = "test"
    max_pages: int = Field(default=5, ge=1, le=15)


class CrystallizeIn(BaseModel):
    suite_id: str | None = None
    suite_name: str | None = None
    save_to_pack: bool = True


class SelfHealIn(BaseModel):
    case_id: str = Field(min_length=1, max_length=80)
    old_selector: str = ""
    new_selector: str = Field(default="", max_length=300)
    verify_run: bool = True
    adopt: bool = False


class AccountRegisterIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    role: str = Field(default="user", max_length=40)
    account_label: str = Field(min_length=1, max_length=120)
    secret_ref: str = Field(default="", max_length=160)


class AccountUnlockIn(BaseModel):
    note: str = Field(min_length=4, max_length=300)


class ScheduleCreateIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    suite_id: str = Field(min_length=1, max_length=120)
    name: str = Field(default="", max_length=200)
    environment: str = "test"
    interval_minutes: int = Field(default=60, ge=5, le=10080)
    max_runs: int = Field(default=0, ge=0, le=10000)
    human_confirmed: bool = False
    template_hash: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class ScheduleToggleIn(BaseModel):
    enabled: bool


@router.post("/packs/{slug}/preflight", response_model=R[dict])
def preflight(slug: str, body: PreflightIn, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.preflight_pack(db, current.project_id or 0, slug, environment=body.environment))


@router.post("/runs/{run_id}/cancel", response_model=R[dict])
def cancel_run(run_id: str, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.cancel_run(db, current.project_id or 0, current.user.id, run_id)
    db.commit()
    return R.ok(res)


@router.get("/runs/{run_id}/export-markdown", response_model=R[dict])
def export_markdown(run_id: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.export_run_markdown(db, current.project_id or 0, run_id))


@router.post("/explore", response_model=R[dict], status_code=201)
def explore(body: ExploreIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.launch_exploration(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=body.pack_slug,
        start_url=body.start_url,
        environment=body.environment,
        max_pages=body.max_pages,
    )
    db.commit()
    return R.ok(res)


@router.post("/runs/{run_id}/crystallize", response_model=R[dict])
def crystallize(run_id: str, body: CrystallizeIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.crystallize_exploration(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        suite_id=body.suite_id,
        suite_name=body.suite_name,
        save_to_pack=body.save_to_pack,
    )
    db.commit()
    return R.ok(res)


@router.post("/runs/{run_id}/self-heal", response_model=R[dict])
def self_heal(run_id: str, body: SelfHealIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.apply_self_heal(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        case_id=body.case_id,
        old_selector=body.old_selector,
        new_selector=body.new_selector,
        verify_run=body.verify_run,
        adopt=body.adopt,
    )
    db.commit()
    return R.ok(res)


@router.get("/sources", response_model=R[dict])
def list_sources(
    pack_slug: str | None = Query(default=None),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(service.list_project_sources(db, current.project_id or 0, pack_slug=pack_slug))


@router.get("/accounts", response_model=R[list[dict]])
def list_accounts(
    pack_slug: str | None = Query(default=None),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(account_pool.list_accounts(db, current.project_id or 0, pack_slug=pack_slug))


@router.post("/accounts", response_model=R[dict], status_code=201)
def register_account(body: AccountRegisterIn, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    res = account_pool.register_account(db, project_id=current.project_id or 0, **body.model_dump())
    db.commit()
    return R.ok(res)


@router.post("/accounts/{lease_id}/unlock", response_model=R[dict])
def unlock_account(lease_id: str, body: AccountUnlockIn, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    res = account_pool.unlock_account(db, project_id=current.project_id or 0, lease_id=lease_id, user_id=current.user.id, note=body.note)
    db.commit()
    return R.ok(res)


@router.get("/schedules", response_model=R[list[dict]])
def list_schedules(
    pack_slug: str | None = Query(default=None),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(scheduler.list_schedules(db, current.project_id or 0, pack_slug=pack_slug))


@router.post("/schedules", response_model=R[dict], status_code=201)
def create_schedule(body: ScheduleCreateIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = scheduler.create_schedule(db, project_id=current.project_id or 0, user_id=current.user.id, **body.model_dump())
    db.commit()
    return R.ok(res)


@router.post("/schedules/{schedule_id}/toggle", response_model=R[dict])
def toggle_schedule(schedule_id: str, body: ScheduleToggleIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = scheduler.toggle_schedule(db, project_id=current.project_id or 0, schedule_id=schedule_id, enabled=body.enabled)
    db.commit()
    return R.ok(res)


@router.post("/schedules/{schedule_id}/trigger", response_model=R[dict])
def trigger_schedule(schedule_id: str, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = scheduler.trigger_schedule(db, project_id=current.project_id or 0, user_id=current.user.id, schedule_id=schedule_id)
    db.commit()
    return R.ok(res)
