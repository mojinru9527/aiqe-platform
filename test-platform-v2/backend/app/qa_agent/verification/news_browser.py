"""Read an isolated, unauthenticated news list without following article or ad links."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.verification.checks import Unavailable, now_ms
from app.qa_agent.verification.news import VISIBLE_LIST

_LINKS = 'a[href*="/news/detail/"]:visible'
_EMPTY = '.news > .noRecords:visible, .news .ant-empty:visible, [data-testid="news-empty"]:visible'
_READ_LINKS = r"""anchors => anchors.filter(a => a.origin === location.origin &&
    /\/news\/detail\/[^/]+\/?$/.test(a.pathname) && getComputedStyle(a).visibility === 'visible')
    .map(a => {
      const visible = Array.from(a.querySelectorAll('*')).filter(x =>
        !x.children.length && x.getClientRects().length && x.innerText.trim());
      return { key: decodeURIComponent(a.pathname.split('/').filter(Boolean).pop()),
               title: (visible[0] || a).innerText.trim() };
    })"""


def _observed_node(nodes: set[str]) -> str | None:
    """A server-rendered landing page may only send the general request, without a list POST."""
    if not nodes:
        return None
    # An empty or inconsistent node is never equivalent to an unobserved header.
    return next(iter(nodes)) if len(nodes) == 1 else ""


def visit_news(
    url: str,
    *,
    api_origin: str,
    client: str,
    sports: list[str],
    locale: str,
    has_tabs: bool,
    timeout_seconds: int,
) -> dict[str, Any]:
    from playwright.sync_api import TimeoutError as BrowserTimeout
    from playwright.sync_api import sync_playwright

    origin = normalize_origin(url)
    mobile = client == "h5"
    deadline = time.monotonic() + timeout_seconds
    requests: list[tuple[str, str]] = []
    nodes: set[str] = set()

    def remaining() -> int:
        ms = int(1000 * (deadline - time.monotonic()))
        if ms <= 0:
            raise Unavailable("等待资讯列表超时")
        return ms

    def route_request(route: Any) -> None:
        req = route.request
        path, host = urlsplit(req.url).path, normalize_origin(req.url)
        if host == origin and req.method == "GET" and req.resource_type in ("document", "script", "stylesheet", "font"):
            route.continue_()
            return
        if host == api_origin:
            if req.method == "GET" and path == "/account-service/ee/client/general" and "node" in req.headers:
                nodes.add(req.headers["node"])
            if req.method == "POST" and path == VISIBLE_LIST:
                body = req.post_data_json or {}
                filters = {q.get("key"): q.get("value1") for q in body.get("queryList", [])}
                requests.append((req.headers.get("node", ""), filters.get("sportType", "")))
                nodes.add(requests[-1][0])
                route.continue_()
                return
            if req.method == "OPTIONS" or (
                req.method == "GET"
                and path in ("/account-service/ee/client/general", "/camel-service/ee/news_kind/list")
            ):
                route.continue_()
                return
        route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, timeout=remaining())
        try:
            ctx = browser.new_context(
                viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 900},
                is_mobile=mobile,
                has_touch=mobile,
                locale=locale,
                service_workers="block",
            )
            ctx.route("**/*", route_request)
            # Keep the read-only socket route disconnected without triggering the site's retry loop.
            ctx.route_web_socket("**/*", lambda _ws: None)
            page = ctx.new_page()
            resp = page.goto(url, wait_until="domcontentloaded", timeout=remaining())
            if not resp or resp.status != 200 or normalize_origin(page.url) != origin:
                raise Unavailable("资讯页加载失败或跳离当前站点")
            if urlsplit(page.url).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
                raise Unavailable("页面跳转到其他栏目")

            def select(sport: str) -> None:
                selector = f".newsSportTab-{sport}"
                tab = page.locator(f"{selector}:visible").first
                for attempt in range(2):
                    tab.click(timeout=remaining())
                    try:
                        page.locator(f"{selector}.newsSportTab-active:visible").first.wait_for(
                            timeout=min(2500, remaining())
                        )
                        break
                    except BrowserTimeout:
                        if attempt:
                            raise Unavailable("未能切换到目标球类") from None

            def observe(sport: str, phase: str) -> dict[str, Any]:
                # Hydration can replace the entire server-rendered list. Keep the first stable view.
                previous = None
                stable_since = time.monotonic()
                while True:
                    links = page.locator(_LINKS).evaluate_all(_READ_LINKS)
                    empty = not links and page.locator(_EMPTY).count() > 0
                    current = (links, empty, len(requests), frozenset(nodes))
                    if current != previous:
                        stable_since = time.monotonic()
                        previous = current
                    if (links or empty) and time.monotonic() - stable_since >= 1:
                        break
                    page.wait_for_timeout(min(150, remaining()))
                if has_tabs and not page.locator(f".newsSportTab-{sport}.newsSportTab-active:visible").count():
                    raise Unavailable("资讯列表球类已变化")
                return {
                    "url": page.url,
                    "client": client,
                    "locale": page.locator("html").get_attribute("lang"),
                    "phase": phase,
                    "observed_ms": now_ms(),
                    "sport": sport,
                    "node": _observed_node(nodes),
                    "node_source": "list" if requests else "general" if nodes else "unobserved",
                    "request_sport": requests[-1][1] if requests else None,
                    "links": links,
                    "empty": empty,
                }

            if not has_tabs:
                return {"views": [observe(sports[0], "initial")]}
            active = page.locator(".newsSportTab-active:visible").first
            active.wait_for(state="visible", timeout=remaining())
            classes = (active.get_attribute("class") or "").split()
            order = [s for s in ("football", "basketball") if f"newsSportTab-{s}" in classes]
            if len(order) != 1:
                raise Unavailable("无法识别首屏选中的球类")
            first = order[0]
            if sports == [first]:
                return {"views": [observe(first, "initial")]}
            other = "basketball" if first == "football" else "football"
            views = []
            for sport, phase in [(first, "initial"), (other, "switched"), (first, "returned")]:
                if phase == "returned" and first not in sports:
                    break
                try:
                    if phase != "initial":
                        select(sport)
                    view = observe(sport, phase)
                    if sport in sports:
                        views.append(view)
                except Exception as exc:
                    # Never discard a first-view failure when a later switch times out.
                    views.append(
                        {
                            "sport": sport if sport in sports else sports[0],
                            "phase": phase,
                            "error": str(exc) if isinstance(exc, Unavailable) else "未能读取球类切换结果",
                        }
                    )
                    break
            return {"views": views}
        finally:
            browser.close()
