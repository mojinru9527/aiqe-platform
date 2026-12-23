"""USB Safari remote automation for an isolated, user-enabled Test5 session."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any
from app.core.target_env import care_entry_url, care_support_prefix
from app.qa_agent.mobile_page import capture

ENTRY = care_entry_url()
SUPPORT = care_support_prefix()
BUTTON = "//*[self::button and (normalize-space(.)='Online support' or normalize-space(.)='在线客服')]"
READY = """return location.href===arguments[0]&&document.visibilityState==='visible'"""


# A zero-size analytics frame can appear while the Test5 widget loads.
# Never exclude a hidden business frame or a visible frame of any origin.
FRAMES = """[...document.querySelectorAll('iframe')].filter(f=>
   f.offsetWidth||f.offsetHeight||f.src.split(/[?#]/)[0]!=='https://mc.yandex.ru/metrika/match.html')"""
EMPTY = "return " + FRAMES + ".length===0"
VISIBLE = (
    """const frames="""
    + FRAMES
    + """;
return frames.length===1&&frames[0].offsetWidth>0&&frames[0].offsetHeight>0&&
 getComputedStyle(frames[0]).visibility==='visible'"""
)


async def touch_entry(session, element):
    """The paired driver sends mouse commands for click and only touch-down for touch."""
    if element.session is not session or session.current_handle:
        return False
    layout = await session.compute_element_layout(element.node_id, False, "LayoutViewport")
    point = layout.get("inViewCenterPoint")
    if layout.get("isObscured") is not False or not isinstance(point, dict):
        return False
    if not all(type(point.get(axis)) is int and point[axis] >= 0 for axis in ("x", "y")):
        return False
    return await touch_point(session, point)


async def touch_point(session, point):
    source = secrets.token_hex(12)
    state = {"sourceId": source, "location": point}
    await session.perform_interaction_sequence(
        [{"sourceId": source, "sourceType": "Touch"}],
        [
            {"states": [{**state, "pressedButton": "Left", "mouseInteraction": "Down"}]},
            {"states": [{**state, "mouseInteraction": "Up"}]},
        ],
    )
    return True


async def connect_native(inspector, safari, state, obs):
    """Try the supported paired handshake on delayed discovery, never override a refusal."""
    diagnostic = obs.setdefault("automation_diagnostic", {})
    disabled = "WIRAutomationAvailabilityNotAvailable"
    diagnostic["availability"] = state if state in ("WIRAutomationAvailabilityAvailable", disabled) else "unknown"
    if state == disabled:
        diagnostic["session_status"] = "disabled_by_device"
        obs["automation"] = "disabled"
        return None
    try:
        session = await inspector.automation_session(safari, timeout=8)
    except Exception as exc:
        diagnostic["session_status"] = type(exc).__name__
        obs["automation"] = "disabled" if type(exc).__name__ == "RemoteAutomationNotEnabledError" else "unavailable"
        # Forwarding timeouts are ambiguous. Never attach to a second tab.
        if obs["automation"] != "disabled":
            raise RuntimeError("Safari 原生会话建立结果不确定，未重试入口") from exc
        return None
    diagnostic["session_status"] = "connected"
    return session


async def visit_isolated(inspector, safari, obs: dict, driver_class, by, *, session=None, mcp_tap=None) -> dict:
    """Never reuse personal tabs or replay a partially completed membership action."""
    if session is None:
        session = await inspector.automation_session(safari, timeout=8)
    try:
        driver = driver_class(session)
        await driver.start_session()
        await driver.get(ENTRY)
        obs["client_evidence"]["connection_mode"] = "usb_safari_automation"
        return await drive(driver, by, obs, usb=session, mcp_tap=mcp_tap)
    finally:
        await session.stop_session()


async def drive(driver, by, obs, *, usb=None, mcp_tap=None):
    obs["automation"] = "isolated"

    async def evaluate(expression: str) -> Any:
        return await driver.execute_script("return (" + expression.strip().rstrip(";") + ")")

    async def tap_support():
        diagnostic = obs.setdefault("automation_diagnostic", {})
        diagnostic["trusted_entry_click"] = False
        obs["input_method"] = "webdriver_unconfirmed"
        if not await driver.execute_script(READY, ENTRY):
            return False
        buttons = await driver.find_elements(by.XPATH, BUTTON)
        if len(buttons) != 1:
            return False
        entry_key = "__qaEntry" + secrets.token_hex(10)
        armed = await driver.execute_script(
            """const [url,key,touch]=arguments;
            if(location.href!==url||window!==top||document.visibilityState!=='visible'||window[key]||
                """
            + FRAMES
            + """.length)return false;
            const nodes=[...document.querySelectorAll('button')].filter(
                el=>/^(online support|在线客服)$/i.test(el.innerText.trim())&&!el.disabled&&el.offsetWidth);
            if(nodes.length!==1)return false;
            const b=nodes[0],r=b.getBoundingClientRect();
            if(!b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))return false;
            const events=touch?['touchstart','touchend','click']:['click'];
            let index=0,observed=false;
            const listen=e=>{
                if(!e.isTrusted)return;
                observed=true;
                if(!e.composedPath().includes(b))return;
                if(e.type===events[index])index++;
                else index=-1;
            };
            for(const name of events)addEventListener(name,listen,true);
            window[key]=stop=>{
                if(stop==='label')return b.innerText.trim();
                if(stop==='recheck'){
                    const rect=b.getBoundingClientRect();
                    return !observed&&b.isConnected&&!b.disabled&&rect.width>0&&rect.height>0&&
                        location.href===url&&document.visibilityState==='visible'&&document.hasFocus()&&
                        b.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2));
                }
                if(stop){
                    for(const name of events)removeEventListener(name,listen,true);
                    delete window[key];
                }
                return index===events.length&&location.href===url&&document.visibilityState==='visible';
            };
            return true;""",
            ENTRY,
            entry_key,
            usb is not None,
        )
        if armed is not True:
            return False
        try:
            if mcp_tap:

                async def recheck():
                    return (
                        await driver.execute_script(
                            "return window[arguments[0]]?.('recheck')===true&&" + FRAMES + ".length===0", entry_key
                        )
                        is True
                    )

                label = await driver.execute_script("return window[arguments[0]]?.('label')", entry_key)
                if not await mcp_tap(label, recheck):
                    return False
            elif usb is not None:
                try:
                    sent = await touch_entry(usb, buttons[0])
                except Exception as exc:
                    # A WebKit viewport rejection is distinct from an ambiguous
                    # timeout. A started gesture, changed document or new frame
                    # must never receive a second tap.
                    if (
                        type(exc).__name__ != "WirError"
                        or str(exc) != "The automation command failed: TargetOutOfBounds"
                    ):
                        raise
                    diagnostic["touch_rejected"] = "TargetOutOfBounds"
                    await asyncio.sleep(0.6)
                    safe = await driver.execute_script(
                        "return window[arguments[0]]?.('recheck')===true&&" + FRAMES + ".length===0", entry_key
                    )
                    if safe is not True:
                        raise
                    diagnostic["touch_relocated"] = True
                    sent = await touch_entry(usb, buttons[0])
                if not sent:
                    return False
            else:
                await buttons[0].click()
            # A tap may acknowledge before WebKit dispatches its click. Only poll.
            for _ in range(12):
                if await driver.execute_script("return window[arguments[0]]?.(false)===true", entry_key) is True:
                    break
                await asyncio.sleep(0.1)
        finally:
            trusted = await driver.execute_script("return window[arguments[0]]?.(true)===true", entry_key)
        diagnostic["trusted_entry_click"] = trusted is True
        if trusted is True:
            obs["input_method"] = (
                "iphone_mcp" if mcp_tap else "webkit_touch" if usb is not None else "webdriver_element_click"
            )
        return trusted is True

    async def support_frame(expression):
        if not await driver.execute_script(READY, ENTRY):
            return None
        if await driver.execute_script(VISIBLE) is not True:
            return None
        # A signed-in widget may navigate away from its initial src. Verify
        # the active frame's location immediately before executing its action.
        frames = await driver.find_elements(
            by.CSS_SELECTOR, 'iframe:not([src^="https://mc.yandex.ru/metrika/match.html"])'
        )
        if len(frames) != 1:
            return None
        try:
            await driver.switch_to.frame(frames[0])
            # Bind the origin check and action in the same script to prevent a navigation race.
            return await driver.execute_script(
                "if(window===top||document.visibilityState!=='visible'||"
                "!location.href.startsWith(arguments[0]))return null;return (" + expression + ")",
                SUPPORT,
            )
        finally:
            await driver.switch_to.default_content()

    async def tap_field(x, y):
        # Only touch the centre of the same empty, visible support textarea.
        # Recheck the child document and then hit-test the parent for overlays.
        if not usb or not all(type(v) in (float, int) and 0 < v < 10000 for v in (x, y)):
            raise ValueError("invalid field point")
        center = await support_frame("""(()=>{
            const nodes=[...document.querySelectorAll("textarea:not(:disabled)")].filter(e=>e.offsetWidth);
            if(nodes.length!==1||nodes[0].value||nodes[0].readOnly)return null;
            const b=nodes[0],r=b.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
            return document.elementFromPoint(x,y)===b?[x,y]:null
        })()""")
        if not isinstance(center, list) or len(center) != 2:
            raise ValueError("input not bound")
        hit = await driver.execute_script(
            """const [url,x,y,dx,dy]=arguments,frames="""
            + FRAMES
            + """;
            if(window!==top||location.href!==url||document.visibilityState!=='visible'||
               frames.length!==1||visualViewport.scale!==1)return false;
            const f=frames[0],r=f.getBoundingClientRect();
            return f===document.elementFromPoint(x,y)&&Math.abs(r.x+f.clientLeft+dx-x)<1&&
               Math.abs(r.y+f.clientTop+dy-y)<1""",
            ENTRY,
            x,
            y,
            *center,
        )
        if hit is not True or usb.current_handle:
            raise ValueError("input covered or moved")
        await touch_point(usb, {"x": round(x), "y": round(y)})

    if usb is not None:
        from app.qa_agent.safari_fault import attach_isolated

        attach_isolated(evaluate, support_frame=support_frame)
        evaluate.tap_field = tap_field  # type: ignore[attr-defined]

    async def no_capture(layout):
        return b""

    from app.qa_agent.care_tabs import safari_background, safari_tab

    if usb is not None:
        evaluate.background_cycle = safari_background(driver)  # type: ignore[attr-defined]
        if mcp_tap and hasattr(mcp_tap, "app_background_cycle"):
            evaluate.app_background_cycle = lambda ev: mcp_tap.app_background_cycle(  # type: ignore[attr-defined]
                lambda: ev(f"location.href==={ENTRY!r}&&document.visibilityState==='visible'")
            )
        if mcp_tap and hasattr(mcp_tap, "native_ime_probe"):
            evaluate.native_ime_probe = mcp_tap.native_ime_probe  # type: ignore[attr-defined]
    evaluate.previous_tab = lambda tag: safari_tab(driver, tap_support, support_frame, tag)  # type: ignore[attr-defined]
    evaluate.tap_support = tap_support  # type: ignore[attr-defined]
    evaluate.support_frame = support_frame  # type: ignore[attr-defined]
    async with asyncio.timeout(18):
        while not await driver.execute_script(READY, ENTRY):
            await asyncio.sleep(0.25)
    await capture(obs, ENTRY, evaluate, no_capture, news=False, settle=8.0)
    return obs
