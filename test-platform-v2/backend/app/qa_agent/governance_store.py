"""Persistent Governance Store, Onboarding Discovery & One-Click Preflight (100% project-agnostic).

Backs all 6 VNext.15 tables:
1. `qa_release_versions` (create/list/3-state signoff GO/CONDITIONAL_GO/NO_GO)
2. `qa_orchestration_sessions` (durable NL orchestration sessions)
3. `qa_run_traces` (redacted whitebox execution step timeline)
4. `qa_defect_ledger` (SHA256-fingerprinted cross-version defect ledger)
5. `qa_heal_patch_reviews` (persistent self-heal selector approval records)
6. `qa_knowledge_feedback_logs` (knowledge flywheel audit + version counter)
"""

from __future__ import annotations

import logging

import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.aiqe.services.evidence_redactor import redact_result
from app.core.exceptions import APIException
from app.qa_agent.evidence_values import mapping_or_empty
from app.qa_agent.target_access import api_connection, api_pin_digest, check_target, onboarding_guard, probe_url
from app.models.qa_agent import QaAgentPack
from app.models.qa_governance import (
    QaDefectLedger,
    QaEvalRevision,
    QaHealPatchReview,
    QaKnowledgeFeedbackLog,
    QaOrchestrationSessionRecord,
    QaReleaseVersion,
    QaRunTrace,
)
from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS, RunTraceStep, SandboxHttpGuard
from app.qa_agent.eval_revision import EvalSuiteRevision
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import ProjectPackConfig
from app.services import ai_client

