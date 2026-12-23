"""Post-Failure Autonomous Root-Cause Drilldown (Bounded 3-Step Read-Only Grey-Box Diagnostics).

Automatically triggered on any FAIL case to upgrade a bare `assertion_failed` into a structured,
redacted `RootCauseDefectCard` containing:
- Phenomenon
- Redacted evidence references
- Up to 3 bounded read-only diagnostic steps (config/rules snapshot, response headers, 422/5xx & WS frames)
- Precise root-cause classification & summary
- Actionable engineering fix suggestion
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.aiqe.services.evidence_redactor import redact_result
from app.qa_agent.pack_loader import stable_digest

MAX_DRILLDOWN_STEPS = 3

RootCauseCategory = Literal[
    "MISSING_OPTIMISTIC_LOCK",
    "RATE_LIMIT_MISCONFIGURED",
    "SECURITY_HEADER_OR_COOKIE_GAP",
    "VALIDATION_SCHEMA_OR_TRACE_LEAK",
    "WS_PROTOCOL_OR_RECONNECT_ERROR",
    "BACKEND_5XX_INTERNAL_ERROR",
    "AUTH_OR_PERMISSION_BOUNDARY",
    "CONFIG_RULE_MISMATCH",
    "UNKNOWN_ASSERTION_FAILURE",
]


class DiagnosticStepRecord(BaseModel):
    step_no: int = Field(ge=1, le=MAX_DRILLDOWN_STEPS)
    kind: Literal["config_snapshot", "header_inspection", "error_body_ws_analysis"]
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class RootCauseDefectCard(BaseModel):
    case_id: str
    title: str
    severity: Literal["P0", "P1", "P2"] = "P1"
    phenomenon: str
    root_cause_category: RootCauseCategory
    root_cause_summary: str
    fix_suggestion: str
    confidence: float = Field(ge=0.0, le=1.0)
    diagnostic_steps: list[DiagnosticStepRecord] = Field(default_factory=list)
    redacted_evidence_refs: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    card_proof: str = ""


_TRACE_LEAK_RE = re.compile(r"(traceback|sqlalchemy\.exc|nullpointerexception|file \"[^\"]+\.py\")", re.I)


def run_root_cause_drilldown(
    *,
    case_id: str,
    title: str,
    failure_reason: str,
    http_status: int = 0,
    response_headers: dict[str, str] | None = None,
    response_body: str = "",
    ws_frames: Sequence[dict[str, Any]] = (),
    config_snapshot_fetcher: Callable[[], dict[str, Any]] | None = None,
    evidence_refs: Sequence[str] = (),
    known_secrets: Sequence[str] = (),
) -> RootCauseDefectCard:
    """Run bounded (<= 3 steps) read-only grey-box diagnosis and produce a redacted RootCauseDefectCard."""
    steps: list[DiagnosticStepRecord] = []
    headers_low = {k.lower(): str(v) for k, v in (response_headers or {}).items()}
    config_snap: dict[str, Any] = {}

    # Step 1 (Read-Only): Pull related config / rule snapshot if fetcher provided
    if config_snapshot_fetcher is not None:
        try:
            raw_snap = config_snapshot_fetcher()
            config_snap = raw_snap if isinstance(raw_snap, dict) else {"value": raw_snap}
            steps.append(
                DiagnosticStepRecord(
                    step_no=1,
                    kind="config_snapshot",
                    summary=f"已拉取只读配置/规则快照（字段数={len(config_snap)}）",
                    evidence={"keys": sorted(config_snap.keys())[:20], "snapshot": config_snap},
                )
            )
        except Exception as exc:
            steps.append(
                DiagnosticStepRecord(
                    step_no=1,
                    kind="config_snapshot",
                    summary=f"只读配置快照拉取异常：{str(exc)[:120]}",
                    evidence={"error": str(exc)[:200]},
                )
            )

    # Step 2 (Read-Only): Inspect HTTP security, concurrency & rate-limit headers
    key_headers = {
        h: headers_low[h]
        for h in (
            "etag",
            "content-security-policy",
            "strict-transport-security",
            "retry-after",
            "cache-control",
            "x-request-id",
            "set-cookie",
        )
        if h in headers_low
    }
    missing_notable = [
        h
        for h in ("etag", "content-security-policy", "retry-after")
        if h not in headers_low
    ]
    steps.append(
        DiagnosticStepRecord(
            step_no=len(steps) + 1,
            kind="header_inspection",
            summary=f"HTTP {http_status or 'N/A'} 响应头检查：命中 {len(key_headers)} 项关键头",
            evidence={"present": key_headers, "missing_notable": missing_notable},
        )
    )

    # Step 3 (Read-Only): Analyze 422/5xx response body & WS error frames
    ws_errors = [
        f
        for f in ws_frames
        if isinstance(f, dict) and (f.get("error") or str(f.get("type", "")).lower() in ("error", "rate_limited", "close"))
    ]
    has_trace_leak = bool(_TRACE_LEAK_RE.search(response_body or ""))
    if len(steps) < MAX_DRILLDOWN_STEPS:
        steps.append(
            DiagnosticStepRecord(
                step_no=len(steps) + 1,
                kind="error_body_ws_analysis",
                summary=(
                    f"响应体与 WS 帧分析：trace_leak={has_trace_leak}, ws_error_frames={len(ws_errors)}"
                ),
                evidence={
                    "http_status": http_status,
                    "body_excerpt": (response_body or "")[:600],
                    "has_trace_leak": has_trace_leak,
                    "ws_error_frames": ws_errors[:5],
                },
            )
        )

    # Enforce strict <= 3 step ceiling
    steps = steps[:MAX_DRILLDOWN_STEPS]

    # Deterministic grey-box root-cause synthesis
    reason_low = (failure_reason or "").lower()
    category: RootCauseCategory = "UNKNOWN_ASSERTION_FAILURE"
    severity: Literal["P0", "P1", "P2"] = "P1"
    confidence = 0.72
    root_cause = f"断言失败：{failure_reason}"
    fix = "结合脱敏取证包与回放脚本定位业务状态分歧，补充对应边界校验。"

    if http_status == 429 or "429" in reason_low or "rate_limit" in reason_low or "限流" in reason_low:
        category = "RATE_LIMIT_MISCONFIGURED"
        confidence = 0.91
        retry_val = headers_low.get("retry-after", "缺失")
        root_cause = (
            f"触发限流边界异常（HTTP {http_status or 429}，Retry-After={retry_val}），"
            f"实际窗口阈值或响应头与预期配置不一致。"
        )
        fix = "检查网关/服务端限流窗口配置，确保 429 响应携带标准 Retry-After 与 X-Request-Id 头。"
    elif has_trace_leak or (http_status == 422 and ("traceback" in (response_body or "").lower() or "detail" in (response_body or "").lower())):
        category = "VALIDATION_SCHEMA_OR_TRACE_LEAK"
        severity = "P0" if has_trace_leak else "P1"
        confidence = 0.92
        root_cause = (
            "422/错误响应体暴露了内部堆栈或未对齐的字段校验契约。"
            if has_trace_leak
            else f"HTTP 422 请求校验拒绝，字段契约与前端/调用方不一致：{response_body[:160]}"
        )
        fix = "在全局异常处理器屏蔽内部 Traceback/文件路径，并统一 422 校验错误码与前端表单约束。"
    elif ws_errors:
        category = "WS_PROTOCOL_OR_RECONNECT_ERROR"
        confidence = 0.88
        root_cause = f"WebSocket 通道收到异常/限频错误帧（共 {len(ws_errors)} 条）：{str(ws_errors[0])[:160]}"
        fix = "检查 WS 心跳/重连退避策略及服务端错误码映射，确保断网恢复后消息序列幂等补齐。"
    elif http_status >= 500:
        category = "BACKEND_5XX_INTERNAL_ERROR"
        severity = "P0"
        confidence = 0.90
        req_id = headers_low.get("x-request-id", "N/A")
        root_cause = f"服务端返回 HTTP {http_status} 内部错误（Request-ID={req_id}）。"
        fix = "根据 Request-ID 检索服务端日志定位未捕获异常，补充降级保护与边界入参防呆。"
    elif "etag" in reason_low or "并发" in reason_low or "optimistic" in reason_low or ("etag" not in headers_low and "overwrite" in reason_low):
        category = "MISSING_OPTIMISTIC_LOCK"
        confidence = 0.89
        root_cause = "目标配置/编辑接口未返回 ETag 或 version 乐观锁字段，并发保存存在静默覆盖风险。"
        fix = "在资源 GET 响应增加 ETag/version 字段，并在 PUT/PATCH 时校验 If-Match，冲突时返回 409/412。"
    elif http_status in (401, 403) or "越权" in reason_low or "idor" in reason_low or "csrf" in reason_low:
        category = "AUTH_OR_PERMISSION_BOUNDARY"
        severity = "P0"
        confidence = 0.90
        root_cause = f"鉴权或越权访问控制不符合预期（HTTP {http_status or 'N/A'}）：{failure_reason}"
        fix = "复核路由鉴权依赖、资源归属 project_id/user_id 校验及 CSRF 防护中间件。"
    elif "csp" in reason_low or "hsts" in reason_low or "cookie" in reason_low:
        category = "SECURITY_HEADER_OR_COOKIE_GAP"
        confidence = 0.87
        root_cause = f"安全响应头或 Cookie 安全属性缺失（缺失项={missing_notable}）。"
        fix = "在反代/网关层统一注入 HSTS、CSP 响应头，并为会话 Cookie 强制设置 HttpOnly/SameSite/Secure。"
    elif config_snap:
        category = "CONFIG_RULE_MISMATCH"
        confidence = 0.84
        root_cause = f"运行表现与只读配置快照存在偏差（快照键={sorted(config_snap.keys())[:6]}）：{failure_reason}"
        fix = "对比环境配置快照与预期业务规则，核实配置热更新是否生效或存在缓存漂移。"

    redacted = redact_result(
        {
            "phenomenon": f"[{case_id}] {title} 失败：{failure_reason}",
            "root_cause_summary": root_cause,
            "fix_suggestion": fix,
            "diagnostic_steps": [s.model_dump(mode="json") for s in steps],
            "redacted_evidence_refs": list(evidence_refs),
        },
        known_secrets=known_secrets,
    )
    safe = dict(redacted.value)

    card = RootCauseDefectCard(
        case_id=case_id,
        title=title,
        severity=severity,
        phenomenon=str(safe["phenomenon"]),
        root_cause_category=category,
        root_cause_summary=str(safe["root_cause_summary"]),
        fix_suggestion=str(safe["fix_suggestion"]),
        confidence=confidence,
        diagnostic_steps=[DiagnosticStepRecord.model_validate(s) for s in safe["diagnostic_steps"]],
        redacted_evidence_refs=[str(r) for r in safe["redacted_evidence_refs"]],
    )
    proof = stable_digest(card.model_dump(mode="json", exclude={"card_proof"}))
    return card.model_copy(update={"card_proof": proof})
