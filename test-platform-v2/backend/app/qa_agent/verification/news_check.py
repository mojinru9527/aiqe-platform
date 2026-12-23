"""Reconcile a single backend record with a site/sport list and independent clients."""

from __future__ import annotations

import re
from functools import cache, partial
from typing import Any
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx

from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import EnvironmentProfile, MatrixSiteItem, NativeNewsChannel, ProjectPackConfig
from app.qa_agent.verification.checks import Checks, Unavailable, collect_parallel, now_ms
from app.qa_agent.verification.events import reconcile
from app.qa_agent.verification.news import (
    ADMIN_QUERY,
    LANGUAGES,
    VISIBLE_LIST,
    Article,
    choose_article,
    normalize_title,
    query_body,
    read_page,
    site_aliases,
    site_map,
    sport_name,
)
from app.qa_agent.verification.sources import Evidence, clients_for, names

HttpFactory = Callable[[int], httpx.Client]


def _public(
    factory: HttpFactory,
    pack: ProjectPackConfig,
    env: EnvironmentProfile,
    site: MatrixSiteItem | NativeNewsChannel,
    article: Article,
    sport: str,
    timeout: int,
    *,
    first_only: bool = False,
    device: str = "",
) -> dict[str, Any]:
    headers = {**pack.target_boundary.default_headers, "node": site.node, "Accept-Language": site.news_locale}
    if device:
        headers["Device"] = device.upper()
    endpoint = env.api_url.rstrip("/") + VISIBLE_LIST
    with factory(timeout) as client:

        def page(key: str = "") -> tuple[list[dict[str, Any]], int]:
            response = client.post(
                endpoint,
                headers=headers,
                json=query_body(article.language, sport, key=key),
                follow_redirects=False,
            )
            return read_page(response, pack.target_boundary.max_response_bytes, size=15)

        rows, total = page()
        if any(not row.get("news_id") for row in rows):
            raise Unavailable("未取得公开资讯的 news_id")
        hits = [r for r in rows if str(r["news_id"]) == article.key]
        scoped = all(
            sport_name(row.get("sportType")) == sport and str(row.get("language")) == article.language for row in rows
        )
        if not scoped and not hits:
            raise Unavailable("公开列表未按球类、语言筛选，不能确认隐藏")
        first_page = bool(hits)
        # Query by the exact key if an unscanned second page might contain this record.
        exact_query = not first_only and not first_page and total > len(rows)
        if exact_query:
            hits, count = page(article.key)
            if count > 1 or any(str(row.get("news_id")) != article.key for row in hits):
                raise Unavailable("公开查询未精确筛选目标资讯")
        if len(hits) > 1 or len({str(r["news_id"]) for r in rows}) != len(rows):
            raise Unavailable("公开列表同一资讯重复出现")
        return {
            "visible": bool(hits),
            "first_page": first_page,
            "scoped": scoped,
            "identity": not hits or article.same_record(hits[0]),
            "page_keys": {str(r["news_id"]) for r in rows},
            "source_ref": stable_digest([site.node, device, sport, article.language, rows, hits, total])[:16],
            "exact_query": exact_query,
            "total": total,
            "observed_ms": now_ms(),
        }


def _matches_page(result: dict[str, Any], site: MatrixSiteItem, client: str, sport: str) -> bool:
    url = urlsplit(str(result.get("url", "")))
    return (
        result.get("client") == client
        and result.get("sport") == sport
        and result.get("locale") == site.news_locale
        and url._replace(fragment="", query="").geturl().rstrip("/") == site.test_url.rstrip("/") + site.news_path
        and all(parse_qs(part).get("sport", [sport]) == [sport] for part in (url.query, url.fragment))
        and result.get("node") in (None, site.node)
        and result.get("request_sport") in (None, sport)
    )


