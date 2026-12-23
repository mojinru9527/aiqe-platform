"""Shared Chromium / WebKit observations. Retain counts and paths, never raw console text or query strings."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from app.core.target_env import (
    care_entry_url,
    care_portal_root,
    care_portal_url,
    care_support_prefix,
    target_web_url,
)


care_observer: ContextVar[Callable[..., Awaitable[None]] | None] = ContextVar("care_observer", default=None)


def test_tab_matches(url: str, target: str) -> bool:
    tabs = {
        care_entry_url(),
        target_web_url() + "/q/news",
        care_portal_root(),
    }
    return same_origin(url, target) or (target in tabs and url.partition("#")[0] in tabs)


def same_origin(url: str, target: str) -> bool:
    if url == target == "about:blank":
        return True
    a, b = urlsplit(url), urlsplit(target)
    return a.scheme in {"http", "https"} and (a.scheme, a.netloc) == (b.scheme, b.netloc)


def _resource(url: str) -> str:
    parts = urlsplit(url)
    # Do not persist arbitrary route segments, user IDs or signed URLs.
    path = parts.path if re.fullmatch(r"/(?:_next/static/)?[\w./%-]+\.(?:css|js|woff2?|svg)", parts.path) else ""
    return (parts.hostname or "") + path[:200]


class BrowserEvents:
    def __init__(self, obs: dict, url: str):
        self.obs = obs
        self.url = url
        self.requests: dict[str, str] = {}
        self.ticket_ids: set[str] | None = None
        self.ticket_failures = 0
        self.last_error = ""
        self.repeats = 0
        self.reset()

    def reset(self) -> None:
        self.requests.clear()
        self.last_error = ""
        self.repeats = 0
        self.obs.update(
            http_status=0,
            http_observed=False,
            failed_requests=[],
            console_errors=[],
            cancelled_requests=0,
            xhr_requests=[],
            responses=0,
        )

    def receive(self, message: dict) -> None:
        method = message.get("method")
        params = message.get("params") or {}
        obs = self.obs
        rid = str(params.get("requestId") or "")
        kind = params.get("type", "")
        if self.ticket_ids is not None and rid:
            from app.qa_agent.care_faults import TICKET

            if method == "Network.requestWillBeSent":
                requested = params.get("request", {}).get("url", "").partition("?")[0]
                if requested == TICKET:
                    self.ticket_ids.add(rid)
                else:
                    self.ticket_ids.discard(rid)
            elif method == "Network.loadingFailed" and rid in self.ticket_ids:
                self.ticket_ids.discard(rid)
                if params.get("blockedReason") == "inspector":
                    self.ticket_failures += 1
        if method == "Network.requestWillBeSent":
            self.requests[rid] = _resource(params.get("request", {}).get("url", ""))
        elif method == "Network.loadingFinished":
            self.requests.pop(rid, None)
        elif method == "Network.loadingFailed":
            resource = self.requests.pop(rid, "")
            if params.get("canceled") or params.get("cancelled"):
                obs["cancelled_requests"] += 1
            else:
                reason = str(params.get("errorText") or "")
                code = reason if re.fullmatch(r"net::ERR_[A-Z_]{1,60}", reason) else "transport"
                obs["failed_requests"].append({"url": resource, "type": kind, "reason": code})
        elif method == "Network.responseReceived":
            response = params.get("response") or {}
            url = str(response.get("url") or "")
            if not url.startswith(("http:", "https:")):
                return
            status = int(response.get("status") or 0)
            obs["responses"] += 1
            if (
                kind == "Document"
                and url.startswith(care_support_prefix())
                and self.url == care_entry_url()
            ):
                obs["care_frame_http"] = status
            if kind == "Document" and same_origin(url, self.url) and status >= 100 and not obs["http_observed"]:
                requested = urlsplit(self.url).path.rstrip("/")
                actual = urlsplit(url).path.rstrip("/")
                if actual == requested or (requested == "/en" and not actual):
                    obs.update(http_status=status, http_observed=True)
            if status >= 400:
                obs["failed_requests"].append({"url": _resource(url), "status": status, "type": kind})
            if kind in {"XHR", "Fetch"} and len(obs["xhr_requests"]) < 40:
                parts = urlsplit(url)
                obs["xhr_requests"].append(
                    {"url": (parts.hostname or "") + parts.path[:160], "status": status, "type": kind.lower()}
                )
        elif method == "Console.messageAdded":
            item = params.get("message") or {}
            self.last_error = ""
            self.repeats = 1
            if item.get("level") == "error":
                source = item.get("source")
                category = source if source in ("network", "javascript", "security", "css") else "console"
                if "websocket" in str(item.get("text", "")).lower():
                    category = "websocket"
                self.last_error = category
                obs["console_errors"].append(category)
        elif method == "Console.messageRepeatCountUpdated" and self.last_error:
            count = min(int(params.get("count") or 0), 10000)
            obs["console_errors"].extend([self.last_error] * max(0, count - self.repeats))
            self.repeats = max(count, self.repeats)
        elif method == "Runtime.exceptionThrown":
            obs["console_errors"].append("javascript")
        elif method == "Runtime.consoleAPICalled" and kind == "error":
            obs["console_errors"].append("console")
        elif method == "Network.webSocketFrameError":
            obs["console_errors"].append("websocket")


# CSS loss may leave scrollWidth unchanged. Check linked sheets and the actual hit target of navigation.
READ_PAGE = r"""(() => {
 const visible = el => { const r=el.getBoundingClientRect();
   if (!(r.width>0 && r.height>0 && r.bottom>0 && r.top<innerHeight && r.right>0 && r.left<innerWidth))return false;
   for(let p=el; p; p=p.parentElement){
     const css=getComputedStyle(p);
     if(css.visibility==='hidden'||css.display==='none'||css.opacity==='0')return false;
     if(p===el)continue;
     const clip=p.getBoundingClientRect();
     if(css.overflowX!=='visible'&&(r.left>=clip.right||r.right<=clip.left))return false;
     if(css.overflowY!=='visible'&&(r.top>=clip.bottom||r.bottom<=clip.top))return false;
   }
   return true; };
 const imgs=[...document.images].filter(i=>i.currentSrc);
 const sheets=[...document.querySelectorAll('link[rel~="stylesheet"]')].filter(
   el=>!el.disabled && (!el.media || matchMedia(el.media).matches));
 const missingSheet=el=>!el.sheet || performance.getEntriesByName(el.href).at(-1)?.responseStatus>=400;
 const tabs=[...document.querySelectorAll('.newsSportTab-active,.sportCategory-itemActive')].filter(visible);
 const tab=tabs[0];
 const sport=tab?.classList.contains('newsSportTab-football')?'football':
   tab?.classList.contains('newsSportTab-basketball')?'basketball':tab?.innerText.trim().toLowerCase();
 const covered=tabs.some(t=>{const r=t.getBoundingClientRect();
   const top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
   return !top || !t.contains(top) || r.height>innerHeight/3;});
 const links=[...document.links].filter(a=>a.origin===location.origin && a.pathname.startsWith('/news/detail/')
   && a.getClientRects().length && getComputedStyle(a).visibility!=='hidden').slice(0,15);
 const ids=links.map(a=>a.pathname.slice('/news/detail/'.length).replace(/\/$/,''));
 const meta=document.querySelector('meta[name=viewport]')?.content || '';
 const sw=document.documentElement.scrollWidth, vw=innerWidth;
 const visibleImgEls=[...document.images].filter(visible);
 const visibleImages=visibleImgEls.slice(0,30).map((i,idx)=>{
   const src=i.currentSrc||i.getAttribute('src')||'';
   let host='';
   let path='';
   try{const u=new URL(src,location.href);host=u.hostname;path=u.pathname;}catch(_e){}
   const status=!src?'not_loaded':i.complete?(i.naturalWidth>0?'loaded':'failed'):'pending';
   return {index:idx,host,path_len:path.length,loading:i.loading||'eager',
     complete:!!i.complete,natural_width:i.naturalWidth||0,status};
 });
 return JSON.stringify({final_url:location.href, title:document.title, dir:document.documentElement.dir,
   text:(document.body?.innerText || '').slice(0,20000), visible:document.visibilityState==='visible',
   undefined_iframes:[...document.querySelectorAll('iframe')].filter(i=>i.src.includes('://undefined/')).map(()=>'undefined'),
   mobile_checks:{locale:document.documentElement.lang,viewport_width:vw,viewport_height:innerHeight,scroll_width:sw,horizontal_overflow:sw>vw+2,
     overflow_px:Math.max(0,sw-vw),device_pixel_ratio:devicePixelRatio,viewport_meta:meta,has_viewport_meta:!!meta,
     viewport_cover:meta.includes('viewport-fit=cover'),stylesheet_count:sheets.length,
     missing_stylesheets:sheets.filter(missingSheet).length,nav_visible:!!tab && !covered,
     broken_image_count:imgs.filter(i=>i.complete&&!i.naturalWidth).length,total_image_count:imgs.length,
     pending_visible_images:imgs.filter(i=>!i.complete&&visible(i)).length,
     visible_images:visibleImages,
     pending_hosts:[...new Set(imgs.filter(i=>!i.complete&&visible(i)).map(i=>
       new URL(i.currentSrc,location.href).hostname))].slice(0,8),
     video_count:document.querySelectorAll('video').length,
     video_error_count:[...document.querySelectorAll('video')].filter(v=>v.error).length,
     dom_content_loaded_ms:Math.round(performance.getEntriesByType('navigation')[0]?.domContentLoadedEventEnd||0),
     user_agent:navigator.userAgent,active_sport:sport,
     matches:[...document.links].filter(a=>a.origin===location.origin &&
       a.pathname.startsWith(sport==='basketball'?'/basketball/game/':'/football/match-')).length},
   care:location.origin==='__CARE_ORIGIN_INIT__'?{
     resumed:!!localStorage.getItem('care-activated'),
     handoff:[...document.querySelectorAll('button')].some(b=>visible(b)&&!b.disabled&&
       (/^(?:联系)?人工客服$|talk to an agent|live agent|human (agent|support)/i.test(b.innerText.trim())
        || /contact (customer service|support)/i.test(b.innerText))),
     input:[...document.querySelectorAll('textarea')].find(b=>visible(b)&&!b.disabled)?.maxLength,
     bot:/VIP\s*(助手|Assistant)/i.test(document.body.innerText),
     uiVariant:/(?:支持|support|在线客服)/i.test(document.body.innerText)?'support':"other"
   }:null,
   news:{path:location.pathname,locale:document.documentElement.lang,sport,ids,
         titles:links.map(a=>(a.querySelector('.news-items-title,h3,h2')?.innerText||'').trim().slice(0,500)),
         placeholders:ids.filter((id,i)=>/this is title/i.test(links[i].innerText))}});
})()"""

_INITIAL_CARE_ORIGIN = care_portal_url()
READ_PAGE = READ_PAGE.replace("'__CARE_ORIGIN_INIT__'", json.dumps(_INITIAL_CARE_ORIGIN), 1)


def read_page_script() -> str:
    """Return READ_PAGE bound to the active runtime care portal origin."""
    current = care_portal_url()
    if current == _INITIAL_CARE_ORIGIN:
        return READ_PAGE
    return READ_PAGE.replace(json.dumps(_INITIAL_CARE_ORIGIN), json.dumps(current), 1)

Evaluate = Callable[[str], Awaitable[Any]]
Screenshot = Callable[[dict], Awaitable[bytes]]


async def capture(
    obs: dict,
    target: str,
    evaluate: Evaluate,
    screenshot: Screenshot,
    *,
    news: bool,
    settle: float = 3.0,
) -> None:
    """Take the initial observation before touching any tab, and never overwrite it with a later pass."""
    phases = (("initial", "football"), ("switched", "basketball"), ("returned", "football"))
    views: list[dict] = []
    if news:
        obs["news_views"] = views
    for phase, sport in phases if news else phases[:1]:
        try:
            if phase != "initial":
                clicked = await evaluate(
                    f"""(() => {{
                    if (location.origin!=={json.dumps(urlsplit(target).scheme + "://" + urlsplit(target).netloc)}
                        || location.pathname!=='/q/news') return false;
                    const el=document.querySelector('button.newsSportTab-{sport}');
                    if (!el || el.innerText.trim().toLowerCase()!=='{sport}') return false;
                    el.click(); return true; }})()"""
                )
                if not clicked:
                    break
            deadline = time.monotonic() + settle
            previous = None
            first_stable = None
            first_png = None
            stable = False
            timed_out = False
            while True:
                page = json.loads(await evaluate(read_page_script()))
                if not same_origin(page["final_url"], target) or not page.get("visible"):
                    raise RuntimeError("目标站点未在前台显示")
                state = page.pop("news")
                layout = page["mobile_checks"]
                ready = not layout["pending_visible_images"] and not layout["missing_stylesheets"]
                if news:
                    ready = ready and bool(state["ids"]) and state["sport"] == sport
                care = page.get("care")
                if care and not care.get("resumed"):
                    ready = ready and care.get("input") is not None and care.get("bot") and care.get("handoff")
                stable = state == previous
                # Never replace the first settled list while waiting for images or CSS.
                if news and stable and state["ids"] and state["sport"] == sport:
                    if first_stable is None:
                        first_stable = state
                        if not ready:
                            try:
                                first_png = await screenshot(layout)
                            except (RuntimeError, TimeoutError, ValueError):
                                first_png = b""
                if first_stable and state != first_stable:
                    state = first_stable
                    stable = False
                    break
                if time.monotonic() >= deadline:
                    timed_out = not (ready and stable)
                    break
                if ready and stable:
                    break
                previous = state
                await asyncio.sleep(0.65)
            bound_images = []
            for img in layout.get("visible_images") or []:
                item = dict(img)
                if item.get("status") == "pending":
                    item["status"] = "timed_out" if timed_out else "not_loaded"
                bound_images.append(item)
            layout["visible_images"] = bound_images
            layout["observation_timed_out"] = timed_out
            if phase == "initial":
                obs.update(page)
            if news:
                views.append(
                    {
                        **state,
                        "stable": stable,
                        "phase": phase,
                        "observed_ms": int(time.time() * 1000),
                        "nav_visible": layout["nav_visible"],
                        "missing_stylesheets": layout["missing_stylesheets"],
                        "pending_visible_images": layout["pending_visible_images"],
                        "visible_images": bound_images,
                        "observation_timed_out": timed_out,
                    }
                )
            entry_target = care_entry_url()
            try:
                if (page.get("care") or {}).get("resumed") or target == entry_target:
                    png = b""
                else:
                    png = first_png if not stable and first_png is not None else await screenshot(layout)
            except (RuntimeError, TimeoutError, ValueError):
                png = b""
            if phase == "initial":
                obs["screenshot_png"] = png
            if news and png:
                views[-1]["screenshot_sha256"] = hashlib.sha256(png).hexdigest()
                obs.setdefault("phase_screenshots", {})[phase] = png
        except Exception:
            if phase == "initial" and not views:
                raise
            # Preserve opening evidence on a later timeout. Missing phases block the result.
            break
    observer = care_observer.get()
    if observer and target in {
        care_portal_root(),
        care_entry_url(),
    }:
        await observer(obs, evaluate, screenshot)
