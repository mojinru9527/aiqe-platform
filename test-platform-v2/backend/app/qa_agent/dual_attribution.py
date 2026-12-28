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

import logging

import math
import os
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS, SandboxHttpGuard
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


def sample_host_resources(
    *,
    max_cpu_threshold: float = 85.0,
    min_mem_threshold_mb: float = 256.0,
) -> HostResourceSnapshot:
    """Sample local load-generator CPU % and available RAM MB (psutil if available, else OS fallback)."""
    cpu_pct = 0.0
    avail_mb = 2048.0
    try:
        import psutil  # type: ignore[import-not-found]

        cpu_pct = float(psutil.cpu_percent(interval=0.05))
        avail_mb = float(psutil.virtual_memory().available) / (1024 * 1024)
    except Exception:
        try:
            if os.name == "nt":
                import ctypes

                class _MemStatus(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                st = _MemStatus()
                st.dwLength = ctypes.sizeof(_MemStatus)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                    avail_mb = float(st.ullAvailPhys) / (1024 * 1024)
            elif os.path.exists("/proc/meminfo"):
                with open("/proc/meminfo", encoding="utf-8") as fh:
                    for line in fh:
                        if line.startswith("MemAvailable:"):
                            avail_mb = float(line.split()[1]) / 1024.0
                            break
                if hasattr(os, "getloadavg"):
                    load1 = os.getloadavg()[0]
                    cpus = max(1, os.cpu_count() or 1)
                    cpu_pct = min(100.0, round((load1 / cpus) * 100.0, 2))
        except Exception as exc:
            logging.getLogger(__name__).debug("Host metrics incomplete: %s", type(exc).__name__)
    return HostResourceSnapshot(
        cpu_percent=max(0.0, min(100.0, round(cpu_pct, 2))),
        available_mem_mb=max(0.0, round(avail_mb, 1)),
        max_cpu_threshold=max_cpu_threshold,
        min_mem_threshold_mb=min_mem_threshold_mb,
    )


def run_live_dual_attribution_probe(
    *,
    target_url: str,
    reference_url: str = "",
    method: Literal["GET", "HEAD"] = "GET",
    headers: dict[str, str] | None = None,
    ramp_steps: Sequence[int] = (1, 2, 4),
    max_total_requests: int = 12,
    expected_429_window: int | None = None,
    target_p95_budget_ms: float = 1500.0,
    reference_p95_healthy_ms: float = 800.0,
    max_cpu_threshold: float = 85.0,
    min_mem_threshold_mb: float = 256.0,
    guard: SandboxHttpGuard | None = None,
    client_factory: Callable[[int], httpx.Client] | None = None,
    host_sampler: Callable[[], HostResourceSnapshot] | None = None,
) -> dict[str, Any]:
    """Execute a bounded graduated read-only HTTP probe with immediate stop-on-429 & host cutoff."""
    url = (target_url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("target_url must be a valid http/https URL")
    lowered = url.lower()
    for denied in PERMANENT_DENIED_PATHS:
        if denied in lowered:
            raise PermissionError(f"DENIED_PATH_BLOCKED: live probe refuses sensitive path '{denied}'")
    if guard is not None:
        guard.assert_allowed(url)

    sampler = host_sampler or (
        lambda: sample_host_resources(
            max_cpu_threshold=max_cpu_threshold,
            min_mem_threshold_mb=min_mem_threshold_mb,
        )
    )
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    req_headers = dict(headers or {})
    bounded_max = max(1, min(int(max_total_requests), 30))

    target_latencies: list[float] = []
    status_dist: dict[str, int] = {}
    first_429_at: int | None = None
    retry_after = ""
    request_id = ""
    stopped_early_reason = ""
    executed_requests = 0

    host_snap = sampler()
    tripped, _ = evaluate_host_guardrail(host_snap)
    if tripped:
        stopped_early_reason = "host_guardrail_tripped_before_probe"

    def _probe_one(u: str, hdrs: dict[str, str]) -> tuple[int, float, dict[str, str]]:
        t0 = time.perf_counter()
        try:
            with factory(8) as client:
                resp = client.request(method, u, headers=hdrs, follow_redirects=True)
            ms = round((time.perf_counter() - t0) * 1000, 2)
            return resp.status_code, ms, {k.lower(): v for k, v in resp.headers.items()}
        except Exception:
            ms = round((time.perf_counter() - t0) * 1000, 2)
            return 0, ms, {}

    if not stopped_early_reason:
        for batch_size in ramp_steps:
            remaining = bounded_max - executed_requests
            if remaining <= 0:
                break
            count = max(1, min(int(batch_size), remaining, 8))
            with ThreadPoolExecutor(max_workers=count) as pool:
                futs = [pool.submit(_probe_one, url, req_headers) for _ in range(count)]
                for fut in futs:
                    code, ms, resp_hdrs = fut.result()
                    executed_requests += 1
                    target_latencies.append(ms)
                    key = str(code)
                    status_dist[key] = status_dist.get(key, 0) + 1
                    if not request_id:
                        request_id = resp_hdrs.get("x-request-id") or resp_hdrs.get("x-trace-id") or ""
                    if code == 429 and first_429_at is None:
                        first_429_at = executed_requests
                        retry_after = resp_hdrs.get("retry-after", "")
            if first_429_at is not None:
                stopped_early_reason = "first_429_detected"
                break
            host_snap = sampler()
            tripped, _ = evaluate_host_guardrail(host_snap)
            if tripped:
                stopped_early_reason = "host_guardrail_tripped_mid_ramp"
                break

    ref_latencies: list[float] = []
    ref_errors = 0
    ref_total = 0
    ref_u = (reference_url or "").strip()
    if ref_u and ref_u.startswith(("http://", "https://")):
        for _ in range(2):
            code, ms, _ = _probe_one(ref_u, {})
            ref_total += 1
            ref_latencies.append(ms)
            if code == 0 or code >= 500:
                ref_errors += 1

    target_snap = TargetMetricsSnapshot(
        endpoint=url,
        latencies_ms=target_latencies,
        status_distribution=status_dist,
        first_429_at=first_429_at,
        expected_429_window=expected_429_window,
        retry_after=retry_after,
        request_id=request_id,
    )
    ref_snap = ReferenceProbeSnapshot(
        probe_url=ref_u or "neutral-reference",
        latencies_ms=ref_latencies,
        error_count=ref_errors,
        total_count=ref_total,
    )
    report = attribute_load_or_ratelimit(
        target=target_snap,
        reference=ref_snap,
        host=host_snap,
        target_p95_budget_ms=target_p95_budget_ms,
        reference_p95_healthy_ms=reference_p95_healthy_ms,
    )
    return {
        "report": report.model_dump(mode="json"),
        "probe_meta": {
            "executed_requests": executed_requests,
            "stopped_early_reason": stopped_early_reason,
            "target_snapshot": target_snap.model_dump(mode="json"),
            "reference_snapshot": ref_snap.model_dump(mode="json"),
            "host_snapshot": host_snap.model_dump(mode="json"),
        },
    }
