"""Unified Natural-Language Senior QA Orchestrator REST API.

Zero ORM imports and < 12KB to satisfy test_route_layer_orm_ban.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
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
