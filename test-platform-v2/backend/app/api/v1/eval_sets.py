"""Senior QA Evaluator REST API: Eval Sets, Risk Waivers, and Cross-Version KB Patches.

Strictly zero ORM imports; thin route layer delegating to `app.services.eval`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.core.target_env import default_pack_slug
from app.schemas.common import R
from app.services.eval import eval_generator, eval_service

router = APIRouter(tags=["资深测评师-评测集与知识演化"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")
_kb_read = require_permission("knowledge:view")
_kb_manage = require_permission("knowledge:manage")


class EvalSetGenerateIn(BaseModel):
    pack_slug: str = Field(default_factory=default_pack_slug, min_length=1, max_length=80)
    title: str = Field(default="", max_length=200)
    requirement_text: str = Field(default="", max_length=12000)
    requirement_id: int | None = None
    lanhu_job_id: int | None = None
    version_task_id: int | None = None
    target_version: str = Field(default="", max_length=64)
    scope_profile: str = Field(default="standard", pattern=r"^(lite|standard|full|mobile_h5)$")
    target_clients: list[str] | None = None
    use_ai: bool = True
    git_base: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{40}$")
    git_head: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{40}$")
    openapi_before: dict[str, Any] | None = None
    openapi_after: dict[str, Any] | None = None


class EvalItemUpdateIn(BaseModel):
    execution_mode: str | None = Field(default=None, pattern=r"^manual_only$")
    title: str | None = Field(default=None, max_length=240)
    priority: str | None = Field(default=None, pattern=r"^(P0|P1|P2)$")
    is_hard_gate: bool | None = None
    target_clients: list[str] | None = None
    oracle: dict[str, Any] | None = None
    review_action: str | None = Field(default=None, pattern=r"^(keep|edited|deleted|added_by_human)$")
    review_note: str | None = Field(default=None, max_length=1000)
    propose_kb_patch: bool = False


class EvalItemAddIn(BaseModel):
    dimension: str = Field(min_length=2, max_length=40)
    title: str = Field(min_length=2, max_length=240)
    priority: str = Field(default="P1", pattern=r"^(P0|P1|P2)$")
    is_hard_gate: bool = False
    preconditions: str = Field(default="", max_length=1000)
    target_clients: list[str] | None = None
    execution_mode: str = Field(default="react_agent", max_length=32)
    instruction: str = Field(default="", max_length=1000)
    oracle_expected: str = Field(min_length=2, max_length=1000)
    oracle_checks: list[str] | None = None
    propose_kb_patch: bool = False


class EvalApproveDispatchIn(BaseModel):
    async_mode: bool = True
    client_override: str | None = Field(default=None, max_length=80)
    client_targets: list[str] | None = None
    dry_run_dispatch: bool = False


class EvalItemOutcomeIn(BaseModel):
    outcome: str = Field(pattern=r"^(PASS|FAIL|BLOCKED|NOT_RUN)$")
    run_id: str | None = Field(default=None, max_length=64)
    summary: dict[str, Any] | None = None


class EvalItemWaiveIn(BaseModel):
    waiver_type: str = Field(default="risk_waive", pattern=r"^(risk_waive|update_spec)$")
    business_reason: str = Field(min_length=2, max_length=1500)
    approver_name: str = Field(default="", max_length=120)
    ttl_days: int = Field(default=14, ge=1, le=60)
    linked_defect_id: int | None = None
    auto_create_defect: bool = False
    updated_oracle_text: str = Field(default="", max_length=2000)


class KnowledgePatchApplyIn(BaseModel):
    decision: str = Field(default="apply", pattern=r"^(apply|reject)$")


@router.post("/eval-sets/generate", response_model=R[dict], status_code=201, summary="依据需求与知识库生成 7 维评测集")
def generate_eval_set(body: EvalSetGenerateIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    try:
        es = eval_generator.generate_eval_set(
            db,
            current.project_id or 0,
            pack_slug=body.pack_slug,
            title=body.title,
            requirement_text=body.requirement_text,
            requirement_id=body.requirement_id,
            lanhu_job_id=body.lanhu_job_id,
            version_task_id=body.version_task_id,
            target_version=body.target_version,
            scope_profile=body.scope_profile,
            target_clients=body.target_clients,
            user_id=current.user.id,
            use_ai=body.use_ai,
            git_base=body.git_base,
            git_head=body.git_head,
            openapi_before=body.openapi_before,
            openapi_after=body.openapi_after,
        )
        detail = eval_service.serialize_eval_set_detail(db, es)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(detail)


@router.get("/eval-sets", response_model=R[list[dict]], summary="获取评测集历史列表")
def list_eval_sets(
    limit: int = Query(default=30, ge=1, le=100),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(eval_service.list_eval_sets(db, current.project_id or 0, limit=limit))


@router.get("/eval-sets/{eval_set_id}", response_model=R[dict], summary="获取评测集详情与双层打分")
def get_eval_set(eval_set_id: int, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    try:
        return R.ok(eval_service.get_eval_set_detail(db, current.project_id or 0, eval_set_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/eval-sets/{eval_set_id}/items/{item_id}", response_model=R[dict], summary="人工审核修改或删除评测项")
def update_eval_item(
    eval_set_id: int,
    item_id: int,
    body: EvalItemUpdateIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        res = eval_service.update_eval_item(
            db, current.project_id or 0, eval_set_id, item_id, **body.model_dump()
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.post("/eval-sets/{eval_set_id}/items", response_model=R[dict], status_code=201, summary="人工补充评测项")
def add_eval_item(
    eval_set_id: int,
    body: EvalItemAddIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        res = eval_service.add_human_eval_item(
            db, current.project_id or 0, eval_set_id, **body.model_dump()
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.post("/eval-sets/{eval_set_id}/retest", response_model=R[dict], summary="基于已冻结定义新建复测草稿")
def create_retest(
    eval_set_id: int,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        draft = eval_service.create_retest_draft(db, current.project_id or 0, eval_set_id, user_id=current.user.id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(draft)


@router.post("/eval-sets/{eval_set_id}/approve-and-dispatch", response_model=R[dict], summary="批准冻结评测集并自动派发多端执行")
def approve_and_dispatch(
    eval_set_id: int,
    body: EvalApproveDispatchIn | None = None,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    req = body or EvalApproveDispatchIn()
    try:
        res = eval_service.approve_and_dispatch_eval_set(
            db,
            current.project_id or 0,
            eval_set_id,
            user_id=current.user.id,
            async_mode=req.async_mode,
            client_override=req.client_override,
            client_targets=req.client_targets,
            dry_run_dispatch=req.dry_run_dispatch,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.post("/eval-sets/{eval_set_id}/items/{item_id}/outcome", response_model=R[dict], summary="记录评测项执行结果并重算版本分")
def record_outcome(
    eval_set_id: int,
    item_id: int,
    body: EvalItemOutcomeIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        res = eval_service.record_item_outcome(
            db,
            current.project_id or 0,
            eval_set_id,
            item_id,
            user_id=current.user.id,
            outcome=body.outcome,
            run_id=body.run_id,
            summary=body.summary,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


class LanguageReview(BaseModel):
    client: str = Field(min_length=1, max_length=64)
    proof: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: str = Field(pattern=r"^(approve|reject|revoke)$")
    note: str = Field(min_length=6, max_length=500)


@router.post("/eval-sets/{eval_set_id}/items/{item_id}/language-review", response_model=R[dict], summary="独立双语复核")
def review_language(
    eval_set_id: int,
    item_id: int,
    req: LanguageReview,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    from app.services.eval.care_review import review

    try:
        res = review(db, current.project_id or 0, eval_set_id, item_id, current.user.id, **req.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.post("/eval-sets/{eval_set_id}/sync-runs", response_model=R[dict], summary="同步已派发 QaAgentRun 最新结果并重算版本分")
def sync_eval_runs(
    eval_set_id: int,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        res = eval_service.sync_eval_set_runs(db, current.project_id or 0, eval_set_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.post("/eval-sets/{eval_set_id}/items/{item_id}/waive", response_model=R[dict], summary="签署风险豁免单（WAIVED_FAIL）或口径变更（UPDATE_SPEC）")
def waive_eval_item(
    eval_set_id: int,
    item_id: int,
    body: EvalItemWaiveIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    try:
        res = eval_service.waive_eval_item(
            db,
            current.project_id or 0,
            eval_set_id,
            item_id,
            user_id=current.user.id,
            **body.model_dump(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return R.ok(res)


@router.get("/knowledge/patches", response_model=R[list[dict]], summary="获取跨版本知识库变更草案列表")
def list_kb_patches(
    status: str | None = Query(default=None),
    eval_set_id: int | None = Query(default=None),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    current: CurrentUser = Depends(_kb_read),
    db: Session = Depends(get_db),
):
    return R.ok(
        eval_service.list_knowledge_patches(
            db, current.project_id or 0, status=status, eval_set_id=eval_set_id, limit=limit, before_id=before_id
        )
    )


@router.post("/knowledge/patches/{patch_id}/apply", response_model=R[dict], summary="应用或拒绝跨版本知识库变更草案")
def apply_kb_patch(
    patch_id: int,
    body: KnowledgePatchApplyIn | None = None,
    current: CurrentUser = Depends(_kb_manage),
    db: Session = Depends(get_db),
):
    dec = body.decision if body else "apply"
    try:
        res = eval_service.apply_knowledge_patch(
            db, current.project_id or 0, patch_id, user_id=current.user.id, decision=dec
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    kb_result = res.get("kb_result") or {}
    if dec == "apply" and kb_result.get("source_id") and not kb_result.get("deduplicated"):
        from app.services.knowledge.vectorize import embed_pending_chunks_in_new_session

        embed_pending_chunks_in_new_session(current.project_id or 0, source_id=kb_result["source_id"])
    return R.ok(res)


@router.get("/eval-sets/{eval_set_id}/screenshots/{digest}", response_class=Response, summary="读取本项目评测截图")
def get_eval_screenshot(
    eval_set_id: int, digest: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)
):
    from app.services.eval.mobile_h5 import get_screenshot

    image = get_screenshot(db, current.project_id or 0, eval_set_id, digest)
    if image is None:
        raise HTTPException(status_code=404, detail="截图不存在或校验失败")
    return Response(content=image, media_type="image/png", headers={"Cache-Control": "private, no-store"})
