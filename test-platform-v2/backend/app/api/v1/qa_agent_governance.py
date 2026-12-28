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
from app.core.exceptions import APIException
from app.qa_agent import acceptance_engine, governance_store, orchestrator_service, service
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.prod_canary import validate_prod_canary_guardrails
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["Senior QA Agent 项目接入与版本治理"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")


class OnboardingDiscoverIn(BaseModel):
    target_url: str = Field(min_length=4, max_length=500)
    api_url: str = Field(default="", max_length=500)
    admin_url: str = Field(default="", max_length=500)
    max_routes: int = Field(default=20, ge=1, le=50)
    use_browser: bool = False
    allow_private: bool = False


class OnboardingRulesSaveIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    rules: list[dict[str, Any] | str] = Field(min_length=1, max_length=2000)


class ProdCanaryValidateIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    environment: str = Field(default="prod", max_length=32)
    run_id: str = Field(min_length=1, max_length=80)
    actor_id: str = Field(min_length=1, max_length=80)
    payload: Any = Field(default_factory=dict)
    human_confirmed: bool = False
    max_retries: int = Field(default=0, ge=0, le=5)
    target_urls: list[str] = Field(default_factory=list)


class AutomationPrefsUpdateIn(BaseModel):
    required_suite_ids: list[str] = Field(default_factory=list)
    alert_channel: Literal["webhook", "feishu", "dingtalk", "slack"] = "webhook"
    alert_webhook: str = Field(default="", max_length=500)
    notify_on_fail_only: bool = True


class OnboardingPreflightIn(BaseModel):
    api_probe_path: str = Field(default="", max_length=400)
    pack_slug: str = Field(default="", max_length=80)
    environment: str = Field(default="test", max_length=32)
    urls: dict[str, str] = Field(default_factory=dict)
    auth_slots: list[str] = Field(default_factory=list)
    allow_private: bool = False
    denied_paths: list[str] = Field(default_factory=list)


class ReleaseVersionCreateIn(BaseModel):
    version_code: str = Field(min_length=1, max_length=64)
    title: str = Field(default="", max_length=240)
    pack_slug: str = Field(min_length=1, max_length=80)


class ReleaseVersionSignoffIn(BaseModel):
    status: Literal["GO", "CONDITIONAL_GO", "NO_GO"]
    sign_note: str = Field(default="", max_length=2000)
    waiver: dict[str, Any] = Field(default_factory=dict)


class OnboardingImportDocIn(BaseModel):
    filename: str = Field(default="", max_length=200)
    content: str = Field(default="", max_length=500000)
    openapi_url: str = Field(default="", max_length=500)
    allow_private: bool = False


class PackSafetyUpdateIn(BaseModel):
    denied_paths: list[str] | None = None
    allowed_origins: list[str] | None = None
    auth_profiles: list[dict[str, Any]] | dict[str, Any] | None = None
    secret_values: dict[str, str] | None = None


class StandaloneSandboxProbeIn(BaseModel):
    pack_slug: str = Field(min_length=1, max_length=80)
    environment: str = Field(default="test", max_length=32)
    code: str = Field(min_length=4, max_length=16000)
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    version_id: str | None = Field(default=None, max_length=36)


@router.post("/onboarding/discover", response_model=R[dict])
def discover_onboarding(body: OnboardingDiscoverIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    if body.allow_private:
        require_permission("execution:manage")(current, db)
    res = governance_store.discover_onboarding_site(
        target_url=body.target_url,
        api_url=body.api_url,
        admin_url=body.admin_url,
        max_routes=body.max_routes,
        use_browser=body.use_browser,
        allow_private=body.allow_private,
    )
    return R.ok(res)


@router.post("/onboarding/rules", response_model=R[dict])
def save_onboarding_rules(
    body: OnboardingRulesSaveIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    actor = (
        getattr(current, "username", "")
        or getattr(current, "email", "")
        or f"user:{getattr(current, 'user_id', 0)}"
    )
    res = governance_store.save_onboarding_rules(
        db,
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        rules=body.rules,
        applied_by=str(actor),
    )
    return R.ok(res)


@router.get("/onboarding/rules", response_model=R[dict])
def list_onboarding_rules(
    pack_slug: str = Query(min_length=1, max_length=80),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = governance_store.list_knowledge_feedback(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        item_type="rule",
    )
    return R.ok(res)


@router.get("/knowledge-feedback", response_model=R[dict])
def list_knowledge_feedback(
    pack_slug: str | None = Query(default=None, max_length=80),
    version_id: str | None = Query(default=None, max_length=36),
    item_type: Literal["rule", "automation", "element"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = governance_store.list_knowledge_feedback(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        version_id=version_id,
        item_type=item_type,
        limit=limit,
    )
    return R.ok(res)


@router.post("/onboarding/import-doc", response_model=R[dict])
def import_onboarding_doc(body: OnboardingImportDocIn, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    if body.allow_private:
        require_permission("execution:manage")(current, db)
    res = acceptance_engine.parse_onboarding_document(
        filename=body.filename,
        content=body.content,
        openapi_url=body.openapi_url,
        allow_private=body.allow_private,
    )
    return R.ok(res)


@router.post("/canary/validate", response_model=R[dict])
def validate_canary_guardrails(
    body: ProdCanaryValidateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    pack = discover_packs().get(body.pack_slug) or service.resolve_pack_for_project(
        db, current.project_id or 0, body.pack_slug
    )
    if pack is None:
        raise APIException(code=404, msg=f"PACK_NOT_FOUND: 未找到项目配置包 {body.pack_slug}", http_status=404)
    decision = validate_prod_canary_guardrails(
        pack,
        environment=body.environment,
        run_id=body.run_id,
        actor_id=body.actor_id,
        payload=body.payload,
        human_confirmed=body.human_confirmed,
        max_retries=body.max_retries,
        target_urls=body.target_urls,
    )
    return R.ok(decision.model_dump(mode="json"))


@router.put("/packs/{pack_slug}/safety", response_model=R[dict])
def update_pack_safety(
    pack_slug: str,
    body: PackSafetyUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = service.update_pack_safety(
        db,
        current.project_id or 0,
        current.user.id,
        pack_slug,
        denied_paths=body.denied_paths,
        allowed_origins=body.allowed_origins,
        auth_profiles=body.auth_profiles,
        secret_values=body.secret_values,
    )
    db.commit()
    return R.ok(res)


@router.post("/sandbox-probe", response_model=R[dict])
def run_standalone_sandbox_probe(
    body: StandaloneSandboxProbeIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = orchestrator_service.run_standalone_sandbox_probe(
        project_id=current.project_id or 0,
        pack_slug=body.pack_slug,
        environment=body.environment,
        code=body.code,
        timeout_seconds=body.timeout_seconds,
        version_id=body.version_id,
        db=db,
    )
    db.commit()
    return R.ok(res)


@router.get("/packs/{pack_slug}/automation-prefs", response_model=R[dict])
def get_automation_prefs(
    pack_slug: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = governance_store.get_pack_automation_prefs(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
    )
    return R.ok(res)


@router.put("/packs/{pack_slug}/automation-prefs", response_model=R[dict])
def update_automation_prefs(
    pack_slug: str,
    body: AutomationPrefsUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    res = governance_store.save_pack_automation_prefs(
        db,
        project_id=current.project_id or 0,
        pack_slug=pack_slug,
        required_suite_ids=body.required_suite_ids,
        alert_channel=body.alert_channel,
        alert_webhook=body.alert_webhook,
        notify_on_fail_only=body.notify_on_fail_only,
    )
    return R.ok(res)


@router.post("/onboarding/preflight", response_model=R[dict])
def preflight_onboarding(
    body: OnboardingPreflightIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_execute),
):
    if body.allow_private:
        require_permission("execution:manage")(current, db)
    res = governance_store.run_onboarding_preflight(
        db,
        api_probe_path=body.api_probe_path,
        allow_private=body.allow_private,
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
        getattr(current.user, "username", "")
        or getattr(current.user, "email", "")
        or f"user:{getattr(current.user, 'id', 0)}"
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
    db.commit()
    return R.ok(res)


@router.get("/versions/{version_id}/readiness", response_model=R[dict])
def get_version_readiness(
    version_id: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = acceptance_engine.compute_version_readiness(
        db,
        project_id=current.project_id or 0,
        version_id=version_id,
    )
    return R.ok(res)


@router.get("/versions/{version_id}/acceptance-report", response_model=R[dict])
def get_version_acceptance_report(
    version_id: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_read),
):
    res = acceptance_engine.build_version_acceptance_report(
        db,
        project_id=current.project_id or 0,
        version_id=version_id,
    )
    return R.ok(res)
