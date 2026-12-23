"""Service facade managing project-scoped NL Orchestration sessions (100% project-agnostic)."""

from __future__ import annotations

import asyncio
from threading import Lock
from typing import Any, Literal

from app.core.exceptions import APIException
from app.qa_agent.change_impact import analyze_change_impact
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


def _save_session(project_id: int, session: OrchestrationSession) -> None:
    with _STORE_LOCK:
        if len(_SESSIONS) >= _MAX_SESSIONS and (project_id, session.session_id) not in _SESSIONS:
            oldest = next(iter(_SESSIONS))
            _SESSIONS.pop(oldest, None)
        _SESSIONS[(int(project_id), session.session_id)] = session


def _load_session(project_id: int, session_id: str) -> OrchestrationSession:
    with _STORE_LOCK:
        session = _SESSIONS.get((int(project_id), session_id))
    if session is None:
        raise APIException(code=404, msg=f"ORCHESTRATION_NOT_FOUND: 未找到会话 {session_id}", http_status=404)
    return session


def clear_sessions() -> None:
    """Test helper to reset in-memory orchestration sessions and patch reviews."""
    with _STORE_LOCK:
        _SESSIONS.clear()
        _PATCH_REVIEWS.clear()


def _register_report_patches(project_id: int, report: dict[str, Any] | None) -> None:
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


def create_plan(
    *,
    project_id: int,
    pack_slug: str,
    instruction: str,
    environment: str = "test",
    client_targets: list[str] | None = None,
    clarifications: dict[str, Any] | None = None,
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
    _save_session(project_id, session)
    return session.model_dump(mode="json")


def submit_clarifications(
    *,
    project_id: int,
    session_id: str,
    answers: dict[str, Any],
) -> dict[str, Any]:
    session = _load_session(project_id, session_id)
    pack = _resolve_pack(session.pack_slug)
    updated = apply_clarifications(pack, session, answers)
    _save_session(project_id, updated)
    return updated.model_dump(mode="json")


def get_session(*, project_id: int, session_id: str) -> dict[str, Any]:
    return _load_session(project_id, session_id).model_dump(mode="json")


def get_repro_pack(*, project_id: int, session_id: str) -> dict[str, Any]:
    """Return the sealed, redacted full-stack repro pack for a completed orchestration session."""
    session = _load_session(project_id, session_id)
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
) -> dict[str, Any]:
    session = _load_session(project_id, session_id)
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
    _save_session(project_id, completed)
    _register_report_patches(project_id, completed.report)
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
) -> dict[str, Any]:
    pid = int(project_id)
    with _STORE_LOCK:
        items = [rec for (proj, _), rec in _PATCH_REVIEWS.items() if proj == pid]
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
) -> dict[str, Any]:
    key = (int(project_id), proposal_id)
    with _STORE_LOCK:
        record = _PATCH_REVIEWS.get(key)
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
    return updated.model_dump(mode="json")


def get_release_decision(
    *,
    project_id: int,
    session_id: str,
    strict_self_heal: bool = False,
    max_flaky_rate: float = 0.20,
) -> dict[str, Any]:
    session = _load_session(project_id, session_id)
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
