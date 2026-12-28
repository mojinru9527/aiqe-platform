"""Multi-Role Cross-System Data Reconciliation Engine (M3).

Deterministically compares read-only responses across multiple systems/roles configured in
any Project Pack (e.g. `web`, `api`, `admin`, and custom `environments.<env>.extra_urls`),
enforcing origin whitelists, denied-path redlines, account lease safety, and secret redaction.
"""

from __future__ import annotations

import logging

import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.aiqe.services.evidence_redactor import redact
from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS, SandboxHttpGuard
from app.qa_agent.engine.evidence_policy import api_target, response_rejected
from app.qa_agent.pack_loader import json_path_get, stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.runner import ArtifactRecorder, DeclarativeScenarioRunner
from app.qa_agent.schema import CrossSystemCheckSpec, ProjectPackConfig, SuiteSpec

EventCallback = Callable[[str, dict[str, Any]], None]

_NOTABLE_HEADERS = ("etag", "x-cache", "age", "cache-control", "content-type")


def resolve_system_base_url(pack: ProjectPackConfig, environment: str, system_key: str) -> str:
    """Resolve `web`, `api`, `admin`, or any custom `extra_urls[system_key]` for an environment."""
    env = pack.environments.get(environment)
    if env is None:
        return ""
    key = (system_key or "").strip().lower()
    if key == "web":
        return (env.web_url or env.api_url or "").strip().rstrip("/")
    if key == "api":
        return (env.api_url or env.web_url or "").strip().rstrip("/")
    if key == "admin":
        return (env.admin_url or "").strip().rstrip("/")
    for ek, ev in (env.extra_urls or {}).items():
        if ek.lower() == key and ev:
            return str(ev).strip().rstrip("/")
    return ""


def _build_guard(pack: ProjectPackConfig, environment: str) -> SandboxHttpGuard:
    env = pack.environments.get(environment)
    origins: list[str] = []
    for raw in pack.target_boundary.allowed_origins or []:
        norm = normalize_origin(raw)
        if norm:
            origins.append(norm)
    if env is not None:
        for candidate in (env.web_url, env.api_url, env.admin_url, *(env.extra_urls or {}).values()):
            norm = normalize_origin(str(candidate or ""))
            if norm and norm not in origins:
                origins.append(norm)
    denied = sorted(set([*PERMANENT_DENIED_PATHS, *(pack.target_boundary.denied_paths or [])]))
    return SandboxHttpGuard(allowed_origins=origins, denied_paths=denied, allow_private_cidrs=pack.target_boundary.allow_private_cidrs)


def _emit(on_event: EventCallback | None, event_type: str, payload: dict[str, Any]) -> None:
    if on_event is not None:
        try:
            on_event(event_type, payload)
        except Exception as exc:
            logging.getLogger(__name__).debug("Reconciliation event not delivered: %s", type(exc).__name__)


