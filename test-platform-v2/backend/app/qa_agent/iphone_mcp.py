"""DamienDrash/iphone-mcp stdio bridge for a leased Test5 Safari device."""

import asyncio
import os
import re
import shutil
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path


async def call(session, name, **arguments):
    async with asyncio.timeout(95 if name == "iphone_start_agent" else 15):
        result = await session.call_tool(name, arguments)
    if (
        getattr(result, "is_error", getattr(result, "isError", True))
        or len(result.content) != 1
        or result.content[0].type != "text"
    ):
        raise RuntimeError("invalid iphone-mcp receipt")
    return result.content[0].text


def parse_foreground_app(text: str) -> str | None:
    """Extract the foreground bundle ID from iphone_status output."""
    for line in text.splitlines():
        match = re.fullmatch(r"Foreground app: .+ \(([^()]+)\)", line.strip())
        if match:
            return match.group(1)
    return None


def status(text, udid):
    lines = text.splitlines()
    if not lines or not lines[0].startswith(f"Controls iPhone: {udid} ("):
        return "device_mismatch"
    if not any(line.startswith("Connected via: USB (") for line in lines):
        return "wda_unavailable"
    if "Locked: no" not in lines:
        return "locked"
    if parse_foreground_app(text) != "com.apple.mobilesafari":
        return "not_safari"
    return "ready"


async def native_app_background_cycle(call_fn, udid: str, recheck_visible):
    """Send Safari to OS background via WDA/iphone-mcp and return to foreground."""
    before = await call_fn("iphone_status")
    if status(before, udid) != "ready":
        return {"app_background_verified": False, "reason": "not_ready_before"}
    await call_fn("iphone_press_home")
    await asyncio.sleep(0.9)
    away = await call_fn("iphone_status")
    left_safari = parse_foreground_app(away) != "com.apple.mobilesafari"
    try:
        await call_fn("iphone_open_app", bundle_id="com.apple.mobilesafari")
        await asyncio.sleep(0.9)
    except Exception:
        return {"app_background_verified": False, "left_safari": left_safari, "returned_to_safari": False}
    after = await call_fn("iphone_status")
    returned = status(after, udid) == "ready"
    visible = bool(await recheck_visible()) if returned else False
    return {
        "app_background_verified": bool(left_safari and returned and visible),
        "left_safari": left_safari,
        "returned_to_safari": returned,
        "page_visible": visible,
    }


async def native_ime_candidate_probe(call_fn, udid: str, marker: str, chat_probe):
    """Type with native iOS keyboard and confirm Return/candidate selection does not auto-send."""
    if status(await call_fn("iphone_status"), udid) != "ready":
        return None
    if not await chat_probe("return !!box&&!box.value&&!!hand&&document.activeElement===box"):
        return None
    try:
        await call_fn("iphone_type", text=marker)
        await asyncio.sleep(0.4)
        await call_fn("iphone_press_key", key="Return")
        await asyncio.sleep(0.4)
        state = await chat_probe(
            "if(!box||document.activeElement!==box)return null;"
            f"return {{bound:box.value.includes({marker!r}),"
            f"unsent:!rows.some(t=>t.includes({marker!r}))}}"
        )
        if not isinstance(state, dict):
            return None
        return {
            "bound": bool(state.get("bound")),
            "unsent": bool(state.get("unsent")),
            "native_selection": True,
            "channel": "iphone_mcp_wda",
        }
    finally:
        await chat_probe(
            f"if(box&&box.value.includes({marker!r})){{"
            "Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(box,'');"
            "box.dispatchEvent(new Event('input',{bubbles:true}))}return !box||!box.value"
        )


@asynccontextmanager
async def connect(udid, diagnostic):
    # Never inherit the operator's credentials, a remote WDA URL or recovery
    # settings that could replay a tap after a transport timeout.
    command = os.getenv("QA_IPHONE_MCP") or shutil.which("iphone-mcp")
    if not command or not Path(command).is_absolute() or not udid:
        diagnostic["iphone_mcp"] = "unconfigured"
        yield None
        return
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = dict(
        IPHONE_MCP_UDID=udid,
        IPHONE_MCP_MODE="usb",
        IPHONE_MCP_AUTO_RECOVER="0",
        IPHONE_MCP_KEEP_AWAKE="0",
        PYTHONUTF8="1",
    )
    async with AsyncExitStack() as stack:
        tap = None
        try:
            log = stack.enter_context(open(os.devnull, "w"))
            streams = await stack.enter_async_context(
                stdio_client(StdioServerParameters(command=command, env=env), errlog=log)
            )
            session = await stack.enter_async_context(ClientSession(*streams))
            async with asyncio.timeout(25):
                await session.initialize()
            state = status(await call(session, "iphone_status"), udid)
            if state == "wda_unavailable":
                devices = await call(session, "iphone_list_devices")
                bound = [s for s in devices.splitlines() if f"UDID {udid}, via cable " in s]
                if len(bound) == 1 and bound[0].endswith("[controlled by this server, set up]"):
                    await call(session, "iphone_start_agent")
                    state = status(await call(session, "iphone_status"), udid)
                elif len(bound) == 1 and bound[0].endswith("[controlled by this server, not set up]"):
                    state = "setup_required"
            diagnostic["iphone_mcp"] = state
            if state == "ready":
                async def _call_bound(name, **kwargs):
                    return await call(session, name, **kwargs)

                async def tap(label, recheck):
                    if label not in ("Online support", "在线客服"):
                        return False
                    if status(await call(session, "iphone_status"), udid) != "ready" or not await recheck():
                        return False
                    receipt = await call(session, "iphone_tap_text", text=label, exact=True)
                    return receipt.startswith(f"Tapped “{label}” at (") and receipt.endswith("match 1 of 1.")

                async def app_background_cycle(recheck_visible):
                    return await native_app_background_cycle(_call_bound, udid, recheck_visible)

                async def native_ime_probe(chat_probe, marker):
                    return await native_ime_candidate_probe(_call_bound, udid, marker, chat_probe)

                tap.app_background_cycle = app_background_cycle  # type: ignore[attr-defined]
                tap.native_ime_probe = native_ime_probe  # type: ignore[attr-defined]
        except Exception:
            diagnostic["iphone_mcp"] = "probe_failed"
        # Never catch errors from the journey or replay a gesture via WebKit.
        yield tap
