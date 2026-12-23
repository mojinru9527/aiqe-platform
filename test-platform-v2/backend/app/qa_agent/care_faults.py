"""Target-local CDP fault injection. Never change the OS network or any global setting."""

from contextlib import asynccontextmanager

from app.core.target_env import care_entry_url, care_ticket_url

ENTRY = care_entry_url()
TICKET = care_ticket_url()


def attach(evaluate, cdp, events):
    @asynccontextmanager
    async def fault(kind):
        if kind not in {"offline", "ticket"} or not await evaluate(
            "location.href==='" + ENTRY + "'&&document.visibilityState==='visible'"
        ):
            raise ValueError("unbound target")
        if kind == "offline":
            method = "Network.emulateNetworkConditions"
            base = dict(latency=0, downloadThroughput=-1, uploadThroughput=-1)
            enable, reset = dict(base, offline=True), dict(base, offline=False)
        else:
            method = "Network.setBlockedURLs"
            enable, reset = {"urls": [TICKET, TICKET + "?*"]}, {"urls": []}
        events.ticket_ids = set()
        events.ticket_failures = 0
        try:
            cdp(method, enable)
            yield lambda: events.ticket_failures
        finally:
            events.ticket_ids = None
            cdp(method, reset)

    async def tap_field(x, y):
        guard = f"""(()=>{{const f=document.querySelectorAll('iframe');
            if(location.href!=={ENTRY!r}||document.visibilityState!=='visible'||f.length!==1)return false;
            return document.elementFromPoint({x:f},{y:f})===f[0]}})()"""
        if not await evaluate(guard):
            raise ValueError("target changed")
        cdp("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        cdp("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    evaluate.tap_field = tap_field
    evaluate.care_fault = fault
