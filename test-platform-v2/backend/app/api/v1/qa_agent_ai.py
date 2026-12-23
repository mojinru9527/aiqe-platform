"""Companion QA Agent AI & Workflow API:
- Natural-language task planning & dispatch (/nl-dispatch)
- AI DOM-based locator self-heal proposal (/runs/{run_id}/self-heal/propose)
- Failed-only one-click retest + round diff (/runs/{run_id}/retest)
- Mark failed case as known issue -> NoiseRule (/runs/{run_id}/mark-known-issue)
- Single-step trial execution (/packs/{slug}/suites/{suite_id}/steps/{step_id}/trial)
- Business Oracle rules CRUD (/packs/{slug}/business-rules)
- Lanhu & Webhook/Feishu/DingTalk integrations (/packs/{slug}/integrations, /test-notify, /sync-lanhu)

Strictly < 12KB with zero ORM imports to comply with test_route_layer_orm_ban.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser, get_db, require_permission
from app.qa_agent import service
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["资深测试 AI Agent 智能闭环"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")
_manage = require_permission("execution:manage")


class NlDispatchIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    instruction: str = Field(min_length=2, max_length=1600)
    plan_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    execute: bool = False
    human_confirmed: bool = False
    async_mode: bool = False
    client_target: str | None = None


class SelfHealProposeIn(BaseModel):
    case_id: str = Field(min_length=1, max_length=80)
    old_selector: str = ""


class MarkKnownIssueIn(BaseModel):
    case_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=3, max_length=500)
    ttl_days: int = Field(default=14, ge=1, le=90)


class BusinessRuleIn(BaseModel):
    rule_id: str = Field(default="", max_length=60)
    title: str = Field(min_length=1, max_length=120)
    detail: str = Field(min_length=1, max_length=800)


class PackIntegrationsIn(BaseModel):
    lanhu_project: str | None = None
    notifications: dict | None = None


class AgentTaskIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=64)
    instruction: str = Field(min_length=2, max_length=1600)
    environment: str = Field(default="test", max_length=32)
    async_mode: bool = True
    client_target: str = Field(default="desktop_chromium", max_length=80)


class RequirementPlanIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=64)
    requirement_text: str = Field(default="", max_length=6000)
    requirement_id: int | None = None
    lanhu_job_id: int | None = None


class CrystallizeAgentIn(BaseModel):
    suite_id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    promote_to_pack: bool = True


@router.post("/nl-dispatch", response_model=R[dict])
def nl_dispatch(body: NlDispatchIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.nl_dispatch(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=body.pack_slug,
        instruction=body.instruction,
        execute=body.execute,
        plan_digest=body.plan_digest,
        human_confirmed=body.human_confirmed,
        async_mode=body.async_mode,
        client_target=body.client_target,
    )
    db.commit()
    return R.ok(res)


@router.post("/runs/{run_id}/self-heal/propose", response_model=R[dict])
def propose_self_heal(run_id: str, body: SelfHealProposeIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.propose_self_heal(
        db,
        project_id=current.project_id or 0,
        run_id=run_id,
        case_id=body.case_id,
        old_selector=body.old_selector,
    )
    return R.ok(res)


@router.post("/runs/{run_id}/retest", response_model=R[dict], status_code=201)
def retest_run(run_id: str, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.retest_failed_cases(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
    )
    db.commit()
    return R.ok(res)


@router.post("/runs/{run_id}/mark-known-issue", response_model=R[dict], status_code=201)
def mark_known_issue(run_id: str, body: MarkKnownIssueIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.mark_case_as_known_issue(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        case_id=body.case_id,
        reason=body.reason,
        ttl_days=body.ttl_days,
    )
    db.commit()
    return R.ok(res)


@router.post("/packs/{slug}/suites/{suite_id}/steps/{step_id}/trial", response_model=R[dict], status_code=201)
def trial_step(slug: str, suite_id: str, step_id: str, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.trial_single_step(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=slug,
        suite_id=suite_id,
        step_id=step_id,
    )
    db.commit()
    return R.ok(res)


@router.post("/packs/{slug}/business-rules", response_model=R[list[dict]])
def upsert_business_rule(slug: str, body: BusinessRuleIn, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    res = service.upsert_business_rule(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=slug,
        rule_id=body.rule_id,
        title=body.title,
        detail=body.detail,
    )
    db.commit()
    return R.ok(res)


@router.delete("/packs/{slug}/business-rules/{rule_id}", response_model=R[list[dict]])
def delete_business_rule(slug: str, rule_id: str, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    res = service.delete_business_rule(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=slug,
        rule_id=rule_id,
    )
    db.commit()
    return R.ok(res)


@router.post("/packs/{slug}/integrations", response_model=R[dict])
def update_integrations(slug: str, body: PackIntegrationsIn, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    res = service.update_pack_integrations(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=slug,
        lanhu_project=body.lanhu_project,
        notifications=body.notifications,
    )
    db.commit()
    return R.ok(res)


@router.post("/packs/{slug}/test-notify", response_model=R[dict])
def test_notify(slug: str, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    return R.ok(service.test_pack_notification(db, project_id=current.project_id or 0, pack_slug=slug))


@router.get("/packs/{slug}/sync-lanhu", response_model=R[dict])
def sync_lanhu(slug: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.sync_pack_lanhu_sources(db, project_id=current.project_id or 0, pack_slug=slug))


@router.post("/agent-task", response_model=R[dict], status_code=201)
def launch_agent_task(body: AgentTaskIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.launch_agent_task(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=body.pack_slug,
        instruction=body.instruction,
        environment=body.environment,
        async_mode=body.async_mode,
        client_target=body.client_target,
    )
    db.commit()
    return R.ok(res)


@router.get("/packs/{slug}/knowledge-overview", response_model=R[dict])
def pack_knowledge_overview(slug: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.get_pack_knowledge_overview(db, project_id=current.project_id or 0, pack_slug=slug))


@router.post("/requirement-plan", response_model=R[dict])
def requirement_plan(body: RequirementPlanIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.plan_requirement_tests(
        db,
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        requirement_text=body.requirement_text,
        requirement_id=body.requirement_id,
        lanhu_job_id=body.lanhu_job_id,
    )
    return R.ok(res)


@router.post("/runs/{run_id}/crystallize-agent", response_model=R[dict], status_code=201)
def crystallize_agent_run(run_id: str, body: CrystallizeAgentIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    res = service.crystallize_agent_run(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        suite_id=body.suite_id,
        name=body.name,
        description=body.description,
        promote_to_pack=body.promote_to_pack,
    )
    db.commit()
    return R.ok(res)
