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
from app.qa_agent.adversarial_playbooks import match_adversarial_playbooks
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
)
from app.qa_agent.eval_revision import (
    EvalSuiteRevision,
    diff_eval_revisions,
    generate_eval_suite,
    select_execution_scope,
)
from app.qa_agent.root_cause_drilldown import run_root_cause_drilldown
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["Senior QA Brain 资深测试思维引擎"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class EvalGenerateIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    version_code: str = Field(min_length=1, max_length=64)
    requirements: str | list[dict[str, Any]]
    changed_files: list[str] = Field(default_factory=list)
    selected_playbooks: list[str] | None = None
    include_historical_defects: bool = True
    title: str = Field(default="", max_length=240)


class EvalDiffIn(BaseModel):
    previous_revision: dict[str, Any]
    new_requirements: str | list[dict[str, Any]]
    changed_files: list[str] = Field(default_factory=list)
    selected_playbooks: list[str] | None = None
    execution_mode: Literal["incremental", "full"] = "incremental"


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
    hist_cases = (
        build_historical_retest_queue(db, project_id=current.project_id or 0, pack_slug=body.pack_slug)
        if body.include_historical_defects
        else []
    )
    rev = generate_eval_suite(
        pack_slug=body.pack_slug,
        version_code=body.version_code,
        requirements=body.requirements,
        changed_files=body.changed_files,
        selected_playbooks=body.selected_playbooks,
        historical_retest_cases=hist_cases,
        title=body.title,
    )
    return R.ok(rev.model_dump(mode="json"))


@router.post("/eval-revisions/diff", response_model=R[dict])
def diff_eval_revision(body: EvalDiffIn, current: CurrentUser = Depends(_execute)):
    _ = current
    prev = EvalSuiteRevision.model_validate(body.previous_revision)
    nxt = diff_eval_revisions(
        prev,
        body.new_requirements,
        changed_files=body.changed_files,
        selected_playbooks=body.selected_playbooks,
    )
    scope = select_execution_scope(nxt, mode=body.execution_mode)
    return R.ok({"revision": nxt.model_dump(mode="json"), "execution_scope": scope})


@router.post("/diagnostics/root-cause", response_model=R[dict])
def run_root_cause(body: RootCauseDrilldownIn, current: CurrentUser = Depends(_execute)):
    _ = current
    card = run_root_cause_drilldown(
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
