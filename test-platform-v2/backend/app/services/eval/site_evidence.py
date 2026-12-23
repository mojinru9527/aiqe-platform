"""Additional multi-site public-list checks. No write replay or assumption about admin publishing."""

from __future__ import annotations

import hashlib
import time

import httpx

from app.qa_agent.verification.news import (
    LANGUAGES,
    VISIBLE_LIST,
    query_body,
    read_page,
    selected_nodes,
    site_map,
    sport_name,
)
from app.services.eval import evidence
from app.services.eval.mobile_h5 import _context
from app.services.eval.rules import evaluate


def scope(pack_slug: str) -> list[dict]:
    pack, env, _ = _context(pack_slug)
    if (
        env.api_url.rstrip("/") not in pack.target_boundary.allowed_origins
        or env.api_url.rstrip("/") in pack.target_boundary.prod_origins
        or VISIBLE_LIST not in pack.target_boundary.allowed_read_post_paths
    ):
        raise ValueError("多站点查询不在测试环境只读范围")
    return [
        dict(site=key, node=site.node, locale=site.news_locale, sport=sport)
        for key, site in sorted(site_map(pack, env).items())
        for sport in site.news_sports
    ]


def item(pack_slug: str, code: str) -> dict:
    sites = scope(pack_slug)
    return dict(
        item_code=code,
        dimension="compatibility_blast",
        priority="P0",
        is_hard_gate=True,
        title="多站点公开资讯接口首屏的站点、语言和球类隔离",
        source_trace={"site_matrix": sites},
        preconditions="仅测试环境公开首屏，每站每球类最多 15 条。后台勾选及指定稿件可见性另验",
        target_clients=["api"],
        execution_mode="site_evidence",
        executable_spec={"sites": sites},
        oracle={
            "expected": "样本逐条符合站点、语言及球类，缺样本阻塞",
            "checks": ["site_isolation", "locale_consistency", "sport_isolation"],
        },
    )


def observe(pack_slug: str, sites: list[dict]) -> dict:
    pack, env, _ = _context(pack_slug)
    if sites != scope(pack_slug) or len({s["site"] for s in sites}) < 2:
        raise ValueError("多站点基线缺失或已变化")
    checks = []
    requests = []
    with httpx.Client(timeout=5, follow_redirects=False) as client:
        for site in sites:
            locale, node, sport = site["locale"], site["node"], site["sport"]
            label = f"{site['site']} · {sport}"
            record = {**site, "path": VISIBLE_LIST, "query_sport": sport, "observed_ms": int(time.time() * 1000)}
            requests.append(record)
            try:
                language = LANGUAGES[locale]
                response = client.post(
                    env.api_url.rstrip("/") + VISIBLE_LIST,
                    json=query_body(language, sport),
                    headers={**pack.target_boundary.default_headers, "node": node, "Accept-Language": locale},
                )
                record.update(status=response.status_code, sha256=hashlib.sha256(response.content).hexdigest())
                rows, _ = read_page(response, pack.target_boundary.max_response_bytes, size=15)
                ids = [str(r.get("news_id") or "").strip() for r in rows]
                if not ids or not all(ids):
                    raise ValueError
                record.update(ids=ids)
                checks.append(evidence.check(label + " · ID 唯一", len(set(ids)), len(ids)))
                for field, kind, expected, convert in (
                    ("nodes", "site_isolation", node, selected_nodes),
                    ("language", "locale_consistency", language, str),
                    ("sportType", "sport_isolation", sport, sport_name),
                ):
                    statuses = [
                        evaluate(kind, sorted(convert(r[field])) if field == "nodes" else convert(r[field]), expected)[
                            "status"
                        ]
                        if r.get(field) is not None
                        else "BLOCKED"
                        for r in rows
                    ]
                    checks.append(
                        dict(
                            check=label + " · " + kind,
                            expected=expected,
                            actual=[key for key, status in zip(ids, statuses, strict=True) if status != "PASS"],
                            status=evidence.aggregate(statuses),
                        )
                    )
            except (ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
                checks.append(evidence.check(label + " · 样本缺失 " + type(exc).__name__, None, True))
    outcome = evidence.aggregate([c["status"] for c in checks])
    return dict(
        client="api",
        probe=True,
        assertions=checks,
        outcome=outcome,
        business_outcome=outcome,
        device={"model": "Test5 多站点公开接口", "requests": requests},
    )
