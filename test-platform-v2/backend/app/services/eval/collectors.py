"""Read-only Test5 observations. One immutable set of observations per dispatch."""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any

import httpx

from app.qa_agent.mobile_page import BrowserEvents, capture
from app.qa_agent.verification.news import (
    LANGUAGES,
    VISIBLE_LIST,
    Unavailable,
    aggregate_query_body,
    query_body,
    read_page,
    selected_nodes,
    sport_name,
)
from app.services.eval.mobile_h5 import PHASES, _context


def api_snapshot(pack_slug: str) -> dict:
    pack, env, site = _context(pack_slug)
    language = LANGUAGES[site.news_locale]
    headers = {**pack.target_boundary.default_headers, "node": site.node, "Accept-Language": site.news_locale}
    result: dict[str, dict] = {}
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        for phase, sport in (*PHASES, ("aggregate", "all")):
            body = aggregate_query_body(language) if sport == "all" else query_body(language, sport)
            entry: dict[str, Any] = {
                "observed_ms": int(time.time() * 1000),
                "path": VISIBLE_LIST,
                "node": site.node,
                "query_sport": sport,
                "language": language,
            }
            result[phase] = entry
            try:
                response = client.post(env.api_url.rstrip("/") + VISIBLE_LIST, headers=headers, json=body)
                entry.update(status=response.status_code, sha256=hashlib.sha256(response.content).hexdigest())
                rows, _ = read_page(response, pack.target_boundary.max_response_bytes, size=15)
                entry["rows"] = [
                    {
                        "id": str(r.get("news_id") or "").strip(),
                        "title": str(r.get("sport_live_news_title") or "").strip()[:500],
                        "sport": sport_name(r.get("sportType")),
                        "language": str(r.get("language", "")),
                        "nodes": sorted(selected_nodes(r.get("nodes"))),
                    }
                    for r in rows
                ]
            except (httpx.HTTPError, Unavailable, ValueError, TypeError) as exc:
                entry["error"] = type(exc).__name__
    return result


async def _desktop(url: str, *, news: bool = True) -> dict:
    from playwright.async_api import async_playwright

    obs: dict[str, Any] = {
        "client_evidence": {"client_kind": "desktop_chromium", "real_device": False, "device_model": "Desktop Chromium"}
    }
    events = BrowserEvents(obs, url)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1366, "height": 880}, locale="en-US")
            session = await page.context.new_cdp_session(page)
            for name in (
                "Network.responseReceived",
                "Network.requestWillBeSent",
                "Network.loadingFailed",
                "Network.loadingFinished",
                "Network.webSocketFrameError",
                "Runtime.exceptionThrown",
                "Runtime.consoleAPICalled",
            ):
                session.on(name, lambda params, method=name: events.receive({"method": method, "params": params}))
            await session.send("Network.enable")
            await session.send("Runtime.enable")
            obs.update(console_observed=True, network_observed=True)
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(1200)

            async def screenshot(_: dict) -> bytes:
                return await page.screenshot(timeout=5000)

            await capture(obs, url, page.evaluate, screenshot, news=news, settle=6)
        finally:
            await browser.close()
    return obs


def browser_snapshot(client: str, url: str, owner: str) -> dict:
    from app.qa_agent.mobile_devices import visit_browser_on_client

    if client == "desktop_chromium":
        return asyncio.run(_desktop(url))
    return visit_browser_on_client(url, client_target=client, owner=owner, timeout_seconds=45, news=True)
