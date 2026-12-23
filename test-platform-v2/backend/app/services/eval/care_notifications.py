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


def classify_notice_channel(delivery, *, dom_toast_clicked=False):
    """Distinguish OS/browser Notification clicks from in-page DOM toast clicks."""
    data = delivery if isinstance(delivery, dict) else {}
    shown = data.get("shown") if type(data.get("shown")) is int and data.get("shown") >= 0 else 0
    trusted = (
        data.get("trusted_click")
        if type(data.get("trusted_click")) is int and data.get("trusted_click") >= 0
        else 0
    )
    matched = data.get("matched") if type(data.get("matched")) is int and data.get("matched") >= 0 else 0
    system_verified = shown > 0 and trusted > 0
    return {
        "channel": "system_notification"
        if system_verified
        else "browser_notification_unclicked"
        if matched > 0
        else "dom_toast"
        if dom_toast_clicked
        else "none",
        "system_notification_matched": matched,
        "system_notification_shown": shown,
        "system_notification_trusted_click": trusted,
        "dom_toast_clicked": bool(dom_toast_clicked),
        "system_notification_verified": system_verified,
    }


@asynccontextmanager
async def notices(pages, marker):
    if not marker.startswith("QA5-") or not pages:
        raise ValueError("unbound notification probe")
    ctx = pages[0].context
    origin = PORTAL.rstrip("/")
    key = "__qaNotice" + secrets.token_hex(12)
    installed = []
    phase_snapshots: dict[str, dict[str, int]] = {}
    phase_deltas: dict[str, dict[str, int]] = {}
    last_totals = {"matched": 0, "shown": 0, "trusted_click": 0}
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

        async def _collect():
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

        async def mark(phase: str):
            nonlocal last_totals
            snap = await _collect()
            delta = {k: max(0, snap[k] - last_totals[k]) for k in ("matched", "shown", "trusted_click")}
            phase_snapshots[phase] = {k: snap[k] for k in ("matched", "shown", "trusted_click")}
            phase_deltas[phase] = delta
            last_totals = {k: snap[k] for k in ("matched", "shown", "trusted_click")}
            return dict(delta)

        async def read():
            snap = await _collect()
            if phase_deltas:
                snap["phases"] = {k: dict(v) for k, v in phase_deltas.items()}
                snap["phase_totals"] = {k: dict(v) for k, v in phase_snapshots.items()}
                snap["system_notification_verified"] = snap["shown"] > 0 and snap["trusted_click"] > 0
            return snap

        read.mark = mark  # type: ignore[attr-defined]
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
