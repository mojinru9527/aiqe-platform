"""Unified QA Agent Runtime REST & SSE API (M1–K1).

Mounted under `/qa-agent/v2/runs`, `/qa-agent/knowledge/*`, and `/qa-agent/defect-ledger/*`.
Zero ORM imports and strictly < 15KB to satisfy `test_route_layer_orm_ban.py`.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.qa_agent.engine import agent_runtime, event_broker
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["Unified QA Agent Runtime & SSE"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class UnifiedRunCreateIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    instruction: str = Field(default="", max_length=4000)
    version_id: str | None = Field(default=None, max_length=36)
    revision_id: str | None = Field(default=None, max_length=36)
    case_ids: list[str] | None = None
    environment: str = Field(default="test", max_length=32)
    client_targets: list[str] | None = None
    attachments: list[dict[str, Any]] | None = Field(default=None, max_length=5)
    parent_run_id: str | None = Field(default=None, max_length=80)
    sync_mode: bool = False


class UnifiedRunInterveneIn(BaseModel):
    action: Literal["pause", "resume", "cancel", "confirm", "clarify", "steer"]
    payload: dict[str, Any] = Field(default_factory=dict)
    sync_mode: bool = False


class UnifiedRunCrystallizeIn(BaseModel):
    suite_id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    promote_to_pack: bool = False


class UnifiedRunFeedbackIn(BaseModel):
    items: list[dict[str, Any]] | None = None
    version_id: str | None = Field(default=None, max_length=36)


class PackProbeRunIn(BaseModel):
    environment: str = Field(default="test", max_length=32)
    version_id: str | None = Field(default=None, max_length=36)
    sync_mode: bool = False


class CrossSystemCheckRunIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    check_id: str = Field(default="", max_length=80)
    inline_spec: dict[str, Any] | None = None
    environment: str = Field(default="test", max_length=32)
    version_id: str | None = Field(default=None, max_length=36)


class KnowledgeSearchIn(BaseModel):
    pack_slug: str = Field(default="", max_length=80)
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=8, ge=1, le=20)
    version_id: str | None = Field(default=None, max_length=36)
    environment: str = Field(default="test", max_length=32)


class KnowledgeRuleCreateIn(BaseModel):
    environment: str = Field(default="test", min_length=1, max_length=32)
    version_id: str | None = Field(default=None, max_length=36)
    pack_slug: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    detail: str = Field(default="", max_length=1000)
    redline: bool = False


class DefectStatusPatchIn(BaseModel):
    pack_slug: str = Field(default="", max_length=80)
    status: Literal["OPEN", "VERIFIED_FIXED", "WAIVED", "ENV_BLOCKED", "FIXED_PENDING_VERIFY"]
    note: str = Field(default="", max_length=400)


@router.get("/health-summary", response_model=R[dict])
def get_qa_health_summary(
    pack_slug: str = Query(default="", max_length=80),
    environment: str = Query(default="test", max_length=32),
    probe_env: bool = Query(default=True),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    return R.ok(agent_runtime.get_health_summary(db, project_id=current.project_id or 0, pack_slug=pack_slug, environment=environment, probe_env=probe_env))


@router.get("/packs/{slug}/extensions", response_model=R[dict])
def get_pack_extensions(slug: str, db: Session = Depends(get_db), current: CurrentUser = Depends(_read)):
    return R.ok(agent_runtime.get_pack_extensions(db, project_id=current.project_id or 0, pack_slug=slug))


@router.post("/packs/{slug}/probes/{probe_id}/run", response_model=R[dict], status_code=201)
def run_pack_probe_endpoint(
    slug: str,
    probe_id: str,
    body: PackProbeRunIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(
        agent_runtime.run_pack_probe(
            db,
            project_id=current.project_id or 0,
            user_id=getattr(current.user, "id", 0) or 0,
            pack_slug=slug,
            probe_id=probe_id,
            environment=body.environment if body else "test",
            version_id=body.version_id if body else None,
            sync_mode=body.sync_mode if body else False,
        )
    )


@router.post("/v2/cross-system-check", response_model=R[dict], status_code=201)
def run_cross_system_check_endpoint(
    body: CrossSystemCheckRunIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(
        agent_runtime.run_cross_system_check(
            db,
            project_id=current.project_id or 0,
            user_id=getattr(current.user, "id", 0) or 0,
            pack_slug=body.pack_slug,
            check_id=body.check_id,
            inline_spec=body.inline_spec,
            environment=body.environment,
            version_id=body.version_id,
        )
    )


@router.post("/v2/runs", response_model=R[dict], status_code=201)
def create_unified_run(
    body: UnifiedRunCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(
        agent_runtime.start_run(
            db,
            project_id=current.project_id or 0,
            user_id=getattr(current.user, "id", 0) or 0,
            pack_slug=body.pack_slug,
            instruction=body.instruction,
            version_id=body.version_id,
            revision_id=body.revision_id,
            case_ids=body.case_ids,
            environment=body.environment,
            client_targets=body.client_targets,
            attachments=body.attachments,
            parent_run_id=body.parent_run_id,
            sync_mode=body.sync_mode,
        )
    )


@router.get("/v2/runs", response_model=R[dict])
def list_unified_runs(
    pack_slug: str | None = Query(default=None, max_length=80),
    version_id: str | None = Query(default=None, max_length=36),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    return R.ok(agent_runtime.list_runs(db, project_id=current.project_id or 0, pack_slug=pack_slug, version_id=version_id, limit=limit))


@router.get("/v2/runs/{run_id}", response_model=R[dict])
def get_unified_run(run_id: str, db: Session = Depends(get_db), current: CurrentUser = Depends(_read)):
    return R.ok(agent_runtime.get_run_snapshot(db, project_id=current.project_id or 0, run_id=run_id))


@router.get("/v2/runs/{run_id}/events")
async def stream_unified_run_events(
    run_id: str,
    last_event_id: int = Query(default=0, ge=0),
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    snapshot = agent_runtime.get_run_snapshot(db, project_id=current.project_id or 0, run_id=run_id)
    snap_terminal = str(snapshot.get("status") or "") in ("COMPLETED", "FAILED", "CANCELLED")
    effective_last = int(last_event_id or 0)
    if last_event_id_header and last_event_id_header.strip().isdigit():
        effective_last = max(effective_last, int(last_event_id_header.strip()))
    generator = event_broker.stream_sse(
        run_id,
        last_event_id=effective_last,
        is_terminal=lambda: snap_terminal or agent_runtime.is_terminal(run_id, db=db),
        fallback_events=list(snapshot.get("events") or ()),
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.post("/v2/runs/{run_id}/intervene", response_model=R[dict])
def intervene_unified_run(
    run_id: str,
    body: UnifiedRunInterveneIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(
        agent_runtime.intervene(
            db,
            project_id=current.project_id or 0,
            user_id=getattr(current.user, "id", 0) or 0,
            run_id=run_id,
            action=body.action,
            payload=body.payload,
            sync_mode=body.sync_mode,
        )
    )


@router.get("/v2/runs/{run_id}/artifacts/{artifact_id}")
def get_unified_run_artifact(
    run_id: str,
    artifact_id: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    path, mime = agent_runtime.get_run_artifact_file(db, project_id=current.project_id or 0, run_id=run_id, artifact_id=artifact_id)
    return FileResponse(path=path, media_type=mime, filename=path.name)


@router.post("/v2/runs/{run_id}/crystallize", response_model=R[dict], status_code=201)
def crystallize_unified_run(
    run_id: str,
    body: UnifiedRunCrystallizeIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(
        agent_runtime.crystallize_run(
            db,
            project_id=current.project_id or 0,
            user_id=getattr(current.user, "id", 0) or 0,
            run_id=run_id,
            suite_id=body.suite_id,
            name=body.name,
            description=body.description,
            promote_to_pack=body.promote_to_pack,
        )
    )


@router.post("/v2/runs/{run_id}/feedback", response_model=R[dict], status_code=201)
def submit_unified_run_feedback(
    run_id: str,
    body: UnifiedRunFeedbackIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    actor = str(getattr(current.user, "username", "") or getattr(current.user, "email", "") or "qa-engineer")
    return R.ok(
        agent_runtime.submit_run_feedback(
            db,
            project_id=current.project_id or 0,
            run_id=run_id,
            applied_by=actor,
            items=body.items if body else None,
            version_id=body.version_id if body else None,
        )
    )


@router.post("/knowledge/search", response_model=R[dict])
def search_knowledge_hub(
    body: KnowledgeSearchIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    return R.ok(agent_runtime.search_knowledge(db, project_id=current.project_id or 0, **body.model_dump()))


@router.post("/knowledge/rules", response_model=R[dict], status_code=201)
def create_knowledge_rule_endpoint(
    body: KnowledgeRuleCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    actor = str(getattr(current.user, "username", "") or getattr(current.user, "email", "") or "qa-engineer")
    return R.ok(
        agent_runtime.create_knowledge_rule(
            db,
            project_id=current.project_id or 0,
            pack_slug=body.pack_slug,
            title=body.title,
            detail=body.detail,
            redline=body.redline,
            environment=body.environment,
            version_id=body.version_id,
            applied_by=actor,
        )
    )


@router.delete("/knowledge/rules/{rule_id}", response_model=R[dict])
def delete_knowledge_rule_endpoint(
    rule_id: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(agent_runtime.delete_knowledge_rule(db, project_id=current.project_id or 0, rule_id=rule_id))


@router.get("/knowledge/doc-preview", response_model=R[dict])
def preview_knowledge_doc_endpoint(
    pack_slug: str = Query(min_length=1, max_length=80),
    doc_path: str = Query(min_length=1, max_length=400),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    return R.ok(agent_runtime.preview_pack_doc(db, project_id=current.project_id or 0, pack_slug=pack_slug, doc_path=doc_path))


@router.patch("/defect-ledger/{fingerprint}", response_model=R[dict])
def patch_defect_ledger_status(
    fingerprint: str,
    body: DefectStatusPatchIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    return R.ok(agent_runtime.update_defect_status(db, project_id=current.project_id or 0, fingerprint=fingerprint, pack_slug=body.pack_slug, status=body.status, note=body.note))


@router.post("/ai-providers/inherit-default", response_model=R[dict], status_code=201)
def inherit_default_ai_provider_endpoint(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_permission("ai_config:manage")),
):
    return R.ok(agent_runtime.inherit_default_ai_provider(db, project_id=current.project_id or 0))


@router.get("/v2/ci-gate", response_model=R[dict])
def evaluate_ci_quality_gate_endpoint(
    pack_slug: str = Query(min_length=1, max_length=80),
    version_id: str | None = Query(default=None, max_length=36),
    version_code: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    return R.ok(
        agent_runtime.evaluate_ci_quality_gate(
            db,
            project_id=current.project_id or 0,
            pack_slug=pack_slug,
            version_id=version_id,
            version_code=version_code,
        )
    )
