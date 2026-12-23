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


def status(text, udid):
    lines = text.splitlines()
    if not lines or not lines[0].startswith(f"Controls iPhone: {udid} ("):
        return "device_mismatch"
    if not any(line.startswith("Connected via: USB (") for line in lines):
        return "wda_unavailable"
    if "Locked: no" not in lines:
        return "locked"
    if not any(re.fullmatch(r"Foreground app: .+ \(com\.apple\.mobilesafari\)", s) for s in lines):
        return "not_safari"
    return "ready"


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

                async def tap(label, recheck):
                    if label not in ("Online support", "在线客服"):
                        return False
                    if status(await call(session, "iphone_status"), udid) != "ready" or not await recheck():
                        return False
                    receipt = await call(session, "iphone_tap_text", text=label, exact=True)
                    return receipt.startswith(f"Tapped “{label}” at (") and receipt.endswith("match 1 of 1.")
        except Exception:
            diagnostic["iphone_mcp"] = "probe_failed"
        # Never catch errors from the journey or replay a gesture via WebKit.
        yield tap
