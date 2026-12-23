"""Controlled Rate-Limit / Concurrency Probing & Dual-Side Attribution Engine.

Eliminates false positives where local machine saturation or proxy/VPN jitter gets misreported
as a backend bottleneck by collecting 3 simultaneous signal streams:
1. Target endpoint metrics: TTFB P50 / P95, status distribution, first-429 count & Retry-After.
2. Independent external reference probe: neutral egress health (latency & error rate).
3. Load-generator host resource guardrails: CPU % & available RAM MB (auto-cuts off probe if tripped).

Produces a deterministic, sealed verdict:
- `CLIENT_OR_PROXY_SATURATION`
- `RATE_LIMIT_MISSING_OR_CHANGED`
- `SERVER_BOTTLENECK`
- `HEALTHY_WITHIN_BUDGET`
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.pack_loader import stable_digest

AttributionVerdict = Literal[
    "SERVER_BOTTLENECK",
    "RATE_LIMIT_MISSING_OR_CHANGED",
    "CLIENT_OR_PROXY_SATURATION",
    "HEALTHY_WITHIN_BUDGET",
]


class TargetMetricsSnapshot(BaseModel):
    endpoint: str
    latencies_ms: list[float] = Field(default_factory=list)
    status_distribution: dict[str, int] = Field(default_factory=dict)
    first_429_at: int | None = None
    expected_429_window: int | None = None
    retry_after: str = ""
    request_id: str = ""


class ReferenceProbeSnapshot(BaseModel):
    probe_url: str = "neutral-reference"
    latencies_ms: list[float] = Field(default_factory=list)
    error_count: int = 0
    total_count: int = 0


class HostResourceSnapshot(BaseModel):
    cpu_percent: float = Field(ge=0.0, le=100.0)
    available_mem_mb: float = Field(ge=0.0)
    max_cpu_threshold: float = Field(default=85.0, ge=10.0, le=100.0)
    min_mem_threshold_mb: float = Field(default=256.0, ge=32.0)


class DualAttributionReport(BaseModel):
    verdict: AttributionVerdict
    target_p50_ms: float
    target_p95_ms: float
    target_error_rate: float
    reference_p95_ms: float
    reference_error_rate: float
    host_guard_tripped: bool
    host_guard_reasons: list[str] = Field(default_factory=list)
    rate_limit_observation: dict[str, Any] = Field(default_factory=dict)
    rationale: str
    recommendation: str
    attribution_proof: str = ""


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def evaluate_host_guardrail(host: HostResourceSnapshot) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if host.cpu_percent > host.max_cpu_threshold:
        reasons.append(f"HOST_CPU_SATURATED: {host.cpu_percent:.1f}% > {host.max_cpu_threshold:.1f}%")
    if host.available_mem_mb < host.min_mem_threshold_mb:
        reasons.append(
            f"HOST_MEMORY_LOW: {host.available_mem_mb:.0f}MB < {host.min_mem_threshold_mb:.0f}MB"
        )
    return bool(reasons), reasons


def attribute_load_or_ratelimit(
    *,
    target: TargetMetricsSnapshot,
    reference: ReferenceProbeSnapshot,
    host: HostResourceSnapshot,
    target_p95_budget_ms: float = 1500.0,
    reference_p95_healthy_ms: float = 800.0,
) -> DualAttributionReport:
    """Compute dual-side attribution across target, independent reference probe, and host guardrails."""
    t_p50 = _percentile(target.latencies_ms, 50)
    t_p95 = _percentile(target.latencies_ms, 95)
    r_p95 = _percentile(reference.latencies_ms, 95)

    total_target = sum(int(v) for v in target.status_distribution.values())
    server_5xx_or_0 = sum(
        int(v)
        for code, v in target.status_distribution.items()
        if str(code).startswith("5") or str(code) == "0"
    )
    t_err_rate = round(server_5xx_or_0 / total_target, 4) if total_target > 0 else 0.0
    r_err_rate = round(reference.error_count / reference.total_count, 4) if reference.total_count > 0 else 0.0

    host_tripped, host_reasons = evaluate_host_guardrail(host)
    ref_degraded = r_err_rate >= 0.10 or (reference.latencies_ms and r_p95 > reference_p95_healthy_ms)

    rl_obs = {
        "first_429_at": target.first_429_at,
        "expected_429_window": target.expected_429_window,
        "retry_after": target.retry_after,
        "request_id": target.request_id,
    }

    # Priority 1: Local host saturation or proxy/network egress degradation -> DO NOT blame server!
    if host_tripped or ref_degraded:
        verdict: AttributionVerdict = "CLIENT_OR_PROXY_SATURATION"
        causes = list(host_reasons)
        if ref_degraded:
            causes.append(f"EXTERNAL_REF_DEGRADED: ref_p95={r_p95}ms, ref_err={r_err_rate:.1%}")
        rationale = "压测侧或网络出口存在饱和/抖动（" + "; ".join(causes) + "），禁止将本次延迟误报为服务端瓶颈。"
        recommendation = "请降低单机并发度、关闭本地代理或更换压测宿主节点后重新采集。"
    else:
        # Priority 2: Expected rate-limit window missing or drifted > 30%
        rate_limit_anomaly = False
        if target.expected_429_window is not None:
            if target.first_429_at is None:
                rate_limit_anomaly = True
            else:
                drift = abs(target.first_429_at - target.expected_429_window) / max(1, target.expected_429_window)
                if drift > 0.30 or not target.retry_after:
                    rate_limit_anomaly = True

        if rate_limit_anomaly:
            verdict = "RATE_LIMIT_MISSING_OR_CHANGED"
            rationale = (
                f"限流策略偏离预期：预期窗口 {target.expected_429_window}，"
                f"实测首次 429={target.first_429_at}，Retry-After={target.retry_after or '缺失'}。"
            )
            recommendation = "核对网关/接口限流配置及 Redis 计数窗口，确保 429 返回完整 Retry-After 响应头。"
        elif t_err_rate >= 0.05 or t_p95 > target_p95_budget_ms:
            verdict = "SERVER_BOTTLENECK"
            rationale = (
                f"独立对照探针健康（ref_p95={r_p95}ms, err={r_err_rate:.1%}）且压测宿主资源充裕，"
                f"目标接口出现服务端瓶颈（target_p95={t_p95}ms, 5xx/timeout={t_err_rate:.1%}）。"
            )
            recommendation = "排查目标接口慢 SQL、下游依赖超时与连接池争用。"
        else:
            verdict = "HEALTHY_WITHIN_BUDGET"
            rationale = (
                f"双侧探针均健康：target_p50={t_p50}ms, target_p95={t_p95}ms, "
                f"ref_p95={r_p95}ms，未触发宿主保护停机。"
            )
            recommendation = "当前接口延迟与限流表现符合预期预算。"

    report = DualAttributionReport(
        verdict=verdict,
        target_p50_ms=t_p50,
        target_p95_ms=t_p95,
        target_error_rate=t_err_rate,
        reference_p95_ms=r_p95,
        reference_error_rate=r_err_rate,
        host_guard_tripped=host_tripped,
        host_guard_reasons=host_reasons,
        rate_limit_observation=rl_obs,
        rationale=rationale,
        recommendation=recommendation,
    )
    proof = stable_digest(report.model_dump(mode="json", exclude={"attribution_proof"}))
    return report.model_copy(update={"attribution_proof": proof})
