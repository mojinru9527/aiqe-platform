"""Service facade managing project-scoped NL Orchestration sessions (100% project-agnostic)."""

from __future__ import annotations

import asyncio
from threading import Lock
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent import governance_store
from app.qa_agent.change_impact import analyze_change_impact
from app.qa_agent.code_sandbox import (
    CodeActSandboxRunner,
    RunTraceStep,
    build_guard_from_pack,
)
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


def _resolve_pack(pack_slug: str, *, db: Session | None = None, project_id: int = 0) -> ProjectPackConfig:
    if db is not None:
        from app.qa_agent import service as qa_service

        pack = qa_service.resolve_pack_for_project(db, project_id, pack_slug)
    else:
        pack = discover_packs().get(pack_slug)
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
            if persisted.get("state") not in ("UNDERSTAND", "CLARIFY", "PLAN_FROZEN", "EXECUTE", "REPORT", "CANCELLED"):
                persisted = {**persisted, "state": "REPORT"}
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
    pack = _resolve_pack(pack_slug, db=db, project_id=project_id)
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
    pack = _resolve_pack(session.pack_slug, db=db, project_id=project_id)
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
    sess_pack = ""
    try:
        sess_pack = _load_session(project_id, session_id, db=db).pack_slug
    except APIException:
        sess_pack = ""
    enriched: list[dict[str, Any]] = []
    for raw in items:
        entry = dict(raw)
        payload = dict(entry.get("payload") or {}) if isinstance(entry.get("payload"), dict) else {}
        if sess_pack and not payload.get("pack_slug"):
            payload["pack_slug"] = sess_pack
        entry["payload"] = payload
        enriched.append(entry)
    return governance_store.record_knowledge_feedback(
        db,
        project_id=project_id,
        session_id=session_id,
        items=enriched,
        applied_by=applied_by,
        version_id=version_id,
    )


def get_session_feedback_candidates(
    *,
    project_id: int,
    session_id: str,
    db: Session | None = None,
) -> dict[str, Any]:
    """Derive dynamic knowledge flywheel candidates from a session's real execution findings & traces."""
    session = _load_session(project_id, session_id, db=db)
    report = session.report if isinstance(session.report, dict) else {}
    items: list[dict[str, Any]] = []

    for idx, finding in enumerate(report.get("findings") or [], start=1):
        if not isinstance(finding, dict):
            continue
        title = str(finding.get("summary") or finding.get("reason") or f"异常规则 #{idx}")[:180]
        items.append(
            {
                "candidate_id": f"rule-{idx}",
                "item_type": "rule",
                "title": f"沉淀回归断言：{title}",
                "detail": str(finding.get("root_cause") or finding.get("fix_suggestion") or finding.get("reason") or ""),
                "payload": {
                    "pack_slug": session.pack_slug,
                    "source": "session_finding",
                    "fingerprint": finding.get("fingerprint", ""),
                    "severity": finding.get("severity", "P1"),
                    "fix_suggestion": finding.get("fix_suggestion", ""),
                },
            }
        )

    resilience = report.get("resilience") if isinstance(report.get("resilience"), dict) else {}
    for idx, heal in enumerate(resilience.get("self_heal_events") or [], start=1):
        if not isinstance(heal, dict):
            continue
        old_sel = str(heal.get("original_selector") or heal.get("old_selector") or "old")
        new_sel = str(heal.get("healed_selector") or heal.get("new_selector") or "new")
        items.append(
            {
                "candidate_id": f"elem-{idx}",
                "item_type": "element",
                "title": f"写回自愈选择器：{old_sel} -> {new_sel}"[:180],
                "detail": str(heal.get("reason") or "运行时自愈命中更稳定定位器"),
                "payload": {
                    "pack_slug": session.pack_slug,
                    "source": "self_heal",
                    "old_selector": old_sel,
                    "new_selector": new_sel,
                },
            }
        )

    for idx, row in enumerate(report.get("sub_goal_results") or [], start=1):
        if not isinstance(row, dict) or row.get("outcome") != "PASS":
            continue
        items.append(
            {
                "candidate_id": f"auto-{idx}",
                "item_type": "automation",
                "title": f"固化核心巡检：{row.get('title') or row.get('target_ref') or idx}"[:180],
                "detail": f"模式={row.get('mode', '')}，环境={session.environment}，可加入版本必跑冒烟集",
                "payload": {
                    "pack_slug": session.pack_slug,
                    "source": "passed_sub_goal",
                    "target_ref": row.get("target_ref", ""),
                    "mode": row.get("mode", ""),
                },
            }
        )

    return {
        "session_id": session.session_id,
        "pack_slug": session.pack_slug,
        "total": len(items),
        "items": items[:15],
    }


def cancel_session(
    *,
    project_id: int,
    session_id: str,
    reason: str = "用户手动终止执行",
    db: Session | None = None,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id, db=db)
    updated = session.model_copy(deep=True)
    updated.state = "CANCELLED"
    if isinstance(updated.report, dict):
        updated.report = {**updated.report, "cancelled_reason": reason}
    else:
        updated.report = {"cancelled_reason": reason, "release_verdict": "NEEDS_INFO"}
    _save_session(project_id, updated, db=db)
    return updated.model_dump(mode="json")


