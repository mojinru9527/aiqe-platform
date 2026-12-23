"""Evidence-only checks. Never evaluate model-authored expressions as code."""

from __future__ import annotations

import re
from typing import Any

from app.models.qa_agent import QaAgentRun

Check = dict[str, Any]


def aggregate(states: list[str]) -> str:
    if not states:
        return "BLOCKED"
    if "FAIL" in states:
        return "FAIL"
    if any(state not in {"PASS", "NOT_RUN"} for state in states):
        return "BLOCKED"
    return "NOT_RUN" if "NOT_RUN" in states else "PASS"


def _count(obs: dict, key: str, count_key: str) -> int | None:
    values = obs.get(key)
    return len(values) if isinstance(values, list) else obs.get(count_key)


def metrics(obs: dict) -> dict[str, Any]:
    layout = obs.get("mobile_checks") or {}
    if not isinstance(layout, dict):
        layout = {}
    return {
        "http_status": obs.get("http_status") if obs.get("http_observed", True) else None,
        "console_errors": _count(obs, "console_errors", "console_error_count")
        if obs.get("console_observed", True)
        else None,
        "failed_requests": _count(obs, "failed_requests", "failed_request_count")
        if obs.get("network_observed", True)
        else None,
        "undefined_iframes": _count(obs, "undefined_iframes", "undefined_iframe_count"),
        "horizontal_overflow": layout.get("horizontal_overflow"),
        "broken_images": layout.get("broken_image_count"),
        "video_errors": layout.get("video_error_count"),
        "viewport_cover": layout.get("viewport_cover"),
        "nav_visible": layout.get("nav_visible"),
        "missing_stylesheets": layout.get("missing_stylesheets"),
    }


def _client_matches(client: str, obs: dict) -> bool:
    info = obs.get("client_evidence") or {}
    if not isinstance(info, dict):
        return False
    if client == "desktop_chromium":
        return not info.get("real_device") and info.get("client_kind", client) == client
    return info.get("real_device") is True and client in {info.get("client_kind"), info.get("device_id")}


def check(name: str, actual: Any, expected: Any) -> Check:
    valid = type(actual) is type(expected) and (type(actual) is not int or actual >= 0)
    state = ("PASS" if actual == expected else "FAIL") if valid else "BLOCKED"
    return {"check": name, "expected": expected, "actual": actual if valid else None, "status": state}


_ALIASES = {
    "no_console_errors": "console_errors==0",
    "no_pageerror": "console_errors==0",
    "no_http_errors": "failed_requests==0",
    "http200": "http_status==200",
}


def supported_checks(checks: Any) -> bool:
    if not isinstance(checks, list) or not checks:
        return False
    has_layout = False
    for raw in checks:
        expr = re.sub(r"\s+", "", str(raw).lower())
        expr = _ALIASES.get(expr, expr)
        if re.fullmatch(r"(?:horizontal_overflow|viewport_cover|nav_visible)==(?:true|false)|(?:broken_images|video_errors|missing_stylesheets|undefined_iframes)==\d+",expr):
            has_layout = True
        elif not re.fullmatch(r"(?:http_status|console_errors|failed_requests)==\d+|status_not_5xx",expr):
            return False
    return has_layout


def compare(oracle: dict, observations: list[dict], assertions: list[dict], *, suite: str = "") -> list[Check]:
    """Use only measured numbers/flags and exact, successful runner assertions."""
    checks = oracle.get("checks") or oracle.get("assertions") or []
    if not isinstance(checks, list):
        checks = [checks]
    results: list[Check] = []
    only_health = True
    for raw in checks:
        name = str(raw).strip()
        normalized = re.sub(r"\s+", "", name.lower())
        expr = _ALIASES.get(normalized, normalized)
        if not re.fullmatch(r"(?:http_status|failed_requests|console_errors)==\d+|status_not_5xx",expr):
            only_health = False
        match = re.fullmatch(r"([a-z_]+)==(true|false|\d{1,5})", expr)
        if match:
            key, literal = match.groups()
            expected = int(literal) if literal.isdigit() else literal == "true"
            values = [row[key] for row in observations if key in row]
            results.extend(
                check(name, value or None if key == "http_status" else value, expected) for value in values or [None]
            )
        elif expr == "status_not_5xx":
            statuses = [row.get("http_status") for row in observations]
            for status in statuses or [None]:
                ok = status < 500 if type(status) is int and status >= 100 else None
                results.append(check(name, ok, True))
        elif expr == "smoke_core_pass" and suite == "smoke-core" and assertions:
            results.append(check(name, all(a.get("status") == "PASS" for a in assertions), True))
        else:
            matched = [a for a in assertions if name and a.get("kind") == name]
            for result in matched or [{}]:
                results.append(check(name, result.get("status"), "PASS"))
    if checks and only_health:
        results.append(check("仅验证了连通性，缺少业务断言", None, True))
    return results


