"""Only counts of generated markers cross the disposable browser boundary."""

from contextlib import asynccontextmanager
import logging
import os
import secrets
from app.services.eval.care import PORTAL


CASES = frozenset({"RBA-07", "RBA-08", "NTF-02"})


def seat_phases(project, journey):
    chosen = set(journey)
    if browser_options(project, chosen):
        return [(chosen - CASES, False), (chosen & CASES, True)]
    return [(chosen, False)]


def browser_options(project, journey):
    """Full Chrome supports per-context notifications where headless shell denies them."""
    if set(journey).intersection(CASES) and os.getenv(f"QA_CARE_NOTIFICATION_BROWSER_{project}") == "chrome":
        return {"channel": "chrome", "headless": True}
    return {}


@asynccontextmanager
async def notices(pages, marker):
    if not marker.startswith("QA5-") or not pages:
        raise ValueError("unbound notification probe")
    ctx = pages[0].context
    origin = PORTAL.rstrip("/")
    key = "__qaNotice" + secrets.token_hex(12)
    installed = []
    try:
        if any(p.context != ctx or not p.url.startswith(PORTAL + "staff/") for p in pages):
            raise ValueError("unexpected notice context")
        await ctx.grant_permissions(["notifications"], origin=origin)
        for p in pages:
            ok = await p.evaluate(
                """([key,marker,origin])=>{
                if(location.origin!==origin||!location.pathname.startsWith('/staff/')||
                   !window.Notification||Notification.permission!=='granted'||window[key])return false;
                const Original=window.Notification;
                const counts={matched:0,shown:0,trusted_click:0};
                const watch=new Proxy(Original,{
                    get(t,k){const v=Reflect.get(t,k,t);
                      return k==='requestPermission'&&typeof v==='function'?v.bind(t):v},
                    construct(t,args){
                        const n=Reflect.construct(t,args);
                        if([n.title,n.body].some(s=>typeof s==='string'&&s.includes(marker))){
                            counts.matched++;
                            n.addEventListener('show',()=>counts.shown++,{once:true});
                            n.addEventListener('click',e=>{if(e.isTrusted)counts.trusted_click++},{once:true});
                        }
                        return n
                    }
                });
                window.Notification=watch;
                if(window.Notification!==watch)return false;
                window[key]=stop=>{
                    if(stop){if(window.Notification===watch)window.Notification=Original;delete window[key]}
                    return {...counts}
                };
                return true
            }""",
                [key, marker, origin],
            )
            if ok:
                installed.append(p)

        async def read():
            result = dict(armed=len(installed), available=0, matched=0, shown=0, trusted_click=0)
            for page in installed:
                if page.is_closed() or not page.url.startswith(PORTAL + "staff/"):
                    continue
                try:
                    values = await page.evaluate("key=>window[key]?.(false)", key)
                except Exception:
                    continue
                fields = ("matched", "shown", "trusted_click")
                if isinstance(values, dict) and all(type(values.get(k)) is int and values[k] >= 0 for k in fields):
                    result["available"] += 1
                    for k in fields:
                        result[k] += values[k]
            return result

        yield read
    finally:
        for p in installed:
            if not p.is_closed() and p.url.startswith(PORTAL + "staff/"):
                try:
                    await p.evaluate("key=>window[key]?.(true)", key)
                except Exception as exc:
                    # The page may have navigated during cleanup. Never log page content.
                    logging.getLogger(__name__).warning("Notification probe cleanup failed (%s)", type(exc).__name__)
        await ctx.clear_permissions()
