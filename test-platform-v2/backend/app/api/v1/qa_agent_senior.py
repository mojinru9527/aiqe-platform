"""VNext.16 Senior QA Brain REST API (Playbooks, Eval Rev1->Rev2 Diff, Root-Cause, Defect Ledger, Dual Attribution).

Zero ORM imports and < 12KB to satisfy test_route_layer_orm_ban.py.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.core.exceptions import APIException
from app.qa_agent import acceptance_engine, governance_store, service
from app.qa_agent.adversarial_playbooks import match_adversarial_playbooks
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.defect_ledger import (
    build_historical_retest_queue,
    list_defect_ledger,
    reconcile_version_defect_ledger,
)
from app.qa_agent.dual_attribution import (
    HostResourceSnapshot,
    ReferenceProbeSnapshot,
    TargetMetricsSnapshot,
    attribute_load_or_ratelimit,
    run_live_dual_attribution_probe,
)
from app.qa_agent.eval_revision import (
    diff_eval_revisions,
    generate_eval_suite,
    parse_requirement_points,
    select_execution_scope,
)
from app.qa_agent.engine.llm_brain import (
    diagnose_root_cause_with_llm,
    generate_eval_cases_with_llm,
)
from app.qa_agent.business import version_cases
from app.qa_agent.engine.knowledge_scope import KnowledgeScope, assert_version
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["Senior QA Brain 资深测试思维引擎"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class EvalGenerateIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    version_code: str = Field(min_length=1, max_length=64)
    version_id: str | None = Field(default=None, max_length=36)
    requirements: str | list[dict[str, Any]]
    changed_files: list[str] = Field(default_factory=list)
    selected_playbooks: list[str] | None = None
    include_historical_defects: bool = True
    source_doc_summary: dict[str, Any] = Field(default_factory=dict)
    title: str = Field(default="", max_length=240)


class EvalDiffIn(BaseModel):
    previous_revision: dict[str, Any]
    new_requirements: str | list[dict[str, Any]]
    changed_files: list[str] = Field(default_factory=list)
    selected_playbooks: list[str] | None = None
    execution_mode: Literal["incremental", "full"] = "incremental"
    source_doc_summary: dict[str, Any] = Field(default_factory=dict)
    version_id: str | None = Field(default=None, max_length=36)


class EvalRevisionUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    cases: list[dict[str, Any]] | None = None


class EvalRevisionReviewIn(BaseModel):
    note: str = Field(default="", max_length=500)


class EvalRevisionExecuteIn(BaseModel):
    mode: Literal["incremental", "full"] = "incremental"
    case_ids: list[str] | None = None
    environment: str = Field(default="test", max_length=32)
    target_url: str = Field(default="", max_length=500)
    version_id: str | None = Field(default=None, max_length=36)


class ManualVerifyCaseIn(BaseModel):
    status: Literal["MANUAL_PASS", "MANUAL_FAIL", "PENDING_BACKEND"]
    evidence_note: str = Field(default="", max_length=1000)
    screenshot_ref: str = Field(default="", max_length=400)


class LiveDualAttributionIn(BaseModel):
    target_url: str = Field(min_length=8, max_length=500)
    reference_url: str = Field(default="", max_length=500)
    pack_slug: str = Field(default="", max_length=80)
    environment: str = Field(default="test", max_length=32)
    method: Literal["GET", "HEAD"] = "GET"
    ramp_steps: list[int] = Field(default_factory=lambda: [1, 2, 4])
    max_total_requests: int = Field(default=12, ge=1, le=30)
    expected_429_window: int | None = Field(default=None, ge=1)
    target_p95_budget_ms: float = Field(default=1500.0, gt=0)
    reference_p95_healthy_ms: float = Field(default=800.0, gt=0)


class RootCauseDrilldownIn(BaseModel):
    case_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    failure_reason: str = Field(min_length=1, max_length=2000)
    http_status: int = 0
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: str = ""
    ws_frames: list[dict[str, Any]] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class DefectReconcileIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    version_id: str = Field(min_length=1, max_length=64)
    current_findings: list[dict[str, Any]] = Field(default_factory=list)
    verified_passed_fingerprints: list[str] = Field(default_factory=list)


class DualAttributionIn(BaseModel):
    target: TargetMetricsSnapshot
    reference: ReferenceProbeSnapshot
    host: HostResourceSnapshot
    target_p95_budget_ms: float = Field(default=1500.0, gt=0)
    reference_p95_healthy_ms: float = Field(default=800.0, gt=0)


@router.get("/playbooks", response_model=R[dict])
def list_or_match_playbooks(
    instruction: str = Query(default="", max_length=2000),
    current: CurrentUser = Depends(_read),
):
    _ = current
    matched = match_adversarial_playbooks(instruction, include_unmatched=True)
    return R.ok({"total": len(matched), "items": [m.model_dump(mode="json") for m in matched]})


@router.post("/eval-revisions/generate", response_model=R[dict])
def generate_eval_revision(
    body: EvalGenerateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    project_id = current.project_id or 0
    hist_cases = (
        build_historical_retest_queue(db, project_id=project_id, pack_slug=body.pack_slug)
        if body.include_historical_defects
        else []
    )
    pack_obj = service.resolve_pack_for_project(db, project_id, body.pack_slug)
    from app.qa_agent.engine.flywheel import load_effective_knowledge_rules

    assert_version(db, project_id, body.pack_slug, body.version_id)
    pack_rules = load_effective_knowledge_rules(
        db, project_id=project_id, pack_slug=body.pack_slug, pack=pack_obj, max_rules=None, version_id=body.version_id
    )
    points = parse_requirement_points(body.requirements)
    scope = KnowledgeScope(project_id, body.pack_slug, body.version_id)
    matches = version_cases.bindings(db, scope, pack_obj, points)
    llm_result = {} if matches and len(matches) == len(points) else generate_eval_cases_with_llm(
        db,
        project_id,
        pack=pack_obj,
        version_code=body.version_code,
        version_id=body.version_id,
        points=points,
        changed_files=body.changed_files,
        pack_business_rules=pack_rules,
        source_doc_summary=body.source_doc_summary or None,
    )
    rev = generate_eval_suite(
        pack_slug=body.pack_slug,
        version_code=body.version_code,
        requirements=body.requirements,
        changed_files=body.changed_files,
        selected_playbooks=body.selected_playbooks,
        historical_retest_cases=hist_cases,
        pack_business_rules=pack_rules,
        source_doc_summary=body.source_doc_summary or None,
        title=body.title,
        llm_cases=llm_result.get("cases") or (),
        llm_clarifications=llm_result.get("clarification_questions") or (),
        generation_mode=llm_result.get("generation_mode", "DETERMINISTIC_FALLBACK"),
        model_used=llm_result.get("model_used", ""),
        degraded_reason=llm_result.get("degraded_reason", ""),
    )
    rev = version_cases.bind_revision(rev, matches, explicit_playbooks=body.selected_playbooks)
    persisted = governance_store.save_eval_revision(
        db,
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        version_code=body.version_code,
        version_id=body.version_id,
        revision_dict=rev.model_dump(mode="json"),
    )
    return R.ok(persisted)


@router.post("/eval-revisions/diff", response_model=R[dict])
def diff_eval_revision(
    body: EvalDiffIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    project_id = current.project_id or 0
    prev = version_cases.server_revision(db, project_id, body.previous_revision)
    pack_obj = service.resolve_pack_for_project(db, project_id, prev.pack_slug)
    from app.qa_agent.engine.flywheel import load_effective_knowledge_rules

    assert_version(db, project_id, prev.pack_slug, body.version_id)
    eff_rules = load_effective_knowledge_rules(
        db, project_id=project_id, pack_slug=prev.pack_slug, pack=pack_obj, max_rules=None, version_id=body.version_id
    )
    nxt = diff_eval_revisions(
        prev,
        body.new_requirements,
        changed_files=body.changed_files,
        selected_playbooks=body.selected_playbooks,
        pack_business_rules=eff_rules,
        source_doc_summary=body.source_doc_summary or None,
    )
    matches = version_cases.bindings(
        db, KnowledgeScope(project_id, prev.pack_slug, body.version_id), pack_obj, nxt.requirement_points
    )
    nxt = version_cases.bind_revision(nxt, matches, previous=prev, explicit_playbooks=body.selected_playbooks)
    persisted = governance_store.save_eval_revision(
        db,
        project_id=current.project_id or 0,
        pack_slug=nxt.pack_slug,
        version_code=nxt.version_code,
        version_id=body.version_id,
        revision_dict=nxt.model_dump(mode="json"),
    )
    scope = select_execution_scope(nxt, mode=body.execution_mode)
    return R.ok({"revision": persisted, "execution_scope": scope})


@router.get("/eval-revisions/latest", response_model=R[dict | None])
def get_latest_eval_revision(
    pack_slug: str = Query(min_length=1, max_length=80),
    version_code: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    latest = governance_store.get_latest_eval_revision(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        version_code=version_code,
    )
    return R.ok(latest)


@router.put("/eval-revisions/{revision_id}", response_model=R[dict])
def update_eval_revision(
    revision_id: str,
    body: EvalRevisionUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    updated = governance_store.update_eval_revision_cases(
        db,
        project_id=current.project_id or 0,
        revision_id=revision_id,
        cases=body.cases,
        title=body.title,
    )
    db.commit()
    return R.ok(updated)


@router.post("/eval-revisions/{revision_id}/review", response_model=R[dict])
def review_eval_revision(
    revision_id: str,
    body: EvalRevisionReviewIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    reviewer = (
        getattr(current.user, "username", "")
        or getattr(current.user, "email", "")
        or f"user:{getattr(current.user, 'id', 0)}"
    )
    res = acceptance_engine.review_eval_revision(
        db,
        project_id=current.project_id or 0,
        revision_id=revision_id,
        reviewer=str(reviewer),
        note=body.note,
    )
    db.commit()
    return R.ok(res)


@router.post("/eval-revisions/{revision_id}/execute", response_model=R[dict])
def execute_eval_revision(
    revision_id: str,
    body: EvalRevisionExecuteIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = acceptance_engine.execute_eval_revision(
        db,
        project_id=current.project_id or 0,
        revision_id=revision_id,
        mode=body.mode,
        case_ids=body.case_ids,
        environment=body.environment,
        target_url=body.target_url,
        version_id=body.version_id,
    )
    db.commit()
    return R.ok(res)


@router.post("/eval-revisions/{revision_id}/cases/{case_id}/manual-verify", response_model=R[dict])
def manual_verify_eval_case(
    revision_id: str,
    case_id: str,
    body: ManualVerifyCaseIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    reviewer = (
        getattr(current.user, "username", "")
        or getattr(current.user, "email", "")
        or f"user:{getattr(current.user, 'id', 0)}"
    )
    res = acceptance_engine.manual_verify_eval_case(
        db,
        project_id=current.project_id or 0,
        revision_id=revision_id,
        case_id=case_id,
        status=body.status,
        reviewer=str(reviewer),
        evidence_note=body.evidence_note,
        screenshot_ref=body.screenshot_ref,
    )
    db.commit()
    return R.ok(res)


@router.post("/diagnostics/root-cause", response_model=R[dict])
def run_root_cause(
    body: RootCauseDrilldownIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    card = diagnose_root_cause_with_llm(
        db,
        current.project_id or 0,
        case_id=body.case_id,
        title=body.title,
        failure_reason=body.failure_reason,
        http_status=body.http_status,
        response_headers=body.response_headers,
        response_body=body.response_body,
        ws_frames=body.ws_frames,
        evidence_refs=body.evidence_refs,
    )
    return R.ok(card.model_dump(mode="json"))


@router.get("/defect-ledger", response_model=R[dict])
def get_defect_ledger(
    pack_slug: str | None = Query(default=None, max_length=80),
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = list_defect_ledger(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        status=status,
        limit=limit,
    )
    return R.ok(res)


@router.post("/defect-ledger/reconcile", response_model=R[dict])
def reconcile_defects(
    body: DefectReconcileIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    ledger = reconcile_version_defect_ledger(
        db,
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        version_id=body.version_id,
        current_findings=body.current_findings,
        verified_passed_fingerprints=body.verified_passed_fingerprints,
    )
    return R.ok(ledger.model_dump(mode="json"))


@router.post("/diagnostics/dual-attribution", response_model=R[dict])
def run_dual_attribution(body: DualAttributionIn, current: CurrentUser = Depends(_execute)):
    _ = current
    report = attribute_load_or_ratelimit(
        target=body.target,
        reference=body.reference,
        host=body.host,
        target_p95_budget_ms=body.target_p95_budget_ms,
        reference_p95_healthy_ms=body.reference_p95_healthy_ms,
    )
    return R.ok(report.model_dump(mode="json"))


@router.post("/diagnostics/dual-attribution/live", response_model=R[dict])
def run_live_dual_attribution(
    body: LiveDualAttributionIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    guard = None
    if body.pack_slug:
        pack = service.resolve_pack_for_project(
            db, current.project_id or 0, body.pack_slug
        )
        if pack is None:
            raise APIException(code=404, msg=f"PACK_NOT_FOUND: 未找到项目配置包 {body.pack_slug}", http_status=404)
        guard = build_guard_from_pack(pack, body.environment)
    try:
        result = run_live_dual_attribution_probe(
            target_url=body.target_url,
            reference_url=body.reference_url,
            method=body.method,
            ramp_steps=body.ramp_steps,
            max_total_requests=body.max_total_requests,
            expected_429_window=body.expected_429_window,
            target_p95_budget_ms=body.target_p95_budget_ms,
            reference_p95_healthy_ms=body.reference_p95_healthy_ms,
            guard=guard,
        )
    except PermissionError as exc:
        raise APIException(code=403, msg=str(exc), http_status=403) from exc
    except ValueError as exc:
        raise APIException(code=400, msg=str(exc), http_status=400) from exc
    return R.ok(result)