def run_cross_system_reconciliation(
    db: Session | None,
    project_id: int,
    pack: ProjectPackConfig,
    *,
    run_id: str,
    environment: str = "test",
    spec: CrossSystemCheckSpec,
    http_client_factory: Callable[[int], httpx.Client] | None = None,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """Execute read-only queries across multiple systems/roles and emit deterministic diff."""
    from app.qa_agent import service as qa_service

    t_start = time.perf_counter()
    guard = _build_guard(pack, environment)
    env_cfg = pack.environments.get(environment)
    env_vars = env_cfg.model_dump() if env_cfg is not None else {}
    auth_runner = DeclarativeScenarioRunner(http_client_factory=http_client_factory)
    client_factory = http_client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False, verify=True))
    secrets: list[str] = []
    auth_sessions: dict[str, dict[str, Any]] = {}
    recorder = ArtifactRecorder(f"{run_id}-xcheck"[:64], secrets=secrets)

    rows: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    any_blocked = False
    any_http_error = False
    seen_sources: set[str] = set()
    teardown_ok = True

    for idx, src in enumerate(spec.sources, start=1):
        label = src.label or src.system_key
        base = resolve_system_base_url(pack, environment, src.system_key)
        if not base:
            any_blocked = True
            rows.append(
                {
                    "system_key": src.system_key,
                    "label": label,
                    "role": src.role or "anonymous",
                    "url": "",
                    "status": "BLOCKED",
                    "http_status": 0,
                    "extracted": None,
                    "expected": src.expected_value,
                    "headers": {},
                    "conflict": False,
                    "error": f"SYSTEM_URL_NOT_CONFIGURED:{src.system_key}",
                }
            )
            continue

        target_url = api_target(base, src.path)
        ok_url, guard_reason = guard.check_url(target_url)
        canonical = httpx.URL(target_url).copy_with(fragment=None)
        key = stable_digest([src.method, str(canonical.copy_with(query=None)),
                             sorted(canonical.params.merge(src.params).multi_items()), src.json_body, src.role or "anonymous"])
        if key in seen_sources:
            ok_url, guard_reason = False, "DUPLICATE_SOURCE: 相同的读取不能作为独立证据"
        seen_sources.add(key)
        if not ok_url:
            any_blocked = True
            rows.append(
                {
                    "system_key": src.system_key,
                    "label": label,
                    "role": src.role or "anonymous",
                    "url": target_url,
                    "status": "BLOCKED",
                    "http_status": 0,
                    "extracted": None,
                    "expected": src.expected_value,
                    "headers": {},
                    "conflict": False,
                    "error": guard_reason or "DENIED_PATH_BLOCKED",
                }
            )
            _emit(
                on_event,
                "network_captured",
                {
                    "run_id": run_id,
                    "method": src.method,
                    "url": target_url,
                    "status": "BLOCKED",
                    "role": src.role or "anonymous",
                    "duration_ms": 0,
                },
            )
            continue

        leases: list[dict[str, Any]] = []
        extra_headers: dict[str, str] = {}
        try:
            if src.role and src.role in pack.auth_profiles:
                if db is not None:
                    tmp_suite = SuiteSpec.model_validate(
                        {
                            "suite_id": f"xcheck-{spec.check_id}-{idx}",
                            "name": spec.title,
                            "environment": environment,
                            "steps": [
                                {
                                    "id": "S1",
                                    "title": label,
                                    "kind": "http",
                                    "auth_profile": src.role,
                                    "url": target_url,
                                    "method": src.method,
                                }
                            ],
                        }
                    )
                    leases = qa_service._acquire_suite_account_leases(
                        db,
                        project_id=project_id,
                        pack_slug=pack.slug,
                        suite=tmp_suite,
                        run_id=f"{run_id}-xc-{idx}"[:64],
                        pack=pack,
                    )
                extra_headers = auth_runner._ensure_auth(
                    pack,
                    src.role,
                    project_id=project_id,
                    env_vars=env_vars,
                    runtime_vars={},
                    secrets=secrets,
                    recorder=recorder,
                    auth_sessions=auth_sessions,
                )

            req_headers = {**pack.target_boundary.default_headers, **extra_headers}
            t0 = time.perf_counter()
            with client_factory(10) as client:
                resp = client.request(
                    src.method,
                    target_url,
                    params=src.params or None,
                    json=src.json_body,
                    headers=req_headers,
                    follow_redirects=False,
                )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            hdrs = {k.lower(): v for k, v in resp.headers.items() if k.lower() in _NOTABLE_HEADERS}
            _emit(
                on_event,
                "network_captured",
                {
                    "run_id": run_id,
                    "method": src.method,
                    "url": target_url,
                    "status": resp.status_code,
                    "role": src.role or "anonymous",
                    "duration_ms": latency_ms,
                },
            )
            if not resp.is_success:
                any_http_error = True
                rows.append(
                    {
                        "system_key": src.system_key,
                        "label": label,
                        "role": src.role or "anonymous",
                        "url": target_url,
                        "status": "FAIL",
                        "http_status": resp.status_code,
                        "extracted": None,
                        "expected": src.expected_value,
                        "headers": hdrs,
                        "duration_ms": latency_ms,
                        "conflict": True,
                        "error": f"HTTP_{resp.status_code}",
                    }
                )
                continue

            body_json: Any = None
            try:
                body_json = redact(resp.json(), known_secrets=secrets)
            except Exception:
                body_json = resp.text[:400]
            extracted = json_path_get(body_json, src.extract_path) if src.extract_path else body_json
            if response_rejected(body_json) or extracted is None or len(resp.content) > 4 * 1024 * 1024:
                any_blocked = True
                rows.append({"system_key": src.system_key, "label": label, "status": "BLOCKED", "url": target_url,
                             "role": src.role or "anonymous", "http_status": resp.status_code, "extracted": None,
                             "expected": src.expected_value, "headers": hdrs, "conflict": False,
                             "duration_ms": latency_ms, "error": "MISSING_OR_INVALID_EVIDENCE"})
                continue
            rows.append(
                {
                    "system_key": src.system_key,
                    "label": label,
                    "role": src.role or "anonymous",
                    "url": target_url,
                    "status": "OK",
                    "http_status": resp.status_code,
                    "extracted": extracted,
                    "expected": src.expected_value,
                    "headers": hdrs,
                    "duration_ms": latency_ms,
                    "conflict": False,
                    "error": "",
                }
            )
        except Exception as exc:
            any_http_error = True
            rows.append(
                {
                    "system_key": src.system_key,
                    "label": label,
                    "role": src.role or "anonymous",
                    "url": target_url,
                    "status": "FAIL",
                    "http_status": 0,
                    "extracted": None,
                    "expected": src.expected_value,
                    "headers": {},
                    "conflict": True,
                    "error": f"{type(exc).__name__}:{str(exc)[:140]}",
                }
            )
        finally:
            cleanup: list[dict[str, Any]] = []
            if auth_sessions:
                try:
                    cleanup = auth_runner._cleanup_auth_sessions(
                        pack, auth_sessions, env_vars, {}, secrets, recorder
                    )
                    auth_sessions.clear()
                    if any(c.get("logout_verified") is False for c in cleanup):
                        teardown_ok = False
                except Exception:
                    teardown_ok = False
                    cleanup = []
            if db is not None and leases:
                try:
                    released = qa_service._release_suite_account_leases(
                        db,
                        leases=leases,
                        run_id=f"{run_id}-xc-{idx}"[:64],
                        auth_cleanup=cleanup,
                    )
                    db.commit()
                    if len(released) != len(leases) or any(slot.get("status") != "FREE" for slot in released):
                        teardown_ok = False
                except Exception:
                    db.rollback()
                    teardown_ok = False

    # Deterministic comparison (fail-closed on insufficient sources!)
    ok_rows = [r for r in rows if r["status"] == "OK"]
    insufficient_sources = len(ok_rows) < len(spec.sources)
    if spec.compare_mode == "match_expected":
        if not ok_rows or not any(r["expected"] is not None for r in ok_rows):
            insufficient_sources = True
        for r in ok_rows:
            if r["expected"] is not None and (type(r["extracted"]) is not type(r["expected"]) or r["extracted"] != r["expected"]):
                r["conflict"] = True
                r["status"] = "CONFLICT"
                conflicts.append(
                    {
                        "system_key": r["system_key"],
                        "label": r["label"],
                        "expected": r["expected"],
                        "actual": r["extracted"],
                        "headers": r["headers"],
                    }
                )
    else:
        if len(ok_rows) < 2:
            insufficient_sources = True
        else:
            baseline = ok_rows[0]["extracted"]
            for r in ok_rows[1:]:
                if type(r["extracted"]) is not type(baseline) or r["extracted"] != baseline:
                    r["conflict"] = True
                    r["status"] = "CONFLICT"
                    conflicts.append(
                        {
                            "system_key": r["system_key"],
                            "label": r["label"],
                            "expected": baseline,
                            "actual": r["extracted"],
                            "headers": r["headers"],
                        }
                    )

    if any_blocked and not conflicts and not any_http_error:
        outcome = "BLOCKED"
    elif conflicts or any_http_error:
        outcome = "FAIL"
    elif any_blocked or insufficient_sources or not teardown_ok:
        outcome = "BLOCKED"
    else:
        outcome = "PASS"

    reason = (
        f"检测到 {len(conflicts)} 项跨系统不一致"
        if conflicts
        else (
            "跨系统对账有效数据源不足（至少需要 2 个可达系统或明确预期值）"
            if (insufficient_sources and not any_blocked and not any_http_error)
            else ("存在被红线拦截或未配置的系统源" if outcome == "BLOCKED" else ("存在接口错误" if any_http_error else "全部系统状态一致"))
        )
    )
    if not teardown_ok:
        reason += "；账号清理或租约释放未验证"
    duration_ms = int((time.perf_counter() - t_start) * 1000)

    payload: dict[str, Any] = {
        "check_id": spec.check_id,
        "title": spec.title,
        "compare_mode": spec.compare_mode,
        "outcome": outcome,
        "reason": reason,
        "rows": rows,
        "conflicts": conflicts,
        "duration_ms": duration_ms,
        "teardown_verified": teardown_ok,
    }
    payload["reconciliation_proof"] = stable_digest(payload)

    _emit(
        on_event,
        "frame_updated",
        {
            "kind": "cross_system_reconciliation",
            "check_id": spec.check_id,
            "title": spec.title,
            "outcome": outcome,
            "reason": reason,
            "rows": rows,
            "conflicts": conflicts,
        },
    )
    return payload