def _browser(
    result: dict[str, Any],
    public: dict[str, Any] | Unavailable,
    article: Article,
    expected: bool,
) -> tuple[bool | None, str]:
    links = result.get("links")
    if not isinstance(links, list) or any(not isinstance(link, dict) or not link.get("key") for link in links):
        return None, "未取得有效资讯列表"
    hits = [link for link in links if link["key"] == article.key]
    if hits:
        if not expected:
            return False, "误展示 · 命中应隐藏的资讯"
        if any(normalize_title(str(hit.get("title", ""))) != article.title for hit in hits):
            return False, "同一 news_id 的标题与后台不一致"
        return True, "可见 · 详情链接和标题一致"
    if isinstance(public, Unavailable):
        return None, "未见目标，缺少可比的公开列表"
    if not links and result.get("empty") is not True:
        return None, "页面没有可见列表或明确空态"
    if expected:
        if not public["first_page"]:
            return None, "目标未在公开首页，不能据此断定前端漏展示"
        return False, "漏展示 · 公开首页有目标，前端未见"
    if public["visible"]:
        return None, "首页未见目标，但公开列表仍可见"
    keys = {str(link["key"]) for link in links}
    if not public["page_keys"].issubset(keys):
        return None, "前端与公开首页范围不一致，不能确认隐藏"
    return True, "首页未展示 · 公开列表精查无此稿"


def compare_keys(view: dict[str, Any], expected_keys: set[str], other_keys: set[str]) -> dict[str, int]:
    """A shared title, position or a missing row cannot identify a foreign sport."""
    visible = {str(link["key"]) for link in view["links"]}
    mixed = visible.intersection(other_keys).difference(expected_keys)
    return {
        "visible": len(visible),
        "matched": len(visible & expected_keys),
        "mixed": len(mixed),
        "unmatched": len(visible - expected_keys - mixed),
    }


def _web_checks(
    checks: Checks,
    result: dict[str, Any],
    public: dict[str, Any] | Unavailable,
    both_requested: bool,
    site: MatrixSiteItem,
    article: Article,
    source: str,
    scope: dict[str, Any],
    expected: bool,
    label: str,
    comparison_page: Callable[[str], set[str]],
) -> None:
    sport = scope["sport"]
    raw_views = result.get("views")
    views = raw_views if isinstance(raw_views, list) else []
    matching = [v for v in views if isinstance(v, dict) and v.get("sport") == sport]
    if not matching:
        checks.add(source.upper(), label, "缺少对应球类的页面观察", None, role="viewer", **scope)
    elif both_requested:
        # On a two-tab check, a successful switch must not erase or replace the opening view.
        phases = [v.get("phase") for v in matching]
        sequence = [v.get("phase") for v in views if isinstance(v, dict)]
        if sequence != ["initial", "switched", "returned"] or phases not in (["initial", "returned"], ["switched"]):
            checks.add(source.upper(), label, "缺少完整的首屏、切换和切回观察", None, role="viewer", **scope)
    for view in matching:
        at = view.get("observed_ms")
        phase = view.get("phase")
        if (
            phase not in {"initial", "switched", "returned"}
            or type(at) is not int
            or not checks.started_ms <= at <= now_ms()
        ):
            checks.add(source.upper(), label, "缺少本轮有效的页面观察", None, role="viewer", **scope, phase=phase)
            continue
        if not _matches_page(view, site, source, sport):
            node_conflict = view.get("node") not in (None, site.node)
            conflict: dict[str, Any] = {}
            if node_conflict:
                conflict = {
                    "node_conflict": True,
                    "source_ref": stable_digest([source, view])[:16],
                    "node_source": view.get("node_source") if view.get("node_source") in ("general", "list") else None,
                }
            checks.add(
                source.upper(),
                label,
                "浏览器请求的 node 与站点映射不一致，不能据此判定稿件可见性"
                if node_conflict else "页面站点、球类、语言或观察端与目标不符",
                None,
                role="viewer",
                observed_ms=at,
                **scope,
                **conflict,
                phase=phase,
            )
            continue
        ok, actual = _browser(view, public, article, expected)
        raw_links = view.get("links")
        links = raw_links if isinstance(raw_links, list) else []
        checks.add(
            source.upper(),
            label,
            actual,
            ok,
            role="viewer",
            observed_ms=at,
            **scope,
            phase=phase,
            source_ref=stable_digest([source, view])[:16],
            request_node=site.node if view.get("node") == site.node else None,
            node_source=view.get("node_source") if view.get("node_source") in ("list", "general") else None,
            link_count=len(links),
            target_links=sum(isinstance(link, dict) and link.get("key") == article.key for link in links),
        )
        if (
            isinstance(public, dict)
            and public["scoped"]
            and isinstance(view.get("links"), list)
            and all(isinstance(link, dict) and link.get("key") for link in view["links"])
        ):
            known = public["page_keys"]
            if public["visible"] and public["identity"] and article.sport == sport:
                known = known | {article.key}
            if not both_requested and all(str(link["key"]) in known for link in links):
                continue
            # Even a matching target can be surrounded by articles from another sport.
            # A single-column site has no tab. Compare the other feed only after the
            # browser independently identifies the node, never by assuming a site alias.
            confirmed = len(site.news_sports) > 1 or view.get("node") == site.node
            other_keys = comparison_page(sport) if confirmed else set()
            comparison = compare_keys(view, known, other_keys)
            mixed = comparison["mixed"]
            if comparison["visible"]:
                unmatched = comparison["unmatched"]
                if mixed:
                    actual = f"混显 · {comparison['visible']} 篇中有 {mixed} 篇仅命中另一球类列表"
                elif unmatched:
                    actual = f"{unmatched} 篇未能按当前球类的公开列表核实，栏目范围待确认"
                else:
                    actual = f"{comparison['matched']} 篇均匹配当前球类"
                checks.add(
                    source.upper(),
                    "当前球类列表无跨球类混显",
                    actual,
                    None if unmatched and not mixed else not mixed,
                    role="viewer",
                    observed_ms=at,
                    **scope,
                    phase=phase,
                    **comparison,
                )