def probe_result(client: str, obs: dict, oracle: dict) -> dict:
    facts = metrics(obs)
    status = facts["http_status"]
    checks = [
        check("目标设备", _client_matches(client, obs) or None, True),
        check("HTTP 200", status or None, 200),
        check("请求失败数", facts["failed_requests"], 0),
        check("控制台错误数", facts["console_errors"], 0),
    ]
    layout = obs.get("mobile_checks") or {}
    if "missing_stylesheets" in layout:
        checks.append(check("样式表缺失", facts["missing_stylesheets"], 0))
    if "pending_visible_images" in layout:
        pending = layout["pending_visible_images"]
        checks.append(check("可见图片待加载数", 0 if pending == 0 else None, 0))
    checks.extend(compare(oracle, [facts], []))
    if not oracle.get("checks") and not oracle.get("assertions"):
        checks.append(check("缺少可执行的业务断言", None, True))
    return {"client": client, "outcome": aggregate([a["status"] for a in checks]), "assertions": checks}


def run_result(run: QaAgentRun | None, client: str, oracle: dict) -> dict:
    if run is None:
        return {"outcome": "BLOCKED", "reason": "缺少本项目运行记录"}
    if run.status in {"RUNNING", "PENDING", "QUEUED"}:
        return {"outcome": "NOT_RUN", "reason": "等待运行完成"}
    if run.outcome == "FAIL" or run.failed_cases:
        return {"outcome": "FAIL", "reason": "执行失败"}
    if (
        run.status != "COMPLETED"
        or run.outcome != "PASS"
        or run.blocked_cases
        or not run.total_cases
        or run.total_cases != run.passed_cases
        or (run.summary_json or {}).get("evidence_mode") == "replay"
    ):
        return {"outcome": "BLOCKED", "reason": "没有完整的实测通过记录"}
    observations: list[dict] = []
    assertions: list[dict] = []
    device_seen = False
    api_seen = False
    if len(run.cases_json or []) != run.total_cases:
        return {"outcome": "BLOCKED", "reason": "运行明细不完整"}
    for case in run.cases_json or []:
        if not isinstance(case, dict) or case.get("outcome") != "PASS":
            return {"outcome": "BLOCKED", "reason": "运行明细与汇总结论冲突"}
        detail = case.get("detail") or {}
        if not isinstance(detail, dict) or not isinstance(detail.get("observation", {}), dict):
            return {"outcome": "BLOCKED", "reason": "运行证据格式异常"}
        obs = detail.get("observation") or {}
        if detail.get("action") in {"inspect_live_page", "browser_execute_flow"} and _client_matches(client, obs):
            device_seen = True
            observations.append(metrics(obs))
        elif detail.get("client_target") == client and _client_matches(client, detail):
            device_seen = True
            observations.append(metrics(detail))
        elif detail.get("action") in {"call_readonly_api", "call_authenticated_api"}:
            api_seen = True
            observations.append({"http_status": obs.get("http_status")})
        elif case.get("platform") == "api" and "status_code" in detail:
            api_seen = True
            observations.append({"http_status": detail["status_code"]})
        assertions.extend(a for a in case.get("assertions") or [] if isinstance(a, dict))
    checks = compare(oracle, observations, assertions, suite=run.suite_id)
    if any(a.get("status") != "PASS" for a in assertions):
        checks.append(check("执行断言全部通过", False, True))
    if not checks:
        checks.append(check("缺少可验证的业务断言", None, True))
    if client == "api" and not api_seen:
        checks.append(check("接口实测证据", None, True))
    elif client != "api" and not device_seen:
        checks.append(check("目标端实测证据", None, True))
    return {"outcome": aggregate([a["status"] for a in checks]), "assertions": checks}
