"""One extra tab owned by a single running membership test."""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx

from app.qa_agent.safari_care import ENTRY, SUPPORT


async def bind(tap, frame, tag):
    script = "document.body.innerText.includes(" + json.dumps(tag) + ")"
    for i in range(24):
        if await frame(script) is True:
            return
        if i in (4, 12):
            await tap()
        await asyncio.sleep(0.4)
    raise RuntimeError("previous member not bound")


async def read_previous(frame, tap, script):
    """Keep a first-frame leak visible even if a later refresh would mask it."""
    for i in range(12):
        value = await frame(script)
        if isinstance(value, list) and len(value) in (3, 4) and any(value):
            return value
        if value is None and i == 2:
            # The application can close the old widget when A logs out.
            # tap() only opens an unambiguous, visible control with no existing frame.
            await tap()
        await asyncio.sleep(0.4)
    return None


@asynccontextmanager
async def safari_tab(driver, tap, frame, tag):
    origin = await driver.get_current_window_handle()
    if not origin:
        raise ValueError("missing original tab")
    before_handles = None
    get_handles = getattr(driver, "get_window_handles", None)
    if callable(get_handles):
        before_handles = set(await get_handles())
    created = None
    try:
        await driver.switch_to.new_window("tab")
        created = await driver.get_current_window_handle()
        if not created or created == origin or (before_handles is not None and created in before_handles):
            raise ValueError("no independent tab")
        await driver.get(ENTRY)
        await bind(tap, frame, tag)
        await driver.switch_to.window(origin)

        async def read(script):
            if before_handles is not None and await driver.get_current_window_handle() != origin:
                raise ValueError("origin tab lost before reading stale tab")
            await driver.switch_to.window(created)
            try:
                if before_handles is not None and await driver.get_current_window_handle() != created:
                    raise ValueError("stale tab handle mismatch")
                return await read_previous(frame, tap, script)
            finally:
                await driver.switch_to.window(origin)

        yield read
    finally:
        try:
            if created and created != origin:
                await driver.switch_to.window(created)
                if await driver.get_current_window_handle() == created:
                    await driver.close()
        finally:
            await driver.switch_to.window(origin)


def browser_command(http, base, method, **params):
    from websockets.sync.client import connect
    from app.qa_agent.mobile_devices import _cdp_send
    from app.qa_agent.mobile_page import BrowserEvents

    endpoint = http.get(base + "/json/version").json()["webSocketDebuggerUrl"]
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "ws"
        or parsed.netloc != urlsplit(base).netloc
        or not parsed.path.startswith("/devtools/browser")
    ):
        raise ValueError("unbound Android browser")
    with connect(endpoint, open_timeout=5, close_timeout=2, proxy=None) as ws:
        return _cdp_send(ws, 1, "Target." + method, params, BrowserEvents({}, ENTRY), timeout=5)


def new_tab(http, base, existing, background):
    import time

    created = browser_command(http, base, "createTarget", url="about:blank", background=background)["targetId"]
    if created in existing or not re.fullmatch(r"[\w-]+", created):
        raise ValueError("not a new tab")
    try:
        for _ in range(15):
            for page in http.get(base + "/json/list").json():
                if page.get("id") != created or page.get("type") != "page":
                    continue
                endpoint = page.get("webSocketDebuggerUrl", "")
                addr = urlsplit(endpoint)
                if (
                    addr.scheme == "ws"
                    and addr.netloc == urlsplit(base).netloc
                    and addr.path == "/devtools/page/" + created
                ):
                    return page
            time.sleep(0.15)
        raise RuntimeError("new tab unavailable")
    except BaseException:
        browser_command(http, base, "closeTarget", targetId=created)
        raise


