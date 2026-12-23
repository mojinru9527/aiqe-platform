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

import os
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
from app.models.qa_governance import (
    QaDefectLedger,
    QaHealPatchReview,
    QaKnowledgeFeedbackLog,
    QaOrchestrationSessionRecord,
    QaReleaseVersion,
    QaRunTrace,
)
from app.qa_agent.code_sandbox import RunTraceStep
from app.qa_agent.pack_loader import discover_packs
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
) -> dict[str, Any]:
    fp = (fingerprint or "").strip().lower()
    row = db.execute(select(QaDefectLedger).where(QaDefectLedger.fingerprint == fp)).scalar_one_or_none()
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
    if not items:
        raise APIException(code=400, msg="FEEDBACK_ITEMS_REQUIRED: 至少提供一条反哺条目", http_status=400)
    actor = (applied_by or "qa-engineer").strip()[:120]

    # Resolve version_id from persisted session if omitted
    resolved_vid = version_id
    if not resolved_vid:
        sess_row = db.execute(
            select(QaOrchestrationSessionRecord).where(
                QaOrchestrationSessionRecord.project_id == int(project_id),
                QaOrchestrationSessionRecord.session_id == session_id,
            )
        ).scalar_one_or_none()
        if sess_row is not None:
            resolved_vid = sess_row.version_id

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
            version_id=resolved_vid,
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

    if resolved_vid:
        ver_row = db.execute(
            select(QaReleaseVersion).where(
                QaReleaseVersion.id == resolved_vid,
                QaReleaseVersion.project_id == int(project_id),
            )
        ).scalar_one_or_none()
        if ver_row is not None:
            ver_row.fed_back_count = int(ver_row.fed_back_count or 0) + len(created)
            ver_row.updated_at = _utcnow()
            db.flush()

    return {
        "session_id": session_id,
        "version_id": resolved_vid,
        "applied_count": len(created),
        "items": created,
    }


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


def discover_onboarding_site(
    *,
    target_url: str,
    api_url: str = "",
    admin_url: str = "",
    max_routes: int = 20,
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """Read-only site auto-discovery extracting routes, interactive controls, and XHR API hints."""
    url = (target_url or "").strip()
    origin = normalize_origin(url)
    if not origin:
        raise APIException(code=400, msg="INVALID_TARGET_URL: 请输入合法的 http/https 地址", http_status=400)

    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    t0 = time.perf_counter()
    http_status = 0
    html = ""
    fetch_error = ""
    try:
        with factory(10) as client:
            resp = client.get(url, follow_redirects=True)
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

    suggested_origins = [o for o in {origin, normalize_origin(api_url), normalize_origin(admin_url)} if o]
    return {
        "target_url": url,
        "origin": origin,
        "reachable": http_status > 0 and http_status < 500,
        "http_status": http_status,
        "latency_ms": round((time.perf_counter() - t0) * 1000),
        "title": parser.title.strip()[:160],
        "fetch_error": fetch_error,
        "discovered_routes": same_origin_routes,
        "discovered_controls": parser.controls[:40],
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
    denied_paths: Sequence[str] = (),
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """4-item one-click onboarding preflight: reachability, auth readiness, guardrails, LLM."""
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    pack: ProjectPackConfig | None = discover_packs().get(pack_slug) if pack_slug else None

    target_urls: dict[str, str] = {}
    if pack is not None and environment in pack.environments:
        env = pack.environments[environment]
        for k, v in (("web_url", env.web_url), ("api_url", env.api_url), ("admin_url", env.admin_url)):
            if v:
                target_urls[k] = v
    if urls:
        for k, v in urls.items():
            if v:
                target_urls[k] = v

    # 1. Multi-end reachability
    reach_details: list[dict[str, Any]] = []
    reach_ok = bool(target_urls)
    for label, u in target_urls.items():
        t0 = time.perf_counter()
        try:
            with factory(8) as client:
                resp = client.get(u, follow_redirects=True)
            ok = resp.status_code < 500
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
                    "error": str(exc)[:200],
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
    for slot in slots:
        present = bool(os.environ.get(slot) or os.environ.get(f"AIQE_SECRET_{slot}"))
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
    llm_ok = ai_cfg is not None
    llm_detail = (
        f"已配置 {getattr(ai_cfg, 'provider_type', 'llm')} / {getattr(ai_cfg, 'model', '')}"
        if llm_ok
        else "尚未配置 LLM Provider（确定性执行不受影响，AI 生成/读图需配置模型）"
    )

    checks = [
        {
            "key": "reachability",
            "title": "多端网络可达性",
            "ok": reach_ok,
            "severity": "BLOCKER",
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
            "details": {"configured": llm_ok, "summary": llm_detail},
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
