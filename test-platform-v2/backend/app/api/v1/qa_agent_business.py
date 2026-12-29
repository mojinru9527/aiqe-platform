"""Project-scoped intake and reviewed business knowledge."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, project_owner_grants, require_permission
from app.qa_agent import onboarding
from app.qa_agent.business import drafting, execution, findings, learning, planning, registry, workspace
from app.qa_agent.business.contracts import Definition, Term, Title
from app.qa_agent.engine import knowledge_hub, request_context
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["业务关系与持续学习"])
_manage = require_permission("project:manage")
_execute = require_permission("mission:execute")
_read = require_permission("mission:list")
_review = require_permission("knowledge:manage")


@router.post("/onboarding/complete", response_model=R[dict], dependencies=[Depends(_execute)])
def complete_onboarding(
    body: onboarding.IntakeRequest, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)
):
    if body.allow_private:
        require_permission("execution:manage")(current, db)
    return R.ok(onboarding.complete(db, current.project_id or 0, current.user.id, body))


@router.get("/knowledge/effective", response_model=R[dict])
def effective_knowledge(
    pack_slug: str,
    version_id: str | None = None,
    environment: str = "test",
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    items = knowledge_hub.effective_catalog(db, current.project_id or 0, pack_slug, version_id, environment)
    return R.ok({"items": items, "total": len(items)})


@router.post("/knowledge/revoke", response_model=R[dict])
def revoke_knowledge(
    rule_id: str,
    pack_slug: str,
    version_id: str | None = None,
    environment: str = "test",
    current: CurrentUser = Depends(_review),
    db: Session = Depends(get_db),
):
    return R.ok(
        knowledge_hub.revoke_reference(
            db,
            project_id=current.project_id or 0,
            pack_slug=pack_slug,
            version_id=version_id,
            environment=environment,
            rule_id=rule_id,
            actor=current.user.username,
        )
    )


class ScopeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    pack_slug: str = Field(min_length=1, max_length=80)
    version_id: str | None = Field(None, max_length=36)
    environment: Literal["test"] = "test"

    def scope(self, current: CurrentUser):
        return KnowledgeScope(current.project_id or 0, self.pack_slug, self.version_id or None, self.environment)


class DraftBody(ScopeBody):
    root: str = Field(max_length=400)
    title: Title
    aliases: list[Term] = Field(min_length=1, max_length=40)
    label: Title
    prefix: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]{0,30}$")
    text: str = Field(default="", max_length=6000)
    document_ids: list[str] = Field(default_factory=list, max_length=40)
    use_model: bool = False


class ProposalBody(ScopeBody):
    definition: Definition
    parent_id: str | None = None
    signal_id: str | None = None


class CorrectionBody(ScopeBody):
    revision_id: str
    text: str = Field(min_length=2, max_length=1500)
    run_id: str = ""
    check_id: str = ""


class ReviewBody(ScopeBody):
    action: Literal["approve", "reject", "revoke", "rollback"]
    note: str = Field(default="", max_length=500)


class ChangedEvidence(ScopeBody):
    run_id: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=5, max_length=500)


class PreviewBody(ScopeBody):
    instruction: str = Field(min_length=1, max_length=12000)
    client_targets: list[str] = Field(default_factory=list, max_length=20)
    parent_run_id: str | None = None
    attachments: list[dict] = Field(default_factory=list, max_length=5)


class BusinessAccess(BaseModel):
    project_id: int
    user_id: int
    execute: bool
    review: bool
    onboard: bool
    private_targets: bool


@router.get("/business/access", response_model=R[BusinessAccess])
def business_access(current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    """UI hints for this principal and project. Every write still has its own permission guard."""
    from app.services.rbac_service import has_permission

    grants = [*current.permissions, *project_owner_grants(current, db)]
    execute = has_permission(grants, "mission:execute")
    onboard = execute and has_permission(grants, "project:manage")
    return R.ok(
        BusinessAccess(
            project_id=current.project_id or 0,
            user_id=current.user.id,
            execute=execute,
            review=has_permission(grants, "knowledge:manage"),
            onboard=onboard,
            private_targets=onboard and has_permission(grants, "execution:manage"),
        )
    )


@router.get("/business/workspace", response_model=R[dict])
def overview(
    pack_slug: str,
    version_id: str | None = None,
    environment: Literal["test"] = "test",
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    scope = KnowledgeScope(current.project_id or 0, pack_slug, version_id or None, environment)
    return R.ok(workspace.workspace(db, scope))


class LibraryImport(ScopeBody):
    files: dict[str, str] = Field(min_length=1, max_length=25)
    primary: str = Field(min_length=1, max_length=160)


class SampleRequest(ScopeBody):
    paths: list[str] = Field(max_length=20)
    generation: int = Field(ge=1)
    extend: bool = False


@router.post("/business/library", response_model=R[dict], dependencies=[Depends(_execute), Depends(_review)])
def import_services(body: LibraryImport, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    from app.qa_agent.business import library

    return R.ok(library.replace(db, body.scope(current), body.files, body.primary, current.user.username))


@router.get("/business/library", response_model=R[dict])
def browse_service(
    pack_slug: str,
    service: str,
    version_id: str | None = None,
    query: str = "",
    offset: int = 0,
    current: CurrentUser = Depends(_read),
    db: Session = Depends(get_db),
):
    from app.qa_agent.business import library

    scope = KnowledgeScope(current.project_id or 0, pack_slug, version_id or None, "test")
    return R.ok(library.browse(db, scope, service, query, max(0, offset)))


@router.post("/business/library/sample", response_model=R[dict], dependencies=[Depends(_execute), Depends(_review)])
def sample_contracts(body: SampleRequest, current: CurrentUser = Depends(_manage), db: Session = Depends(get_db)):
    from app.qa_agent.business import inference

    require_permission("execution:manage")(current, db)
    return R.ok(
        inference.sample(
            db, body.scope(current), body.paths, current.user.username, generation=body.generation, extend=body.extend
        )
    )


@router.post("/business/suggest", response_model=R[dict])
def suggest(body: DraftBody, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    return R.ok(
        drafting.suggest(db, body.scope(current), **body.model_dump(exclude={"pack_slug", "environment", "version_id"}))
    )


@router.post("/business/proposals", response_model=R[dict])
def submit(body: ProposalBody, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    return R.ok(
        workspace.submit(
            db,
            body.scope(current),
            body.definition,
            actor=current.user.username,
            parent_id=body.parent_id,
            signal_id=body.signal_id,
        )
    )


@router.post("/business/revisions/{revision_id}/inherit", response_model=R[dict])
def inherit(revision_id: str, body: ScopeBody, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    candidate = registry.inherit(db, body.scope(current), revision_id, actor=current.user.username)
    return R.ok(workspace.summary(candidate))


@router.post("/business/correct", response_model=R[dict])
def correct(body: CorrectionBody, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    row = learning.amend(
        db,
        body.scope(current),
        body.revision_id,
        body.text,
        actor=current.user.username,
        run_id=body.run_id,
        check_id=body.check_id,
    )
    return R.ok(workspace.summary(row))


@router.post("/business/revisions/{revision_id}/review", response_model=R[dict])
def review(revision_id: str, body: ReviewBody, current: CurrentUser = Depends(_review), db: Session = Depends(get_db)):
    row = registry.review(
        db, body.scope(current), revision_id, action=body.action, actor=current.user.username, note=body.note
    )
    return R.ok(workspace.summary(row))


@router.post("/business/signals/{signal_id}/dismiss", response_model=R[dict])
def dismiss(signal_id: str, body: ScopeBody, current: CurrentUser = Depends(_review), db: Session = Depends(get_db)):
    return R.ok(workspace.dismiss(db, body.scope(current), signal_id, current.user.username))


@router.post("/business/preview", response_model=R[dict])
def preview(body: PreviewBody, current: CurrentUser = Depends(_execute), db: Session = Depends(get_db)):
    scope = body.scope(current)
    pack = registry.resolve(db, scope)
    query, context = request_context.bind_request(
        db,
        project_id=scope.project_id,
        user_id=current.user.id,
        pack_slug=scope.pack_slug,
        environment=scope.environment,
        version_id=scope.version_id,
        instruction=body.instruction,
        attachments=request_context.prepare_attachments(body.attachments),
        parent_run_id=body.parent_run_id,
    )
    result = planning.decide(db, pack, scope, query, context=context, targets=body.client_targets)
    if result is None:
        return R.ok({"matched": False, "detail": "未匹配到已审批的业务关系或明确字段预期"})
    return R.ok({"matched": True, **{k: v for k, v in result.items() if k != "plan"}})


@router.post("/v2/runs/{run_id}/recompute", response_model=R[dict])
def recompute(
    run_id: str, use_current: bool = False, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)
):
    return R.ok(execution.recompute(db, current.project_id or 0, run_id, use_current=use_current))


@router.post("/business/revisions/{revision_id}/simulate", response_model=R[dict])
def simulate(revision_id: str, body: ScopeBody, current: CurrentUser = Depends(_read), db: Session = Depends(get_db)):
    from app.qa_agent.business.simulation import simulate as simulate_candidate

    return R.ok(simulate_candidate(db, body.scope(current), revision_id))


@router.post("/business/findings/{fingerprint}/accept-change", response_model=R[dict])
def accept_change(
    fingerprint: str, body: ChangedEvidence, current: CurrentUser = Depends(_review), db: Session = Depends(get_db)
):
    return R.ok(
        findings.accept_change(
            db, body.scope(current), fingerprint, run_id=body.run_id, note=body.note, actor=current.user.username
        )
    )