def android_tab(base, source_ws):
    from websockets.sync.client import connect
    from app.qa_agent.mobile_devices import _cdp_send
    from app.qa_agent.mobile_page import BrowserEvents

    @asynccontextmanager
    async def previous(tag):
        origin = source_ws.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[\w-]+", origin):
            raise ValueError("unbound original")
        with httpx.Client(trust_env=False, timeout=5) as http:
            existing = {p["id"] for p in http.get(base + "/json/list").json()}
            if origin not in existing:
                raise ValueError("original closed")
            target = new_tab(http, base, existing, True)
            created = target["id"]

            def activate(key):
                browser_command(http, base, "activateTarget", targetId=key)

            try:
                ws_url = target["webSocketDebuggerUrl"]
                with connect(ws_url, open_timeout=5, close_timeout=2, proxy=None) as ws:
                    events = BrowserEvents({}, ENTRY)
                    seq = 0

                    def call(method, **kw):
                        nonlocal seq
                        seq += 1
                        return _cdp_send(ws, seq, method, kw, events, timeout=5)

                    async def frame(script):
                        tree = call("Page.getFrameTree")["frameTree"]
                        frames = tree.get("childFrames", [])
                        if (
                            tree["frame"]["url"] != ENTRY
                            or len(frames) != 1
                            or not frames[0]["frame"]["url"].startswith(SUPPORT)
                        ):
                            return None
                        cid = call("Page.createIsolatedWorld", frameId=frames[0]["frame"]["id"], worldName="care-stale")
                        guarded = (
                            "document.visibilityState==='visible'&&location.href.startsWith("
                            + json.dumps(SUPPORT)
                            + ")?("
                            + script
                            + "):null"
                        )
                        return call(
                            "Runtime.evaluate",
                            expression=guarded,
                            contextId=cid["executionContextId"],
                            returnByValue=True,
                        )["result"].get("value")

                    async def tap():
                        script = f"""(()=>{{
                           if(location.href!=={json.dumps(ENTRY)}||
                             document.visibilityState!=='visible'||document.querySelector('iframe'))return null;
                           const bs=[...document.querySelectorAll('button')].filter(b=>b.offsetWidth&&!b.disabled&&
                             /^(Online support|在线客服)$/i.test(b.innerText.trim()));
                           if(bs.length!==1)return null;
                           const r=bs[0].getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
                           return bs[0].contains(document.elementFromPoint(x,y))?{{x,y}}:null;
                        }})()"""
                        point = call("Runtime.evaluate", expression=script, returnByValue=True)["result"].get("value")
                        if point:
                            call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[point])
                            call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])

                    activate(created)
                    call("Page.navigate", url=ENTRY)
                    await bind(tap, frame, tag)
                    activate(origin)

                    async def read(script):
                        activate(created)
                        await asyncio.sleep(0.35)
                        try:
                            return await read_previous(frame, tap, script)
                        finally:
                            activate(origin)

                    yield read
            finally:
                try:
                    if not browser_command(http, base, "closeTarget", targetId=created).get("success"):
                        raise RuntimeError("test tab cleanup not confirmed")
                finally:
                    activate(origin)

    return previous


def background_probe(base, source_ws):
    """Use only a new blank tab and return the leased tab to the foreground."""

    async def cycle(evaluate):
        if not await evaluate(f"location.href==={ENTRY!r}&&document.visibilityState==='visible'"):
            raise ValueError("unbound background probe")
        origin = source_ws.rsplit("/", 1)[-1]
        with httpx.Client(trust_env=False, timeout=5) as http:
            existing = {p["id"] for p in http.get(base + "/json/list").json()}
            if not re.fullmatch(r"[\w-]+", origin) or origin not in existing:
                raise ValueError("unbound tab")
            target = new_tab(http, base, existing, False)["id"]
            try:
                browser_command(http, base, "activateTarget", targetId=target)
                await asyncio.sleep(0.7)
                hidden = await evaluate(f"location.href==={ENTRY!r}&&document.visibilityState==='hidden'")
            finally:
                try:
                    browser_command(http, base, "activateTarget", targetId=origin)
                finally:
                    browser_command(http, base, "closeTarget", targetId=target)
            for _ in range(10):
                if await evaluate(f"location.href==={ENTRY!r}&&document.visibilityState==='visible'"):
                    return hidden is True
                await asyncio.sleep(0.25)
            raise RuntimeError("original page unavailable")

    return cycle


def safari_background(driver):
    """Measure visibility transitions on the original page, without opening another site."""
    import secrets

    async def cycle(evaluate):
        origin = await driver.get_current_window_handle()
        key = json.dumps("__qaVisibility" + secrets.token_hex(12))
        arm = """((url,key)=>{
            if(window!==top||location.href!==url||document.visibilityState!=='visible'||window[key])return false;
            const transitions=[];
            const listen=e=>{if(e.isTrusted&&location.href===url)transitions.push(document.visibilityState)};
            document.addEventListener('visibilitychange',listen);
            window[key]=()=>{
                document.removeEventListener('visibilitychange',listen);
                delete window[key];
                return location.href===url&&document.visibilityState==='visible'&&transitions.join()==='hidden,visible';
            };
            return true;
        })"""
        if not origin or await evaluate(f"{arm}({json.dumps(ENTRY)},{key})") is not True:
            raise ValueError("unbound Safari page")
        created = None
        try:
            await driver.switch_to.new_window("tab")
            created = await driver.get_current_window_handle()
            if not created or created == origin:
                raise ValueError("missing Safari probe tab")
            await asyncio.sleep(0.8)
        finally:
            try:
                if created and created != origin and await driver.get_current_window_handle() == created:
                    await driver.close()
            finally:
                await driver.switch_to.window(origin)
                await asyncio.sleep(0.4)
                restored = await evaluate(f"window[{key}]?.()===true")
        return restored is True

    return cycle
