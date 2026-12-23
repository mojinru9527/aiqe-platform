"""Unified Natural-Language Senior QA Orchestrator REST API.

Zero ORM imports and < 12KB to satisfy test_route_layer_orm_ban.py.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.deps import CurrentUser, require_permission
from app.qa_agent import orchestrator_service
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent/orchestrate", tags=["Senior QA Agent 统一自然语言编排"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class OrchestratePlanIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    instruction: str = Field(min_length=2, max_length=2000)
    environment: str = Field(default="test", max_length=32)
    client_targets: list[str] | None = None
    clarifications: dict[str, Any] | None = None


class OrchestrateClarifyIn(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class OrchestrateExecuteIn(BaseModel):
    plan_digest: str = Field(pattern="^[0-9a-f]{64}$")
    human_confirmed: bool = False


class ChangeImpactIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    changed_files: list[str] = Field(default_factory=list)
    change_summary: str = Field(default="", max_length=2000)
    diff_excerpt: str = Field(default="", max_length=8000)
    environment: str = Field(default="test", max_length=32)


class PatchReviewIn(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    note: str = Field(default="", max_length=500)


@router.post("/impact-analysis", response_model=R[dict])
def analyze_orchestration_impact(body: ChangeImpactIn, current: CurrentUser = Depends(_execute)):
    res = orchestrator_service.analyze_pack_change_impact(
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        changed_files=body.changed_files,
        change_summary=body.change_summary,
        diff_excerpt=body.diff_excerpt,
        environment=body.environment,
    )
    return R.ok(res)


@router.get("/heal-proposals", response_model=R[dict])
def list_orchestration_heal_proposals(
    pack_slug: str | None = Query(default=None, max_length=80),
    status: Literal["PENDING_REVIEW", "APPROVED", "REJECTED"] | None = Query(default=None),
    current: CurrentUser = Depends(_read),
):
    res = orchestrator_service.list_heal_proposals(
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        status=status,
    )
    return R.ok(res)


@router.post("/heal-proposals/{proposal_id}/review", response_model=R[dict])
def review_orchestration_heal_proposal(
    proposal_id: str,
    body: PatchReviewIn,
    current: CurrentUser = Depends(_execute),
):
    reviewer = getattr(current, "username", "") or getattr(current, "email", "") or f"user:{current.id}"
    res = orchestrator_service.review_heal_proposal(
        project_id=current.project_id or 0,
        proposal_id=proposal_id,
        decision=body.decision,
        reviewer=str(reviewer),
        note=body.note,
    )
    return R.ok(res)


@router.post("/plan", response_model=R[dict])
def plan_orchestration(body: OrchestratePlanIn, current: CurrentUser = Depends(_execute)):
    res = orchestrator_service.create_plan(
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        instruction=body.instruction,
        environment=body.environment,
        client_targets=body.client_targets,
        clarifications=body.clarifications,
    )
    return R.ok(res)


@router.post("/{session_id}/clarify", response_model=R[dict])
def clarify_orchestration(session_id: str, body: OrchestrateClarifyIn, current: CurrentUser = Depends(_execute)):
    res = orchestrator_service.submit_clarifications(
        project_id=current.project_id or 0,
        session_id=session_id,
        answers=body.answers,
    )
    return R.ok(res)


@router.post("/{session_id}/execute", response_model=R[dict])
def execute_orchestration(session_id: str, body: OrchestrateExecuteIn, current: CurrentUser = Depends(_execute)):
    res = orchestrator_service.run_frozen_session(
        project_id=current.project_id or 0,
        session_id=session_id,
        plan_digest=body.plan_digest,
        human_confirmed=body.human_confirmed,
    )
    return R.ok(res)


@router.get("/{session_id}/release-decision", response_model=R[dict])
def get_orchestration_release_decision(
    session_id: str,
    strict_self_heal: bool = Query(default=False),
    max_flaky_rate: float = Query(default=0.20, ge=0.0, le=1.0),
    current: CurrentUser = Depends(_read),
):
    res = orchestrator_service.get_release_decision(
        project_id=current.project_id or 0,
        session_id=session_id,
        strict_self_heal=strict_self_heal,
        max_flaky_rate=max_flaky_rate,
    )
    return R.ok(res)


@router.get("/{session_id}/repro-pack", response_model=R[dict])
def get_orchestration_repro_pack(session_id: str, current: CurrentUser = Depends(_read)):
    res = orchestrator_service.get_repro_pack(
        project_id=current.project_id or 0,
        session_id=session_id,
    )
    return R.ok(res)


@router.get("/{session_id}", response_model=R[dict])
def get_orchestration(session_id: str, current: CurrentUser = Depends(_read)):
    res = orchestrator_service.get_session(
        project_id=current.project_id or 0,
        session_id=session_id,
    )
    return R.ok(res)