def _observe_site(
    checks: Checks,
    pack: ProjectPackConfig,
    env: EnvironmentProfile,
    factory: HttpFactory,
    visit: Callable[..., dict[str, Any]],
    evidence: Evidence,
    site_id: str,
    site: MatrixSiteItem | NativeNewsChannel,
    sports: list[str],
    article: Article,
    clients: list[str],
    timeout: int,
    device_ids: dict[str, set[str]],
) -> None:
    native_client = clients[0] if isinstance(site, NativeNewsChannel) else ""
    scopes: dict[str, dict[str, Any]] = {}
    jobs: dict[str, Callable[[], dict[str, Any]]] = {}
    for sport in sports:
        scope: dict[str, Any] = {
            "site": site_id,
            "node": site.node,
            "sport": sport,
            "news_id": article.key,
            "sport_match": sport == article.sport,
            "node_selected": site.node in article.nodes,
        }
        if sport not in site.news_sports or LANGUAGES.get(site.news_locale) != article.language:
            label = "应展示" if article.expected(sport, site.node) else "应隐藏"
            if sport not in site.news_sports:
                reason = "该观察端没有开放所选球类栏目，请核对本站栏目配置"
            else:
                reason = f"稿件语言与目标页 {site.news_locale} 不一致，请提供该语种的稿件 ID"
                if not native_client:
                    reason += "，或同时选择原稿语言的站点以核对同组译稿"
            checks.add("站点栏目", label, reason, None, locale=site.news_locale, **scope)
            continue
        scopes[sport] = scope
        jobs[sport] = partial(_public, factory, pack, env, site, article, sport, timeout, device=native_client)
        for client in clients:
            if client in {"android", "ios"}:
                jobs[f"{sport}/{client}"] = partial(
                    evidence.get,
                    "device",
                    f"viewer:{client}",
                    {
                        "object_type": "news",
                        "object_key": article.key,
                        "record_id": article.record_id,
                        "group_id": article.group_id,
                        "site": site_id,
                        "node": site.node,
                        "sport": sport,
                        "language": article.language,
                        "client": client,
                    },
                )
    if not scopes:
        return
    for client in clients:
        if client in {"pc", "h5"} and isinstance(site, MatrixSiteItem):
            jobs[client] = partial(
                visit,
                site.test_url.rstrip("/") + site.news_path,
                api_origin=normalize_origin(env.api_url),
                client=client,
                sports=list(scopes),
                locale=site.news_locale,
                has_tabs=len(site.news_sports) > 1,
                timeout_seconds=timeout,
            )
    results = collect_parallel(jobs)

    @cache
    def comparison_page(current: str) -> set[str]:
        other = "football" if current == "basketball" else "basketball"
        page = results.get(other)
        if page is None:
            # The user selected just one tab. Only fetch the other first page for
            # unexplained keys, sharing it between PC, H5 and repeated observations.
            read = partial(_public, factory, pack, env, site, article, other, timeout, first_only=True)
            page = collect_parallel({other: read})[other]
        return page["page_keys"] if isinstance(page, dict) and page["scoped"] else set()

    for sport, scope in scopes.items():
        expected = article.expected(sport, site.node)
        label = "应展示" if expected else "应隐藏"
        public = results[sport]
        devices = device_ids.setdefault(sport, set())
        for source in ["api", *clients]:
            browser = source in {"pc", "h5"}
            data = public if source == "api" else results[source if browser else f"{sport}/{source}"]
            source_label = f"{native_client.upper()} API" if source == "api" and native_client else source.upper()
            if isinstance(data, Unavailable):
                checks.add(source_label, label, str(data), None, role="viewer", **scope)
                continue
            ok: bool | None
            extra: dict[str, Any] = {}
            if source == "api":
                extra = {key: data[key] for key in ("source_ref", "exact_query", "first_page", "total")}
                ok = data["identity"] and data["visible"] == expected and data["scoped"]
                actual = "可见" if data["visible"] else "精查无此稿"
                if not data["identity"]:
                    actual = "记录 id、标题、球类、上线网站、语言或翻译组不一致"
                elif not ok:
                    actual = (
                        "误展示"
                        if data["visible"] and not expected
                        else ("返回了其他球类或语言的资讯" if not data["scoped"] else "漏展示")
                    )
            elif browser and isinstance(site, MatrixSiteItem):
                _web_checks(
                    checks,
                    data,
                    public,
                    len(scopes) > 1,
                    site,
                    article,
                    source,
                    scope,
                    expected,
                    label,
                    comparison_page,
                )
                continue
            else:
                device = data.get("device_id")
                if (
                    data.get("platform") != source
                    or data.get("native") is not True
                    or not isinstance(device, str)
                    or not device.strip()
                    or device in devices
                    or type(data.get("visible")) is not bool
                ):
                    ok, actual = None, "缺少独立原生设备观察"
                else:
                    devices.add(device)
                    ok = data["visible"] == expected and (
                        not data["visible"] or normalize_title(str(data.get("title", ""))) == article.title
                    )
                    actual = ("可见 · 标题一致" if ok else "展示或标题不符") if data["visible"] else "未展示"
                    extra = {key: data[key] for key in ("source_ref", "version_ref")}
                    extra["device_ref"] = stable_digest(device)[:12]
            checks.add(
                source_label, label, actual, ok, role="viewer", observed_ms=data.get("observed_ms"), **scope, **extra
            )


