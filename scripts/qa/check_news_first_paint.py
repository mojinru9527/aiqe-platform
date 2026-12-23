"""Read-only Test5 diagnostic. No login, server writes, article contents or saved cookies."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "test-platform-v2" / "backend"))
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.verification.checks import Unavailable, collect_parallel
from app.qa_agent.verification.news import (
    LANGUAGES,
    VISIBLE_LIST,
    Article,
    aggregate_query_body,
    normalize_title,
    query_body,
    read_page,
    site_aliases,
    site_map,
)
from app.qa_agent.verification.news_browser import visit_news
from app.qa_agent.verification.news_check import compare_keys


class _ArticleLinks(HTMLParser):
    """Read ordinary same-origin links, never embedded scripts or cross-site ads."""

    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.keys: list[str] = []
        self.language: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "html":
            self.language = dict(attrs).get("lang")
        if tag != "a":
            return
        target = urlsplit(urljoin(self.url, dict(attrs).get("href") or ""))
        if (target.scheme, target.netloc) != ("https", urlsplit(self.url).netloc):
            return
        match = re.search(r"/news/detail/([^/]+)/?$", target.path)
        if match:
            key = unquote(match[1], errors="strict")
            if key not in self.keys:
                self.keys.append(key)


def _html_sample(url: str, locale: str, limit: int) -> dict[str, Any]:
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        response = client.get(url, headers={"Accept-Language": locale})
    if response.status_code != 200 or len(response.content) > limit:
        raise Unavailable("未取得同站点的完整 HTML")
    anchors = _ArticleLinks(url)
    anchors.feed(response.text)
    anchors.close()
    if anchors.language != locale or not anchors.keys:
        raise Unavailable("原始 HTML 缺少同语种的可比链接")
    return {"keys": anchors.keys, "sha256": hashlib.sha256(response.content).hexdigest()}


def _target_sample(
    fetch: Callable[..., dict[str, Any]],
    key: str,
    node: str,
) -> dict[str, Any]:
    # These are independent API observations. Only an admin record can establish the intended selection.
    found = []
    for sport in ("football", "basketball"):
        exact = fetch(sport, key)
        if exact["total"] > 1 or exact["keys"].difference({key}):
            raise Unavailable("查询未按目标 ID 精确过滤")
        if exact["total"] == 1:
            found.append(Article.from_admin(exact["rows"][0]))
    if len(found) > 1:
        raise Unavailable("同一 ID 在两个球类下均有记录")
    article = found[0] if found else None
    return {
        "hit_sport": article.sport if article else None,
        "returned_nodes": sorted(article.nodes) if article else None,
        "requested_node_in_record": node in article.nodes if article else None,
        "title": article.title if article else None,
    }


def _explain_missing(
    sport: str,
    first: dict[str, Any],
    missing: set[str],
    fetch: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Resolve one page of missing keys without assuming the site has a second tab."""
    if len(missing) > 15 or any(len(key) > 240 for key in missing):
        return {"unresolved": len(missing)}
    other = "basketball" if sport == "football" else "football"
    absent: set[str] = set()
    found = unresolved = requests = 0
    for key in sorted(missing):
        if first["total"] > len(first["keys"]):
            try:
                requests += 1
                exact = fetch(sport, key)
                if exact["total"] > 1 or exact["keys"].difference({key}):
                    raise Unavailable("查询未按目标 ID 精确过滤")
                if key in exact["keys"]:
                    found += 1
                    continue
            except (Unavailable, httpx.HTTPError):
                unresolved += 1
                continue
        absent.add(key)
    matched_other = None
    if absent:
        try:
            requests += 1
            matched_other = len(absent & fetch(other)["keys"])
        except (Unavailable, httpx.HTTPError):
            matched_other = None
    return {
        "sport": sport,
        "outside_first": len(missing),
        "found_by_key": found,
        "unresolved": unresolved,
        "absent_from_sport": len(absent),
        "other_sport": other,
        "matched_other_first": matched_other,
        "extra_requests": requests,
    }