SignoffStatus = Literal["GO", "CONDITIONAL_GO", "NO_GO"]
FeedbackItemType = Literal["rule", "automation", "element"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


# ── 1. Release Versions (3-state signoff) ───────────────────────────────────


def _serialize_version(row: QaReleaseVersion) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "version_code": row.version_code,
        "title": row.title,
        "pack_slug": row.pack_slug,
        "status": row.status,
        "signed_by": row.signed_by,
        "signed_at": _iso(row.signed_at),
        "sign_note": row.sign_note,
        "waiver": row.waiver_json or {},
        "fed_back_count": int(row.fed_back_count or 0),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def list_release_versions(
    db: Session,
    *,
    project_id: int,
    pack_slug: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    stmt = select(QaReleaseVersion).where(QaReleaseVersion.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaReleaseVersion.pack_slug == pack_slug)
    if status:
        stmt = stmt.where(QaReleaseVersion.status == status)
    stmt = stmt.order_by(QaReleaseVersion.created_at.desc()).limit(max(1, min(limit, 200)))
    rows = list(db.execute(stmt).scalars().all())
    return {"total": len(rows), "items": [_serialize_version(r) for r in rows]}


def create_release_version(
    db: Session,
    *,
    project_id: int,
    version_code: str,
    title: str,
    pack_slug: str,
) -> dict[str, Any]:
    code = (version_code or "").strip()
    slug = (pack_slug or "").strip()
    if not code or not slug:
        raise APIException(code=400, msg="INVALID_VERSION: version_code 与 pack_slug 均不能为空", http_status=400)
    existing = db.execute(
        select(QaReleaseVersion).where(
            QaReleaseVersion.project_id == int(project_id),
            QaReleaseVersion.pack_slug == slug,
            QaReleaseVersion.version_code == code,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise APIException(
            code=409,
            msg=f"VERSION_EXISTS: 版本 {code} ({slug}) 已存在",
            http_status=409,
        )
    row = QaReleaseVersion(
        project_id=int(project_id),
        version_code=code,
        title=(title or code).strip()[:240],
        pack_slug=slug,
        status="TESTING",
        waiver_json={},
        fed_back_count=0,
    )
    db.add(row)
    db.flush()
    return _serialize_version(row)


def signoff_release_version(
    db: Session,
    *,
    project_id: int,
    version_id: str,
    status: SignoffStatus,
    signed_by: str,
    sign_note: str = "",
    waiver: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if status not in ("GO", "CONDITIONAL_GO", "NO_GO"):
        raise APIException(code=400, msg=f"INVALID_SIGNOFF_STATUS: {status}", http_status=400)
    signer = (signed_by or "").strip()
    if not signer:
        raise APIException(code=400, msg="SIGNER_REQUIRED: signed_by 不能为空", http_status=400)

    row = db.execute(
        select(QaReleaseVersion).where(
            QaReleaseVersion.id == version_id,
            QaReleaseVersion.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if row is None:
        raise APIException(code=404, msg=f"VERSION_NOT_FOUND: 未找到版本 {version_id}", http_status=404)

    waiver_data = dict(waiver or {})
    if status == "CONDITIONAL_GO":
        reason = str(waiver_data.get("reason") or "").strip()
        approver = str(waiver_data.get("approver") or "").strip()
        if not reason or not approver:
            raise APIException(
                code=400,
                msg="WAIVER_REQUIRED: CONDITIONAL_GO 必须填写 waiver.reason 与 waiver.approver（P2 豁免凭据）",
                http_status=400,
            )

    # Check if any linked orchestration session reported canary residue -> block GO/CONDITIONAL_GO!
    if status in ("GO", "CONDITIONAL_GO"):
        linked_sessions = db.execute(
            select(QaOrchestrationSessionRecord).where(
                QaOrchestrationSessionRecord.project_id == int(project_id),
                QaOrchestrationSessionRecord.version_id == version_id,
            )
        ).scalars().all()
        for sess in linked_sessions:
            report = (sess.session_json or {}).get("report") or {}
            canary = report.get("canary_reconciliation") or {}
            if canary.get("status") == "RESIDUE_DETECTED" or canary.get("release_blocked") is True:
                raise APIException(
                    code=409,
                    msg=(
                        f"RESIDUE_DETECTED_BLOCKS_SIGNOFF: 会话 {sess.session_id} 检测到生产金丝雀残留，"
                        "严禁签发 GO / CONDITIONAL_GO"
                    ),
                    http_status=409,
                )

    # VNext.18 + v5.0: Hard Senior QA readiness gates prevent empty/fake GO & CONDITIONAL_GO signoffs!
    if status in ("GO", "CONDITIONAL_GO"):
        from app.qa_agent.acceptance_engine import compute_version_readiness

        readiness = compute_version_readiness(db, project_id=project_id, version_id=version_id)
        gates = readiness.get("blocking_gates") or []
        if status == "GO" and (gates or not readiness.get("can_go")):
            summary = "；".join(f"[{g['code']}] {g['message']}" for g in gates[:4]) or "存在未解除的会话失败阻断"
            raise APIException(
                code=409,
                msg=f"READINESS_GATE_BLOCKED: 当前版本不满足 GO 放行门禁 — {summary}",
                http_status=409,
            )
        if status == "CONDITIONAL_GO" and not readiness.get("can_conditional_go"):
            hard_gates = [g for g in gates if g.get("severity") == "BLOCKER"]
            summary = "；".join(f"[{g['code']}] {g['message']}" for g in hard_gates[:4]) or "缺少有效实测执行证据或存在阻断缺陷"
            raise APIException(
                code=409,
                msg=f"READINESS_GATE_BLOCKED: 当前版本不满足 CONDITIONAL_GO 带条件放行门禁 — {summary}",
                http_status=409,
            )

    row.status = status
    row.signed_by = signer[:120]
    row.signed_at = _utcnow()
    row.sign_note = (sign_note or "").strip()
    row.waiver_json = waiver_data
    row.updated_at = _utcnow()
    db.flush()
    return _serialize_version(row)


# ── 2. Orchestration Sessions Persistence ───────────────────────────────────


def upsert_orchestration_session(
    db: Session,
    *,
    project_id: int,
    session_dict: dict[str, Any],
    version_id: str | None = None,
    mode: str = "orchestrate",
) -> dict[str, Any]:
    sid = str(session_dict.get("session_id") or "").strip()
    if not sid:
        raise ValueError("session_id is required")
    row = db.execute(
        select(QaOrchestrationSessionRecord).where(
            QaOrchestrationSessionRecord.session_id == sid,
            QaOrchestrationSessionRecord.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if row is None:
        row = QaOrchestrationSessionRecord(
            project_id=int(project_id),
            version_id=version_id,
            session_id=sid,
            pack_slug=str(session_dict.get("pack_slug") or ""),
            environment=str(session_dict.get("environment") or "test"),
            mode=mode,
            state=str(session_dict.get("state") or "UNDERSTAND"),
            plan_digest=str(session_dict.get("plan_digest") or ""),
            session_json=session_dict,
        )
        db.add(row)
    else:
        if version_id is not None:
            row.version_id = version_id
        row.environment = str(session_dict.get("environment") or row.environment)
        row.state = str(session_dict.get("state") or row.state)
        row.plan_digest = str(session_dict.get("plan_digest") or row.plan_digest)
        row.session_json = session_dict
        row.updated_at = _utcnow()
    db.flush()
    return _serialize_session_row(row)


def _serialize_session_row(row: QaOrchestrationSessionRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "version_id": row.version_id,
        "session_id": row.session_id,
        "pack_slug": row.pack_slug,
        "environment": row.environment,
        "mode": row.mode,
        "state": row.state,
        "plan_digest": row.plan_digest,
        "session": row.session_json or {},
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def list_persisted_sessions(
    db: Session,
    *,
    project_id: int,
    pack_slug: str | None = None,
    version_id: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    stmt = select(QaOrchestrationSessionRecord).where(
        QaOrchestrationSessionRecord.project_id == int(project_id)
    )
    if pack_slug:
        stmt = stmt.where(QaOrchestrationSessionRecord.pack_slug == pack_slug)
    if version_id:
        stmt = stmt.where(QaOrchestrationSessionRecord.version_id == version_id)
    stmt = stmt.order_by(QaOrchestrationSessionRecord.updated_at.desc()).limit(max(1, min(limit, 200)))
    rows = list(db.execute(stmt).scalars().all())
    return {"total": len(rows), "items": [_serialize_session_row(r) for r in rows]}


def load_persisted_session(
    db: Session,
    *,
    project_id: int,
    session_id: str,
) -> dict[str, Any] | None:
    row = db.execute(
        select(QaOrchestrationSessionRecord).where(
            QaOrchestrationSessionRecord.project_id == int(project_id),
            QaOrchestrationSessionRecord.session_id == session_id,
        )
    ).scalar_one_or_none()
    return dict(row.session_json) if row is not None else None


# ── 3. Whitebox Run Traces Persistence ──────────────────────────────────────


def append_run_traces(
    db: Session,
    *,
    project_id: int,
    session_id: str,
    steps: Sequence[RunTraceStep | dict[str, Any]],
    known_secrets: Sequence[str] = (),
) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    for idx, raw in enumerate(steps):
        step = raw if isinstance(raw, RunTraceStep) else RunTraceStep.model_validate(raw)
        red = redact_result(
            {
                "thought": step.thought,
                "action": step.action,
                "observation": step.observation,
                "assertions": step.assertions,
                "screenshot_ref": step.screenshot_ref,
            },
            known_secrets=known_secrets,
        )
        safe = dict(red.value)
        row = QaRunTrace(
            project_id=int(project_id),
            session_id=session_id,
            step_index=step.step_index if step.step_index is not None else idx,
            step_id=step.step_id[:80],
            status=step.status,
            thought=str(safe["thought"]),
            action_json=safe["action"] if isinstance(safe["action"], dict) else {},
            observation_json=safe["observation"] if isinstance(safe["observation"], dict) else {},
            assertions_json=safe["assertions"] if isinstance(safe["assertions"], list) else [],
            screenshot_path=str(safe["screenshot_ref"])[:500],
            duration_ms=max(0, int(step.duration_ms)),
        )
        db.add(row)
        db.flush()
        saved.append(_serialize_trace(row))
    return saved


def _serialize_trace(row: QaRunTrace) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "session_id": row.session_id,
        "step_index": row.step_index,
        "step_id": row.step_id,
        "status": row.status,
        "thought": row.thought,
        "action": row.action_json or {},
        "observation": row.observation_json or {},
        "assertions": row.assertions_json or [],
        "screenshot_path": row.screenshot_path,
        "duration_ms": row.duration_ms,
        "created_at": _iso(row.created_at),
    }


def list_run_traces(
    db: Session,
    *,
    project_id: int,
    session_id: str,
) -> dict[str, Any]:
    rows = list(
        db.execute(
            select(QaRunTrace)
            .where(
                QaRunTrace.project_id == int(project_id),
                QaRunTrace.session_id == session_id,
            )
            .order_by(QaRunTrace.step_index.asc(), QaRunTrace.created_at.asc())
        )
        .scalars()
        .all()
    )
    return {
        "session_id": session_id,
        "total_steps": len(rows),
        "steps": [_serialize_trace(r) for r in rows],
    }


# ── 4. Defect Ledger Persistence ────────────────────────────────────────────


def upsert_defect_ledger_entry(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    fingerprint: str,
    title: str,
    severity: str = "P1",
    version_id: str | None = None,
    root_cause: str = "",
    fix_suggestion: str = "",
    repro_pack: dict[str, Any] | None = None,
    status: str = "OPEN",
    measured_business: bool = False,
) -> dict[str, Any]:
    fp = (fingerprint or "").strip().lower()
    row = db.execute(
        select(QaDefectLedger).where(
            QaDefectLedger.project_id == int(project_id),
            QaDefectLedger.pack_slug == pack_slug,
            QaDefectLedger.fingerprint == fp,
        )
    ).scalar_one_or_none()
    if row is not None and row.business_finding and not measured_business:
        raise APIException(code=409, msg="业务反例只能通过同范围业务复测更新", http_status=409)
    if row is None:
        row = QaDefectLedger(
            project_id=int(project_id),
            pack_slug=pack_slug,
            fingerprint=fp,
            first_version_id=version_id,
            last_version_id=version_id,
            severity=severity,
            status=status,
            title=title[:300],
            root_cause=root_cause,
            fix_suggestion=fix_suggestion,
            repro_pack_json=repro_pack or {},
        )
        db.add(row)
    else:
        if version_id:
            row.last_version_id = version_id
        if root_cause:
            row.root_cause = root_cause
        if fix_suggestion:
            row.fix_suggestion = fix_suggestion
        if repro_pack:
            row.repro_pack_json = repro_pack
        row.status = status
        row.updated_at = _utcnow()
    db.flush()
    return {
        "id": row.id,
        "project_id": row.project_id,
        "pack_slug": row.pack_slug,
        "fingerprint": row.fingerprint,
        "first_version_id": row.first_version_id,
        "last_version_id": row.last_version_id,
        "severity": row.severity,
        "status": row.status,
        "title": row.title,
        "root_cause": row.root_cause,
        "fix_suggestion": row.fix_suggestion,
        "repro_pack": row.repro_pack_json or {},
    }


# ── 5. Self-Heal Patch Reviews Persistence ──────────────────────────────────


def upsert_heal_patch_review(
    db: Session,
    *,
    project_id: int,
    proposal_id: str,
    pack_slug: str,
    session_id: str,
    status: str,
    reviewer: str,
    payload: dict[str, Any],
) -> None:
    row = db.execute(
        select(QaHealPatchReview).where(
            QaHealPatchReview.project_id == int(project_id),
            QaHealPatchReview.proposal_id == proposal_id,
        )
    ).scalar_one_or_none()
    if row is None:
        row = QaHealPatchReview(
            project_id=int(project_id),
            proposal_id=proposal_id,
            pack_slug=pack_slug,
            session_id=session_id,
            status=status,
            reviewer=reviewer,
            payload_json=payload,
        )
        db.add(row)
    else:
        row.status = status
        row.reviewer = reviewer
        row.payload_json = payload
        row.updated_at = _utcnow()
    db.flush()


def list_persisted_heal_patch_reviews(
    db: Session,
    *,
    project_id: int,
    pack_slug: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(QaHealPatchReview).where(QaHealPatchReview.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaHealPatchReview.pack_slug == pack_slug)
    if status:
        stmt = stmt.where(QaHealPatchReview.status == status)
    rows = list(db.execute(stmt.order_by(QaHealPatchReview.created_at.desc())).scalars().all())
    return [dict(r.payload_json) for r in rows if isinstance(r.payload_json, dict)]


# ── 6. Knowledge Feedback Flywheel ──────────────────────────────────────────


def record_knowledge_feedback(
    db: Session,
    *,
    project_id: int,
    session_id: str,
    items: Sequence[dict[str, Any]],
    applied_by: str,
    version_id: str | None = None,
) -> dict[str, Any]:
    """Write experience only into the domain where the source session actually ran."""
    from app.qa_agent.engine.knowledge_scope import assert_version

    row = db.scalar(
        select(QaOrchestrationSessionRecord).filter_by(project_id=project_id, session_id=session_id)
    )
    if not row:
        raise APIException(code=404, msg="FEEDBACK_SESSION_MISSING: 未找到当前项目的会话", http_status=404)
    if not row.pack_slug or not row.environment or (version_id and version_id != row.version_id):
        raise APIException(code=409, msg="FEEDBACK_SCOPE_MISMATCH: 请在原任务所属版本提交经验", http_status=409)
    assert_version(db, project_id, row.pack_slug, row.version_id)
    scope = {"pack_slug": row.pack_slug, "version_id": row.version_id, "environment": row.environment}
    scoped = []
    for item in items:
        payload = mapping_or_empty(item.get("payload"))
        if any(payload.get(k) not in (None, "", v) for k, v in scope.items()):
            raise APIException(code=409, msg="FEEDBACK_SCOPE_MISMATCH: 条目与来源任务的范围不符", http_status=409)
        scoped.append({**item, "payload": {**payload, **scope}})
    return _save_feedback(
        db, project_id=project_id, session_id=session_id, items=scoped, applied_by=applied_by, version_id=row.version_id
    )


def _save_feedback(
    db: Session,
    *,
    project_id: int,
    session_id: str,
    items: Sequence[dict[str, Any]],
    applied_by: str,
    version_id: str | None = None,
) -> dict[str, Any]:
    if not items:
        raise APIException(code=400, msg="FEEDBACK_ITEMS_REQUIRED: 至少提供一条反哺条目", http_status=400)
    actor = (applied_by or "qa-engineer").strip()[:120]

    created: list[dict[str, Any]] = []
    for raw in items:
        itype = str(raw.get("item_type") or "rule").strip().lower()
        if itype not in ("rule", "automation", "element"):
            raise APIException(code=400, msg=f"INVALID_FEEDBACK_TYPE: {itype}", http_status=400)
        title = str(raw.get("title") or "").strip()[:240]
        if not title:
            raise APIException(code=400, msg="FEEDBACK_TITLE_REQUIRED: title 不能为空", http_status=400)
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        safe_payload = dict(redact_result(payload).value)
        row = QaKnowledgeFeedbackLog(
            project_id=int(project_id),
            version_id=version_id,
            session_id=session_id,
            item_type=itype,
            title=title,
            payload_json=safe_payload,
            applied_by=actor,
        )
        db.add(row)
        db.flush()
        created.append(
            {
                "id": row.id,
                "version_id": row.version_id,
                "session_id": row.session_id,
                "item_type": row.item_type,
                "title": row.title,
                "payload": row.payload_json,
                "applied_by": row.applied_by,
                "applied_at": _iso(row.applied_at),
            }
        )

    if version_id:
        ver_row = db.execute(
            select(QaReleaseVersion).where(
                QaReleaseVersion.id == version_id,
                QaReleaseVersion.project_id == int(project_id),
            )
        ).scalar_one_or_none()
        if ver_row is not None:
            ver_row.fed_back_count = int(ver_row.fed_back_count or 0) + len(created)
            ver_row.updated_at = _utcnow()
            db.flush()

    return {
        "session_id": session_id,
        "version_id": version_id,
        "applied_count": len(created),
        "items": created,
    }


def list_knowledge_feedback(
    db: Session,
    *,
    project_id: int,
    pack_slug: str | None = None,
    version_id: str | None = None,
    item_type: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    stmt = select(QaKnowledgeFeedbackLog).where(QaKnowledgeFeedbackLog.project_id == int(project_id))
    if version_id:
        stmt = stmt.where(QaKnowledgeFeedbackLog.version_id == version_id)
    if item_type:
        stmt = stmt.where(QaKnowledgeFeedbackLog.item_type == item_type)
    if pack_slug:
        owner = QaKnowledgeFeedbackLog.payload_json["pack_slug"].as_string()
        stmt = stmt.where((owner == pack_slug) | (
            (owner.is_(None) | (owner == "")) &
            QaKnowledgeFeedbackLog.session_id.endswith(f":{pack_slug}", autoescape=True)
        ))
    rows = list(
        db.execute(stmt.order_by(QaKnowledgeFeedbackLog.applied_at.desc()).limit(max(1, min(limit, 300))))
        .scalars()
        .all()
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        row_pack = str(payload.get("pack_slug") or "")
        if pack_slug and row_pack and row_pack != pack_slug:
            continue
        if pack_slug and not row_pack and not row.session_id.endswith(f":{pack_slug}"):
            continue
        items.append(
            {
                "id": row.id,
                "version_id": row.version_id,
                "session_id": row.session_id,
                "pack_slug": row_pack or (pack_slug or ""),
                "item_type": row.item_type,
                "title": row.title,
                "payload": payload,
                "applied_by": row.applied_by,
                "applied_at": _iso(row.applied_at),
            }
        )
    return {"total": len(items), "items": items}


def save_onboarding_rules(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    rules: Sequence[dict[str, Any] | str],
    applied_by: str,
) -> dict[str, Any]:
    slug = (pack_slug or "").strip()
    if not slug:
        raise APIException(code=400, msg="PACK_SLUG_REQUIRED: pack_slug 不能为空", http_status=400)
    formatted: list[dict[str, Any]] = []
    for idx, raw in enumerate(rules, start=1):
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                continue
            formatted.append(
                {
                    "item_type": "rule",
                    "title": text[:240],
                    "payload": {"pack_slug": slug, "source": "onboarding_review", "rule_index": idx, "detail": text},
                }
            )
        elif isinstance(raw, dict):
            title = str(raw.get("title") or raw.get("text") or "").strip()
            if not title:
                continue
            payload = dict(raw.get("payload") or {}) if isinstance(raw.get("payload"), dict) else {}
            payload.update({"pack_slug": slug, "source": "onboarding_review", "rule_index": idx})
            if raw.get("detail"):
                payload["detail"] = str(raw["detail"])
            formatted.append({"item_type": "rule", "title": title[:240], "payload": payload})
    if not formatted:
        raise APIException(code=400, msg="RULES_REQUIRED: 至少提供一条有效业务规则", http_status=400)
    return _save_feedback(
        db,
        project_id=project_id,
        session_id=f"onboarding:{slug}",
        items=formatted,
        applied_by=applied_by,
    )


# ── 6b. Eval Revisions Persistence (Rev 1 -> Rev 2 & Inline Edits) ──────────


def _serialize_eval_revision_row(row: QaEvalRevision) -> dict[str, Any]:
    body = dict(row.revision_json or {})
    body["revision_id"] = row.id
    body["version_id"] = row.version_id
    body["updated_at"] = _iso(row.updated_at)
    return body


def save_eval_revision(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    version_code: str,
    revision_dict: dict[str, Any],
    version_id: str | None = None,
) -> dict[str, Any]:
    row = QaEvalRevision(
        project_id=int(project_id),
        pack_slug=(pack_slug or "").strip(),
        version_id=version_id,
        version_code=(version_code or "").strip(),
        revision=max(1, int(revision_dict.get("revision") or 1)),
        title=str(revision_dict.get("title") or "")[:240],
        revision_json=revision_dict,
    )
    db.add(row)
    db.flush()
    return _serialize_eval_revision_row(row)


def get_latest_eval_revision(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    version_code: str | None = None,
) -> dict[str, Any] | None:
    stmt = select(QaEvalRevision).where(
        QaEvalRevision.project_id == int(project_id),
        QaEvalRevision.pack_slug == pack_slug,
    )
    if version_code:
        stmt = stmt.where(QaEvalRevision.version_code == version_code)
    row = db.execute(
        stmt.order_by(QaEvalRevision.updated_at.desc(), QaEvalRevision.revision.desc()).limit(1)
    ).scalar_one_or_none()
    return _serialize_eval_revision_row(row) if row is not None else None


def update_eval_revision_cases(
    db: Session,
    *,
    project_id: int,
    revision_id: str,
    cases: list[dict[str, Any]] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    row = db.execute(
        select(QaEvalRevision).where(
            QaEvalRevision.id == revision_id,
            QaEvalRevision.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if row is None:
        raise APIException(code=404, msg=f"EVAL_REVISION_NOT_FOUND: 未找到评测集修订 {revision_id}", http_status=404)
    current = dict(row.revision_json or {})
    if current.get("review_status") == "REVIEWED_FROZEN":
        raise APIException(
            code=409,
            msg="REVISION_FROZEN: 当前评测集基线已评审冻结（REVIEWED_FROZEN），禁止直接篡改；请生成新修订版",
            http_status=409,
        )
    if title is not None:
        current["title"] = title.strip()[:240]
        row.title = current["title"]
    if cases is not None:
        existing_by_id = {
            str(c.get("case_id")): c
            for c in (current.get("cases") or [])
            if isinstance(c, dict) and c.get("case_id")
        }
        from app.qa_agent.business.version_cases import protect_cases

        protect_cases(existing_by_id, cases)
        sanitized_cases: list[dict[str, Any]] = []
        for incoming in cases:
            if not isinstance(incoming, dict):
                continue
            cid = str(incoming.get("case_id") or "")
            if not cid or any(c["case_id"] == cid for c in sanitized_cases):
                raise APIException(code=400, msg="INVALID_CASE_ID: 用例编号为空或重复", http_status=400)
            prev = existing_by_id.get(cid)
            merged_c = dict(incoming)
            if prev is not None:
                prev_status = str(prev.get("status") or "NOT_RUN")
                steps_changed = list(merged_c.get("steps") or []) != list(prev.get("steps") or [])
                oracle_changed = dict(merged_c.get("oracle") or {}) != dict(prev.get("oracle") or {})
                if (steps_changed or oracle_changed or merged_c.get("title") != prev.get("title") or merged_c.get("preconditions") != prev.get("preconditions")) and prev_status in ("PASS", "MANUAL_PASS"):
                    merged_c["status"] = "STALE_NEED_RETEST"
                    merged_c["evidence_source"] = "NONE"
                    merged_c["evidence_note"] = "步骤或预期结果（Oracle）已修改，需重新验证"
                else:
                    merged_c["status"] = prev_status
                    merged_c["evidence_source"] = prev.get("evidence_source", "NONE")
                    merged_c["evidence_note"] = prev.get("evidence_note", "")
                merged_c["execution_history"] = prev.get("execution_history", [])
                merged_c["root_cause_card"] = prev.get("root_cause_card")
                merged_c["screenshot_ref"] = prev.get("screenshot_ref", "")
            else:
                merged_c["status"] = "NOT_RUN"
                merged_c["evidence_source"] = "NONE"
                merged_c["evidence_note"] = ""
                merged_c["execution_history"] = []
                merged_c["root_cause_card"] = None
            sanitized_cases.append(merged_c)
        current["cases"] = sanitized_cases
    validated = EvalSuiteRevision.model_validate(current)
    from app.qa_agent.eval_revision import _compute_coverage

    recomputed_cov = _compute_coverage(validated.requirement_points, validated.cases)
    validated = validated.model_copy(update={"coverage": recomputed_cov})
    proof = stable_digest(validated.model_dump(mode="json", exclude={"revision_proof"}))
    sealed = validated.model_copy(update={"revision_proof": proof}).model_dump(mode="json")
    row.revision_json = sealed
    row.updated_at = _utcnow()
    db.flush()
    return _serialize_eval_revision_row(row)


# ── 6c. Pack Automation Preferences Persistence ─────────────────────────────


def get_pack_automation_prefs(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
) -> dict[str, Any]:
    row = db.execute(
        select(QaAgentPack).where(
            QaAgentPack.project_id == int(project_id),
            QaAgentPack.slug == pack_slug,
        )
    ).scalar_one_or_none()
    override = (row.config_override_json or {}) if row is not None else {}
    prefs = mapping_or_empty(override.get("automation_prefs"))
    return {
        "pack_slug": pack_slug,
        "required_suite_ids": list(prefs.get("required_suite_ids") or []),
        "alert_channel": str(prefs.get("alert_channel") or "webhook"),
        "alert_webhook": str(prefs.get("alert_webhook") or ""),
        "notify_on_fail_only": bool(prefs.get("notify_on_fail_only", True)),
    }


def save_pack_automation_prefs(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    required_suite_ids: Sequence[str],
    alert_channel: str = "webhook",
    alert_webhook: str = "",
    notify_on_fail_only: bool = True,
) -> dict[str, Any]:
    slug = (pack_slug or "").strip()
    if not slug:
        raise APIException(code=400, msg="PACK_SLUG_REQUIRED: pack_slug 不能为空", http_status=400)
    row = db.execute(
        select(QaAgentPack).where(
            QaAgentPack.project_id == int(project_id),
            QaAgentPack.slug == slug,
        )
    ).scalar_one_or_none()
    prefs = {
        "required_suite_ids": sorted({str(s).strip() for s in required_suite_ids if str(s).strip()}),
        "alert_channel": (alert_channel or "webhook").strip()[:32],
        "alert_webhook": (alert_webhook or "").strip()[:500],
        "notify_on_fail_only": bool(notify_on_fail_only),
    }
    if row is None:
        row = QaAgentPack(
            project_id=int(project_id),
            slug=slug,
            display_name=slug,
            config_override_json={"automation_prefs": prefs},
        )
        db.add(row)
    else:
        override = dict(row.config_override_json or {})
        override["automation_prefs"] = prefs
        row.config_override_json = override
        row.updated_at = _utcnow()
    db.flush()
    return {"pack_slug": slug, **prefs}


# ── 7. Onboarding Site Discovery & 4-Item One-Click Preflight ───────────────


class _HtmlDiscoveryParser(HTMLParser):
    """Lightweight, zero-browser HTML parser extracting routes, controls, and API hints."""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.title = ""
        self._in_title = False
        self.routes: list[dict[str, str]] = []
        self.controls: list[dict[str, str]] = []
        self.xhr_hints: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        t = tag.lower()
        if t == "title":
            self._in_title = True
        elif t == "a" and attr_map.get("href"):
            href = attr_map["href"].strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                full = urljoin(self.base_url, href)
                self.routes.append({"url": full, "path": urlsplit(full).path or "/"})
        elif t in ("button", "input", "select", "textarea", "form"):
            tid = attr_map.get("data-testid") or attr_map.get("id") or attr_map.get("name") or ""
            selector = (
                f'[data-testid="{attr_map["data-testid"]}"]'
                if attr_map.get("data-testid")
                else (f"#{attr_map['id']}" if attr_map.get("id") else f"{t}[name='{attr_map.get('name', '')}']")
            )
            self.controls.append(
                {
                    "tag": t,
                    "type": attr_map.get("type", ""),
                    "identifier": tid,
                    "selector": selector if tid else t,
                    "aria_label": attr_map.get("aria-label", ""),
                }
            )
            if t == "form" and attr_map.get("action"):
                self.xhr_hints.append(urljoin(self.base_url, attr_map["action"]))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


_API_PATH_HINT_RE = re.compile(r"""["'](/api/[a-zA-Z0-9_./:-]{2,100})["']""")
_SPA_SHELL_HINT_RE = re.compile(r"""id=["'](?:root|app|__next|__nuxt)["']""", re.IGNORECASE)


def _discover_spa_with_playwright(
    url: str,
    origin: str,
    max_routes: int,
    guard: SandboxHttpGuard | None = None,
) -> dict[str, Any] | None:
    """Optional headless Playwright Chromium SPA discovery guarded by same-origin & denied_paths."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except Exception:
        return None

    guard = guard or SandboxHttpGuard(allowed_origins=[origin], denied_paths=list(PERMANENT_DENIED_PATHS))
    xhr_urls: set[str] = set()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(service_workers="block")
                page = context.new_page()

                def _route_guard(route: Any) -> None:
                    req_url = str(getattr(route.request, "url", ""))
                    rtype = str(getattr(route.request, "resource_type", ""))
                    if route.request.method not in ("GET", "HEAD", "OPTIONS"):
                        return route.abort("blockedbyclient")
                    try:
                        check_target(req_url, guard)
                    except APIException:
                        return route.abort("blockedbyclient")
                    if rtype in ("xhr", "fetch"):
                        xhr_urls.add(req_url.split("?")[0])
                    route.continue_()

                context.route("**/*", _route_guard)
                if hasattr(context, "route_web_socket"):
                    context.route_web_socket("**/*", lambda ws: ws.close())
                resp = page.goto(url, wait_until="domcontentloaded", timeout=10000)
                try:
                    page.wait_for_load_state("networkidle", timeout=4000)
                except Exception as exc:
                    logging.getLogger(__name__).debug("Discovery page did not settle: %s", type(exc).__name__)
                title = (page.title() or "").strip()[:160]
                dom_data = page.evaluate(
                    """() => {
                        const routes = Array.from(document.querySelectorAll('a[href]')).map(a => a.href).filter(Boolean);
                        const controls = Array.from(document.querySelectorAll('button,input,select,textarea,[data-testid]'))
                          .slice(0, 40)
                          .map(el => ({
                            tag: el.tagName.toLowerCase(),
                            type: el.getAttribute('type') || '',
                            identifier: el.getAttribute('data-testid') || el.id || el.getAttribute('name') || '',
                            selector: el.getAttribute('data-testid')
                              ? `[data-testid="${el.getAttribute('data-testid')}"]`
                              : (el.id ? `#${el.id}` : el.tagName.toLowerCase()),
                            aria_label: el.getAttribute('aria-label') || (el.textContent || '').trim().slice(0, 40),
                          }));
                        return { routes, controls };
                    }"""
                )
                status = resp.status if resp is not None else 200
            finally:
                browser.close()
    except Exception:
        return None

    seen: set[str] = set()
    routes_out: list[dict[str, str]] = []
    for href in dom_data.get("routes") or []:
        full = str(href)
        if normalize_origin(full) != origin:
            continue
        path = urlsplit(full).path or "/"
        if path in seen:
            continue
        seen.add(path)
        routes_out.append({"url": full, "path": path})
        if len(routes_out) >= max(1, min(max_routes, 50)):
            break
    return {
        "http_status": status,
        "title": title,
        "routes": routes_out,
        "controls": list(dom_data.get("controls") or [])[:40],
        "xhr_urls": sorted(xhr_urls)[:30],
    }


def discover_onboarding_site(
    *,
    target_url: str,
    api_url: str = "",
    admin_url: str = "",
    max_routes: int = 20,
    use_browser: bool = False,
    allow_private: bool = False,
    client_factory: Callable[[int], httpx.Client] | None = None,
    browser_discover_fn: Callable[[str, str, int], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Read-only site auto-discovery (static HTML + optional headless Playwright SPA renderer)."""
    url = (target_url or "").strip()
    origin = normalize_origin(url)
    if not origin:
        raise APIException(code=400, msg="INVALID_TARGET_URL: 请输入合法的 http/https 地址", http_status=400)

    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    guard = onboarding_guard([url], allow_private)
    check_target(url, guard, resolve=client_factory is None)
    t0 = time.perf_counter()
    http_status = 0
    html = ""
    fetch_error = ""
    try:
        with factory(10) as client:
            resp = client.get(url, follow_redirects=False)
            http_status = resp.status_code
            html = resp.text[:512_000]
    except Exception as exc:
        fetch_error = str(exc)[:240]

    parser = _HtmlDiscoveryParser(url)
    if html:
        parser.feed(html)

    seen_routes: set[str] = set()
    same_origin_routes: list[dict[str, str]] = []
    for item in parser.routes:
        if normalize_origin(item["url"]) != origin:
            continue
        if item["path"] in seen_routes:
            continue
        seen_routes.add(item["path"])
        same_origin_routes.append(item)
        if len(same_origin_routes) >= max(1, min(max_routes, 50)):
            break

    xhr_set = set(parser.xhr_hints)
    for match in _API_PATH_HINT_RE.findall(html):
        xhr_set.add(urljoin(api_url or origin, match))

    discovery_mode = "static_html"
    controls = list(parser.controls[:40])
    title = parser.title.strip()[:160]
    should_try_spa = use_browser or (
        browser_discover_fn is not None
        or (client_factory is None and not same_origin_routes and bool(_SPA_SHELL_HINT_RE.search(html)))
    )
    if should_try_spa:
        spa_res = (browser_discover_fn(url, origin, max_routes) if browser_discover_fn
                   else _discover_spa_with_playwright(url, origin, max_routes, guard))
        if spa_res is not None:
            discovery_mode = "playwright_spa"
            http_status = int(spa_res.get("http_status") or http_status or 200)
            if spa_res.get("title"):
                title = str(spa_res["title"])[:160]
            for rt in spa_res.get("routes") or []:
                if isinstance(rt, dict) and rt.get("path") and rt["path"] not in seen_routes:
                    seen_routes.add(rt["path"])
                    same_origin_routes.append({"url": str(rt.get("url") or url), "path": str(rt["path"])})
            if spa_res.get("controls"):
                controls = list(spa_res["controls"])[:40]
            for x in spa_res.get("xhr_urls") or []:
                xhr_set.add(str(x))

    suggested_origins = [o for o in {origin, normalize_origin(api_url), normalize_origin(admin_url)} if o]
    return {
        "target_url": url,
        "origin": origin,
        "discovery_mode": discovery_mode,
        "reachable": 200 <= http_status < 300,
        "http_status": http_status,
        "latency_ms": round((time.perf_counter() - t0) * 1000),
        "title": title,
        "fetch_error": fetch_error,
        "discovered_routes": same_origin_routes[: max(1, min(max_routes, 50))],
        "discovered_controls": controls,
        "discovered_xhr_endpoints": sorted(xhr_set)[:30],
        "suggested_allowed_origins": sorted(suggested_origins),
        "suggested_denied_paths": ["/pay", "/payment", "/recharge", "/withdraw", "/refund", "/transfer", "/drop"],
    }


def run_onboarding_preflight(
    db: Session,
    *,
    project_id: int,
    pack_slug: str = "",
    environment: str = "test",
    urls: dict[str, str] | None = None,
    auth_slots: Sequence[str] = (),
    allow_private: bool = False,
    denied_paths: Sequence[str] = (),
    client_factory: Callable[[int], httpx.Client] | None = None,
    api_probe_path: str = "",
) -> dict[str, Any]:
    """4-item one-click onboarding preflight: reachability, auth readiness, guardrails, LLM."""
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    from app.qa_agent import service as qa_service

    pack: ProjectPackConfig | None = (
        qa_service.resolve_pack_for_project(db, project_id, pack_slug) if pack_slug else None
    )

    explicit_urls = {k: v.strip() for k, v in (urls or {}).items() if isinstance(v, str) and v.strip()}
    target_urls: dict[str, str] = {}
    if explicit_urls:
        # P0-4 fix: when caller supplies explicit environment URL(s), probe ONLY those URLs
        # and never pollute with unreachable placeholder URLs from a template pack!
        target_urls.update(explicit_urls)
    elif pack is not None and environment in pack.environments:
        env = pack.environments[environment]
        for k, v in (("web_url", env.web_url), ("api_url", env.api_url), ("admin_url", env.admin_url)):
            if v:
                target_urls[k] = v

    # 1. Multi-end reachability
    reach_details: list[dict[str, Any]] = []
    from app.qa_agent.code_sandbox import build_guard_from_pack

    guard = (build_guard_from_pack(pack, environment) if pack and not explicit_urls
             else onboarding_guard(target_urls.values(), allow_private, denied_paths))
    reach_ok = bool(target_urls)
    for label, u in target_urls.items():
        t0 = time.perf_counter()
        try:
            base = u
            pin = ""
            if pack and (
                normalize_origin(base) in {normalize_origin(p) for p in pack.target_boundary.prod_origins}
                or (not explicit_urls and pack.environments[environment].is_production)
            ):
                raise ValueError("禁止预检生产环境")
            if label == "api_url" and environment == "test":
                if not explicit_urls and pack:
                    pin = pack.environments[environment].api_pin_digest
                    api_probe_path = pack.environments[environment].api_probe_path
                elif allow_private:
                    pin = api_pin_digest(project_id, base)
                u = probe_url(base, api_probe_path)
            target, options = api_connection(u, guard, project_id, base, pin, resolve=client_factory is None)
            with factory(8) as client:
                resp = client.get(target, follow_redirects=False, **options)
            ok = 200 <= resp.status_code < 300
            reach_details.append(
                {
                    "endpoint": label,
                    "url": u,
                    "ok": ok,
                    "http_status": resp.status_code,
                    "latency_ms": round((time.perf_counter() - t0) * 1000),
                }
            )
            if not ok:
                reach_ok = False
        except Exception as exc:
            reach_ok = False
            reach_details.append(
                {
                    "endpoint": label,
                    "url": u,
                    "ok": False,
                    "http_status": 0,
                    "latency_ms": round((time.perf_counter() - t0) * 1000),
                    "error": "内网 API 预检失败，请核实绑定、解析和证书" if pin else str(exc)[:200],
                }
            )

    # 2. Account / auth slot readiness (existence check only, never leak values)
    slots = list(auth_slots)
    if pack is not None and not slots:
        slots = [
            p.secret_ref.replace("${SECRET:", "").rstrip("}").strip()
            for p in pack.auth_profiles.values()
            if p.secret_ref
        ]
    auth_details = []
    auth_ok = True
    from app.qa_agent.pack_loader import resolve_secret_value

    encrypted_slots = next((p._encrypted_secrets for p in pack.auth_profiles.values()), {}) if pack else {}
    for slot in slots:
        present = bool(resolve_secret_value(slot, ciphertexts=encrypted_slots))
        auth_details.append({"slot": slot, "present": present})
        if not present:
            auth_ok = False

    # 3. Security redline guardrail verification
    effective_denied = list(denied_paths) or (list(pack.target_boundary.denied_paths) if pack else [])
    required_redlines = {"/pay", "/withdraw", "/refund"}
    lowered = {p.strip().lower() for p in effective_denied}
    missing_redlines = sorted(r for r in required_redlines if not any(r in p for p in lowered))
    security_ok = len(missing_redlines) == 0

    # 4. LLM connectivity / configuration check
    ai_cfg = ai_client.resolve_config(db, project_id)
    from app.services.ai_errors import ai_health_registry

    health = ai_health_registry.get(project_id)
    llm_ok = ai_cfg is not None and health.status == "ok" and health.provider_id == getattr(ai_cfg, "provider_id", None)
    llm_detail = (
        f"已配置 {getattr(ai_cfg, 'provider_type', 'llm')} / {getattr(ai_cfg, 'model', '')}"
        if llm_ok
        else ("模型尚未通过连通验证" if ai_cfg else "尚未配置 LLM Provider（确定性执行不受影响，AI 生成/读图需配置模型）")
    )

    primary_targets = [d for d in reach_details if d.get("endpoint") in ("web_url", "api_url")]
    primary_ok = any(d.get("ok") for d in (primary_targets or reach_details))
    reach_severity = "BLOCKER" if (not reach_ok and not primary_ok) else ("WARN" if not reach_ok else "PASS")

    checks = [
        {
            "key": "reachability",
            "title": "多端网络可达性",
            "ok": reach_ok,
            "severity": reach_severity,
            "details": reach_details,
        },
        {
            "key": "auth_readiness",
            "title": "账号登录态与凭证槽位",
            "ok": auth_ok,
            "severity": "WARN",
            "details": auth_details,
        },
        {
            "key": "security_guardrails",
            "title": "安全红线策略校验",
            "ok": security_ok,
            "severity": "BLOCKER",
            "details": {"denied_paths": effective_denied, "missing_required": missing_redlines},
        },
        {
            "key": "llm_connectivity",
            "title": "LLM 模型连通配置",
            "ok": llm_ok,
            "severity": "WARN",
            "details": {"configured": ai_cfg is not None, "verified": llm_ok, "summary": llm_detail},
        },
    ]
    has_blocker = any((not c["ok"]) and c["severity"] == "BLOCKER" for c in checks)
    has_warn = any((not c["ok"]) and c["severity"] == "WARN" for c in checks)
    overall = "BLOCKED" if has_blocker else ("DEGRADED" if has_warn else "READY")
    return {
        "pack_slug": pack_slug,
        "environment": environment,
        "status": overall,
        "ok": not has_blocker,
        "checks": checks,
    }
