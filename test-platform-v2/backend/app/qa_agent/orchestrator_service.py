"""Service facade managing project-scoped NL Orchestration sessions (100% project-agnostic)."""

from __future__ import annotations

import asyncio
from threading import Lock
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent import governance_store
from app.qa_agent.change_impact import analyze_change_impact
from app.qa_agent.code_sandbox import RunTraceStep
from app.qa_agent.orchestrator import (
    OrchestrationSession,
    apply_clarifications,
    execute_frozen_plan,
    understand_and_plan,
)
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.primitives.executor import PackV2ScenarioExecutor
from app.qa_agent.release_governance import (
    PatchReviewRecord,
    ReleasePolicy,
    apply_patch_review_decision,
    evaluate_release_readiness,
    export_approved_ui_map_patch_bundle,
    extract_patch_records_from_report,
)
from app.qa_agent.repro_pack import build_fullstack_repro_pack
from app.qa_agent.resilience import CircuitBreaker
from app.qa_agent.schema import ProjectPackConfig

_STORE_LOCK = Lock()
_SESSIONS: dict[tuple[int, str], OrchestrationSession] = {}
_PATCH_REVIEWS: dict[tuple[int, str], PatchReviewRecord] = {}
_MAX_SESSIONS = 256


def _resolve_pack(pack_slug: str) -> ProjectPackConfig:
    packs = discover_packs()
    pack = packs.get(pack_slug)
    if pack is None:
        raise APIException(code=404, msg=f"PACK_NOT_FOUND: 未找到项目配置包 {pack_slug}", http_status=404)
    return pack


def _save_session(
    project_id: int,
    session: OrchestrationSession,
    *,
    db: Session | None = None,
    version_id: str | None = None,
) -> None:
    with _STORE_LOCK:
        if len(_SESSIONS) >= _MAX_SESSIONS and (project_id, session.session_id) not in _SESSIONS:
            oldest = next(iter(_SESSIONS))
            _SESSIONS.pop(oldest, None)
        _SESSIONS[(int(project_id), session.session_id)] = session
    if db is not None:
        governance_store.upsert_orchestration_session(
            db,
            project_id=project_id,
            session_dict=session.model_dump(mode="json"),
            version_id=version_id,
        )


def _load_session(project_id: int, session_id: str, *, db: Session | None = None) -> OrchestrationSession:
    with _STORE_LOCK:
        session = _SESSIONS.get((int(project_id), session_id))
    if session is None and db is not None:
        persisted = governance_store.load_persisted_session(db, project_id=project_id, session_id=session_id)
        if persisted is not None:
            session = OrchestrationSession.model_validate(persisted)
            with _STORE_LOCK:
                _SESSIONS[(int(project_id), session_id)] = session
    if session is None:
        raise APIException(code=404, msg=f"ORCHESTRATION_NOT_FOUND: 未找到会话 {session_id}", http_status=404)
    return session


def clear_sessions() -> None:
    """Test helper to reset in-memory orchestration sessions and patch reviews."""
    with _STORE_LOCK:
        _SESSIONS.clear()
        _PATCH_REVIEWS.clear()


def _register_report_patches(
    project_id: int,
    report: dict[str, Any] | None,
    *,
    db: Session | None = None,
) -> None:
    if not isinstance(report, dict):
        return
    records = extract_patch_records_from_report(report)
    if not records:
        return
    with _STORE_LOCK:
        for rec in records:
            key = (int(project_id), rec.proposal_id)
            if key not in _PATCH_REVIEWS:
                _PATCH_REVIEWS[key] = rec
    if db is not None:
        for rec in records:
            governance_store.upsert_heal_patch_review(
                db,
                project_id=project_id,
                proposal_id=rec.proposal_id,
                pack_slug=rec.pack_slug,
                session_id=rec.session_id,
                status=rec.status,
                reviewer=rec.reviewer,
                payload=rec.model_dump(mode="json"),
            )