def run_session_sandbox_probe(
    *,
    project_id: int,
    session_id: str,
    code: str,
    timeout_seconds: int = 30,
    db: Session | None = None,
) -> dict[str, Any]:
    """Execute an AST-audited Code-Act probe bound to the session's pack/environment guard."""
    session = _load_session(project_id, session_id, db=db)
    pack = _resolve_pack(session.pack_slug, db=db, project_id=project_id)
    guard = build_guard_from_pack(pack, session.environment)
    runner = CodeActSandboxRunner(guard, timeout_seconds=timeout_seconds)
    result = runner.run(code, run_id=f"{session.session_id}-probe")
    if db is not None and result.trace_steps:
        governance_store.append_run_traces(
            db,
            project_id=project_id,
            session_id=session.session_id,
            steps=result.trace_steps,
        )
    return result.model_dump(mode="json")


def run_standalone_sandbox_probe(
    *,
    project_id: int,
    pack_slug: str,
    code: str,
    environment: str = "test",
    timeout_seconds: int = 30,
    version_id: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    """Run an AST-audited Code-Act probe directly without requiring an existing orchestration session."""
    import uuid

    pack = _resolve_pack(pack_slug, db=db, project_id=project_id)
    guard = build_guard_from_pack(pack, environment)
    runner = CodeActSandboxRunner(guard, timeout_seconds=timeout_seconds)
    probe_session_id = f"probe-{uuid.uuid4().hex[:10]}"
    result = runner.run(code, run_id=probe_session_id)
    if db is not None:
        governance_store.upsert_orchestration_session(
            db,
            project_id=project_id,
            session_dict={
                "session_id": probe_session_id,
                "pack_slug": pack_slug,
                "environment": environment,
                "instruction": "Code-Act 沙盒只读探针",
                "state": "REPORT",
                "plan_digest": result.result_proof,
                "report": {
                    "session_id": probe_session_id,
                    "pack_slug": pack_slug,
                    "environment": environment,
                    "summary": {
                        "total_sub_goals": 1,
                        "passed": 1 if result.outcome == "PASS" else 0,
                        "failed": 0 if result.outcome == "PASS" else 1,
                        "blocked": 1 if result.outcome == "BLOCKED" else 0,
                    },
                    "sub_goal_results": [],
                    "findings": [],
                    "sandbox_probe": result.model_dump(mode="json"),
                },
            },
            version_id=version_id,
            mode="sandbox_probe",
        )
        if result.trace_steps:
            governance_store.append_run_traces(
                db,
                project_id=project_id,
                session_id=probe_session_id,
                steps=result.trace_steps,
            )
    out = result.model_dump(mode="json")
    out["session_id"] = probe_session_id
    return out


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
    user_id: int = 0,
    scenario_executor: PackV2ScenarioExecutor | None = None,
    suite_runner: Any = None,
    react_runner: Any = None,
    sandbox_runner: Any = None,
    circuit_breaker: CircuitBreaker | None = None,
    max_retries: int = 0,
    existing_fingerprints: list[str] | None = None,
    version_id: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id, db=db)
    pack = _resolve_pack(session.pack_slug, db=db, project_id=project_id)
    if (
        scenario_executor is None
        or suite_runner is None
        or react_runner is None
        or sandbox_runner is None
    ):
        from app.qa_agent.engine.executors import build_default_executors

        defaults = build_default_executors(
            db,
            project_id,
            user_id,
            run_id=session_id,
            pack=pack,
            environment=session.environment,
        )
        scenario_executor = scenario_executor or defaults["scenario_executor"]
        suite_runner = suite_runner or defaults["suite_runner"]
        react_runner = react_runner or defaults["react_runner"]
        sandbox_runner = sandbox_runner or defaults["sandbox_runner"]
    try:
        completed = asyncio.run(
            execute_frozen_plan(
                pack,
                session,
                expected_plan_digest=plan_digest,
                scenario_executor=scenario_executor,
                suite_runner=suite_runner,
                react_runner=react_runner,
                sandbox_runner=sandbox_runner,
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
    db: Session | None = None,
) -> dict[str, Any]:
    pack = _resolve_pack(pack_slug, db=db, project_id=project_id)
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
    seen_reports: dict[str, dict[str, Any]] = {}
    reviews_by_id: dict[str, PatchReviewRecord] = {}
    if db is not None:
        from app.models.qa_governance import QaOrchestrationSessionRecord
        from sqlalchemy import select as _sa_select

        db_sessions = list(
            db.execute(
                _sa_select(QaOrchestrationSessionRecord).where(
                    QaOrchestrationSessionRecord.project_id == pid,
                    QaOrchestrationSessionRecord.pack_slug == session.pack_slug,
                )
            ).scalars().all()
        )
        for ds in db_sessions:
            if ds.session_id == session_id:
                continue
            rep = (ds.session_json or {}).get("report") if isinstance(ds.session_json, dict) else None
            if isinstance(rep, dict):
                seen_reports[ds.session_id] = rep
        for raw in governance_store.list_persisted_heal_patch_reviews(
            db, project_id=pid, pack_slug=session.pack_slug
        ):
            rec = PatchReviewRecord.model_validate(raw)
            reviews_by_id[rec.proposal_id] = rec
    with _STORE_LOCK:
        for (proj, sid), s in _SESSIONS.items():
            if proj == pid and sid != session_id and s.pack_slug == session.pack_slug and isinstance(s.report, dict):
                seen_reports.setdefault(sid, s.report)
        for (proj, _), rec in _PATCH_REVIEWS.items():
            if proj == pid and rec.pack_slug == session.pack_slug:
                reviews_by_id.setdefault(rec.proposal_id, rec)
    prior_reports = list(seen_reports.values())
    patch_reviews = list(reviews_by_id.values())
    decision = evaluate_release_readiness(
        session.report,
        historical_reports=prior_reports,
        patch_reviews=patch_reviews,
        policy=ReleasePolicy(strict_self_heal=strict_self_heal, max_flaky_rate=max_flaky_rate),
    )
    return decision.model_dump(mode="json")
