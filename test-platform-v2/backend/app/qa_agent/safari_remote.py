"""W3C Safari transport for the same guarded Test5 flow as USB automation."""

import asyncio
import os
import re
from contextvars import ContextVar
from urllib.parse import urlsplit

from app.qa_agent.safari_care import ENTRY, drive

ELEMENT = "element-6066-11e4-a52e-4f735466cecf"


target: ContextVar[tuple[str, str] | None] = ContextVar("test5_safari_target", default=None)


def project_target(project):
    endpoint = os.getenv(f"QA_CARE_SAFARI_ENDPOINT_{project}", "").strip().rstrip("/")
    identifier = os.getenv(f"QA_CARE_SAFARI_UDID_{project}", "").strip()
    if not endpoint and not identifier:
        return None
    parts = urlsplit(endpoint)
    local = parts.hostname in {"127.0.0.1", "localhost", "::1"}
    if (
        not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or (parts.scheme != "https" and not (local and parts.scheme == "http"))
        or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", identifier)
    ):
        raise ValueError("invalid project Safari endpoint")
    return identifier, endpoint


def bound(caps, device_id):
    ids = [caps[k] for k in ("safari:deviceUDID", "appium:udid", "udid", "deviceUDID") if k in caps]
    return (
        bool(device_id and ids)
        and all(v == device_id for v in ids)
        and str(caps.get("platformName")).lower() == "ios"
        and str(caps.get("browserName")).lower() == "safari"
        and (caps.get("safari:useSimulator") is False or caps.get("appium:isRealMobile") is True)
        and not caps.get("safari:useSimulator")
        and caps.get("appium:isRealMobile") is not False
    )


class Node:
    def __init__(self, driver, data):
        self.driver = driver
        self.key = data[ELEMENT]
        if not re.fullmatch(r"[\w-]+", self.key):
            raise ValueError("invalid element")

    async def click(self):
        await self.driver.call("element/" + self.key + "/click", {})


class Safari:
    XPATH = "xpath"
    CSS_SELECTOR = "css selector"

    def __init__(self, client, session):
        self.client = client
        self.session = session
        self.switch_to = self

    async def call(self, path, body=None, method="POST"):
        r = await asyncio.to_thread(self.client.request, method, self.session + "/" + path, json=body)
        r.raise_for_status()
        value = r.json()["value"]
        if isinstance(value, dict) and "error" in value:
            raise RuntimeError("Safari command rejected")
        return value

    async def get(self, url):
        if url != ENTRY:
            raise ValueError("unexpected Test5 target")
        await self.call("url", {"url": url})

    async def find_elements(self, by, value):
        return [Node(self, n) for n in await self.call("elements", {"using": by, "value": value})]

    async def execute_script(self, script, *args):
        return await self.call("execute/sync", {"script": script, "args": list(args)})

    async def frame(self, frame):
        await self.call("frame", {"id": {ELEMENT: frame.key}})

    async def default_content(self):
        await self.call("frame", {"id": None})

    async def get_current_window_handle(self):
        return await self.call("window", method="GET")

    async def new_window(self, kind):
        created = await self.call("window/new", {"type": kind})
        await self.window(created["handle"])

    async def window(self, handle):
        await self.call("window", {"handle": handle})

    async def close(self):
        await self.call("window", method="DELETE")


async def visit(client, session, caps, obs):
    if not bound(caps, obs["client_evidence"]["device_id"]):
        raise ValueError("远程 Safari 未证明目标真机身份")
    driver = Safari(client, session)
    await driver.get(ENTRY)
    return await drive(driver, Safari, obs)


def project_device(devices, identifier, endpoint):
    """Resolve exact paired UDID without requiring a second global registration."""
    from dataclasses import replace

    paired = [
        d
        for d in devices
        if d.platform == "ios" and d.connection_mode == "usb_webinspector" and d.serial_or_udid == identifier
    ]
    registered = [d for d in devices if d.device_id == identifier]
    if len(paired) > 1 or len(registered) > 1:
        raise RuntimeError("Safari 项目设备绑定不唯一")
    if registered and (
        registered[0].platform != "ios"
        or registered[0].connection_mode != "remote_webdriver"
        or registered[0].remote_url.rstrip("/") != endpoint
    ):
        raise RuntimeError("Safari 项目设备绑定冲突")
    if not paired and not registered:
        raise RuntimeError("Safari 项目设备绑定未找到真机")
    if any(d.status != "ready" or not d.real_device for d in paired + registered):
        raise RuntimeError("Safari 项目设备绑定未就绪")
    if paired:
        device = replace(paired[0], device_id=identifier, connection_mode="remote_webdriver", remote_url=endpoint)
        return device, paired[0].device_id
    return registered[0], None


def visit_project(url, *, client_target, owner, timeout_seconds):
    from app.qa_agent.mobile_devices import device_lease_manager, discover_local_devices, visit_ios_real_safari

    selected = target.get()
    if not selected or url != ENTRY or selected[0] != client_target:
        raise ValueError("Safari 项目设备绑定错误")
    device, usb_id = project_device(discover_local_devices(), *selected)
    if usb_id:
        device_lease_manager.acquire(usb_id, owner=owner, ttl_seconds=max(90, timeout_seconds * 3))
    try:
        return visit_ios_real_safari(url, device=device, owner=owner, timeout_seconds=timeout_seconds)
    finally:
        if usb_id:
            device_lease_manager.release(usb_id, owner=owner)