def diagnose(
    site_key: str = "g3_tv",
    *,
    explain_unmatched: bool = False,
    news_id: str = "",
    compare_html: bool = False,
    serial: bool = False,
) -> dict[str, Any]:
    if len(news_id) > 240 or news_id.strip() != news_id or any(ord(c) < 32 for c in news_id):
        raise Unavailable("无效的 news_id")
    pack = discover_packs()["demo-webapp"]
    env = pack.environments["test"]
    sites = site_map(pack, env)
    site_key = site_aliases(sites).get(site_key.strip().lower(), "")
    site = sites.get(site_key)
    if (
        env.is_production
        or env.api_url != "https://api.example.test"
        or env.api_url not in pack.target_boundary.allowed_origins
        or env.api_url in pack.target_boundary.prod_origins
        or site is None
        or site.test_url not in pack.target_boundary.allowed_origins
        or site.test_url in pack.target_boundary.prod_origins
        or site.news_locale not in LANGUAGES
        or VISIBLE_LIST not in pack.target_boundary.allowed_read_post_paths
    ):
        raise Unavailable("请指定有效的 Test5 站点并核对环境映射")
    sports = list(site.news_sports)
    language = LANGUAGES[site.news_locale]
    clients = ["pc", "h5"]

    def fetch(sport: str, key: str = "") -> dict[str, Any]:
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            response = client.post(
                env.api_url + VISIBLE_LIST,
                headers={"node": site.node, "Accept-Language": site.news_locale, "Device": "WEB"},
                json=query_body(language, sport, key=key) if sport else aggregate_query_body(language),
            )
        rows, total = read_page(response, pack.target_boundary.max_response_bytes, size=15)
        if not all(
            (not sport or r.get("sportType") == sport) and str(r.get("language")) == language and r.get("news_id")
            for r in rows
        ):
            raise Unavailable("无可比列表")
        identities = {str(r["news_id"]) for r in rows}
        if len(identities) != len(rows):
            raise Unavailable("公开页身份重复")
        return {"keys": identities, "total": total, "rows": rows, "order": [str(r["news_id"]) for r in rows]}

    jobs = {s: partial(fetch, s) for s in sports}
    url = site.test_url + site.news_path
    if compare_html:
        jobs["html"] = partial(_html_sample, url, site.news_locale, pack.target_boundary.max_response_bytes)
        jobs["aggregate"] = partial(fetch, "")
    if news_id:
        jobs["target"] = partial(_target_sample, fetch, news_id, site.node)
    browsers = {
        c: partial(
            visit_news,
            url,
            api_origin=env.api_url,
            client=c,
            sports=sports,
            locale=site.news_locale,
            has_tabs=len(sports) > 1,
            timeout_seconds=30,
        )
        for c in clients
    }
    if serial:
        results = collect_parallel(jobs)
        for name, visit in browsers.items():
            results.update(collect_parallel({name: visit}))
    else:
        results = collect_parallel({**jobs, **browsers})
    detail: dict[str, Any] = {}
    incomplete = any(isinstance(v, Unavailable) for v in results.values())
    target = results.get("target")
    if news_id:
        detail["news_id"] = news_id
        detail["exact_public"] = {k: v for k, v in target.items() if k != "title"} if isinstance(target, dict) else None
    html = results.get("html")
    aggregate = results.get("aggregate")
    first = results[sports[0]]
    if isinstance(html, dict) and isinstance(aggregate, dict) and isinstance(first, dict):
        detail["html"] = {
            "sha256": html["sha256"],
            "links": len(html["keys"]),
            "same_order_as_unfiltered": html["keys"] == aggregate["order"],
            "reference_sport": sports[0],
            "same_order_as_filtered": html["keys"] == first["order"],
            **({"contains_target": news_id in html["keys"]} if news_id else {}),
        }
    observations = []
    visible: dict[str, set[str]] = {}
    configured_nodes = {s.node for s in sites.values()}
    for client in clients:
        data = results[client]
        for view in [] if isinstance(data, Unavailable) else data["views"]:
            sport = view["sport"]
            keys = results[sport]
            other = results[sports[1 - sports.index(sport)]] if len(sports) == 2 else {"keys": set()}
            node = view.get("node")
            if node not in (None, site.node):
                detail.setdefault("node_conflicts", []).append({
                    "client": client, "phase": view["phase"], "expected": site.node,
                    "observed": node if isinstance(node, str) and node in configured_nodes else None,
                })
                incomplete = True
                continue
            if (
                isinstance(keys, Unavailable)
                or isinstance(other, Unavailable)
                or view.get("url") not in (url, f"{url}#sport={sport}")
                or view.get("client") != client
                or view.get("locale") != site.news_locale
                or view.get("request_sport") not in (None, sport)
            ):
                continue
            if len(sports) == 1:
                visible[client] = {str(link["key"]) for link in view["links"]}
            target_info = {}
            if news_id:
                hits = [link for link in view["links"] if link["key"] == news_id]
                title = target.get("title") if isinstance(target, dict) else None
                target_info = {
                    "target_visible": bool(hits),
                    "target_in_public_page": news_id in keys["keys"],
                    "target_title_matches": (
                        all(normalize_title(h["title"]) == title for h in hits) if hits and title else None
                    ),
                }
                if hits and not title:
                    incomplete = True
            observations.append(
                {
                    "client": client,
                    "phase": view["phase"],
                    "request_node": view.get("node"),
                    "node_source": view.get("node_source"),
                    "request_sport": view.get("request_sport"),
                    "sport": sport,
                    "public": len(keys["keys"]),
                    "empty": view["empty"],
                    **target_info,
                    **compare_keys(view, keys["keys"], other["keys"]),
                }
            )
    status = "NO_MIX_DETECTED"
    phases = ["initial", "switched", "returned"] if len(sports) > 1 else ["initial"]
    if (
        incomplete
        or any([o["phase"] for o in observations if o["client"] == client] != phases for client in clients)
        or any(
            o["unmatched"] or o["visible"] != o["public"] or (not o["visible"] and not o["empty"]) for o in observations
        )
    ):
        status = "INCOMPLETE"
    if any(o["mixed"] for o in observations):
        status = "MIXED_SPORTS"
    if any(o.get("target_title_matches") is False for o in observations):
        status = "TARGET_MISMATCH"
    if isinstance(target, dict) and target["requested_node_in_record"] is False:
        status = "NODE_MISMATCH"
    follow_up: dict[str, Any] = {}
    if explain_unmatched and len(sports) == 1 and set(visible) == set(clients):
        first = results[sports[0]]
        if isinstance(first, dict) and visible["pc"] == visible["h5"]:
            missing = visible["pc"] - first["keys"]
            if missing:
                follow_up = _explain_missing(sports[0], first, missing, fetch)
                if (
                    status == "INCOMPLETE"
                    and follow_up.get("matched_other_first")
                    and all(o.get("request_node") == site.node for o in observations)
                ):
                    status = "MIXED_SPORTS"
    return {
        "observed_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": "test5",
        "site": site_key,
        "node": site.node,
        "locale": site.news_locale,
        "path": site.news_path,
        "status": status,
        "scope": "Anonymous web vs public first page by news_id. Admin selection unverified.",
        "observations": observations,
        **detail,
        **({"same_pc_h5": True, "follow_up": follow_up} if follow_up else {}),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test5", required=True, action="store_true", help="read public Test5 pages only")
    parser.add_argument("--site", default="g3_tv", help="site key or alias in the Test5 matrix, e.g. bball1")
    parser.add_argument("--explain-unmatched", action="store_true", help="check unmatched keys on single-column pages")
    parser.add_argument("--news-id", default="", help="trace one exact public key in both sports and each view")
    parser.add_argument(
        "--compare-html", action="store_true", help="compare raw links with both filtered and all feeds"
    )
    parser.add_argument("--serial", action="store_true", help="start only one browser at a time")
    args = parser.parse_args()
    try:
        report = diagnose(
            args.site,
            explain_unmatched=args.explain_unmatched,
            news_id=args.news_id,
            compare_html=args.compare_html,
            serial=args.serial,
        )
    except Unavailable as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit({"NO_MIX_DETECTED": 0, "INCOMPLETE": 2}.get(report["status"], 1))
