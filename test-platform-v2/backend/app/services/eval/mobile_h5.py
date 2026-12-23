"""Read-only Camel H5 acceptance using the actual initial, switched and returned lists."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from sqlalchemy.orm import Session

from app.models.eval_set import EvalItem, EvalSet
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.verification.news import (
    LANGUAGES,
    VISIBLE_LIST,
    Unavailable,
    aggregate_query_body,
    query_body,
    read_page,
    site_map,
    sport_name,
)

CLIENTS = ["android_real_chrome", "ios_real_safari"]
ROUTES = {
    "/": ("client_ux", "足球首页显示本球类赛事，导航可用"),
    "/basketball": ("compatibility_blast", "篮球页赛事与样式资源正常"),
    "/q/news": ("contract", "足球资讯直达、切换篮球、切回足球均按球类隔离，无占位标题"),
}
PHASES = (("initial", "football"), ("switched", "basketball"), ("returned", "football"))


def _context(pack_slug: str) -> tuple:
    from app.core.target_env import is_primary_pack

    if not is_primary_pack(pack_slug):
        raise ValueError("双端 H5 验收仅支持已配置的主项目配置包")
    pack = discover_packs()[pack_slug]
    env = pack.environments["test"]
    site = site_map(pack, env).get("g3_tv")
    if (
        not site
        or env.is_production
        or site.test_url.rstrip("/") != env.web_url.rstrip("/")
        or site.news_path != "/q/news"
        or site.news_locale != "en"
    ):
        raise ValueError("缺少测试主站与英语资讯的站点映射")
    return pack, env, site


def create_plan(
    db: Session, project_id: int, user_id: int, pack_slug: str, target_version: str, version_task_id: int | None
) -> EvalSet:
    from app.services.eval.eval_service import _recompute_quality_score

    _, env, site = _context(pack_slug)
    acs = [{"id": f"AC-{i}", "text": title} for i, (_, title) in enumerate(ROUTES.values(), 1)]
    refs = {"acs": acs, "node": site.node, "api_url": env.api_url, "locale": "en", "generation": "mobile_h5"}
    es = EvalSet(
        project_id=project_id,
        created_by=user_id,
        pack_slug=pack_slug,
        scope_profile="mobile_h5",
        title="Test5 · 双端 H5 真机验收",
        target_version=target_version,
        version_task_id=version_task_id,
        source_refs_json=json.dumps(refs, ensure_ascii=False),
    )
    db.add(es)
    db.flush()
    for i, (path, (dim, title)) in enumerate(ROUTES.items(), 1):
        checks = [
            "horizontal_overflow == false",
            "broken_images == 0",
            "undefined_iframes == 0",
            "video_errors == 0",
            "viewport_cover == true",
            "nav_visible == true",
        ]
        spec = {"url": env.web_url.rstrip("/") + path, "h5_route": path}
        db.add(
            EvalItem(
                eval_set_id=es.id,
                item_code=f"EV-{i:03d}",
                dimension=dim,
                title=title,
                priority="P0",
                is_hard_gate=True,
                preconditions="两台真机已解锁，Safari 前台打开测试站或空白页。仅访问公开页面。",
                source_trace_json=json.dumps({"ac_ref": f"AC-{i}"}),
                target_clients_json=json.dumps(CLIENTS),
                execution_mode="mobile_probe",
                executable_spec_json=json.dumps(spec),
                oracle_json=json.dumps({"expected": title, "checks": checks}, ensure_ascii=False),
            )
        )
    db.flush()
    _recompute_quality_score(db, es)
    return es


def validate_plan(es: EvalSet, items: list[EvalItem]) -> None:
    _, env, site = _context(es.pack_slug)
    refs = json.loads(es.source_refs_json)
    if refs.get("node") != site.node or refs.get("api_url") != env.api_url:
        raise ValueError("站点或环境已变化，请重新生成验收计划")
    if len(items) != len(ROUTES):
        raise ValueError("双端验收必须包含三个页面")
    for item, path in zip(items, ROUTES, strict=True):
        spec = json.loads(item.executable_spec_json)
        if (
            spec.get("h5_route") != path
            or spec.get("url") != env.web_url.rstrip("/") + path
            or json.loads(item.target_clients_json) != CLIENTS
            or item.execution_mode != "mobile_probe"
            or not item.is_hard_gate
            or item.priority != "P0"
        ):
            raise ValueError("双端验收要求两个真实浏览器完成全部自动检查")


def references(pack_slug: str) -> dict[str, list[str]]:
    pack, env, site = _context(pack_slug)
    lang = LANGUAGES[site.news_locale]
    headers = {**pack.target_boundary.default_headers, "node": site.node, "Accept-Language": site.news_locale}
    result: dict[str, list[str]] = {}
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        for sport in ("football", "basketball", "aggregate"):
            body = aggregate_query_body(lang) if sport == "aggregate" else query_body(lang, sport)
            try:
                response = client.post(env.api_url.rstrip("/") + VISIBLE_LIST, headers=headers, json=body)
                rows, _ = read_page(response, pack.target_boundary.max_response_bytes, size=15)
            except (Unavailable, httpx.HTTPError):
                continue
            ids = [str(row.get("news_id") or "") for row in rows]
            if not ids or not all(ids) or len(set(ids)) != len(ids):
                continue
            if any(
                str(row.get("language")) != lang or (sport != "aggregate" and sport_name(row.get("sportType")) != sport)
                for row in rows
            ):
                continue
            result[sport] = ids
    if set(result.get("football", [])) & set(result.get("basketball", [])):
        raise ValueError("两个球类接口返回冲突稿件")
    return result


def compare_news(views: list[dict], refs: dict[str, list[str]]) -> list[dict]:
    checks = []
    for idx, (phase, sport) in enumerate(PHASES):
        view = views[idx] if idx < len(views) else {}
        other = "basketball" if sport == "football" else "football"
        valid = (
            view.get("phase") == phase
            and view.get("sport") == sport
            and view.get("locale") == "en"
            and view.get("path") == "/q/news"
            and len(views) <= 3
        )
        ids = [unquote(s) for s in view.get("ids", [])]
        placeholders = [unquote(s) for s in view.get("placeholders", [])]
        expected = refs.get(sport, [])
        mixed = [key for key in ids if key in refs.get(other, []) and key not in expected]
        status = "BLOCKED"
        if valid and ids and all(ids):
            if placeholders or mixed:
                status = "FAIL"
            elif refs.get(other) and ids == expected and view.get("stable") is True:
                status = "PASS"
        checks.append(
            {
                "phase": phase,
                "sport": sport,
                "status": status,
                "ids": ids,
                "expected_ids": expected,
                "mixed": mixed,
                "placeholders": placeholders,
                "aggregate_match": bool(ids and ids == refs.get("aggregate")),
                "observed_ms": view.get("observed_ms"),
                "screenshot_sha256": view.get("screenshot_sha256"),
            }
        )
    return checks


def business_checks(visit: dict, path: str, pack_slug: str) -> tuple[list[dict], dict]:
    from app.services.eval.evidence import check

    layout = visit.get("mobile_checks") or {}
    actual = urlsplit(visit.get("final_url") or "").path
    checks = [
        check("目标页面", actual or None, path),
        check(
            "真实响应与日志已采集",
            True
            if all(visit.get(k) is True for k in ("http_observed", "network_observed", "console_observed", "visible"))
            else None,
            True,
        ),
        check("英语页面", layout.get("locale"), "en"),
        check("样式表缺失数", layout.get("missing_stylesheets"), 0),
        check("样式表已加载", bool(layout.get("stylesheet_count")) or None, True),
    ]
    if "pending_visible_images" not in layout:
        checks.append(check("可见图片待加载数", None, 0))
    details: dict[str, Any] = {}
    if path != "/q/news":
        sport = "football" if path == "/" else "basketball"
        count = layout.get("matches")
        checks.extend(
            [
                check("当前球类", layout.get("active_sport"), sport),
                check("本球类赛事链接", count > 0 if isinstance(count, int) else None, True),
            ]
        )
        details["match_links"] = count
    else:
        try:
            refs = references(pack_slug)
        except Exception as exc:
            refs = {}
            details["reference_error"] = type(exc).__name__
        if not {"football", "basketball"} <= refs.keys():
            details.setdefault("reference_error", "缺少有效的分球类列表")
        views = visit.get("news_views") or []
        phases = compare_news(views, refs)
        for phase, title in zip(phases, ("首次进入足球", "切换篮球", "切回足球"), strict=True):
            checks.append(
                {
                    "check": title,
                    "expected": "稿件与分球类接口一致，无占位标题",
                    "actual": f"{len(phase['ids'])} 条，混入 {len(phase['mixed'])} 条，占位 {len(phase['placeholders'])} 条"
                    if phase["ids"]
                    else None,
                    "status": phase["status"],
                }
            )
        for view in views[1:]:
            checks.append(check("切换后样式缺失", view.get("missing_stylesheets"), 0))
            checks.append(check("切换后导航可用", view.get("nav_visible"), True))
            checks.append(check("切换后可见图片完成", True if view.get("pending_visible_images") == 0 else None, True))
        details["news"] = phases
    return checks, details


def _directory(project_id: int, eval_set_id: int) -> Path:
    from app.qa_agent.runner import default_artifacts_root

    return default_artifacts_root() / f"eval-{project_id}-{eval_set_id}"


def store_screenshots(project_id: int, eval_set_id: int, visit: dict) -> dict[str, str]:
    directory = _directory(project_id, eval_set_id)
    images = visit.get("phase_screenshots") or {"initial": visit.get("screenshot_png")}
    result = {}
    for phase, _ in PHASES:
        png = images.get(phase)
        if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            continue
        digest = hashlib.sha256(png).hexdigest()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{digest}.png").write_bytes(png)
        except OSError:
            continue
        result[phase] = digest
    return result


def get_screenshot(db: Session, project_id: int, eval_set_id: int, digest: str) -> bytes | None:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        return None
    items = (
        db.query(EvalItem)
        .join(EvalSet, EvalItem.eval_set_id == EvalSet.id)
        .filter(EvalSet.project_id == project_id, EvalSet.id == eval_set_id)
    )
    for item in items:
        summary = json.loads(item.execution_summary_json or "{}")
        records = [*summary.get("records", []), *summary.get("history", [])]
        if not any(digest in row.get("device", {}).get("screenshots", {}).values() for row in records):
            continue
        try:
            png = (_directory(project_id, eval_set_id) / f"{digest}.png").read_bytes()
        except OSError:
            return None
        return png if hashlib.sha256(png).hexdigest() == digest else None
    return None