def _persist_report_artifacts(
    db: Session | None,
    *,
    project_id: int,
    session: OrchestrationSession,
    version_id: str | None = None,
) -> None:
    if db is None or not isinstance(session.report, dict):
        return
    trace_steps: list[RunTraceStep] = []
    for idx, row in enumerate(session.report.get("sub_goal_results") or []):
        if not isinstance(row, dict):
            continue
        ev = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        trace_steps.append(
            RunTraceStep(
                step_index=idx,
                step_id=str(row.get("sub_goal_id") or f"SG-{idx + 1:02d}"),
                status=str(row.get("outcome") or "BLOCKED")
                if str(row.get("outcome") or "") in ("PASS", "FAIL", "BLOCKED", "SKIPPED")
                else "BLOCKED",
                thought=f"执行子目标：{row.get('title', '')}（模式={row.get('mode', '')}，风险={row.get('risk_level', 'L0')}）",
                action={
                    "mode": row.get("mode", ""),
                    "target_ref": row.get("target_ref", ""),
                    "client_targets": row.get("client_targets", []),
                },
                observation={
                    "outcome": row.get("outcome", ""),
                    "reason": row.get("reason", ""),
                    "teardown_verified": row.get("teardown_verified"),
                    "evidence_keys": sorted(ev.keys())[:20],
                },
                screenshot_ref=str(ev.get("screenshot_path") or ""),
                assertions=list(ev.get("assertions") or []) if isinstance(ev.get("assertions"), list) else [],
                duration_ms=int(ev.get("duration_ms") or 0),
            )
        )
    if trace_steps:
        governance_store.append_run_traces(
            db,
            project_id=project_id,
            session_id=session.session_id,
            steps=trace_steps,
        )
    repro = session.report.get("repro_pack") if isinstance(session.report.get("repro_pack"), dict) else {}
    for finding in session.report.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        fp = str(finding.get("fingerprint") or "").strip()
        if not fp:
            continue
        governance_store.upsert_defect_ledger_entry(
            db,
            project_id=project_id,
            pack_slug=session.pack_slug,
            fingerprint=fp,
            title=str(finding.get("summary") or finding.get("reason") or "Unnamed defect"),
            severity=str(finding.get("severity") or "P1"),
            version_id=version_id,
            root_cause=str(finding.get("root_cause") or ""),
            fix_suggestion=str(finding.get("fix_suggestion") or ""),
            repro_pack=repro,
            status="OPEN",
        )