def _translated_article(
    source: Article,
    language: str,
    query: Callable[[dict[str, Any]], tuple[list[dict[str, Any]], int]],
) -> Article:
    """The CMS ignores groupId as a filter. Resolve it locally and reconfirm the exact translated row."""
    rows, total = query({"language": language, "current": 1, "size": 50, "sport_live_news_show": "1", "audit_status": 1})
    if len(rows) != total:
        raise Unavailable("译稿列表不完整，不能确认同组记录唯一")
    variants = [
        row for row in rows
        if str(row.get("groupId")) == source.group_id and str(row.get("language")) == language
    ]
    if len(variants) != 1:
        raise Unavailable("未唯一匹配到同组同语种的上线译稿")
    candidate = Article.from_admin(variants[0])
    if candidate.record_id == source.record_id or candidate.key == source.key or len(candidate.key) > 240:
        raise Unavailable("译稿缺少独立记录标识")
    exact, count = query({"news_id": candidate.key, "current": 1, "size": 3})
    if count != 1 or len(exact) != 1 or Article.from_admin(exact[0]) != candidate:
        raise Unavailable("译稿精查与后台列表不一致")
    if candidate.sport != source.sport or candidate.nodes != source.nodes:
        raise Unavailable("译稿与原稿的球类或上线网站不一致，需单独核对")
    return candidate


