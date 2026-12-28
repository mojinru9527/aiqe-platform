"""Small, target-bound transport checks. Their results never teach a business rule."""

from __future__ import annotations

import re
import time

import httpx

from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.schema import ProjectPackConfig


def _plan(text: str) -> tuple[set[str], bool]:
    needs: set[str] = set()
    if re.search(r"首页|主页|网站|网页|页面|站点|(?<![a-z])(?:pc|web|home(?:page)?)(?![a-z])", text, re.I):
        needs.add("web_url")
    if re.search(r"接口|(?<![a-z])api(?![a-z])", text, re.I):
        needs.add("api_url")
    explicit = re.search(
        r"可用|连通|可达|通不通|能否打开|能打开|探活|状态码|reachability|connectivity|ping", text, re.I
    )
    baseline = re.search(r"基线|安全|巡检|响应头|冒烟|header|hsts|nosniff|security|smoke", text, re.I)
    return needs, bool(baseline or not explicit)


def probe(pack: ProjectPackConfig, environment: str, instruction: str, factory, emit, no_model: bool) -> dict:
    start = time.perf_counter()
    env = pack.environments.get(environment)
    required, baseline = _plan(instruction)
    targets = {name: getattr(env, name, None) for name in ("web_url", "api_url")}
    requested = required or {name for name, url in targets.items() if url}
    blocked = []
    notes = []
    assertions: list[dict] = []
    status = 0
    if not requested or not env or env.is_production:
        blocked.append("没有已授权的测试入口")
    elif re.search(r"泄露|敏感|耗时|速度", instruction):
        blocked.append("请明确需要检查的字段、泄露模式或性能阈值")
    else:
        guard = build_guard_from_pack(pack, environment)
        for label in sorted(requested):
            url = targets[label]
            if not url or not guard.check_url(url)[0]:
                blocked.append(f"{label} 缺少已授权入口")
                continue
            try:
                before = time.perf_counter()
                with factory(8) if factory else httpx.Client(timeout=8, trust_env=False) as client:
                    response = client.get(url, follow_redirects=False)
                elapsed = int((time.perf_counter() - before) * 1000)
                status = response.status_code
                emit("network_captured", {"method": "GET", "status": status, "url": url, "duration_ms": elapsed})
                assertions.append(
                    {
                        "label": f"[{label}] 可达性 {url}",
                        "expected": "HTTP 2xx",
                        "actual": f"HTTP {status} ({elapsed}ms)",
                        "passed": response.is_success,
                    }
                )
                notes.append(f"{label} HTTP {status}（{elapsed}ms）")
                if baseline:
                    for name, expected in (
                        ("X-Content-Type-Options", "nosniff"),
                        ("Strict-Transport-Security", "present"),
                    ):
                        if name == "Strict-Transport-Security" and not url.lower().startswith("https://"):
                            continue
                        value = response.headers.get(name, "")
                        ok = bool(value.strip()) if expected == "present" else value.lower().strip() == expected
                        assertions.append(
                            {
                                "label": f"[{label}] 安全头 {name}",
                                "expected": expected,
                                "actual": value[:128] or "缺失",
                                "passed": ok,
                            }
                        )
                    leaked = any(
                        word in response.text for word in ("Traceback (most recent call last)", "SQLAlchemyError")
                    )
                    assertions.append(
                        {
                            "label": f"[{label}] Python 和 SQLAlchemy 错误标记",
                            "expected": "无",
                            "actual": "发现错误标记" if leaked else "无",
                            "passed": not leaked,
                        }
                    )
            except httpx.HTTPError as exc:
                blocked.append(f"{label} 连接失败（{type(exc).__name__}）")
    failed = [a["label"] for a in assertions if not a["passed"]]
    outcome = "FAIL" if failed else "BLOCKED" if blocked or not assertions else "PASS"
    detail = "；".join([*notes, *blocked, *("未通过 " + item for item in failed)])
    label_text = "入口和安全头基线" if baseline else "入口可达性"
    message = ("当前项目尚未配置 AI 模型。" if no_model else "") + f"检查范围为{label_text}。{detail}"
    return {
        "outcome": outcome,
        "reason": message,
        "http_status": status,
        "assertions": assertions,
        "teardown_verified": True,
        "duration_ms": int((time.perf_counter() - start) * 1000),
        "summary": {"mode": "deterministic_baseline", "notes": notes, "failed_assertions": len(failed)},
        "cases": [],
        "artifacts": [],
        "react_trace": [],
        "screenshot_path": "",
        "evidence_refs": [],
    }
