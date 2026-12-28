"""One-click Project Pack Preflight (network reachability, auth secret slots, AI & browser)."""
from __future__ import annotations

from app.qa_agent.pack_loader import resolve_secret_value
import time
from typing import Any
from collections.abc import Callable

import httpx
from sqlalchemy.orm import Session

from app.qa_agent.schema import ProjectPackConfig
from app.services import ai_client


def _probe_url(url: str, *, client_factory: Callable[[int], httpx.Client]) -> dict[str, Any]:
    if not url:
        return {"ok": True, "skipped": True, "detail": "未配置地址"}
    t0 = time.perf_counter()
    try:
        with client_factory(8) as client:
            resp = client.get(url, follow_redirects=True)
        return {
            "ok": 200 <= resp.status_code < 400,
            "http_status": resp.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "url": url,
            "detail": f"HTTP {resp.status_code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "http_status": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "url": url,
            "detail": str(exc)[:240],
        }


def run_pack_preflight(
    db: Session,
    project_id: int,
    pack: ProjectPackConfig,
    *,
    environment: str = "test",
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """Read-only environment, auth-slot, AI provider, and browser preflight check."""
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    env_profile = pack.environments.get(environment)
    checks: list[dict[str, Any]] = []
    unblock: list[str] = []

    if env_profile is None:
        checks.append({"name": "environment", "ok": False, "severity": "BLOCKER", "detail": f"环境 {environment} 未定义"})
        unblock.append(f"在项目配置包 {pack.slug} 中补齐 {environment} 环境 URL")
    else:
        for label, url in (
            ("web_url", env_profile.web_url),
            ("api_url", env_profile.api_url),
            ("admin_url", env_profile.admin_url),
        ):
            if not url:
                continue
            res = _probe_url(url, client_factory=factory)
            checks.append({"name": f"reachability:{label}", "severity": "BLOCKER" if label != "admin_url" else "WARN", **res})
            if not res["ok"]:
                unblock.append(f"检查网络/VPN 连通性：{label} ({url}) 无法访问（{res['detail']}）")

    # Auth secret slot readiness (check presence ONLY — never echo secret values!)
    for name, profile in pack.auth_profiles.items():
        if not profile.secret_ref:
            checks.append({"name": f"auth:{name}", "ok": True, "severity": "INFO", "detail": "无需静态密钥（匿名/无登录）"})
            continue
        key = profile.secret_ref.replace("${SECRET:", "").rstrip("}").strip()
        present = bool(resolve_secret_value(key, ciphertexts=profile._encrypted_secrets))
        checks.append(
            {
                "name": f"auth:{name}",
                "ok": present,
                "severity": "WARN",
                "detail": f"凭据槽位 {key} 已注入" if present else f"环境变量 {key} 未注入（涉及该角色的套件会标记阻塞）",
            }
        )
        if not present:
            unblock.append(f"在运行环境注入 {key} 以启用 {name} 相关巡检")

    # AI provider readiness
    ai_cfg = ai_client.resolve_config(db, project_id)
    if ai_cfg is not None:
        checks.append(
            {
                "name": "ai_provider",
                "ok": True,
                "severity": "INFO",
                "detail": f"已配置 {getattr(ai_cfg, 'provider_type', 'llm')} / {getattr(ai_cfg, 'model', '')}",
            }
        )
    else:
        checks.append(
            {
                "name": "ai_provider",
                "ok": False,
                "severity": "WARN",
                "detail": "尚未配置 Gemini/LLM（L0 确定性巡检可正常运行；AI 编译/视觉诊断将使用离线规则回退）",
            }
        )
        unblock.append("在「项目配置包 → AI 模型」配置 Gemini Key 或本地代理网关，开启多模态读图诊断与 AI 编译")

    # Playwright availability
    try:
        import playwright  # noqa: F401

        checks.append({"name": "browser_engine", "ok": True, "severity": "INFO", "detail": "Playwright Chromium 驱动可用"})
    except ImportError:
        checks.append({"name": "browser_engine", "ok": False, "severity": "WARN", "detail": "未安装 Playwright"})
        unblock.append("执行 pip install playwright && python -m playwright install chromium")

    has_blocker = any((not c["ok"]) and c.get("severity") == "BLOCKER" for c in checks)
    has_warn = any((not c["ok"]) and c.get("severity") == "WARN" for c in checks)
    status = "BLOCKED" if has_blocker else ("DEGRADED" if has_warn else "READY")
    return {
        "pack_slug": pack.slug,
        "environment": environment,
        "status": status,
        "ok": not has_blocker,
        "checks": checks,
        "unblock_actions": unblock,
    }