def create_plan(
    *,
    project_id: int,
    pack_slug: str,
    instruction: str,
    environment: str = "test",
    client_targets: list[str] | None = None,
    clarifications: dict[str, Any] | None = None,
    version_id: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    pack = _resolve_pack(pack_slug)
    try:
        session = understand_and_plan(
            pack,
            instruction,
            environment=environment,
            client_targets=client_targets,
            clarifications=clarifications,
        )
    except ValueError as exc:
        raise APIException(code=400, msg=str(exc), http_status=400) from exc
    _save_session(project_id, session, db=db, version_id=version_id)
    return session.model_dump(mode="json")


def submit_clarifications(
    *,
    project_id: int,
    session_id: str,
    answers: dict[str, Any],
    db: Session | None = None,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id, db=db)
    pack = _resolve_pack(session.pack_slug)
    updated = apply_clarifications(pack, session, answers)
    _save_session(project_id, updated, db=db)
    return updated.model_dump(mode="json")


def get_session(*, project_id: int, session_id: str, db: Session | None = None) -> dict[str, Any]:
    return _load_session(project_id, session_id, db=db).model_dump(mode="json")


def list_sessions(
    *,
    project_id: int,
    pack_slug: str | None = None,
    version_id: str | None = None,
    limit: int = 50,
    db: Session | None = None,
) -> dict[str, Any]:
    if db is not None:
        return governance_store.list_persisted_sessions(
            db,
            project_id=project_id,
            pack_slug=pack_slug,
            version_id=version_id,
            limit=limit,
        )
    pid = int(project_id)
    with _STORE_LOCK:
        items = [s.model_dump(mode="json") for (proj, _), s in _SESSIONS.items() if proj == pid]
    if pack_slug:
        items = [s for s in items if s.get("pack_slug") == pack_slug]
    return {"total": len(items[:limit]), "items": items[:limit]}


def get_session_trace(*, project_id: int, session_id: str, db: Session | None = None) -> dict[str, Any]:
    if db is not None:
        return governance_store.list_run_traces(db, project_id=project_id, session_id=session_id)
    return {"session_id": session_id, "total_steps": 0, "steps": []}


def apply_session_feedback(
    *,
    project_id: int,
    session_id: str,
    items: list[dict[str, Any]],
    applied_by: str,
    version_id: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    if db is None:
        raise APIException(code=500, msg="DB_SESSION_REQUIRED", http_status=500)
    return governance_store.record_knowledge_feedback(
        db,
        project_id=project_id,
        session_id=session_id,
        items=items,
        applied_by=applied_by,
        version_id=version_id,
    )


def get_repro_pack(*, project_id: int, session_id: str, db: Session | None = None) -> dict[str, Any]:
    """Return the sealed, redacted full-stack repro pack for a completed orchestration session."""
    session = _load_session(project_id, session_id, db=db)
    if not session.report:
        raise APIException(
            code=409,
            msg=f"REPRO_PACK_NOT_READY: 会话 {session_id} 尚未完成执行",
            http_status=409,
        )
    repro = session.report.get("repro_pack")
    if isinstance(repro, dict):
        return repro
    return build_fullstack_repro_pack(session.report)


def run_frozen_session(
    *,
    project_id: int,
    session_id: str,
    plan_digest: str,
    human_confirmed: bool = False,
    scenario_executor: PackV2ScenarioExecutor | None = None,
    suite_runner: Any = None,
    react_runner: Any = None,
    circuit_breaker: CircuitBreaker | None = None,
    max_retries: int = 0,
    existing_fingerprints: list[str] | None = None,
    version_id: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id, db=db)
    pack = _resolve_pack(session.pack_slug)
    try:
        completed = asyncio.run(
            execute_frozen_plan(
                pack,
                session,
                expected_plan_digest=plan_digest,
                scenario_executor=scenario_executor,
                suite_runner=suite_runner,
                react_runner=react_runner,
                human_confirmed=human_confirmed,
                circuit_breaker=circuit_breaker,
                max_retries=max_retries,
                existing_fingerprints=existing_fingerprints or (),
            )
        )
    except PermissionError as exc:
        raise APIException(code=403, msg=str(exc), http_status=403) from exc
    except ValueError as exc:
        raise APIException(code=409, msg=str(exc), http_status=409) from exc
    _save_session(project_id, completed, db=db, version_id=version_id)
    _register_report_patches(project_id, completed.report, db=db)
    _persist_report_artifacts(db, project_id=project_id, session=completed, version_id=version_id)
    return completed.model_dump(mode="json")


def analyze_pack_change_impact(
    *,
    project_id: int,
    pack_slug: str,
    changed_files: list[str] | None = None,
    change_summary: str = "",
    diff_excerpt: str = "",
    environment: str = "test",
) -> dict[str, Any]:
    _ = project_id
    pack = _resolve_pack(pack_slug)
    try:
        report = analyze_change_impact(
            pack,
            changed_files=changed_files or (),
            change_summary=change_summary,
            diff_excerpt=diff_excerpt,
            environment=environment,
        )
    except ValueError as exc:
        raise APIException(code=400, msg=str(exc), http_status=400) from exc
    return report.model_dump(mode="json")


def list_heal_proposals(
    *,
    project_id: int,
    pack_slug: str | None = None,
    status: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    pid = int(project_id)
    by_id: dict[str, PatchReviewRecord] = {}
    if db is not None:
        for raw in governance_store.list_persisted_heal_patch_reviews(
            db, project_id=pid, pack_slug=pack_slug, status=status
        ):
            rec = PatchReviewRecord.model_validate(raw)
            by_id[rec.proposal_id] = rec
    with _STORE_LOCK:
        for (proj, _), rec in _PATCH_REVIEWS.items():
            if proj == pid and rec.proposal_id not in by_id:
                by_id[rec.proposal_id] = rec
    items = list(by_id.values())
    if pack_slug:
        items = [r for r in items if r.pack_slug == pack_slug]
    if status:
        items = [r for r in items if r.status == status]
    bundle = export_approved_ui_map_patch_bundle(pack_slug, items) if pack_slug else None
    return {
        "total": len(items),
        "items": [r.model_dump(mode="json") for r in items],
        "approved_patch_bundle": bundle,
    }


def review_heal_proposal(
    *,
    project_id: int,
    proposal_id: str,
    decision: Literal["APPROVED", "REJECTED"],
    reviewer: str,
    note: str = "",
    db: Session | None = None,
) -> dict[str, Any]:
    key = (int(project_id), proposal_id)
    with _STORE_LOCK:
        record = _PATCH_REVIEWS.get(key)
    if record is None and db is not None:
        for raw in governance_store.list_persisted_heal_patch_reviews(db, project_id=int(project_id)):
            if raw.get("proposal_id") == proposal_id:
                record = PatchReviewRecord.model_validate(raw)
                break
    if record is None:
        raise APIException(
            code=404,
            msg=f"PATCH_PROPOSAL_NOT_FOUND: 未找到自愈补丁建议 {proposal_id}",
            http_status=404,
        )
    try:
        updated = apply_patch_review_decision(record, decision=decision, reviewer=reviewer, note=note)
    except ValueError as exc:
        raise APIException(code=409, msg=str(exc), http_status=409) from exc
    with _STORE_LOCK:
        _PATCH_REVIEWS[key] = updated
    if db is not None:
        governance_store.upsert_heal_patch_review(
            db,
            project_id=int(project_id),
            proposal_id=updated.proposal_id,
            pack_slug=updated.pack_slug,
            session_id=updated.session_id,
            status=updated.status,
            reviewer=updated.reviewer,
            payload=updated.model_dump(mode="json"),
        )
    return updated.model_dump(mode="json")


def get_release_decision(
    *,
    project_id: int,
    session_id: str,
    strict_self_heal: bool = False,
    max_flaky_rate: float = 0.20,
    db: Session | None = None,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id, db=db)
    if not session.report:
        raise APIException(
            code=409,
            msg=f"RELEASE_DECISION_NOT_READY: 会话 {session_id} 尚未完成执行",
            http_status=409,
        )
    pid = int(project_id)
    with _STORE_LOCK:
        prior_reports = [
            s.report
            for (proj, sid), s in _SESSIONS.items()
            if proj == pid and sid != session_id and s.pack_slug == session.pack_slug and isinstance(s.report, dict)
        ]
        patch_reviews = [
            rec
            for (proj, _), rec in _PATCH_REVIEWS.items()
            if proj == pid and rec.pack_slug == session.pack_slug
        ]
    decision = evaluate_release_readiness(
        session.report,
        historical_reports=prior_reports,
        patch_reviews=patch_reviews,
        policy=ReleasePolicy(strict_self_heal=strict_self_heal, max_flaky_rate=max_flaky_rate),
    )
    return decision.model_dump(mode="json")
