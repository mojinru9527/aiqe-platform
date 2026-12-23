"""USB Safari WebInspector driver. Use a foreground test tab, never an unrelated application."""

from __future__ import annotations

import asyncio
import base64
import json
from contextlib import AsyncExitStack, suppress
from typing import Any

from app.qa_agent.mobile_page import BrowserEvents, capture, same_origin, test_tab_matches


async def detach(session):
    session._receive_task.cancel()
    with suppress(asyncio.CancelledError, Exception):
        await session._receive_task


async def find_page(inspector: Any, safari: Any, url: str, *, attach: bool = False) -> Any:
    """The highest page identifier may be a background tab. Never navigate to test visibility."""
    for _ in range(15):
        await inspector.get_open_pages()
        pages = inspector.application_pages.get(safari.id_, {})
        candidates = [
            page
            for page in pages.values()
            if not getattr(page, "web_connection_id", "")
            and (
                test_tab_matches(page.web_url or "", url)
                or page.web_url in ("about:blank", "favorites://", "about:startpage")
            )
        ]
        if candidates:
            break
        await asyncio.sleep(0.3)
    for page in sorted(candidates, key=lambda p: p.id_, reverse=True)[:6]:
        if not attach:
            return page
        session = None
        selected = False
        try:
            session = await asyncio.wait_for(inspector.inspector_session(safari, page), 6)
            state = await asyncio.wait_for(
                session.runtime_evaluate("[document.visibilityState,location.href]", return_by_value=True), 3
            )
            if not isinstance(state, list) or len(state) != 2 or state[0] != "visible":
                continue
            if not (test_tab_matches(state[1], url) or state[1] in ("about:blank", "favorites://", "about:startpage")):
                continue
            selected = True
            return session
        except (TimeoutError, RuntimeError):
            continue
        finally:
            if session is not None and not selected:
                await detach(session)
    raise RuntimeError("未找到可独占的前台 Safari 测试页，请解锁并打开目标站点或空白页")


async def _actions(evaluate: Any, actions: list[dict], wait_selector: str, url: str) -> None:
    steps = ([{"type": "wait_selector", "selector": wait_selector}] if wait_selector else []) + actions
    for action in steps:
        kind = action.get("type")
        sel = json.dumps(str(action.get("selector", "")))
        element = f"document.querySelector({sel})"
        if kind == "wait_ms":
            await asyncio.sleep(max(0.05, int(action.get("ms") or 500) / 1000))
        elif kind == "wait_selector":
            async with asyncio.timeout(8):
                while not await evaluate(f"Boolean({element})"):
                    await asyncio.sleep(0.25)
        elif kind == "scroll":
            await evaluate(f"window.scrollBy(0,{int(action.get('y', action.get('delta_y', 500)))})")
        elif kind in {"click", "tap", "fill", "press"}:
            if not same_origin(str(await evaluate("location.href")), url):
                raise RuntimeError("Safari 已离开目标站点")
            effect = "el.click()"
            if kind == "fill":
                value = json.dumps(str(action.get("value", "")))
                effect = f"el.value={value}; el.dispatchEvent(new Event('input',{{bubbles:true}}))"
            elif kind == "press":
                key = json.dumps(str(action.get("key", "Enter")))
                effect = f"el.dispatchEvent(new KeyboardEvent('keydown',{{key:{key},bubbles:true}}))"
            if not await evaluate(f"(() => {{const el={element}; if(!el)return false; {effect}; return true}})()"):
                raise RuntimeError("Safari 未找到操作目标")
        else:
            raise ValueError("Safari 不支持此操作")
        await asyncio.sleep(0.25)