def check_news(
    checks: Checks,
    pack: ProjectPackConfig,
    env: EnvironmentProfile,
    params: dict[str, Any],
    auth: dict[str, str],
    factory: HttpFactory,
    visit: Callable[..., dict[str, Any]],
    evidence: Evidence,
    timeout: int,
    after_admin: Callable[[], None] | None = None,
    *,
    native_channels: dict[str, NativeNewsChannel],
) -> None:
    sites = site_map(pack, env)
    aliases = site_aliases(sites)
    requested = names(params.get("sites", params.get("site", params.get("node"))), ["g3_tv"])
    if not all(item in aliases for item in requested):
        raise Unavailable("站点映射缺失或 node 对应多个站点，请指定具体站点")
    keys = list(dict.fromkeys(aliases[n] for n in requested))
    if "site" in params and "sites" in params:
        raise Unavailable("请使用一个站点选择范围，不能同时指定 site 与 sites")
    if "node" in params and any(sites[k].node != params["node"] for k in keys):
        raise Unavailable("指定的 node 与目标站点映射不一致")
    first = sites[keys[0]]
    if sum(field in params for field in ("sports", "sport", "sportType")) > 1:
        raise Unavailable("请使用一个球类选择范围，不能重复指定球类")
    selected = params.get("sports", params.get("sport", params.get("sportType")))
    if type(selected) is int:
        selected = sport_name(selected)
    sports = list(dict.fromkeys(sport_name(v) for v in names(selected, list(first.news_sports), maximum=2)))
    clients = clients_for(params)
    key = params.get("news_id", "")
    if not isinstance(key, str) or len(key) > 240 or key.strip() != key or any(ord(c) < 32 for c in key):
        raise Unavailable("无效的 news_id")
    if not auth.get("Cookie"):
        raise Unavailable("没有后台资讯列表的只读会话")
    for url, path in [(env.admin_url, ADMIN_QUERY), (env.api_url, VISIBLE_LIST)]:
        if (
            normalize_origin(url) != url.rstrip("/")
            or url.rstrip("/") not in pack.target_boundary.allowed_origins
            or url.rstrip("/") in pack.target_boundary.prod_origins
            or path not in pack.target_boundary.allowed_read_post_paths
        ):
            raise Unavailable("后台或公开查询不在本环境只读范围内")
    form: dict[str, Any] = {"current": 1, "size": 3 if key else 30}
    if key:
        form["news_id"] = key
    else:
        form.update({"language": LANGUAGES[first.news_locale], "sport_live_news_show": "1", "audit_status": 1})
        if len(sports) == 1:
            form["sportType"] = sports[0]
    variants: dict[str, Article] = {}
    variant_errors: dict[str, str] = {}
    refs = params.get("news_variant_refs", [])
    if not isinstance(refs, list) or not all(isinstance(ref, str) and ":" in ref for ref in refs):
        raise Unavailable("无效的译稿复测标识")
    pinned = dict(item.split(":", 1) for item in refs)
    if len(pinned) != len(refs) or any(
        loc not in LANGUAGES or not re.fullmatch(r"[0-9a-f]{64}", ref) for loc, ref in pinned.items()
    ):
        raise Unavailable("译稿复测标识重复或无效")
    try:
        with factory(timeout) as admin_client:
            def query(values: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
                response = admin_client.post(
                    env.admin_url.rstrip("/") + ADMIN_QUERY,
                    data=values,
                    follow_redirects=False,
                    headers={**auth, "X-Requested-With": "XMLHttpRequest"},
                )
                return read_page(response, pack.target_boundary.max_response_bytes)

            rows, total = query(form)
            if key and total != 1:
                raise Unavailable("后台返回默认页或目标不唯一")
            article = choose_article(rows, key, LANGUAGES[first.news_locale], sports, first.node)
            if params.get("news_record_id") and str(params["news_record_id"]) != article.record_id:
                raise Unavailable("该 news_id 对应的后台记录已变化，请重新核对目标")
            locales = {sites[k].news_locale for k in keys}
            if params.get("locale"):
                locales.intersection_update([params["locale"]])
            # Keep an explicit single-language target exact. Only expand a multilingual comparison
            # anchored in the source language, never substitute a translation for the only requested ID.
            if article.language not in {LANGUAGES.get(loc) for loc in locales}:
                locales.clear()
            if set(pinned) - locales or any(LANGUAGES.get(loc) == article.language for loc in pinned):
                raise Unavailable("复测语言与原稿或已选择的站点不符")
            for locale in sorted(locales):
                language = LANGUAGES.get(locale)
                if not language or language == article.language:
                    continue
                try:
                    variant = _translated_article(article, language, query)
                    ref = stable_digest([variant.group_id, variant.key, variant.record_id])
                    if locale in pinned and pinned[locale] != ref:
                        raise Unavailable("该语种的译稿标识已变化，请重新核对目标")
                    variants[locale] = variant
                    pinned[locale] = ref
                except Unavailable as exc:
                    variant_errors[locale] = str(exc)
                except httpx.HTTPError:
                    variant_errors[locale] = "译稿后台查询暂不可用"
    finally:
        if after_admin:
            after_admin()
    checks.target.update(
        {
            "news_id": article.key,
            "record_id": article.record_id,
            "language": article.language,
            "sport": article.sport,
            "nodes": sorted(article.nodes),
            "sites": keys,
            "clients": clients,
            "sports": sports if selected is not None else sorted({s for k in keys for s in sites[k].news_sports}),
        }
    )
    checks.add(
        "内容管理 / 资讯列表",
        "已上线的同一篇资讯",
        "已按记录确认球类和上线网站",
        True,
        role="admin",
        news_id=article.key,
        sport=article.sport,
        source_ref=stable_digest(
            [
                article.record_id,
                article.key,
                article.group_id,
                article.language,
                article.title,
                article.sport,
                sorted(article.nodes),
            ]
        )[:16],
    )
    web_clients = [c for c in clients if c in {"pc", "h5"}]
    if pinned:
        checks.target["news_variant_refs"] = sorted(f"{locale}:{ref}" for locale, ref in pinned.items())
    device_ids: dict[str, set[str]] = {}
    for site_id in keys:
        site = sites[site_id]
        if params.get("locale") and params["locale"] != site.news_locale:
            checks.add("站点语言", "目标语种资讯页", "该站点未配置所请求的语种入口", None, site=site_id)
            continue
        if site.news_locale in variant_errors:
            checks.add("内容管理 / 译稿", "同组同语种的上线译稿", variant_errors[site.news_locale], None,
                       role="admin", site=site_id, node=site.node, locale=site.news_locale)
            continue
        local = variants.get(site.news_locale, article)
        if local is not article:
            checks.add("内容管理 / 译稿", "同组同语种的上线译稿", f"已核对 {local.key}", True,
                       role="admin", site=site_id, node=site.node, locale=site.news_locale, news_id=local.key,
                       source_ref=pinned[site.news_locale][:16])
        requested_sports: list[str] = sports if selected is not None else list(site.news_sports)
        _observe_site(
            checks, pack, env, factory, visit, evidence, site_id, site, requested_sports, local, web_clients,
            timeout, device_ids,
        )
        for sport in requested_sports:
            if sport not in site.news_sports or LANGUAGES.get(site.news_locale) != local.language:
                continue
            reconcile(
                checks,
                evidence,
                params,
                {
                    "object_type": "sports_news",
                    "object_key": local.record_id,
                    "news_id": local.key,
                    "site": site_id,
                    "node": site.node,
                    "sport": sport,
                    "language": local.language,
                },
            )
    # A single app observation cannot stand in for multiple websites, or vice versa.
    for client in clients:
        if client in web_clients:
            continue
        channel = native_channels.get(client)
        if not channel:
            reason = "iPhone 待接入 Windows 真机并确认 node" if client == "ios" else "缺少原生应用 node 映射"
            checks.add(client.upper(), "独立原生渠道", reason, None, role="viewer", client=client)
            continue
        if params.get("locale") and params["locale"] != channel.news_locale:
            checks.add(client.upper(), "目标语种资讯页", "该应用未配置所请求的语种", None, client=client)
            continue
        _observe_site(
            checks, pack, env, factory, visit, evidence, "app", channel,
            sports if selected is not None else list(channel.news_sports), article, [client], timeout, device_ids,
        )
