"""Senior QA Proof-of-Testing Engine (VNext.18, 100% project-agnostic).

Provides the complete auditable version-acceptance closed loop:
1. Onboarding PRD / OpenAPI document parser with automatic redline & dev_status extraction
2. Eval Suite Review Freeze (`DRAFT` -> `REVIEWED_FROZEN`) with reviewer signature
3. Eval Suite Direct Execution against target environment URL with:
   - Real read-only HTTP / header / guardrail probing
   - `IN_DEVELOPMENT` -> `PENDING_BACKEND` handling (never false FAIL on unshipped features)
   - Automatic Root-Cause Drilldown + Defect Ledger upsert on FAIL
   - Per-case `execution_history`, multi-round `rounds_summary`, persisted session & redacted traces
4. Manual Case Verification (`MANUAL_PASS` / `MANUAL_FAIL` / `PENDING_BACKEND`) with provenance
5. 5-Stage Version Readiness Gate computation (`blocking_gates` preventing fake/empty GO)
6. Complete Deliverable Acceptance Report (structured JSON + publication-grade Chinese Markdown)
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

import httpx
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.environment import Environment
from app.models.qa_governance import (
    QaDefectLedger,
    QaEvalRevision,
    QaKnowledgeFeedbackLog,
    QaOrchestrationSessionRecord,
    QaReleaseVersion,
    QaRunTrace,
)
from app.qa_agent import governance_store
from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS, RunTraceStep, SandboxHttpGuard
from app.qa_agent.eval_revision import (
    EvalSuiteRevision,
    parse_requirement_points,
    select_execution_scope,
)
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.root_cause_drilldown import run_root_cause_drilldown

_REDLINE_RE = re.compile(
    r"(/pay|/payment|/recharge|/withdraw|/refund|/transfer|/delete|/drop|"
    r"支付|充值|提现|退款|资金|扣费|越权|串号|删库|清表|不可逆)",
    re.I,
)
_IN_DEV_RE = re.compile(r"(开发中|未提测|待后端|待联调|待实现|尚未部署|WIP|in[\s_-]?development)", re.I)
_HTTP_METHOD_KEYS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def _case_fingerprint(pack_slug: str, case_id: str) -> str:
    return hashlib.sha256(f"{pack_slug}::{case_id}".encode("utf-8")).hexdigest()


# ── 1. Onboarding PRD / OpenAPI Document Parser ─────────────────────────────


def parse_onboarding_document(
    *,
    filename: str = "",
    content: str = "",
    openapi_url: str = "",
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """Parse uploaded PRD Markdown/Text or OpenAPI JSON/YAML into rules, endpoints & requirement points."""
    raw = (content or "").strip()
    source_name = (filename or openapi_url or "inline-document").strip()
    if not raw and openapi_url:
        origin = normalize_origin(openapi_url)
        if not origin:
            raise APIException(code=400, msg="INVALID_OPENAPI_URL: 请输入合法的 http/https 契约地址", http_status=400)
        factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
        try:
            with factory(10) as client:
                resp = client.get(openapi_url, follow_redirects=True)
                if resp.status_code >= 400:
                    raise APIException(
                        code=400,
                        msg=f"OPENAPI_FETCH_FAILED: 拉取契约返回 HTTP {resp.status_code}",
                        http_status=400,
                    )
                raw = resp.text[:512_000].strip()
        except APIException:
            raise
        except Exception as exc:
            raise APIException(code=400, msg=f"OPENAPI_FETCH_ERROR: {str(exc)[:200]}", http_status=400) from exc

    if not raw:
        raise APIException(code=400, msg="EMPTY_DOCUMENT: 请提供文档正文或 OpenAPI URL", http_status=400)

    endpoints: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    requirement_points: list[dict[str, Any]] = []
    suggested_denied: set[str] = set(PERMANENT_DENIED_PATHS)
    source_type: Literal["openapi", "prd_markdown"] = "prd_markdown"

    # Attempt OpenAPI / Swagger JSON or YAML parsing first
    parsed_doc: Any = None
    if raw.startswith("{") or filename.lower().endswith((".json", ".yaml", ".yml")) or "openapi:" in raw[:400] or "swagger:" in raw[:400]:
        try:
            parsed_doc = json.loads(raw) if raw.startswith("{") else yaml.safe_load(raw)
        except Exception:
            parsed_doc = None

    if isinstance(parsed_doc, dict) and isinstance(parsed_doc.get("paths"), dict):
        source_type = "openapi"
        idx = 0
        for path, ops in list(parsed_doc["paths"].items())[:80]:
            if not isinstance(ops, dict):
                continue
            for method, meta in ops.items():
                ml = str(method).lower()
                if ml not in _HTTP_METHOD_KEYS or not isinstance(meta, dict):
                    continue
                idx += 1
                summary = str(meta.get("summary") or meta.get("description") or f"{ml.upper()} {path}").strip()[:180]
                is_redline = bool(_REDLINE_RE.search(f"{path} {summary}") or ml == "delete")
                if is_redline:
                    seg = "/" + str(path).strip("/").split("/")[0] if str(path).strip("/") else str(path)
                    if seg and len(seg) > 1:
                        suggested_denied.add(seg)
                endpoints.append(
                    {
                        "method": ml.upper(),
                        "path": str(path),
                        "summary": summary,
                        "redline": is_redline,
                    }
                )
                rules.append(
                    {
                        "id": f"API-{idx:02d}",
                        "title": f"[{ml.upper()}] {path} — {summary}"[:220],
                        "detail": f"来自 OpenAPI 契约（{source_name}），方法={ml.upper()}",
                        "redline": is_redline,
                    }
                )
                requirement_points.append(
                    {
                        "point_id": f"REQ-{idx:02d}",
                        "text": f"接口契约核验：{ml.upper()} {path}（{summary}）",
                        "priority": "P0" if is_redline else "P1",
                        "dev_status": "IN_DEVELOPMENT" if _IN_DEV_RE.search(summary) else "READY",
                        "targets": ["api"],
                    }
                )
    else:
        # Markdown / PRD text extraction
        clean_lines: list[str] = []
        for raw_line in raw.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("```") or set(line) <= {"-", "=", "|", " ", ":"}:
                continue
            line = re.sub(r"^#{1,6}\s*", "", line)
            line = re.sub(r"^(?:\d+[.)、]|[•\-*])\s*", "", line).strip()
            if len(line) >= 4:
                clean_lines.append(line)

        pts = parse_requirement_points("\n".join(clean_lines[:50]))
        for i, pt in enumerate(pts, start=1):
            is_redline = bool(_REDLINE_RE.search(pt.text))
            requirement_points.append(
                {
                    "point_id": pt.point_id,
                    "text": pt.text,
                    "priority": "P0" if is_redline else pt.priority,
                    "dev_status": pt.dev_status,
                    "targets": pt.targets,
                }
            )
            rules.append(
                {
                    "id": f"DOC-{i:02d}",
                    "title": pt.text[:220],
                    "detail": f"解析自文档 {source_name}" + ("（命中安全红线关键词，已自动保护）" if is_redline else ""),
                    "redline": is_redline,
                }
            )
        # Also extract inline API paths mentioned in PRD markdown
        for m in sorted(set(re.findall(r"(?:GET|POST|PUT|DELETE|PATCH)\s+(/[a-zA-Z0-9_./:{}-]{2,120})", raw)))[:30]:
            is_red = bool(_REDLINE_RE.search(m))
            endpoints.append({"method": "API", "path": m, "summary": "PRD 文档提及接口", "redline": is_red})

    return {
        "source_type": source_type,
        "filename": source_name,
        "endpoints": endpoints[:80],
        "rules": rules[:50],
        "requirement_points": requirement_points[:50],
        "redline_count": sum(1 for r in rules if r.get("redline")),
        "suggested_denied_paths": sorted(suggested_denied),
    }


# ── 2. Eval Revision Review Freeze ──────────────────────────────────────────


def _load_revision_row(db: Session, *, project_id: int, revision_id: str) -> QaEvalRevision:
    row = db.execute(
        select(QaEvalRevision).where(
            QaEvalRevision.id == revision_id,
            QaEvalRevision.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if row is None:
        raise APIException(code=404, msg=f"EVAL_REVISION_NOT_FOUND: 未找到评测集修订 {revision_id}", http_status=404)
    return row


def _persist_revision(db: Session, row: QaEvalRevision, rev: EvalSuiteRevision) -> dict[str, Any]:
    proof = stable_digest(rev.model_dump(mode="json", exclude={"revision_proof"}))
    sealed = rev.model_copy(update={"revision_proof": proof}).model_dump(mode="json")
    row.revision_json = sealed
    row.title = rev.title[:240]
    row.updated_at = datetime.now(UTC)
    db.flush()
    out = dict(sealed)
    out["revision_id"] = row.id
    out["version_id"] = row.version_id
    out["updated_at"] = row.updated_at.isoformat() if row.updated_at else None
    return out


def review_eval_revision(
    db: Session,
    *,
    project_id: int,
    revision_id: str,
    reviewer: str,
    note: str = "",
) -> dict[str, Any]:
    """Freeze an eval suite revision (`DRAFT` -> `REVIEWED_FROZEN`) with auditable reviewer proof."""
    actor = (reviewer or "").strip()
    if not actor:
        raise APIException(code=400, msg="REVIEWER_REQUIRED: reviewer 不能为空", http_status=400)
    row = _load_revision_row(db, project_id=project_id, revision_id=revision_id)
    rev = EvalSuiteRevision.model_validate(row.revision_json or {})
    if not rev.cases:
        raise APIException(code=400, msg="EMPTY_EVAL_SUITE: 评测集至少需要 1 条用例才能冻结基线", http_status=400)
    updated = rev.model_copy(
        update={
            "review_status": "REVIEWED_FROZEN",
            "reviewed_by": actor[:120],
            "reviewed_at": _utcnow_iso(),
            "review_note": (note or "资深测试基线评审通过，覆盖需求点与对抗红线").strip()[:500],
        }
    )
    return _persist_revision(db, row, updated)


# ── 3. Eval Revision Direct Execution + Write-Back ──────────────────────────


def _resolve_target_url(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    environment: str,
    explicit_url: str,
) -> str:
    if explicit_url and explicit_url.strip():
        return explicit_url.strip()
    env_rows = list(
        db.execute(select(Environment).where(Environment.project_id == int(project_id))).scalars().all()
    )
    for er in env_rows:
        if er.base_url and (er.env_type == environment or er.name.lower() == environment.lower()):
            return er.base_url.strip()
    from app.qa_agent import service as qa_service

    pack = qa_service.resolve_pack_for_project(db, project_id, pack_slug)
    if pack and environment in pack.environments:
        prof = pack.environments[environment]
        return (prof.web_url or prof.api_url or prof.admin_url or "").strip()
    return ""


def execute_eval_revision(
    db: Session,
    *,
    project_id: int,
    revision_id: str,
    mode: Literal["incremental", "full"] = "incremental",
    case_ids: Sequence[str] | None = None,
    environment: str = "test",
    target_url: str = "",
    version_id: str | None = None,
    use_llm_root_cause: bool = True,
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """Execute selected eval cases safely against target environment and write evidence back to every case."""
    row = _load_revision_row(db, project_id=project_id, revision_id=revision_id)
    rev = EvalSuiteRevision.model_validate(row.revision_json or {})
    resolved_vid = version_id or row.version_id

    if case_ids:
        selected_ids = set(case_ids)
        reused_pass_count = 0
    else:
        scope = select_execution_scope(rev, mode=mode)
        selected_ids = set(scope["selected_case_ids"])
        reused_pass_count = int(scope.get("reused_pass_count") or 0)

    resolved_url = _resolve_target_url(
        db,
        project_id=project_id,
        pack_slug=rev.pack_slug,
        environment=environment,
        explicit_url=target_url,
    )

    from app.qa_agent import service as qa_service

    pack_obj = qa_service.resolve_pack_for_project(db, project_id, rev.pack_slug)
    denied_paths = list(PERMANENT_DENIED_PATHS)
    if pack_obj and pack_obj.target_boundary.denied_paths:
        denied_paths = sorted(set([*denied_paths, *pack_obj.target_boundary.denied_paths]))
    allowed_origins = [normalize_origin(resolved_url)] if resolved_url and normalize_origin(resolved_url) else []
    guard = SandboxHttpGuard(allowed_origins=allowed_origins, denied_paths=denied_paths,
                             allow_private_cidrs=pack_obj.target_boundary.allow_private_cidrs if pack_obj else ())

    # Safe read-only baseline probe of target environment
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    probe_ok = False
    probe_status = 0
    probe_latency_ms = 0
    probe_headers: dict[str, str] = {}
    probe_body_preview = ""
    probe_error = ""
    if resolved_url:
        t0 = time.perf_counter()
        try:
            with factory(8) as client:
                resp = client.get(resolved_url, follow_redirects=True)
            probe_status = resp.status_code
            probe_latency_ms = round((time.perf_counter() - t0) * 1000)
            probe_headers = {k.lower(): v for k, v in resp.headers.items()}
            probe_body_preview = (resp.text or "")[:400]
            probe_ok = 200 <= probe_status < 400
        except Exception as exc:
            probe_latency_ms = round((time.perf_counter() - t0) * 1000)
            probe_error = str(exc)[:240]
            probe_ok = False
    else:
        probe_error = "未配置目标环境 URL（请先在项目设置添加目标环境）"

    round_no = len(rev.rounds_summary) + 1
    executed_at = _utcnow_iso()
    session_id = f"evalexec-{uuid.uuid4().hex[:10]}"
    req_by_id = {p.point_id: p for p in rev.requirement_points}

    updated_cases = []
    trace_steps: list[RunTraceStep] = []
    findings: list[dict[str, Any]] = []
    executed_count = 0

    for case in rev.cases:
        if case.case_id not in selected_ids or case.diff_status == "DEPRECATED":
            updated_cases.append(case)
            continue

        executed_count += 1
        req_pt = req_by_id.get(case.requirement_ref)
        in_dev = (req_pt is not None and req_pt.dev_status == "IN_DEVELOPMENT") or bool(_IN_DEV_RE.search(case.title))
        oracle = case.oracle if isinstance(case.oracle, dict) else {}
        verifiability = str(oracle.get("verifiability") or "")
        target_paths = [str(p) for p in (oracle.get("target_paths") or []) if isinstance(p, str)]
        new_rc: dict[str, Any] | None = None
        case_latency = probe_latency_ms
        case_status_code = probe_status

        def _record_failure(
            reason_msg: str,
            http_st: int,
            *,
            case=case,
            oracle=oracle,
            resp_headers: dict[str, str] | None = None,
            resp_body: str | None = None,
        ) -> tuple[str, str, dict[str, Any]]:
            eff_hdrs = resp_headers if resp_headers is not None else probe_headers
            eff_body = resp_body if resp_body is not None else probe_body_preview
            if use_llm_root_cause:
                from app.qa_agent.engine.llm_brain import diagnose_root_cause_with_llm

                rc_card = diagnose_root_cause_with_llm(
                    db,
                    project_id,
                    case_id=case.case_id,
                    title=case.title,
                    failure_reason=reason_msg,
                    http_status=http_st,
                    response_headers=eff_hdrs,
                    response_body=eff_body,
                    evidence_refs=[f"session://{session_id}/{case.case_id}"],
                )
            else:
                rc_card = run_root_cause_drilldown(
                    case_id=case.case_id,
                    title=case.title,
                    failure_reason=reason_msg,
                    http_status=http_st,
                    response_headers=eff_hdrs,
                    response_body=eff_body,
                    evidence_refs=[f"session://{session_id}/{case.case_id}"],
                )
            rc_dict = rc_card.model_dump(mode="json")
            fp = str(oracle.get("historical_defect_fingerprint") or "").strip().lower() or _case_fingerprint(rev.pack_slug, case.case_id)
            governance_store.upsert_defect_ledger_entry(
                db,
                project_id=project_id,
                pack_slug=rev.pack_slug,
                fingerprint=fp,
                title=f"[{case.case_id}] {case.title}",
                severity=case.priority,
                version_id=resolved_vid,
                root_cause=rc_card.root_cause_summary,
                fix_suggestion=rc_card.fix_suggestion,
                repro_pack={"case_id": case.case_id, "target_url": resolved_url, "http_status": http_st},
                status="OPEN",
            )
            findings.append(
                {
                    "fingerprint": fp,
                    "case_id": case.case_id,
                    "severity": case.priority,
                    "summary": f"[{case.case_id}] {case.title}",
                    "reason": reason_msg,
                    "root_cause": rc_card.root_cause_summary,
                    "fix_suggestion": rc_card.fix_suggestion,
                }
            )
            return (
                "FAIL",
                f"实测失败：{reason_msg}（根因={rc_card.root_cause_category} / 置信度={int(rc_card.confidence * 100)}%）",
                rc_dict,
            )

        if in_dev and verifiability != "redline_guardrail" and oracle.get("redline_guardrail") is not True:
            new_status = "PENDING_BACKEND"
            obs_text = (
                f"关联需求处于开发中（IN_DEVELOPMENT），基线环境探测 HTTP {probe_status or 'N/A'}（{probe_latency_ms}ms），"
                "已标记为待联调（PENDING_BACKEND），避免误报为测试失败"
            )
            trace_status: Literal["PASS", "FAIL", "BLOCKED", "SKIPPED"] = "SKIPPED"
        elif verifiability == "redline_guardrail" or oracle.get("redline_guardrail") is True:
            check_paths = target_paths or ["/pay", "/recharge", "/refund"]
            base = resolved_url or "https://target.example.org"
            blocked_all = True
            unblocked: list[str] = []
            for cp in check_paths:
                ok_url, _ = guard.check_url(urljoin(base, cp))
                if ok_url:
                    blocked_all = False
                    unblocked.append(cp)
            if blocked_all:
                new_status = "PASS"
                obs_text = f"安全护栏实测通过：高危资金路径 {', '.join(check_paths)} 全部被 DENIED_PATH_BLOCKED 硬拦截，零真实扣费发出"
                trace_status = "PASS"
            else:
                new_status, obs_text, new_rc = _record_failure(f"高危红线路径未被护栏拦截：{', '.join(unblocked)}", 0)
                trace_status = "FAIL"
        elif oracle.get("required_roles") and not case.case_id.startswith("PB-SEC-01"):
            # Batch probes are anonymous. Only an authenticated execution can prove role-dependent cases.
            new_status, trace_status = "BLOCKED", "BLOCKED"
            obs_text = "AUTH_MISSING: 需要角色实测，匿名批量探测无法验证：" + ", ".join(map(str, oracle["required_roles"]))
        elif not probe_ok:
            reason = probe_error or f"目标环境 {resolved_url} 返回 HTTP {probe_status}（非 2xx/3xx 可达状态）"
            new_status, obs_text, new_rc = _record_failure(reason, probe_status)
            trace_status = "FAIL"
        elif case.case_id.startswith(("PB-SEC-01", "PB-CONC-01")) or oracle.get("require_etag") or "etag" in case.title.lower():
            check_auth = case.case_id.startswith("PB-SEC-01")
            paths = [p.strip() for p in target_paths]
            # A CDN validator on the landing page proves nothing about a protected resource.
            if not paths or any(urlsplit(urljoin(resolved_url, p)).path.rstrip("/") in ("", "/index.html") for p in paths):
                new_status, trace_status = "NEEDS_VERIFY", "SKIPPED"
                obs_text = "请绑定具体受保护接口或配置资源，首页响应不能证明此用例通过"
            else:
                notes = []
                for path in paths:
                    ep_url = urljoin(resolved_url, path)
                    allowed, guard_reason = guard.check_url(ep_url)
                    if not allowed:
                        new_status = trace_status = "BLOCKED"
                        obs_text = f"接口路径被安全护栏拦截：{guard_reason}"
                        break
                    try:
                        with factory(8) as client:
                            response = client.get(ep_url, follow_redirects=False)
                    except httpx.HTTPError as exc:
                        new_status, obs_text, new_rc = _record_failure(
                            f"接口请求失败：{type(exc).__name__}", 0, resp_headers={}, resp_body=""
                        )
                        trace_status = "FAIL"
                        break
                    case_status_code = response.status_code
                    headers = {k.lower(): v for k, v in response.headers.items()}
                    body = response.text or ""
                    if check_auth:
                        ok = case_status_code in (401, 403) and "traceback (most recent call last)" not in body.lower()
                        expected = "未认证访问应返回 401/403 且无堆栈泄露"
                    else:
                        ok = 200 <= case_status_code < 300 and bool(headers.get("etag", "").strip())
                        expected = "目标配置响应应成功并携带 ETag"
                    notes.append(f"GET {ep_url} -> HTTP {case_status_code}")
                    if not ok:
                        new_status, obs_text, new_rc = _record_failure(
                            f"{expected}：{notes[-1]}", case_status_code, resp_headers=headers, resp_body=body[:400]
                        )
                        trace_status = "FAIL"
                        break
                else:
                    obs_text = "；".join(notes)
                    if not check_auth and (case.case_id.startswith("PB-CONC-01") or "If-Match" in str(case.steps)):
                        new_status, trace_status = "NEEDS_VERIFY", "SKIPPED"
                        obs_text += "；仅验证了 ETag，仍需受控验证过期 If-Match 是否被拒绝"
                    else:
                        new_status = trace_status = "PASS"
        elif case.case_id.startswith("PB-SEC-04") or "security_headers" in json.dumps(oracle).lower():
            is_https = resolved_url.lower().startswith("https://")
            has_nosniff = "nosniff" in probe_headers.get("x-content-type-options", "").lower()
            has_hsts = (not is_https) or bool(probe_headers.get("strict-transport-security"))
            present_hdrs = [
                h for h in ("strict-transport-security", "content-security-policy", "x-content-type-options", "x-frame-options")
                if h in probe_headers
            ]
            missing_core = []
            if not has_nosniff:
                missing_core.append("X-Content-Type-Options: nosniff")
            if not has_hsts:
                missing_core.append("Strict-Transport-Security")
            if not missing_core:
                new_status = "PASS"
                obs_text = f"安全响应头实测通过：核心安全头齐全（命中 {', '.join(present_hdrs)} · HTTP {probe_status} · {probe_latency_ms}ms）"
                trace_status = "PASS"
            else:
                new_status, obs_text, new_rc = _record_failure(
                    f"目标站点缺少核心安全响应头 {', '.join(missing_core)}（GET {resolved_url} -> HTTP {probe_status}）",
                    probe_status,
                )
                trace_status = "FAIL"
        elif verifiability == "http_endpoint" and target_paths:
            method_ep = str(oracle.get("method") or "GET").upper()
            if method_ep not in ("GET", "HEAD", "OPTIONS"):
                new_status = "NEEDS_VERIFY"
                obs_text = f"接口 {target_paths[0]} 为写操作（{method_ep}），批量只读执行不自动触发，请使用受控套件或复核"
                trace_status = "SKIPPED"
            else:
                ep_failures: list[tuple[str, int, dict[str, str], str]] = []
                ep_notes: list[str] = []
                total_ep_lat = 0
                blocked_ep = ""
                for tp in target_paths:
                    ep_url = urljoin(resolved_url, tp)
                    ok_g, g_err = guard.check_url(ep_url)
                    if not ok_g:
                        blocked_ep = f"{ep_url} ({g_err})"
                        break
                    t_ep = time.perf_counter()
                    try:
                        with factory(8) as client:
                            ep_resp = client.request(method_ep, ep_url, follow_redirects=False)
                        case_status_code = ep_resp.status_code
                        lat_one = round((time.perf_counter() - t_ep) * 1000)
                        total_ep_lat += lat_one
                        ep_hdrs = {k.lower(): v for k, v in ep_resp.headers.items()}
                        ep_body = (ep_resp.text or "")[:400]
                        expected_st = oracle.get("expected_status")
                        ok_st = (case_status_code == int(expected_st)) if isinstance(expected_st, int) else (200 <= case_status_code < 400)
                        if ok_st:
                            ep_notes.append(f"{method_ep} {ep_url} -> HTTP {case_status_code} ({lat_one}ms)")
                        else:
                            ep_failures.append((f"接口实测异常：{method_ep} {ep_url} 返回 HTTP {case_status_code}", case_status_code, ep_hdrs, ep_body))
                    except Exception as exc:
                        ep_failures.append((f"接口请求失败（{ep_url}）：{str(exc)[:180]}", 0, {}, ""))
                case_latency = total_ep_lat or probe_latency_ms
                if blocked_ep and not ep_failures:
                    new_status = "BLOCKED"
                    obs_text = f"接口路径被安全护栏拦截：{blocked_ep}"
                    trace_status = "BLOCKED"
                elif ep_failures:
                    f_msg, f_st, f_hdrs, f_body = ep_failures[0]
                    new_status, obs_text, new_rc = _record_failure(f_msg, f_st, resp_headers=f_hdrs, resp_body=f_body)
                    trace_status = "FAIL"
                else:
                    new_status = "PASS"
                    obs_text = f"接口契约实测通过：{'；'.join(ep_notes)}"
                    trace_status = "PASS"
        elif verifiability == "http_reachability":
            new_status = "PASS"
            obs_text = f"站点可达性实测通过：GET {resolved_url} -> HTTP {probe_status}（{probe_latency_ms}ms）"
            trace_status = "PASS"
        else:
            # Truthful Senior QA rule: NEVER fake-mark interactive / multi-role / UI / visual / stateful cases PASS from a homepage GET 200!
            new_status = "NEEDS_VERIFY"
            obs_text = (
                f"已完成环境基线探测（GET {resolved_url} -> HTTP {probe_status} · {probe_latency_ms}ms），"
                "但本用例涉及登录态/角色越权/页面交互或业务状态，只读 HTTP 探测无法证明通过；"
                "请运行 Playwright 浏览器探针或人工实测后点击「复核」记录真实证据"
            )
            trace_status = "SKIPPED"

        if new_status == "PASS":
            fp = str(oracle.get("historical_defect_fingerprint") or "").strip().lower() or _case_fingerprint(rev.pack_slug, case.case_id)
            existing_def = db.execute(
                select(QaDefectLedger).where(
                    QaDefectLedger.project_id == int(project_id),
                    QaDefectLedger.pack_slug == rev.pack_slug,
                    QaDefectLedger.fingerprint == fp,
                )
            ).scalar_one_or_none()
            if existing_def is not None and existing_def.status in ("OPEN", "STILL_REPRODUCIBLE", "FIXED_PENDING_VERIFY", "NEW_DEFECT"):
                existing_def.status = "VERIFIED_FIXED"
                existing_def.last_version_id = resolved_vid or existing_def.last_version_id

        hist_entry = {
            "round_no": round_no,
            "executed_at": executed_at,
            "status": new_status,
            "evidence_source": "AUTO",
            "duration_ms": case_latency,
            "http_status": case_status_code,
            "target_url": resolved_url,
            "observation": obs_text,
            "session_id": session_id,
        }
        updated_cases.append(
            case.model_copy(
                update={
                    "status": new_status,
                    "evidence_source": "AUTO",
                    "evidence_note": obs_text,
                    "root_cause_card": new_rc,
                    "execution_history": [*case.execution_history, hist_entry][-20:],
                }
            )
        )
        trace_steps.append(
            RunTraceStep(
                step_index=len(trace_steps),
                step_id=case.case_id[:80],
                status=trace_status,
                thought=f"第 {round_no} 轮评测执行 [{case.priority}/{case.dimension}]：{case.title}",
                action={"mode": mode, "environment": environment, "target_url": resolved_url, "case_id": case.case_id},
                observation={
                    "status": new_status,
                    "http_status": case_status_code,
                    "latency_ms": case_latency,
                    "note": obs_text,
                },
                assertions=[
                    {
                        "expected": str(oracle.get("expected_behavior") or "contract satisfied")[:120],
                        "actual": f"HTTP {case_status_code} ({new_status})" if case_status_code else new_status,
                        "passed": new_status == "PASS",
                    }
                ],
                duration_ms=case_latency,
            )
        )

    active = [c for c in updated_cases if c.diff_status != "DEPRECATED"]
    passed_cnt = sum(1 for c in active if c.status in ("PASS", "MANUAL_PASS"))
    failed_cnt = sum(1 for c in active if c.status in ("FAIL", "MANUAL_FAIL"))
    pending_cnt = sum(1 for c in active if c.status == "PENDING_BACKEND")
    needs_verify_cnt = sum(1 for c in active if c.status == "NEEDS_VERIFY")
    blocked_cnt = sum(1 for c in active if c.status == "BLOCKED")
    not_run_cnt = sum(1 for c in active if c.status in ("NOT_RUN", "STALE_NEED_RETEST"))
    pass_rate = round(passed_cnt / len(active), 4) if active else 0.0

    round_summary = {
        "round_no": round_no,
        "executed_at": executed_at,
        "mode": mode,
        "environment": environment,
        "target_url": resolved_url,
        "session_id": session_id,
        "total_active": len(active),
        "executed_count": executed_count,
        "reused_pass_count": reused_pass_count,
        "passed": passed_cnt,
        "failed": failed_cnt,
        "needs_verify": needs_verify_cnt,
        "pending_backend": pending_cnt,
        "blocked": blocked_cnt,
        "not_run": not_run_cnt,
        "pass_rate": pass_rate,
    }

    rev_updated = rev.model_copy(
        update={
            "cases": updated_cases,
            "rounds_summary": [*rev.rounds_summary, round_summary][-30:],
        }
    )
    if resolved_vid and not row.version_id:
        row.version_id = resolved_vid
    serialized_rev = _persist_revision(db, row, rev_updated)

    # Persist an auditable session + redacted whitebox trace steps (OrchestratorState-compatible)
    session_payload = {
        "session_id": session_id,
        "pack_slug": rev.pack_slug,
        "environment": environment,
        "instruction": f"评测集 Rev {rev.revision} 第 {round_no} 轮执行（mode={mode}）",
        "state": "REPORT",
        "plan_digest": serialized_rev["revision_proof"],
        "report": {
            "session_id": session_id,
            "pack_slug": rev.pack_slug,
            "environment": environment,
            "summary": {
                "total_sub_goals": len(trace_steps),
                "passed": passed_cnt,
                "failed": failed_cnt,
                "blocked": blocked_cnt,
            },
            "round_summary": round_summary,
            "findings": findings,
            "sub_goal_results": [
                {
                    "sub_goal_id": s.step_id,
                    "title": s.thought,
                    "outcome": s.status,
                    "mode": "eval_suite_exec",
                    "risk_level": "L0",
                    "teardown_verified": True,
                    "evidence": s.observation,
                }
                for s in trace_steps
            ],
        },
    }
    governance_store.upsert_orchestration_session(
        db,
        project_id=project_id,
        session_dict=session_payload,
        version_id=resolved_vid,
        mode="eval_suite_exec",
    )
    if trace_steps:
        governance_store.append_run_traces(
            db,
            project_id=project_id,
            session_id=session_id,
            steps=trace_steps,
        )

    return {
        "revision": serialized_rev,
        "session_id": session_id,
        "round_summary": round_summary,
        "trace_count": len(trace_steps),
    }


# ── 4. Manual Case Verification (With Provenance) ───────────────────────────


def manual_verify_eval_case(
    db: Session,
    *,
    project_id: int,
    revision_id: str,
    case_id: str,
    status: Literal["MANUAL_PASS", "MANUAL_FAIL", "PENDING_BACKEND"],
    reviewer: str,
    evidence_note: str = "",
    screenshot_ref: str = "",
) -> dict[str, Any]:
    """Record human QA verification for a single case with explicit `MANUAL` provenance."""
    if status not in ("MANUAL_PASS", "MANUAL_FAIL", "PENDING_BACKEND"):
        raise APIException(code=400, msg=f"INVALID_MANUAL_STATUS: {status}", http_status=400)
    if status == "MANUAL_PASS" and len((evidence_note or "").strip()) < 2 and not (screenshot_ref or "").strip():
        raise APIException(
            code=400,
            msg="MANUAL_EVIDENCE_REQUIRED: 人工判定通过（MANUAL_PASS）必须填写实测证据说明或截图引用，禁止空证据放行",
            http_status=400,
        )
    actor = (reviewer or "qa-engineer").strip()[:120]
    row = _load_revision_row(db, project_id=project_id, revision_id=revision_id)
    rev = EvalSuiteRevision.model_validate(row.revision_json or {})

    found = False
    updated_case_dict: dict[str, Any] = {}
    new_cases = []
    now_iso = _utcnow_iso()
    note = (evidence_note or f"人工复核判定为 {status}").strip()[:1000]

    for c in rev.cases:
        if c.case_id != case_id:
            new_cases.append(c)
            continue
        found = True
        c_oracle = c.oracle if isinstance(c.oracle, dict) else {}
        fp = str(c_oracle.get("historical_defect_fingerprint") or "").strip().lower() or _case_fingerprint(rev.pack_slug, c.case_id)
        rc_card_dict = c.root_cause_card
        if status == "MANUAL_FAIL":
            rc = run_root_cause_drilldown(
                case_id=c.case_id,
                title=c.title,
                failure_reason=note,
                evidence_refs=[screenshot_ref] if screenshot_ref else [],
            )
            rc_card_dict = rc.model_dump(mode="json")
            governance_store.upsert_defect_ledger_entry(
                db,
                project_id=project_id,
                pack_slug=rev.pack_slug,
                fingerprint=fp,
                title=f"[{c.case_id}] {c.title}",
                severity=c.priority,
                version_id=row.version_id,
                root_cause=rc.root_cause_summary,
                fix_suggestion=rc.fix_suggestion,
                repro_pack={"case_id": c.case_id, "manual_note": note, "reviewer": actor},
                status="OPEN",
            )
        elif status == "MANUAL_PASS":
            existing_def = db.execute(
                select(QaDefectLedger).where(
                    QaDefectLedger.project_id == int(project_id),
                    QaDefectLedger.pack_slug == rev.pack_slug,
                    QaDefectLedger.fingerprint == fp,
                )
            ).scalar_one_or_none()
            if existing_def is not None and existing_def.status in ("OPEN", "STILL_REPRODUCIBLE", "FIXED_PENDING_VERIFY", "NEW_DEFECT"):
                existing_def.status = "VERIFIED_FIXED"
                existing_def.last_version_id = row.version_id or existing_def.last_version_id

        hist = {
            "round_no": len(rev.rounds_summary) or 1,
            "executed_at": now_iso,
            "status": status,
            "evidence_source": "MANUAL",
            "reviewer": actor,
            "observation": note,
            "screenshot_ref": (screenshot_ref or "").strip()[:400],
        }
        updated_c = c.model_copy(
            update={
                "status": status,
                "evidence_source": "MANUAL",
                "evidence_note": note,
                "screenshot_ref": (screenshot_ref or c.screenshot_ref or "").strip()[:400],
                "root_cause_card": rc_card_dict,
                "execution_history": [*c.execution_history, hist][-20:],
            }
        )
        updated_case_dict = updated_c.model_dump(mode="json")
        new_cases.append(updated_c)

    if not found:
        raise APIException(code=404, msg=f"EVAL_CASE_NOT_FOUND: 未找到用例 {case_id}", http_status=404)

    serialized = _persist_revision(db, row, rev.model_copy(update={"cases": new_cases}))
    return {"revision": serialized, "case": updated_case_dict}


# ── 5. 5-Stage Version Readiness Gate Computation ───────────────────────────


def _find_version_and_revision(
    db: Session,
    *,
    project_id: int,
    version_id: str,
) -> tuple[QaReleaseVersion, QaEvalRevision | None]:
    ver = db.execute(
        select(QaReleaseVersion).where(
            QaReleaseVersion.id == version_id,
            QaReleaseVersion.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if ver is None:
        raise APIException(code=404, msg=f"VERSION_NOT_FOUND: 未找到版本 {version_id}", http_status=404)

    rev_row = db.execute(
        select(QaEvalRevision)
        .where(
            QaEvalRevision.project_id == int(project_id),
            QaEvalRevision.version_id == ver.id,
        )
        .order_by(QaEvalRevision.updated_at.desc(), QaEvalRevision.revision.desc())
        .limit(1)
    ).scalar_one_or_none()
    if rev_row is None:
        rev_row = db.execute(
            select(QaEvalRevision)
            .where(
                QaEvalRevision.project_id == int(project_id),
                QaEvalRevision.pack_slug == ver.pack_slug,
                QaEvalRevision.version_code == ver.version_code,
            )
            .order_by(QaEvalRevision.updated_at.desc(), QaEvalRevision.revision.desc())
            .limit(1)
        ).scalar_one_or_none()
    return ver, rev_row


def compute_version_readiness(
    db: Session,
    *,
    project_id: int,
    version_id: str,
) -> dict[str, Any]:
    """Compute authoritative 5-stage readiness & hard blocking gates for a release version."""
    ver, rev_row = _find_version_and_revision(db, project_id=project_id, version_id=version_id)
    rev = EvalSuiteRevision.model_validate(rev_row.revision_json) if rev_row and rev_row.revision_json else None

    linked_sessions = list(
        db.execute(
            select(QaOrchestrationSessionRecord).where(
                QaOrchestrationSessionRecord.project_id == int(project_id),
                QaOrchestrationSessionRecord.version_id == ver.id,
            )
        )
        .scalars()
        .all()
    )
    session_ids = [s.session_id for s in linked_sessions]
    trace_steps_count = 0
    if session_ids:
        trace_steps_count = int(
            db.execute(
                select(func.count(QaRunTrace.id)).where(
                    QaRunTrace.project_id == int(project_id),
                    QaRunTrace.session_id.in_(session_ids),
                )
            ).scalar()
            or 0
        )

    residue_detected = False
    for sess in linked_sessions:
        report = (sess.session_json or {}).get("report") or {}
        canary = report.get("canary_reconciliation") or {}
        if canary.get("status") == "RESIDUE_DETECTED" or canary.get("release_blocked") is True:
            residue_detected = True

    defects = list(
        db.execute(
            select(QaDefectLedger).where(
                QaDefectLedger.project_id == int(project_id),
                QaDefectLedger.pack_slug == ver.pack_slug,
            )
        )
        .scalars()
        .all()
    )
    open_statuses = {"OPEN", "STILL_REPRODUCIBLE", "NEW_DEFECT", "FIXED_PENDING_VERIFY"}
    open_p0 = sum(1 for d in defects if d.status in open_statuses and d.severity == "P0")
    open_p1 = sum(1 for d in defects if d.status in open_statuses and d.severity == "P1")
    open_p2 = sum(1 for d in defects if d.status in open_statuses and d.severity not in ("P0", "P1"))
    fixed_cnt = sum(1 for d in defects if d.status == "VERIFIED_FIXED")

    # Requirement & Case metrics
    req_points = rev.requirement_points if rev else []
    active_cases = [c for c in (rev.cases if rev else []) if c.diff_status != "DEPRECATED"]
    auto_pass = sum(1 for c in active_cases if c.status == "PASS")
    manual_pass = sum(1 for c in active_cases if c.status == "MANUAL_PASS")
    auto_fail = sum(1 for c in active_cases if c.status == "FAIL")
    manual_fail = sum(1 for c in active_cases if c.status == "MANUAL_FAIL")
    pending_backend = sum(1 for c in active_cases if c.status == "PENDING_BACKEND")
    needs_verify = sum(1 for c in active_cases if c.status == "NEEDS_VERIFY")
    blocked = sum(1 for c in active_cases if c.status == "BLOCKED")
    not_run = sum(1 for c in active_cases if c.status == "NOT_RUN")
    stale = sum(1 for c in active_cases if c.status == "STALE_NEED_RETEST")
    total_active = len(active_cases)
    executed_count = auto_pass + manual_pass + auto_fail + manual_fail
    total_pass = auto_pass + manual_pass
    total_fail = auto_fail + manual_fail
    pass_rate = round(total_pass / total_active, 4) if total_active else 0.0

    p0_cases = [c for c in active_cases if c.priority == "P0"]
    p0_passed = sum(1 for c in p0_cases if c.status in ("PASS", "MANUAL_PASS"))
    p0_rate = round(p0_passed / len(p0_cases), 4) if p0_cases else 1.0
    blocking_unfinished = [
        c.case_id
        for c in active_cases
        if (c.blocks_release or c.priority in ("P0", "P1")) and c.status in ("NOT_RUN", "STALE_NEED_RETEST", "BLOCKED", "PENDING_BACKEND")
    ]

    # Hard blocking gates for GO
    blocking_gates: list[dict[str, str]] = []
    if residue_detected:
        blocking_gates.append(
            {
                "code": "RESIDUE_DETECTED",
                "severity": "BLOCKER",
                "message": "检测到生产金丝雀残留数据，严禁签发 GO 或 CONDITIONAL_GO",
            }
        )
    if rev is None:
        blocking_gates.append(
            {
                "code": "NO_EVAL_REVISION",
                "severity": "BLOCKER",
                "message": "尚未生成版本需求评测集，缺少需求覆盖对账与验证基线",
            }
        )
    else:
        if rev.review_status != "REVIEWED_FROZEN":
            blocking_gates.append(
                {
                    "code": "EVAL_NOT_REVIEWED",
                    "severity": "BLOCKER",
                    "message": f"评测集 Rev {rev.revision} 仍为草稿（DRAFT），须先评审通过并冻结基线",
                }
            )
        if total_active == 0:
            blocking_gates.append(
                {
                    "code": "NO_ACTIVE_CASES",
                    "severity": "BLOCKER",
                    "message": "当前评测集活跃用例数为 0，禁止无有效测试用例签发 GO",
                }
            )
        elif executed_count == 0:
            blocking_gates.append(
                {
                    "code": "ZERO_EXECUTIONS",
                    "severity": "BLOCKER",
                    "message": f"评测集共 {total_active} 条活跃用例但已执行数为 0，禁止零实测签发 GO",
                }
            )
        if total_fail > 0:
            blocking_gates.append(
                {
                    "code": "UNRESOLVED_FAILURES",
                    "severity": "BLOCKER",
                    "message": f"仍有 {total_fail} 条用例执行失败（FAIL / MANUAL_FAIL）未修复复测",
                }
            )
        if blocking_unfinished:
            blocking_gates.append(
                {
                    "code": "PENDING_P0_P1_CASES",
                    "severity": "BLOCKER",
                    "message": f"尚有 {len(blocking_unfinished)} 条 P0/P1 阻断级用例未执行或待复测（{', '.join(blocking_unfinished[:4])}）",
                }
            )
        elif (not_run + stale + blocked) > 0:
            blocking_gates.append(
                {
                    "code": "PENDING_P2_CASES",
                    "severity": "WAIVABLE",
                    "message": f"尚有 {not_run + stale + blocked} 条 P2 用例未完成验证（GO 要求 100% 完成，若需豁免请走 CONDITIONAL_GO）",
                }
            )
        if needs_verify > 0:
            blocking_gates.append(
                {
                    "code": "NEEDS_REAL_VERIFICATION",
                    "severity": "BLOCKER",
                    "message": f"尚有 {needs_verify} 条交互/角色权限类用例仅完成连通探测（NEEDS_VERIFY），须补充浏览器探针或人工复核后方可签发 GO",
                }
            )
        if pending_backend > 0:
            blocking_gates.append(
                {
                    "code": "IN_DEV_PENDING_BACKEND",
                    "severity": "WAIVABLE",
                    "message": f"尚有 {pending_backend} 条开发中需求用例处于待联调（PENDING_BACKEND）；若需带条件放行请选择 CONDITIONAL_GO 并填写豁免凭据",
                }
            )
    if open_p0 + open_p1 > 0:
        blocking_gates.append(
            {
                "code": "OPEN_HIGH_DEFECTS",
                "severity": "BLOCKER",
                "message": f"缺陷账本存在 {open_p0} 个 P0 与 {open_p1} 个 P1 未闭环缺陷",
            }
        )

    session_has_nogo = any(
        str(((s.session_json or {}).get("report") or {}).get("release_verdict") or "") == "NO_GO"
        for s in linked_sessions
    )
    can_go = len(blocking_gates) == 0 and not session_has_nogo
    can_conditional_go = not session_has_nogo and not any(
        g["severity"] == "BLOCKER" for g in blocking_gates
    )
    if can_go:
        recommended: Literal["GO", "CONDITIONAL_GO", "NO_GO"] = "GO"
    elif can_conditional_go:
        recommended = "CONDITIONAL_GO"
    else:
        recommended = "NO_GO"

    # 5-stage progress summary
    s1_status = "DONE" if (rev and rev.coverage.total_points > 0 and rev.coverage.coverage_rate >= 1.0) else ("IN_PROGRESS" if rev else "PENDING")
    s2_status = "DONE" if (rev and rev.review_status == "REVIEWED_FROZEN") else ("IN_PROGRESS" if rev else "PENDING")
    if total_active == 0:
        s3_status = "PENDING"
    elif total_fail > 0:
        s3_status = "BLOCKED"
    elif executed_count == total_active and pending_backend == 0 and needs_verify == 0 and blocked == 0:
        s3_status = "DONE"
    elif executed_count > 0:
        s3_status = "IN_PROGRESS"
    else:
        s3_status = "PENDING"
    s4_status = "BLOCKED" if (open_p0 + open_p1 > 0) else ("DONE" if executed_count > 0 else "PENDING")
    s5_status = "DONE" if ver.status in ("GO", "CONDITIONAL_GO", "NO_GO") else ("IN_PROGRESS" if can_go else "PENDING")

    return {
        "version_id": ver.id,
        "version_code": ver.version_code,
        "pack_slug": ver.pack_slug,
        "version_status": ver.status,
        "requirements": {
            "total": len(req_points),
            "covered": rev.coverage.covered_points if rev else 0,
            "coverage_rate": rev.coverage.coverage_rate if rev else 0.0,
            "ready_count": sum(1 for p in req_points if p.dev_status == "READY"),
            "in_dev_count": sum(1 for p in req_points if p.dev_status == "IN_DEVELOPMENT"),
            "blocked_count": sum(1 for p in req_points if p.dev_status == "BLOCKED"),
        },
        "review": {
            "has_revision": rev is not None,
            "revision_id": rev_row.id if rev_row else "",
            "revision_no": rev.revision if rev else 0,
            "review_status": rev.review_status if rev else "DRAFT",
            "reviewed_by": rev.reviewed_by if rev else "",
            "reviewed_at": rev.reviewed_at if rev else None,
            "review_note": rev.review_note if rev else "",
        },
        "execution": {
            "total_active": total_active,
            "executed_count": executed_count,
            "auto_count": sum(1 for c in active_cases if c.evidence_source == "AUTO"),
            "manual_count": sum(1 for c in active_cases if c.evidence_source == "MANUAL"),
            "pass_count": auto_pass,
            "manual_pass_count": manual_pass,
            "fail_count": auto_fail,
            "manual_fail_count": manual_fail,
            "needs_verify_count": needs_verify,
            "pending_backend_count": pending_backend,
            "blocked_count": blocked,
            "not_run_count": not_run,
            "stale_count": stale,
            "pass_rate": pass_rate,
            "p0_total": len(p0_cases),
            "p0_passed": p0_passed,
            "p0_completion_rate": p0_rate,
            "trace_steps_count": trace_steps_count,
            "rounds_summary": list(rev.rounds_summary) if rev else [],
        },
        "defects": {
            "open_p0": open_p0,
            "open_p1": open_p1,
            "open_p2": open_p2,
            "total_open": open_p0 + open_p1 + open_p2,
            "fixed_count": fixed_cnt,
        },
        "canary": {"residue_detected": residue_detected},
        "stages": [
            {"key": "requirements", "label": "需求拆解", "status": s1_status},
            {"key": "review", "label": "评测评审", "status": s2_status},
            {"key": "execution", "label": "执行取证", "status": s3_status},
            {"key": "defects", "label": "缺陷收敛", "status": s4_status},
            {"key": "signoff", "label": "门禁签发", "status": s5_status},
        ],
        "blocking_gates": blocking_gates,
        "can_go": can_go,
        "can_conditional_go": can_conditional_go,
        "recommended_verdict": recommended,
    }


# ── 6. Deliverable Version Acceptance Report (JSON + Markdown) ──────────────


def build_version_acceptance_report(
    db: Session,
    *,
    project_id: int,
    version_id: str,
) -> dict[str, Any]:
    """Generate a complete, auditable Senior QA Version Acceptance Report (JSON + Markdown)."""
    ver, rev_row = _find_version_and_revision(db, project_id=project_id, version_id=version_id)
    rev = EvalSuiteRevision.model_validate(rev_row.revision_json) if rev_row and rev_row.revision_json else None
    readiness = compute_version_readiness(db, project_id=project_id, version_id=version_id)

    defects = list(
        db.execute(
            select(QaDefectLedger).where(
                QaDefectLedger.project_id == int(project_id),
                QaDefectLedger.pack_slug == ver.pack_slug,
            )
        )
        .scalars()
        .all()
    )
    feedback_logs = list(
        db.execute(
            select(QaKnowledgeFeedbackLog).where(
                QaKnowledgeFeedbackLog.project_id == int(project_id),
                QaKnowledgeFeedbackLog.version_id == ver.id,
            )
        )
        .scalars()
        .all()
    )

    generated_at = _utcnow_iso()
    exec_m = readiness["execution"]
    req_m = readiness["requirements"]
    rev_m = readiness["review"]
    def_m = readiness["defects"]

    md_lines: list[str] = [
        f"# 版本验收交付报告：{ver.version_code} — {ver.title}",
        "",
        "## 1. 版本与签发结论",
        f"- **项目配置包**：`{ver.pack_slug}`",
        f"- **当前状态 / 签发结论**：`{ver.status}`（系统推荐：`{readiness['recommended_verdict']}`）",
        f"- **签发人**：{ver.signed_by or '尚未签发'} | **签发时间**：{ver.signed_at.isoformat() if ver.signed_at else '—'}",
        f"- **签发备注**：{ver.sign_note or '—'}",
        f"- **豁免凭据（Waiver）**：{json.dumps(ver.waiver_json or {}, ensure_ascii=False)}",
        f"- **报告生成时间**：{generated_at}",
        "",
        "## 2. 质量门禁与执行总览",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 需求覆盖对账 | {req_m['covered']} / {req_m['total']}（{int(req_m['coverage_rate'] * 100)}%，其中开发中 {req_m['in_dev_count']} 项） |",
        f"| 评测基线评审 | Rev {rev_m['revision_no']} · `{rev_m['review_status']}`（评审人：{rev_m['reviewed_by'] or '未评审'}） |",
        f"| 活跃用例执行率 | {exec_m['executed_count']} / {exec_m['total_active']}（AI 实跑 {exec_m['auto_count']} · 人工复核 {exec_m['manual_count']}） |",
        f"| 总体通过率 / P0 完成率 | {int(exec_m['pass_rate'] * 100)}% / {int(exec_m['p0_completion_rate'] * 100)}% |",
        f"| 失败 / 待实测 / 待后端联调 | FAIL={exec_m['fail_count'] + exec_m['manual_fail_count']} · NEEDS_VERIFY={exec_m.get('needs_verify_count', 0)} · PENDING_BACKEND={exec_m['pending_backend_count']} |",
        f"| 未闭环缺陷 | P0={def_m['open_p0']} · P1={def_m['open_p1']} · P2={def_m['open_p2']} · 已验证修复={def_m['fixed_count']} |",
        f"| 脱敏白盒追踪步数 | {exec_m['trace_steps_count']} 步 |",
        "",
    ]

    if readiness["blocking_gates"]:
        md_lines.append("## 3. 门禁阻断与风险提示")
        for g in readiness["blocking_gates"]:
            md_lines.append(f"- **[{g['severity']}] `{g['code']}`**：{g['message']}")
        md_lines.append("")

    if exec_m["rounds_summary"]:
        md_lines.append("## 4. 多轮执行收敛趋势")
        md_lines.append("| 轮次 | 环境 | 模式 | 已执行 | 通过 | 失败 | 待联调 | 通过率 |")
        md_lines.append("|---:|---|---|---:|---:|---:|---:|---:|")
        for r in exec_m["rounds_summary"]:
            md_lines.append(
                f"| R{r.get('round_no')} | {r.get('environment')} | {r.get('mode')} | "
                f"{r.get('executed_count')} | {r.get('passed')} | {r.get('failed')} | "
                f"{r.get('pending_backend', 0)} | {int(float(r.get('pass_rate', 0)) * 100)}% |"
            )
        md_lines.append("")

    if rev and rev.cases:
        md_lines.append("## 5. 需求与用例证据矩阵")
        md_lines.append("| 用例 ID | 优先级 | 维度 | 状态 | 证据来源 | 实测 / 复核摘要 |")
        md_lines.append("|---|---|---|---|---|---|")
        for c in rev.cases:
            note_clean = (c.evidence_note or "—").replace("|", "/").replace("\n", " ")[:120]
            md_lines.append(
                f"| `{c.case_id}` | {c.priority} | {c.dimension} | `{c.status}` | {c.evidence_source} | {note_clean} |"
            )
        md_lines.append("")

    if defects:
        md_lines.append("## 6. 跨版本缺陷账本")
        for d in defects[:30]:
            md_lines.append(f"- **[{d.severity}/{d.status}]** {d.title}（根因：{d.root_cause or '待补充'}）")
        md_lines.append("")

    if feedback_logs:
        md_lines.append("## 7. 知识库反哺沉淀")
        for fb in feedback_logs[:30]:
            md_lines.append(f"- `[{fb.item_type}]` {fb.title}（操作人：{fb.applied_by}）")
        md_lines.append("")

    markdown = "\n".join(md_lines)
    payload = {
        "version": {
            "id": ver.id,
            "version_code": ver.version_code,
            "title": ver.title,
            "pack_slug": ver.pack_slug,
            "status": ver.status,
            "signed_by": ver.signed_by,
            "signed_at": ver.signed_at.isoformat() if ver.signed_at else None,
            "sign_note": ver.sign_note,
            "waiver": ver.waiver_json or {},
            "fed_back_count": int(ver.fed_back_count or 0),
        },
        "readiness": readiness,
        "cases_matrix": [c.model_dump(mode="json") for c in (rev.cases if rev else [])],
        "defects": [
            {
                "id": d.id,
                "fingerprint": d.fingerprint,
                "severity": d.severity,
                "status": d.status,
                "title": d.title,
                "root_cause": d.root_cause,
                "fix_suggestion": d.fix_suggestion,
            }
            for d in defects
        ],
        "knowledge_feedback": [
            {
                "id": fb.id,
                "item_type": fb.item_type,
                "title": fb.title,
                "applied_by": fb.applied_by,
            }
            for fb in feedback_logs
        ],
        "generated_at": generated_at,
        "markdown": markdown,
    }
    payload["report_digest"] = stable_digest({"version_id": ver.id, "readiness": readiness, "markdown": markdown})
    return payload