async def visit(url: str, device: Any, actions: list[dict], wait_selector: str, news: bool) -> dict:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.webinspector import WebinspectorService

    if not device.serial_or_udid:
        raise ValueError("iPhone 缺少设备标识")
    lockdown = await create_using_usbmux(serial=device.serial_or_udid, autopair=False)
    inspector = WebinspectorService(lockdown=lockdown)
    obs: dict[str, Any] = {
        "network_observed": False,
        "popups": [],
        "forbidden_popups": [],
        "visible_selectors": {},
        "occluded_selectors": [],
        "interactive_dom_snapshot": [],
        "console_observed": False,
        "screenshot_png": b"",
        "client_evidence": {
            "client_kind": "ios_real_safari",
            "real_device": True,
            "device_id": device.device_id,
            "device_model": device.model,
            "os_version": device.os_version,
            "browser_name": "Safari",
            "browser_version": device.browser_version,
            "connection_mode": "usb_webinspector",
        },
    }
    mcp_tap = None
    async with AsyncExitStack() as tools:
        tools.push_async_callback(lockdown.close)
        tools.push_async_callback(inspector.close)
        await inspector.connect()
        safari = await inspector.open_app("com.apple.mobilesafari")
        if safari.bundle != "com.apple.mobilesafari":
            raise RuntimeError("应用不是 Safari")
        from app.qa_agent.mobile_page import care_observer
        from app.qa_agent.safari_care import ENTRY, visit_isolated

        if url == ENTRY and care_observer.get() and not actions and not news and not wait_selector:
            state = getattr(inspector, "state", None)
            obs["automation_diagnostic"] = {
                "availability": state
                if state in ("WIRAutomationAvailabilityAvailable", "WIRAutomationAvailabilityNotAvailable")
                else "unknown",
                "safari_ready": bool(getattr(safari, "ready", False)),
                "web_inspector": True,
            }
            # Availability can arrive after open_app. Wait for the paired
            # device to advertise automation, never override a disabled state.
            for _ in range(6):
                if state == "WIRAutomationAvailabilityAvailable":
                    break
                await asyncio.sleep(0.25)
                state = getattr(inspector, "state", None)
            from app.qa_agent.iphone_mcp import connect
            from app.qa_agent.safari_care import connect_native

            # XCTest and Safari remote automation compete for the same iOS automation slot.
            # Use WebInspector with MCP only for entry validation, never for member credentials.
            if getattr(care_observer.get(), "entry_only", False) is True:
                mcp_tap = await tools.enter_async_context(connect(device.serial_or_udid, obs["automation_diagnostic"]))
            if mcp_tap:
                obs["automation"] = "inspector"
            else:
                native = await connect_native(inspector, safari, state, obs)
                if native is not None:
                    from pymobiledevice3.services.web_protocol.driver import By, WebDriver

                    return await visit_isolated(inspector, safari, obs, WebDriver, By, session=native)
        session = await find_page(inspector, safari, url, attach=True)
        tools.push_async_callback(detach, session)
        events = BrowserEvents(obs, url)
        # Register both messages: the library's repeat handler expects its own last-message cache.
        # Unknown WebKit events may contain raw cookies or signed URLs. The upstream
        # fallback logs their entire payload. Drop unused notifications before dispatch.
        dispatch = session.response_methods["Target.dispatchMessageFromTarget"]

        def filtered(message: dict) -> None:
            inner = json.loads(message["params"]["message"])
            if "id" in inner or inner.get("method") in session.response_methods:
                dispatch(message)

        session.response_methods["Target.dispatchMessageFromTarget"] = filtered
        for name in (
            "Network.responseReceived",
            "Network.requestWillBeSent",
            "Network.loadingFailed",
            "Network.loadingFinished",
            "Network.webSocketFrameError",
            "Console.messageAdded",
            "Console.messageRepeatCountUpdated",
        ):
            session.response_methods[name] = events.receive

        async def send(method: str, **params: Any) -> dict:
            reply = await asyncio.wait_for(session.send_command(method, **params), 5)
            message = json.loads(reply["params"]["message"]) if session.target_id else reply
            if "result" not in message:
                raise RuntimeError("WebInspector 未返回可验证结果")
            return message["result"]

        async def evaluate(script: str) -> Any:
            return await asyncio.wait_for(session.runtime_evaluate(script, return_by_value=True), 5)

        async def screenshot(layout: dict) -> bytes:
            with suppress(RuntimeError, TimeoutError, ValueError, KeyError):
                result = await send(
                    "Page.snapshotRect",
                    x=0,
                    y=0,
                    width=layout["viewport_width"],
                    height=layout["viewport_height"],
                    coordinateSystem="Viewport",
                )
                prefix = "data:image/png;base64,"
                if result["dataURL"].startswith(prefix):
                    return base64.b64decode(result["dataURL"][len(prefix) :], validate=True)
            return b""

        if await evaluate("document.visibilityState") != "visible":
            raise RuntimeError("目标 Safari 标签页未在前台")
        from app.core.target_env import care_entry_url, care_portal_url, care_support_prefix

        if url == care_entry_url():
            contexts = {}
            care_origin = care_portal_url()
            support_prefix = care_support_prefix()

            def register(message):
                info = message.get("params", {}).get("context", {})
                if info.get("frameId") and info.get("id") is not None:
                    contexts[info["frameId"]] = info["id"]

            session.response_methods["Runtime.executionContextCreated"] = register

            async def support_frame(script):
                tree = (await send("Page.getResourceTree"))["frameTree"]
                if tree["frame"]["url"] != url:
                    return None
                # Safari can omit cross-origin children from Page.getResourceTree.
                # Check each page context before evaluating any visitor action.
                valid = []
                for context in list(contexts.values()):
                    try:
                        probe = await send(
                            "Runtime.evaluate",
                            expression=f"window!==top && location.origin==={care_origin!r} && "
                            "location.pathname.startsWith('/support/')",
                            contextId=context,
                            returnByValue=True,
                        )
                        if probe.get("result", {}).get("value") is True:
                            valid.append(context)
                    except RuntimeError:
                        continue
                if len(set(valid)) != 1:
                    return None
                if not await evaluate(
                    "document.querySelectorAll('iframe').length===1 && document.querySelector('iframe').offsetWidth>0"
                ):
                    return None
                guarded = (
                    "window!==top && document.visibilityState==='visible' && "
                    f"location.href.startsWith({support_prefix!r})"
                    " ? (" + script + ") : null"
                )
                result = await send("Runtime.evaluate", expression=guarded, contextId=valid[0], returnByValue=True)
                return result.get("result", {}).get("value")

            async def tap_support():
                from app.qa_agent.safari_access import native_entry

                if mcp_tap:
                    ok = await native_entry(lockdown, evaluate, obs, mcp_tap=mcp_tap)
                    obs["input_method"] = "iphone_mcp" if ok else "iphone_mcp_unconfirmed"
                    return ok
                if care_observer.get() and await native_entry(lockdown, evaluate, obs):
                    obs["input_method"] = "ios_accessibility_press"
                    return True
                # Never synthesize a DOM click on a real customer-support session.
                # A late accessibility event must not trigger two handoffs.
                diagnostic = obs.setdefault("automation_diagnostic", {})
                requested = diagnostic.get("accessibility", {}).get("pressed")
                obs["input_method"] = "ios_accessibility_unconfirmed" if requested else "unavailable"
                return False

            evaluate.tap_support = tap_support  # type: ignore[attr-defined]
            evaluate.support_frame = support_frame  # type: ignore[attr-defined]
            from app.qa_agent.safari_fault import attach

            attach(evaluate, send, session.response_methods)
            await send("Runtime.enable")
            await send("Page.enable")
        await send("Network.enable")
        await send("Console.enable")
        await asyncio.sleep(0.3)
        events.reset()  # Discard WebKit's buffered log for the previous page.
        obs.update(network_observed=True, console_observed=True)
        # JSON encoding avoids interpolating URL characters as executable JavaScript.
        await evaluate(f"location.assign({json.dumps(url)})")
        await asyncio.sleep(2)
        while not await evaluate("document.body && document.readyState!='loading'"):
            await asyncio.sleep(0.3)
        await _actions(evaluate, actions, wait_selector, url)
        await capture(obs, url, evaluate, screenshot, news=news, settle=8.0)
        if session._receive_task.done():
            obs.update(network_observed=False, console_observed=False)
        return obs
