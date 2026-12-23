"""Phase-level business evidence. The same captured navigation serves multiple criteria."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import unquote

from app.qa_agent.verification.news import LANGUAGES, VISIBLE_LIST
from app.services.eval import collectors, evidence
from app.services.eval.mobile_h5 import PHASES, _context, store_screenshots
from app.services.eval.rules import evaluate

SPORTS = dict(PHASES)
PLACEHOLDER = re.compile(r"\b(?:this\s+is\s+title|lorem ipsum|untitled|placeholder)\b|占位标题", re.I)


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _ids(entry: dict) -> list[str]:
    return [r["id"] for r in entry.get("rows", [])]


def _api_checks(entry: dict, phase: str, node: str) -> list[dict]:
    rows = entry.get("rows", [])
    ids = _ids(entry)
    checks = [
        evidence.check("公开接口 HTTP", entry.get("status"), 200),
        evaluate("field_equals", entry.get("query_sport"), SPORTS[phase], label="请求球类"),
        evaluate("field_equals", entry.get("node"), node, label="请求节点"),
        evaluate("locale_consistency", entry.get("language"), LANGUAGES["en"], label="请求语言"),
        evidence.check(
            "接口样本完整",
            True
            if ids
            and all(ids)
            and re.fullmatch("[0-9a-f]{64}", str(entry.get("sha256")))
            and entry.get("observed_ms")
            and entry.get("path") == VISIBLE_LIST
            else None,
            True,
        ),
        evidence.check("稿件 ID 唯一", len(ids) == len(set(ids)) if ids else None, True),
    ]
    for kind, field, expected in (
        ("sport_isolation", "sport", SPORTS[phase]),
        ("site_isolation", "nodes", node),
        ("locale_consistency", "language", LANGUAGES["en"]),
    ):
        decisions = [evaluate(kind, row.get(field), expected)["status"] for row in rows]
        checks.append(
            {
                "check": kind,
                "expected": expected,
                "actual": [r.get(field) for r in rows] if decisions else None,
                "status": evidence.aggregate(decisions),
            }
        )
    return checks


def _title_check(rows: list[dict]) -> dict:
    return evaluate("no_placeholder_content", [r.get("title") for r in rows], label="标题无占位文案")


def _check_order(actual: list, expected: list, *, reference_ok: bool, mixed: bool) -> dict:
    if not reference_ok:
        return evidence.check("分球类接口证据", None, True)
    check = evaluate("cross_client_consistency", actual, expected, label="页面与接口稿件顺序")
    if check["status"] == "FAIL" and not mixed and set(actual) != set(expected):
        # A different, unknown ID may be a concurrent publication, not proven contamination.
        check["status"] = "BLOCKED"
    return check


def audit_visible_images(view: dict) -> dict:
    """Bind per-image outcomes and separate not_loaded, failed, and timed_out states."""
    items = view.get("visible_images")
    timed_out_flag = view.get("observation_timed_out") is True
    if not isinstance(items, list):
        pending = view.get("pending_visible_images")
        if pending == 0:
            return {
                "bound": False,
                "total_visible": 0,
                "loaded": 0,
                "failed": 0,
                "not_loaded": 0,
                "timed_out": 0,
                "observation_timed_out": timed_out_flag,
                "verdict": True,
            }
        return {
            "bound": False,
            "total_visible": pending if isinstance(pending, int) and pending > 0 else 0,
            "loaded": 0,
            "failed": 0,
            "not_loaded": 0 if timed_out_flag else (pending if isinstance(pending, int) and pending > 0 else 0),
            "timed_out": pending if timed_out_flag and isinstance(pending, int) and pending > 0 else 0,
            "observation_timed_out": timed_out_flag,
            "verdict": None,
        }
    counts = {"loaded": 0, "failed": 0, "not_loaded": 0, "timed_out": 0}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        st = entry.get("status")
        if st == "pending":
            st = "timed_out" if timed_out_flag else "not_loaded"
        if st in counts:
            counts[st] += 1
        elif entry.get("complete") is True and (entry.get("natural_width") or 0) > 0:
            counts["loaded"] += 1
        elif entry.get("complete") is True:
            counts["failed"] += 1
        else:
            counts["timed_out" if timed_out_flag else "not_loaded"] += 1
    if counts["failed"] > 0:
        verdict = False
    elif counts["timed_out"] > 0 or counts["not_loaded"] > 0:
        verdict = None
    elif view.get("pending_visible_images") not in (None, 0):
        verdict = None
    else:
        verdict = True
    return {
        "bound": True,
        "total_visible": len(items),
        **counts,
        "observation_timed_out": timed_out_flag or counts["timed_out"] > 0,
        "verdict": verdict,
    }


def _view_check(view: dict, phase: str, ref: dict, other: dict, node: str, shots: dict) -> tuple[list[dict], dict]:
    ids = [unquote(v) for v in view.get("ids", [])]
    expected = _ids(ref)
    wrong = set(_ids(other)) - set(expected)
    other_phase = "initial" if phase == "switched" else "switched"
    other_ok = all(a["status"] == "PASS" for a in _api_checks(other, other_phase, node))
    mixed = [i for i in ids if i in wrong]
    valid = all(a["status"] == "PASS" for a in _api_checks(ref, phase, node))
    img_audit = audit_visible_images(view)
    assertions = [
        evidence.check("采集阶段", view.get("phase"), phase),
        evidence.check("资讯路径", view.get("path"), "/q/news"),
        evidence.check("英语页面", view.get("locale"), "en"),
        evidence.check("当前球类", view.get("sport"), SPORTS[phase]),
        evidence.check("采集时间", True if view.get("observed_ms") else None, True),
        evidence.check("列表已稳定", True if view.get("stable") is True else None, True),
        evidence.check(
            "阶段截图", True if shots.get(phase) and shots[phase] == view.get("screenshot_sha256") else None, True
        ),
        evidence.check("导航可见", view.get("nav_visible"), True),
        evidence.check("缺失样式", view.get("missing_stylesheets"), 0),
        evidence.check("可见图片完成", img_audit["verdict"], True),
        evidence.check("稿件唯一", len(ids) == len(set(ids)) if ids else None, True),
        evidence.check("跨球类稿件数", len(mixed) if ids and wrong and valid and other_ok else None, 0),
        _check_order(ids, expected, reference_ok=valid, mixed=bool(mixed) and other_ok),
    ]
    return assertions, dict(
        phase=phase,
        ids=ids,
        expected_ids=expected,
        mixed=mixed,
        placeholders=[unquote(s) for s in view.get("placeholders", [])],
        observed_ms=view.get("observed_ms"),
        image_audit=img_audit,
        visible_images=view.get("visible_images") or [],
        status=evidence.aggregate([a["status"] for a in assertions]),
    )


def collect(es: Any, spec: dict, clients: list[str]) -> dict:
    _, env, site = _context(es.pack_slug)
    if (
        spec["url"] != env.web_url.rstrip("/") + "/q/news"
        or spec["node"] != site.node
        or spec["api_url"] != env.api_url
        or spec["locale"] != "en"
    ):
        raise ValueError("站点映射变更，请重新生成")
    snapshot: dict[str, Any] = {}
    try:
        snapshot["api"] = collectors.api_snapshot(es.pack_slug)
    except Exception as exc:
        snapshot["api"] = {"error": type(exc).__name__}
    for client in clients:
        if client == "api":
            continue
        try:
            visit = collectors.browser_snapshot(client, spec["url"], f"eval:{es.id}:news")
            snapshot[client] = (visit, store_screenshots(es.project_id, es.id, visit))
        except Exception as exc:
            snapshot[client] = ({"error": type(exc).__name__}, {})
    return snapshot


def record(snapshot: dict, client: str, spec: dict) -> dict:
    source = snapshot["api"]
    stage = spec["stage"]
    titles = stage == "titles"
    forbid = spec.get("forbid_placeholder", True)
    phases = [x for x in spec["stages"] if x in SPORTS] if titles else [stage]
    checks: list[dict] = []
    details: dict[str, Any] = {"news": []}
    api = client == "api"
    visit, shots = ({}, {}) if api else snapshot[client]
    views = visit.get("news_views", [])
    if not api:
        layout = visit.get("mobile_checks", {})
        details.update(
            screenshots=shots,
            model=visit.get("client_evidence", {}).get("device_model"),
            width=layout.get("viewport_width"),
            errors=visit.get("console_errors", [])[:12],
            resources=visit.get("failed_requests", [])[:24],
            cancelled=visit.get("cancelled_requests"),
            pending_images=layout.get("pending_visible_images"),
            pending_hosts=layout.get("pending_hosts"),
        )
        health = evidence.probe_result(
            client,
            visit,
            {
                "checks": [
                    "horizontal_overflow == false",
                    "broken_images == 0",
                    "nav_visible == true",
                    "undefined_iframes == 0",
                ]
            },
        )
        checks.extend(health["assertions"])
        checks.extend(
            [
                evidence.check("目标站点及路径", visit.get("final_url"), spec["url"]),
                evidence.check(
                    "真实采集",
                    True
                    if all(
                        visit.get(k) is True
                        for k in ("http_observed", "network_observed", "console_observed", "visible")
                    )
                    else None,
                    True,
                ),
                evidence.check("活动样式表", True if layout.get("stylesheet_count") else None, True),
            ]
        )
    else:
        details.update(
            model="Test5 公开接口",
            requests=[{k: v for k, v in source.get(name, {}).items() if k != "rows"} for name in phases],
        )
    health_count = len(checks)
    for phase in phases:
        ref = source.get(phase, {})
        other = source.get("initial" if phase == "switched" else "switched", {})
        rows = ref.get("rows", [])
        if api:
            rules = _api_checks(ref, phase, spec["node"])
            if titles:
                values = [r.get("title") for r in rows]
                rules.append(evidence.check("接口标题完整", True if values and all(
                    isinstance(v, str) and v.strip() for v in values
                ) else None, True))
                if forbid:
                    rules.append(_title_check(rows))
            if phase == "returned":
                rules.append(evaluate("readback_consistent", _ids(ref), _ids(source.get("initial", {}))))
            news = dict(
                phase=phase,
                ids=_ids(ref),
                expected_ids=_ids(source.get("initial", {})) if phase == "returned" else [],
                mixed=[r["id"] for r in rows if r["sport"] != SPORTS[phase]],
                placeholders=[r["id"] for r in rows if PLACEHOLDER.search(r["title"])],
                observed_ms=ref.get("observed_ms"),
            )
        else:
            idx = list(SPORTS).index(phase)
            view = views[idx] if idx < len(views) else {}
            rules, news = _view_check(view, phase, ref, other, spec["node"], shots)
            if phase == "returned":
                states = [v.get("sport") for v in views] if len(views) == len(SPORTS) else None
                rules.append(evaluate("state_transition_valid", states, list(SPORTS.values())))
            if titles:
                actual = [" ".join(t.split()) for t in view.get("titles", [])]
                expected: dict[str, str | None] = {}
                for part in ("aggregate", "initial", "switched", "returned"):
                    for row in source.get(part, {}).get("rows", []):
                        key, value = row["id"], " ".join(row["title"].split())
                        expected[key] = value if expected.get(key, value) == value else None
                reference = [expected.get(i) for i in news["ids"]]
                if actual and len(actual) == len(reference) and all(reference) and all(actual):
                    pairs = list(zip(news["ids"], actual, reference, strict=True))
                    news["shared_placeholders"] = [i for i, a, b in pairs if a == b and PLACEHOLDER.search(a)]
                    news["title_mismatches"] = [i for i, a, b in pairs if a != b]
                if forbid:
                    rules.append(evaluate("no_placeholder_content", actual))
                    rules.append(evidence.check("占位标题数", len(news["placeholders"]) if news["ids"] else None, 0))
                rules = [a for a in rules if a["check"] not in ("跨球类稿件数", "页面与接口稿件顺序")]
                rules.extend(
                    [
                        evaluate(
                            "list_order_equals",
                            actual,
                            reference,
                            label="稿件标题与接口一致",
                        ),
                    ]
                )
        for rule in spec.get("conditions", []):
            from app.services.eval.requirements import evaluate as evaluate_requirement
            if rule.get("client") in (None, client):
                values = [r.get("title") for r in rows] if api else view.get("titles", [])
                rules.append(evaluate_requirement(rule, news["ids"], values))
        if titles and api and news["placeholders"]:
            news["shared_placeholders"] = news["placeholders"]
        news["aggregate_match"] = bool(news["ids"] and news["ids"] == _ids(source.get("aggregate", {})))
        news["status"] = evidence.aggregate([a["status"] for a in rules])
        details["news"].append(news)
        for rule in rules:
            rule["phase"] = phase
        checks.extend(rules)
    error = (source if api else visit).get("error")
    if error:
        details["reference_error"] = error
    return dict(
        client=client,
        probe=True,
        device=details,
        assertions=checks,
        business_outcome=evidence.aggregate([a["status"] for a in checks[health_count:]]),
        session_outcome=evidence.aggregate([a["status"] for a in checks[:health_count]]) if health_count else None,
        outcome=evidence.aggregate([a["status"] for a in checks]),
    )


def artifacts_valid(es: Any, row: dict, checked: dict[str, bool]) -> bool:
    """Only re-read each referenced PNG once per decision, independent of the number of rules."""
    from app.services.eval.mobile_h5 import _directory

    for sha in row.get("device", {}).get("screenshots", {}).values():
        if not re.fullmatch("[0-9a-f]{64}", sha):
            return False
        if sha not in checked:
            try:
                content = (_directory(es.project_id, es.id) / f"{sha}.png").read_bytes()
                checked[sha] = hashlib.sha256(content).hexdigest() == sha
            except OSError:
                checked[sha] = False
        if not checked[sha]:
            return False
    return True
