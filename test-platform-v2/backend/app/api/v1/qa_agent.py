"""Generic QA Agent REST API (project-agnostic, thin route layer, zero ORM calls)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser, get_db, require_permission
from app.qa_agent import service
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["资深测试 AI Agent"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")
_manage = require_permission("execution:manage")


class PackUpsertIn(BaseModel):
    slug: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    display_name: str = Field(min_length=1, max_length=160)
    description: str = ""
    platforms: list[str] | None = None
    environments: dict[str, Any] | None = None
    target_boundary: dict[str, Any] | None = None
    risk_policy: dict[str, Any] | None = None
    sources: dict[str, Any] | None = None
    auth_profiles: dict[str, Any] | list[dict[str, Any]] | None = None
    ui_map: dict[str, Any] | None = None
    secret_values: dict[str, str] | None = None


class SuiteSaveIn(BaseModel):
    yaml_spec: str = Field(min_length=10, max_length=200000)


class RunLaunchIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    suite_id: str = Field(min_length=1, max_length=120)
    environment: str | None = None
    human_confirmed: bool = False
    template_hash: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    mode: str = "suite"
    async_mode: bool = False
    extra_vars: dict[str, Any] | None = None
    client_target: str | None = None


class DiagnoseIn(BaseModel):
    case_id: str | None = None


class CreateDefectIn(BaseModel):
    title: str = Field(min_length=2, max_length=280)
    description: str = Field(min_length=2, max_length=20000)
    severity: str = "P1"
    reproduction_steps: list[str] | None = None
    evidence_refs: list[str] | None = None
    human_confirmed: bool = False


class SwaggerDiffIn(BaseModel):
    baseline_text: str = ""
    candidate_text: str = Field(min_length=2, max_length=500000)


class CompileCaseIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    goal: str = Field(min_length=2, max_length=2000)
    source_type: str = "swagger_diff"
    source_ref: str = ""
    endpoint_ids: list[int] | None = None
    inline_endpoints: list[dict[str, Any]] | None = None
    requirement_text: str = ""
    requirement_id: int | None = None
    lanhu_job_id: int | None = None
    target_page_url: str | None = None
    allow_deterministic_fallback: bool = False


class SandboxRunIn(BaseModel):
    yaml_override: str | None = None


class PromoteCaseIn(BaseModel):
    review_note: str = ""
    yaml_override: str | None = None


@router.get("/packs", response_model=R[list[dict]])
def list_packs(current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.list_packs(db, current.project_id or 0))


@router.get("/packs/{slug}", response_model=R[dict])
def get_pack(slug: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.get_pack(db, current.project_id or 0, slug))


@router.post("/packs", response_model=R[dict], status_code=201)
def upsert_pack(body: PackUpsertIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    has_pin = any(isinstance(env, dict) and env.get("api_pin_digest") for env in (body.environments or {}).values())
    if has_pin or (body.target_boundary or {}).get("allow_private_cidrs") or body.secret_values or body.auth_profiles:
        _manage(current, db)
    result = service.upsert_pack(db, current.project_id or 0, current.user.id, **body.model_dump())
    db.commit()
    return R.ok(result)


@router.post("/packs/{slug}/suites", response_model=R[dict], status_code=201)
def save_suite(slug: str, body: SuiteSaveIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    result = service.save_suite_to_pack(db, current.project_id or 0, current.user.id, slug, body.yaml_spec)
    db.commit()
    return R.ok(result)


@router.post("/runs", response_model=R[dict], status_code=201)
def launch_run(body: RunLaunchIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    merged_vars = dict(body.extra_vars or {})
    if body.client_target:
        merged_vars["client_target"] = body.client_target
    result = service.launch_suite_run(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        pack_slug=body.pack_slug,
        suite_id=body.suite_id,
        environment=body.environment,
        human_confirmed=body.human_confirmed,
        expected_template_hash=(body.template_hash or "") if body.human_confirmed else None,
        mode=body.mode,
        async_mode=body.async_mode,
        extra_vars=merged_vars or None,
    )
    db.commit()
    return R.ok(result)


@router.get("/runs", response_model=R[list[dict]])
def list_runs(
    pack_slug: str | None = Query(default=None),
    suite_id: str | None = Query(default=None),
    run_ids: str | None = Query(default=None, max_length=6499, pattern=r"^[A-Za-z0-9_-]{1,64}(,[A-Za-z0-9_-]{1,64}){0,99}$"),
    limit: int = Query(default=40, ge=1, le=100),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(service.list_runs(
        db, current.project_id or 0, pack_slug=pack_slug, suite_id=suite_id, limit=limit,
        run_ids=run_ids.split(",") if run_ids else None,
    ))


@router.get("/runs/{run_id}", response_model=R[dict])
def get_run(run_id: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    return R.ok(service.get_run(db, current.project_id or 0, run_id))


@router.get("/runs/{run_id}/artifacts/{artifact_id}")
def get_artifact(run_id: str, artifact_id: str, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    path, mime = service.get_run_artifact(db, current.project_id or 0, run_id, artifact_id)
    return FileResponse(path=path, media_type=mime, filename=path.name)


@router.post("/runs/{run_id}/diagnose", response_model=R[dict])
def diagnose_run(
    run_id: str,
    body: DiagnoseIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    result = service.diagnose_run(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        case_id=body.case_id,
    )
    db.commit()
    return R.ok(result)


@router.post("/runs/{run_id}/create-defect", response_model=R[dict], status_code=201)
def create_defect(
    run_id: str,
    body: CreateDefectIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    result = service.create_defect_for_run(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        run_id=run_id,
        **body.model_dump(),
    )
    db.commit()
    return R.ok(result)


@router.post("/compile/diff", response_model=R[dict])
def swagger_diff(body: SwaggerDiffIn, current: CurrentUser = Depends(_read)):
    return R.ok(service.compute_swagger_diff(body.baseline_text, body.candidate_text))


@router.post("/compile", response_model=R[dict], status_code=201)
def compile_case(body: CompileCaseIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    result = service.compile_case_from_changes(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        **body.model_dump(),
    )
    db.commit()
    return R.ok(result)


@router.get("/compiled", response_model=R[list[dict]])
def list_compiled(
    pack_slug: str | None = Query(default=None),
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    return R.ok(service.list_compiled_cases(db, current.project_id or 0, pack_slug=pack_slug))


@router.post("/compiled/{case_id}/sandbox", response_model=R[dict])
def sandbox_compiled(
    case_id: str,
    body: SandboxRunIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    result = service.sandbox_run_compiled_case(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        case_id=case_id,
        yaml_override=body.yaml_override,
    )
    db.commit()
    return R.ok(result)


@router.post("/compiled/{case_id}/promote", response_model=R[dict])
def promote_compiled(
    case_id: str,
    body: PromoteCaseIn,
    current: CurrentUser = Depends(_execute),
    db: Session = Depends(get_db),
):
    result = service.promote_compiled_case(
        db,
        project_id=current.project_id or 0,
        user_id=current.user.id,
        case_id=case_id,
        review_note=body.review_note,
        yaml_override=body.yaml_override,
    )
    db.commit()
    return R.ok(result)
