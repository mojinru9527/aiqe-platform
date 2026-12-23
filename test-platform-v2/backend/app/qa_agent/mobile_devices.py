"""Local Real Mobile Device Pool & Real-Browser Drivers (Android Chrome CDP + iPhone Safari).

Strictly adheres to ADR-0033 client evidence honesty:
- Never disguises desktop Playwright emulation as a real Android or iPhone browser.
- Uses real Android Chrome via ADB port-forwarding + Chrome DevTools Protocol (CDP).
- Uses real iPhone Safari via Windows USB usbmuxd / pymobiledevice3 WebInspector
  (or optional remote W3C WebDriver / SafariDriver endpoint), returning explicit
  `BLOCKED` + actionable setup hints when iOS WebInspector / pairing is not ready.
- Coordinates physical phone access via an in-process thread-safe lease lock so
  concurrent test runs never collide on the same handset.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.qa_agent.mobile_page import BrowserEvents, capture, test_tab_matches

ClientKind = str  # "desktop_chromium" | "android_real_chrome" | "ios_real_safari"

_CHROME_PACKAGE = "com.android.chrome"
_CHROME_MAIN_ACTIVITY = "com.android.chrome/com.google.android.apps.chrome.Main"
_CHROME_DEVTOOLS_SOCKET = "localabstract:chrome_devtools_remote"


@dataclass
class MobileDeviceInfo:
    device_id: str
    platform: str  # "android" | "ios"
    client_kind: str  # "android_real_chrome" | "ios_real_safari"
    browser_name: str  # "Chrome" | "Safari"
    browser_version: str = ""
    model: str = ""
    brand: str = ""
    os_version: str = ""
    connection_mode: str = ""  # "usb_adb_cdp" | "usb_webinspector" | "remote_webdriver"
    status: str = "offline"  # "ready" | "needs_setup" | "busy" | "offline"
    real_device: bool = True
    serial_or_udid: str = ""
    remote_url: str = ""
    busy_by: str = ""
    setup_hints: list[str] = field(default_factory=list)
    capabilities: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        """Return UI/API-safe metadata without leaking raw secret tokens."""
        data = asdict(self)
        # Keep short stable suffix for display while preserving device_id for selection
        data.pop("serial_or_udid", None)
        return data


class DeviceLeaseError(RuntimeError):
    """Raised when a physical mobile device is already leased by another run."""


class DeviceLeaseManager:
    """Thread-safe TTL lease manager preventing concurrent collisions on a physical handset."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leases: dict[str, dict[str, Any]] = {}

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [did for did, info in self._leases.items() if float(info["expires_at"]) <= now]
        for did in expired:
            self._leases.pop(did, None)

    def acquire(self, device_id: str, owner: str, ttl_seconds: int = 180) -> None:
        with self._lock:
            self._prune_expired()
            existing = self._leases.get(device_id)
            if existing and existing["owner"] != owner:
                raise DeviceLeaseError(f"真机 {device_id} 正被任务 {existing['owner']} 占用，请稍后重试")
            self._leases[device_id] = {
                "owner": owner,
                "acquired_at": datetime.now(UTC).isoformat(),
                "expires_at": time.monotonic() + max(15, int(ttl_seconds)),
            }

    def release(self, device_id: str, owner: str | None = None) -> None:
        with self._lock:
            existing = self._leases.get(device_id)
            if not existing:
                return
            if owner is None or existing["owner"] == owner:
                self._leases.pop(device_id, None)

    def holder(self, device_id: str) -> str:
        with self._lock:
            self._prune_expired()
            info = self._leases.get(device_id)
            return str(info["owner"]) if info else ""


device_lease_manager = DeviceLeaseManager()

# Optional in-memory registry for remote WebDriver/Appium mobile nodes
_remote_devices_lock = threading.Lock()
_remote_devices: dict[str, MobileDeviceInfo] = {}


def register_remote_device(
    *,
    device_id: str,
    platform: str,
    remote_url: str,
    model: str = "",
    os_version: str = "",
    browser_version: str = "",
) -> MobileDeviceInfo:
    plat = platform.strip().lower()
    if plat not in {"android", "ios"}:
        raise ValueError("platform 必须为 android 或 ios")
    if not remote_url.strip().startswith(("http://", "https://")):
        raise ValueError("remote_url 必须为合法 http/https 地址")
    info = MobileDeviceInfo(
        device_id=device_id.strip(),
        platform=plat,
        client_kind="ios_real_safari" if plat == "ios" else "android_real_chrome",
        browser_name="Safari" if plat == "ios" else "Chrome",
        browser_version=browser_version.strip(),
        model=model.strip() or ("Remote iPhone" if plat == "ios" else "Remote Android"),
        os_version=os_version.strip(),
        connection_mode="remote_webdriver",
        status="ready",
        real_device=True,
        remote_url=remote_url.strip().rstrip("/"),
    )
    with _remote_devices_lock:
        _remote_devices[info.device_id] = info
    return info


def _run_cmd(args: list[str], timeout: int = 8) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except FileNotFoundError:
        return 127, "", f"command not found: {args[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"command timed out: {' '.join(args[:3])}"
    except Exception as exc:
        return 1, "", str(exc)


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _usbmux_port_open(host: str = "127.0.0.1", port: int = 27015) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def discover_android_devices() -> list[MobileDeviceInfo]:
    """Discover locally connected Android devices via ADB and inspect Chrome CDP readiness."""
    rc, out, _err = _run_cmd(["adb", "devices", "-l"], timeout=6)
    if rc != 0:
        return []

    devices: list[MobileDeviceInfo] = []
    for raw_line in out.splitlines()[1:]:
        line = raw_line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        did = f"android:{serial}"
        busy_by = device_lease_manager.holder(did)
        if state != "device":
            devices.append(
                MobileDeviceInfo(
                    device_id=did,
                    platform="android",
                    client_kind="android_real_chrome",
                    browser_name="Chrome",
                    model=serial,
                    connection_mode="usb_adb_cdp",
                    status="needs_setup" if state == "unauthorized" else "offline",
                    serial_or_udid=serial,
                    busy_by=busy_by,
                    setup_hints=[
                        "请在手机屏幕上点击「允许 USB 调试」并勾选一律允许此计算机调试"
                        if state == "unauthorized"
                        else f"ADB 设备状态异常: {state}"
                    ],
                )
            )
            continue

        _, prop_out, _ = _run_cmd(
            [
                "adb",
                "-s",
                serial,
                "shell",
                "getprop ro.product.brand; getprop ro.product.model; getprop ro.build.version.release",
            ],
            timeout=5,
        )
        prop_lines = [p.strip() for p in prop_out.splitlines() if p.strip()]
        brand = prop_lines[0] if len(prop_lines) > 0 else ""
        model = prop_lines[1] if len(prop_lines) > 1 else serial
        os_ver = prop_lines[2] if len(prop_lines) > 2 else ""

        _, pkg_out, _ = _run_cmd(
            ["adb", "-s", serial, "shell", f"dumpsys package {_CHROME_PACKAGE}"],
            timeout=6,
        )
        m_ver = re.search(r"versionName=([^\s]+)", pkg_out)
        chrome_ver = m_ver.group(1) if m_ver else ""

        _, sock_out, _ = _run_cmd(
            ["adb", "-s", serial, "shell", "cat /proc/net/unix"],
            timeout=5,
        )
        cdp_active = "chrome_devtools_remote" in sock_out

        hints: list[str] = []
        status = "ready"
        if not chrome_ver:
            status = "needs_setup"
            hints.append("未检测到 Google Chrome (com.android.chrome)，请先在真机安装 Chrome 浏览器")
        elif busy_by:
            status = "busy"

        devices.append(
            MobileDeviceInfo(
                device_id=did,
                platform="android",
                client_kind="android_real_chrome",
                browser_name="Chrome",
                browser_version=chrome_ver,
                model=model,
                brand=brand,
                os_version=f"Android {os_ver}".strip() if os_ver else "Android",
                connection_mode="usb_adb_cdp",
                status=status,
                serial_or_udid=serial,
                busy_by=busy_by,
                setup_hints=hints,
                capabilities={
                    "cdp_socket_active": cdp_active,
                    "real_browser": True,
                    "supports_console": True,
                    "supports_network": True,
                    "supports_screenshot": True,
                },
            )
        )
    return devices


def _discover_ios_via_pymobiledevice3() -> list[MobileDeviceInfo]:
    """Use pymobiledevice3 over local usbmuxd when installed (supports both sync and v11+ async APIs)."""
    try:
        import asyncio
        import inspect

        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.usbmux import list_devices
    except Exception:
        return []

    async def _maybe_await(val: Any) -> Any:
        return await val if inspect.isawaitable(val) else val

    async def _query() -> list[MobileDeviceInfo]:
        out: list[MobileDeviceInfo] = []
        try:
            usb_devs = await _maybe_await(list_devices())
        except Exception:
            return []

        for dev in usb_devs or []:
            udid = str(getattr(dev, "serial", "") or "")
            if not udid:
                continue
            did = f"ios:{udid[:12]}"
            busy_by = device_lease_manager.holder(did)
            model = "Apple iPhone"
            os_ver = ""
            paired = False
            hints: list[str] = []
            try:
                lockdown = await _maybe_await(create_using_usbmux(serial=udid, autopair=False))
                vals = getattr(lockdown, "all_values", None) or {}
                if not vals and hasattr(lockdown, "get_value"):
                    vals = await _maybe_await(lockdown.get_value()) or {}
                model = str(vals.get("ProductType") or vals.get("DeviceName") or "Apple iPhone")
                os_ver = str(vals.get("ProductVersion") or "")
                paired = bool(getattr(lockdown, "paired", True))
                if hasattr(lockdown, "close"):
                    await _maybe_await(lockdown.close())
            except Exception as exc:
                hints.append(f"iPhone 尚未完成信任/配对（请在手机解锁并点击「信任此电脑」）：{str(exc)[:120]}")

            major = 0
            if os_ver:
                m = re.match(r"^(\d+)", os_ver)
                if m:
                    major = int(m.group(1))
            if paired:
                hints.append("请确认 iPhone 已开启：设置 → Safari 浏览器 → 高级 → 网页检查器")
                if major >= 17:
                    hints.append("iOS 17+ 需在「设置 → 隐私与安全性 → 开发者模式」开启开发者模式")

            status = "busy" if busy_by else ("ready" if paired else "needs_setup")
            out.append(
                MobileDeviceInfo(
                    device_id=did,
                    platform="ios",
                    client_kind="ios_real_safari",
                    browser_name="Safari",
                    browser_version=f"iOS {os_ver} Safari".strip() if os_ver else "Safari",
                    model=model,
                    brand="Apple",
                    os_version=f"iOS {os_ver}".strip() if os_ver else "iOS",
                    connection_mode="usb_webinspector",
                    status=status,
                    serial_or_udid=udid,
                    busy_by=busy_by,
                    setup_hints=hints,
                    capabilities={
                        "usbmux_connected": True,
                        "paired": paired,
                        "webinspector_driver": "pymobiledevice3",
                        "real_browser": True,
                    },
                )
            )
        return out

    try:
        return asyncio.run(_query())
    except RuntimeError:
        # Already inside an event loop: run in a dedicated worker thread
        holder: list[MobileDeviceInfo] = []
        t = threading.Thread(target=lambda: holder.extend(asyncio.run(_query())), daemon=True)
        t.start()
        t.join(timeout=8)
        return holder


def _discover_ios_via_windows_pnp() -> list[MobileDeviceInfo]:
    """Windows fallback inventory when pymobiledevice3 is unavailable (aligned with check-windows-iphone.ps1)."""
    if os.name != "nt":
        return []
    ps_cmd = (
        "$devs = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter 'Present = TRUE' "
        "-Property Name,PNPClass,Status,DeviceID); "
        "$phones = @($devs | Where-Object { $_.Name -match '\\biPhone\\b' -and $_.PNPClass -eq 'WPD' }); "
        "$usb = @($devs | Where-Object { $_.Name -match 'Apple Mobile Device.*USB|Apple USB' -and $_.Status -eq 'OK' }); "
        "[pscustomobject]@{ phone_count=$phones.Count; usb_count=$usb.Count; "
        "phones=@($phones | Select-Object Name,Status); "
        "usb=@($usb | Select-Object Name,Status,DeviceID) } | ConvertTo-Json -Depth 4"
    )
    rc, out, _ = _run_cmd(["powershell", "-NoProfile", "-Command", ps_cmd], timeout=6)
    if rc != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
    except Exception:
        return []

    phone_count = int(data.get("phone_count") or 0)
    usb_count = int(data.get("usb_count") or 0)
    if phone_count == 0 and usb_count == 0:
        return []

    usbmux_ok = _usbmux_port_open()
    usb_items = data.get("usb") or []
    if isinstance(usb_items, dict):
        usb_items = [usb_items]
    udid = ""
    for item in usb_items:
        dev_id = str(item.get("DeviceID") or "")
        # e.g. USB\VID_05AC&PID_12A8\00008120000155510CE0C01E
        m = re.search(r"\\([0-9A-Fa-f]{16,40})$", dev_id)
        if m:
            udid = m.group(1)
            break

    did = f"ios:{udid[:12]}" if udid else "ios:usb-local-1"
    busy_by = device_lease_manager.holder(did)
    hints = [
        "已在 Windows 检测到本地 USB iPhone；若要直接自动化驱动真机 Safari，请在后端虚拟环境安装 pymobiledevice3（pip install pymobiledevice3）",
        "请在 iPhone 解锁并点击「信任此电脑」，并在「设置 → Safari 浏览器 → 高级」开启「网页检查器」",
    ]
    if not usbmux_ok:
        hints.append("未检测到本机 usbmuxd（127.0.0.1:27015），请确保已安装并启动 Apple Mobile Device Service / iTunes 驱动")

    return [
        MobileDeviceInfo(
            device_id=did,
            platform="ios",
            client_kind="ios_real_safari",
            browser_name="Safari",
            browser_version="Mobile Safari",
            model="Apple iPhone (USB)",
            brand="Apple",
            os_version="iOS",
            connection_mode="usb_webinspector",
            status="busy" if busy_by else "needs_setup",
            serial_or_udid=udid,
            busy_by=busy_by,
            setup_hints=hints,
            capabilities={
                "usbmux_connected": usbmux_ok,
                "apple_usb_driver_present": usb_count > 0,
                "webinspector_driver": "missing_pymobiledevice3",
                "real_browser": True,
            },
        )
    ]


def discover_ios_devices() -> list[MobileDeviceInfo]:
    """Discover locally connected iPhones on Windows via pymobiledevice3 or Windows PnP fallback."""
    devs = _discover_ios_via_pymobiledevice3()
    if devs:
        return devs
    return _discover_ios_via_windows_pnp()


def discover_local_devices() -> list[MobileDeviceInfo]:
    """Discover all local Android + iOS real devices plus any registered remote mobile nodes."""
    result: list[MobileDeviceInfo] = []
    result.extend(discover_android_devices())
    result.extend(discover_ios_devices())
    with _remote_devices_lock:
        for dev in _remote_devices.values():
            copy = MobileDeviceInfo(**asdict(dev))
            copy.busy_by = device_lease_manager.holder(copy.device_id)
            if copy.busy_by:
                copy.status = "busy"
            result.append(copy)
    return result


def resolve_device(device_id_or_kind: str) -> MobileDeviceInfo | None:
    """Resolve an explicit device_id (e.g. 'android:dcd8891f') or client_kind ('android_real_chrome')."""
    target = (device_id_or_kind or "").strip()
    if not target:
        return None
    devices = discover_local_devices()
    for d in devices:
        if d.device_id == target:
            return d
    for d in devices:
        if d.client_kind == target and d.status in {"ready", "needs_setup"}:
            return d
    for d in devices:
        if d.platform == target and d.status in {"ready", "needs_setup"}:
            return d
    return None


def _collect_mobile_layout_checks(page: Any) -> dict[str, Any]:
    """Evaluate mobile viewport rendering quality (overflow, DPR, viewport meta, UA)."""
    try:
        return page.evaluate(
            """() => {
                const vw = window.innerWidth || document.documentElement.clientWidth || 0;
                const vh = window.innerHeight || document.documentElement.clientHeight || 0;
                const sw = document.documentElement.scrollWidth || 0;
                const meta = document.querySelector('meta[name="viewport"]');
                return {
                    viewport_width: vw,
                    viewport_height: vh,
                    scroll_width: sw,
                    horizontal_overflow: sw > vw + 2,
                    overflow_px: Math.max(0, sw - vw),
                    device_pixel_ratio: window.devicePixelRatio || 1,
                    has_viewport_meta: Boolean(meta),
                    viewport_meta: meta ? (meta.getAttribute('content') || '') : '',
                    user_agent: navigator.userAgent || '',
                };
            }"""
        ) or {}
    except Exception:
        return {}


def _execute_page_actions(page: Any, actions: list[dict[str, Any]], timeout_ms: int) -> None:
    for action in actions or []:
        act_type = str(action.get("type") or "")
        sel = str(action.get("selector") or "")
        step_timeout = min(10000, timeout_ms)
        if act_type == "goto" and action.get("url"):
            page.goto(str(action["url"]), wait_until="domcontentloaded", timeout=timeout_ms)
        elif act_type in {"click", "tap"} and sel:
            loc = page.locator(sel).first
            if act_type == "tap":
                try:
                    loc.tap(timeout=step_timeout)
                except Exception:
                    loc.click(timeout=step_timeout)
            else:
                loc.click(timeout=step_timeout)
        elif act_type == "fill" and sel:
            page.locator(sel).first.fill(str(action.get("value") or ""), timeout=step_timeout)
        elif act_type == "press" and sel:
            page.locator(sel).first.press(str(action.get("key") or "Enter"), timeout=step_timeout)
        elif act_type == "select_option" and sel:
            page.locator(sel).first.select_option(str(action.get("value") or ""), timeout=step_timeout)
        elif act_type == "scroll":
            dy = int(action.get("y") or action.get("delta_y") or 500)
            page.evaluate(f"() => window.scrollBy(0, {dy})")
        elif act_type == "wait_selector" and sel:
            page.wait_for_selector(sel, timeout=step_timeout)
        elif act_type == "wait_ms":
            page.wait_for_timeout(int(action.get("ms") or 500))


def _cdp_send(ws: Any, msg_id: int, method: str, params: dict[str, Any] | None,
              events: BrowserEvents, timeout: float = 12.0) -> dict[str, Any]:
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rem = max(0.1, deadline - time.monotonic())
        try:
            raw = ws.recv(timeout=rem)
        except TimeoutError:
            break
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if "error" in data:
                raise RuntimeError(f"Chrome CDP {method} 未成功")
            return data.get("result") or {}
        events.receive(data)
    raise TimeoutError(f"Chrome CDP {method} 超时")


def visit_android_real_chrome(
    url: str,
    *,
    device: MobileDeviceInfo,
    owner: str = "qa-agent",
    wait_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    critical_selectors: list[str] | None = None,
    forbidden_domains: list[str] | None = None,
    check_selectors: list[str] | None = None,
    headers: dict[str, str] | None = None,
    news: bool = False,
    timeout_seconds: int = 35,
) -> dict[str, Any]:
    """Drive the real Google Chrome browser on a locally attached Android device over ADB + pure-Python CDP."""
    from websockets.sync.client import connect as ws_connect

    serial = device.serial_or_udid
    if not serial:
        raise ValueError(f"Android 真机 {device.device_id} 缺少 ADB 序列号")

    actions = actions or []
    critical_selectors = critical_selectors or []
    forbidden_domains = forbidden_domains or []
    check_selectors = check_selectors or []
    headers = headers or {}

    obs: dict[str, Any] = {
        "final_url": url,
        "http_status": 0,
        "title": "",
        "dir": "",
        "text": "",
        "console_errors": [],
        "policy_abort_errors": 0,
        "blocked_resources": {},
        "failed_requests": [],
        "xhr_requests": [],
        "popups": [],
        "forbidden_popups": [],
        "undefined_iframes": [],
        "visible_selectors": {},
        "occluded_selectors": [],
        "interactive_dom_snapshot": [],
        "screenshot_png": b"",
        "mobile_checks": {},
        "client_evidence": {
            "client_kind": "android_real_chrome",
            "real_device": True,
            "device_id": device.device_id,
            "device_model": f"{device.brand} {device.model}".strip(),
            "os_version": device.os_version,
            "browser_name": "Chrome",
            "browser_version": device.browser_version,
            "connection_mode": "usb_adb_cdp",
        },
    }

    device_lease_manager.acquire(device.device_id, owner=owner, ttl_seconds=max(90, timeout_seconds * 3))
    local_port = _pick_free_local_port()
    forwarded = False
    created_target_id = ""
    cdp_base = f"http://127.0.0.1:{local_port}"
    try:
        # Bring real Chrome to foreground so its DevTools unix socket responds immediately
        _run_cmd(["adb", "-s", serial, "shell", "am", "start", "-n", _CHROME_MAIN_ACTIVITY], timeout=6)
        time.sleep(0.8)

        rc, _out, err = _run_cmd(
            ["adb", "-s", serial, "forward", f"tcp:{local_port}", _CHROME_DEVTOOLS_SOCKET],
            timeout=6,
        )
        if rc != 0:
            raise RuntimeError(f"ADB 端口转发失败: {err.strip()}")
        forwarded = True

        cdp_meta: dict[str, Any] = {}
        page_ws_url = ""
        with httpx.Client(trust_env=False, timeout=5.0) as http_cli:
            for _ in range(8):
                try:
                    resp = http_cli.get(f"{cdp_base}/json/version")
                    if resp.status_code == 200:
                        cdp_meta = resp.json()
                        break
                except Exception:
                    time.sleep(0.4)
            if not cdp_meta:
                raise RuntimeError(
                    f"无法连接 Android 真机 {device.model} 的 Chrome DevTools（请确认手机已亮屏解锁且 Chrome 已打开）"
                )
            # Pick existing page target or create a fresh tab
            targets = http_cli.get(f"{cdp_base}/json/list").json() or []
            page_targets = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
                            and (test_tab_matches(t.get("url") or "", url) or t.get("url") in {
                                "about:blank", "chrome://newtab/", "chrome-native://newtab/",
                            })]
            if page_targets:
                page_ws_url = str(page_targets[0]["webSocketDebuggerUrl"])
            else:
                try:
                    from app.qa_agent.care_tabs import new_tab as create_tab

                    new_tab = create_tab(http_cli, cdp_base, {t["id"] for t in targets}, False)
                except ValueError as exc:
                    raise RuntimeError("请在 Android Chrome 前台打开测试站或空白页") from exc
                created_target_id = str(new_tab.get("id") or "")
                page_ws_url = str(new_tab.get("webSocketDebuggerUrl") or "")

        if not page_ws_url:
            raise RuntimeError("Android Chrome 未返回可用的页面 DevTools WebSocket 地址")

        obs["client_evidence"]["browser_version"] = str(cdp_meta.get("Browser") or device.browser_version)
        obs["client_evidence"]["user_agent"] = str(cdp_meta.get("User-Agent") or "")

        events = BrowserEvents(obs, url)
        seq = 0

        def call_cdp(method: str, params: dict[str, Any] | None = None, timeout: float = 12.0) -> dict[str, Any]:
            nonlocal seq
            seq += 1
            return _cdp_send(ws, seq, method, params, events, timeout=timeout)

        def eval_js(expression: str, timeout: float = 10.0) -> Any:
            res = call_cdp("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
            return (res.get("result") or {}).get("value")

        with ws_connect(page_ws_url, open_timeout=8, close_timeout=3, max_size=20 * 1024 * 1024, proxy=None) as ws:
            call_cdp("Page.enable")
            call_cdp("Runtime.enable")
            call_cdp("Network.enable")
            if headers:
                call_cdp("Network.setExtraHTTPHeaders", {"headers": headers})

            events.reset()
            obs.update(console_observed=True, network_observed=True)
            call_cdp("Page.navigate", {"url": url}, timeout=float(timeout_seconds))
            # Wait for document readyState interactive/complete
            ready_deadline = time.monotonic() + min(15.0, float(timeout_seconds))
            while time.monotonic() < ready_deadline:
                state = eval_js("document.readyState", timeout=4.0)
                if state in {"interactive", "complete"}:
                    break
                time.sleep(0.35)
            time.sleep(1.2)

            if wait_selector:
                sel_deadline = time.monotonic() + 8.0
                while time.monotonic() < sel_deadline:
                    if eval_js(f"Boolean(document.querySelector({json.dumps(wait_selector)}))", timeout=3.0):
                        break
                    time.sleep(0.3)

            for action in actions:
                act_type = str(action.get("type") or "")
                sel = str(action.get("selector") or "")
                if act_type == "goto" and action.get("url"):
                    call_cdp("Page.navigate", {"url": str(action["url"])}, timeout=float(timeout_seconds))
                    time.sleep(1.2)
                elif act_type in {"click", "tap"} and sel:
                    eval_js(f"(() => {{ const el = document.querySelector({json.dumps(sel)}); if (el) {{ el.scrollIntoView({{block:'center'}}); el.click(); return true; }} return false; }})()")
                    time.sleep(0.4)
                elif act_type == "fill" and sel:
                    val = str(action.get("value") or "")
                    eval_js(
                        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); if (!el) return false; "
                        f"el.focus(); el.value = {json.dumps(val)}; "
                        f"el.dispatchEvent(new Event('input', {{bubbles:true}})); "
                        f"el.dispatchEvent(new Event('change', {{bubbles:true}})); return true; }})()"
                    )
                elif act_type == "press" and sel:
                    key = str(action.get("key") or "Enter")
                    eval_js(
                        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); if (!el) return false; "
                        f"el.dispatchEvent(new KeyboardEvent('keydown', {{key:{json.dumps(key)}, bubbles:true}})); "
                        f"el.dispatchEvent(new KeyboardEvent('keyup', {{key:{json.dumps(key)}, bubbles:true}})); return true; }})()"
                    )
                elif act_type == "scroll":
                    dy = int(action.get("y") or action.get("delta_y") or 500)
                    eval_js(f"window.scrollBy(0, {dy})")
                    time.sleep(0.3)
                elif act_type == "wait_selector" and sel:
                    sel_deadline = time.monotonic() + 8.0
                    while time.monotonic() < sel_deadline:
                        if eval_js(f"Boolean(document.querySelector({json.dumps(sel)}))", timeout=3.0):
                            break
                        time.sleep(0.3)
                elif act_type == "wait_ms":
                    time.sleep(max(0.05, int(action.get("ms") or 500) / 1000.0))

            async def evaluate(script: str) -> Any:
                return eval_js(script)

            async def screenshot(layout: dict) -> bytes:
                result = call_cdp("Page.captureScreenshot", {"format": "png"})
                return base64.b64decode(result.get("data") or "")

            async def tap_support():
                from app.core.target_env import care_entry_url

                entry = care_entry_url()
                point = eval_js(f"""(()=>{{
                  if(location.href!=={entry!r}||
                     document.visibilityState!=='visible'||document.querySelector('iframe'))return null;
                  const targets=[...document.querySelectorAll('button')].filter(e=>e.offsetWidth&&!e.disabled&&
                    /^(online support|在线客服)$/i.test(e.innerText.trim()));
                  if(targets.length!==1)return null;
                  const b=targets[0],r=b.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
                  return b.contains(document.elementFromPoint(x,y))?{{x,y}}:null;
                }})()""")
                if not point:
                    return False
                call_cdp("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
                call_cdp("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                return True

            evaluate.tap_support = tap_support  # type: ignore[attr-defined]

            async def support_frame(script: str):
                from app.core.target_env import care_entry_url, care_support_prefix

                # Only the visible configured embedded support document, never an arbitrary frame.
                tree = call_cdp("Page.getFrameTree")["frameTree"]
                if tree["frame"]["url"] != care_entry_url():
                    return None
                matches = [
                    f["frame"]
                    for f in tree.get("childFrames", [])
                    if f["frame"]["url"].startswith(care_support_prefix())
                ]
                if len(matches) != 1:
                    return None
                context = call_cdp("Page.createIsolatedWorld", {"frameId": matches[0]["id"], "worldName": "care-test5"})
                reply = call_cdp(
                    "Runtime.evaluate",
                    {"expression": script, "contextId": context["executionContextId"], "returnByValue": True},
                )
                return reply.get("result", {}).get("value")

            evaluate.support_frame = support_frame  # type: ignore[attr-defined]
            from app.qa_agent.care_faults import ENTRY, attach
            if url == ENTRY:
                from app.qa_agent.care_tabs import android_tab, background_probe

                from app.qa_agent.care_android_input import attach as attach_android_input

                attach(evaluate, call_cdp, events)
                attach_android_input(evaluate, call_cdp)
                evaluate.background_cycle = background_probe(cdp_base, page_ws_url)  # type: ignore[attr-defined]
                evaluate.previous_tab = android_tab(cdp_base, page_ws_url)  # type: ignore[attr-defined]
            asyncio.run(capture(obs, url, evaluate, screenshot, news=news))

            for sel in check_selectors:
                obs["visible_selectors"][sel] = bool(
                    eval_js(
                        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); "
                        f"if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }})()"
                    )
                )

            for sel in critical_selectors:
                occluded = bool(
                    eval_js(
                        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); if (!el) return false; "
                        f"const r = el.getBoundingClientRect(); if (r.width === 0 || r.height === 0) return false; "
                        f"const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); "
                        f"return Boolean(top && top !== el && !el.contains(top) && !top.contains(el)); }})()"
                    )
                )
                if occluded:
                    obs["occluded_selectors"].append(sel)

    finally:
        if created_target_id:
            try:
                with httpx.Client(trust_env=False, timeout=3.0) as http_cli:
                    from app.qa_agent.care_tabs import browser_command

                    browser_command(http_cli, cdp_base, "closeTarget", targetId=created_target_id)
            except Exception as exc:
                logging.getLogger(__name__).debug("Could not close browser target: %s", type(exc).__name__)
        if forwarded:
            _run_cmd(["adb", "-s", serial, "forward", "--remove", f"tcp:{local_port}"], timeout=5)
        device_lease_manager.release(device.device_id, owner=owner)

    return obs


def _visit_ios_via_remote_webdriver(
    url: str,
    *,
    device: MobileDeviceInfo,
    actions: list[dict[str, Any]],
    timeout_seconds: int,
) -> dict[str, Any]:
    """Drive real iPhone Safari via a remote W3C WebDriver / SafariDriver / Appium endpoint."""
    base = device.remote_url.rstrip("/")
    obs: dict[str, Any] = {
        "final_url": url,
        "http_status": 0,
        "http_observed": False,
        "console_observed": False,
        "network_observed": False,
        "title": "",
        "dir": "",
        "text": "",
        "console_errors": [],
        "failed_requests": [],
        "xhr_requests": [],
        "popups": [],
        "forbidden_popups": [],
        "undefined_iframes": [],
        "visible_selectors": {},
        "occluded_selectors": [],
        "interactive_dom_snapshot": [],
        "screenshot_png": b"",
        "mobile_checks": {},
        "client_evidence": {
            "client_kind": "ios_real_safari",
            "real_device": True,
            "device_id": device.device_id,
            "device_model": device.model,
            "os_version": device.os_version,
            "browser_name": "Safari",
            "browser_version": device.browser_version,
            "connection_mode": "remote_webdriver",
        },
    }
    from app.qa_agent.mobile_page import care_observer
    from app.qa_agent.safari_remote import ENTRY, target, visit

    care_session = url == ENTRY and not actions and care_observer.get() is not None
    if care_session and target.get() != (device.device_id, base):
        raise ValueError("未绑定本项目的 Safari 自动化节点及设备")
    session_id = ""
    with httpx.Client(trust_env=False, timeout=float(timeout_seconds)) as cli:
        sess_resp = cli.post(
            f"{base}/session",
            json={
                "capabilities": {
                    "alwaysMatch": {
                        "platformName": "iOS",
                        "browserName": "Safari",
                        **({"safari:deviceUDID": device.device_id, "safari:useSimulator": False} if care_session else {}),
                    }
                }
            },
        )
        sess_resp.raise_for_status()
        payload = sess_resp.json()
        session_id = str(payload.get("value", {}).get("sessionId") or payload.get("sessionId") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", session_id):
            raise RuntimeError("远程 iOS Safari WebDriver 未返回有效 sessionId")
        try:
            if care_session:
                caps = payload.get("value", {}).get("capabilities", {})
                return asyncio.run(asyncio.wait_for(
                    visit(cli, f"{base}/session/{session_id}", caps, obs), timeout_seconds
                ))
            cli.post(f"{base}/session/{session_id}/url", json={"url": url}).raise_for_status()
            time.sleep(1.2)
            for action in actions:
                act_type = str(action.get("type") or "")
                sel = str(action.get("selector") or "")
                if act_type == "wait_ms":
                    time.sleep(max(0.1, int(action.get("ms") or 500) / 1000.0))
                elif act_type in {"click", "tap"} and sel:
                    cli.post(
                        f"{base}/session/{session_id}/execute/sync",
                        json={"script": "const el=document.querySelector(arguments[0]); if(el) el.click();", "args": [sel]},
                    )
                elif act_type == "fill" and sel:
                    cli.post(
                        f"{base}/session/{session_id}/execute/sync",
                        json={
                            "script": "const el=document.querySelector(arguments[0]); if(el){el.value=arguments[1];el.dispatchEvent(new Event('input',{bubbles:true}));}",
                            "args": [sel, str(action.get("value") or "")],
                        },
                    )
                elif act_type == "scroll":
                    dy = int(action.get("y") or action.get("delta_y") or 500)
                    cli.post(
                        f"{base}/session/{session_id}/execute/sync",
                        json={"script": f"window.scrollBy(0, {dy});", "args": []},
                    )

            obs["final_url"] = str(cli.get(f"{base}/session/{session_id}/url").json().get("value") or url)
            obs["title"] = str(cli.get(f"{base}/session/{session_id}/title").json().get("value") or "")
            eval_res = cli.post(
                f"{base}/session/{session_id}/execute/sync",
                json={
                    "script": (
                        "return {dir: document.documentElement.getAttribute('dir')||'', "
                        "text: ((document.body&&document.body.innerText)||'').slice(0,20000), "
                        "vw: window.innerWidth||0, vh: window.innerHeight||0, "
                        "sw: document.documentElement.scrollWidth||0, dpr: window.devicePixelRatio||1, "
                        "ua: navigator.userAgent||''};"
                    ),
                    "args": [],
                },
            ).json().get("value") or {}
            if isinstance(eval_res, dict):
                obs["dir"] = str(eval_res.get("dir") or "")
                obs["text"] = str(eval_res.get("text") or "")
                vw = int(eval_res.get("vw") or 0)
                sw = int(eval_res.get("sw") or 0)
                obs["mobile_checks"] = {
                    "viewport_width": vw,
                    "viewport_height": int(eval_res.get("vh") or 0),
                    "scroll_width": sw,
                    "horizontal_overflow": sw > vw + 2 if vw else False,
                    "overflow_px": max(0, sw - vw) if vw else 0,
                    "device_pixel_ratio": eval_res.get("dpr") or 1,
                    "user_agent": str(eval_res.get("ua") or ""),
                }
            shot_b64 = cli.get(f"{base}/session/{session_id}/screenshot").json().get("value") or ""
            if isinstance(shot_b64, str) and shot_b64:
                obs["screenshot_png"] = base64.b64decode(shot_b64)
        finally:
            try:
                cli.delete(f"{base}/session/{session_id}")
            except Exception as exc:
                logging.getLogger(__name__).debug("Could not close device session: %s", type(exc).__name__)
    return obs


def visit_ios_real_safari(
    url: str,
    *,
    device: MobileDeviceInfo,
    owner: str = "qa-agent",
    wait_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    news: bool = False,
    timeout_seconds: int = 35,
) -> dict[str, Any]:
    """Drive real iPhone Safari via remote WebDriver or Windows USB pymobiledevice3 WebInspector."""
    actions = actions or []
    device_lease_manager.acquire(device.device_id, owner=owner, ttl_seconds=max(90, timeout_seconds * 3))
    try:
        if device.connection_mode == "remote_webdriver" and device.remote_url:
            return _visit_ios_via_remote_webdriver(
                url, device=device, actions=actions, timeout_seconds=timeout_seconds
            )

        from app.qa_agent.webkit_driver import visit

        return asyncio.run(asyncio.wait_for(visit(url, device, actions, wait_selector, news), timeout_seconds))
    finally:
        device_lease_manager.release(device.device_id, owner=owner)


def probe_device(device_id: str, test_url: str = "about:blank") -> dict[str, Any]:
    """Run a live health probe against a real Android Chrome or iPhone Safari device."""
    device = resolve_device(device_id)
    if device is None:
        return {
            "device_id": device_id,
            "ok": False,
            "status": "offline",
            "message": f"未找到在线设备: {device_id}",
            "setup_hints": ["请检查手机 USB 数据线连接并刷新设备列表"],
        }

    started = time.monotonic()
    try:
        if device.platform == "android":
            obs = visit_android_real_chrome(
                test_url,
                device=device,
                owner=f"probe:{device.device_id}",
                timeout_seconds=25,
            )
        else:
            obs = visit_ios_real_safari(
                test_url,
                device=device,
                owner=f"probe:{device.device_id}",
                timeout_seconds=25,
            )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "device_id": device.device_id,
            "ok": True,
            "status": "ready",
            "elapsed_ms": elapsed_ms,
            "final_url": obs.get("final_url", test_url),
            "title": obs.get("title", ""),
            "has_screenshot": bool(obs.get("screenshot_png")),
            "mobile_checks": obs.get("mobile_checks") or {},
            "client_evidence": obs.get("client_evidence") or {},
            "message": f"真机 {device.model} ({device.browser_name}) 探活成功",
        }
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "device_id": device.device_id,
            "ok": False,
            "status": "needs_setup",
            "elapsed_ms": elapsed_ms,
            "message": str(exc),
            "setup_hints": device.setup_hints,
        }


def visit_browser_on_client(
    url: str,
    *,
    client_target: str = "desktop_chromium",
    desktop_visitor: Callable[..., dict[str, Any]] | None = None,
    owner: str = "qa-agent",
    viewport: dict[str, int] | None = None,
    wait_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    critical_selectors: list[str] | None = None,
    forbidden_domains: list[str] | None = None,
    check_selectors: list[str] | None = None,
    headers: dict[str, str] | None = None,
    read_boundary: Any = None,
    read_api: str = "",
    news: bool = False,
    timeout_seconds: int = 30,
) -> dict[str, Any]:
    """Unified client router: desktop Playwright Chromium, Android Real Chrome, or iPhone Real Safari."""
    target = (client_target or "desktop_chromium").strip()
    if target in {"", "desktop", "desktop_chromium", "web"}:
        if desktop_visitor is None:
            from app.qa_agent.runner import _default_browser_visit

            desktop_visitor = _default_browser_visit
        obs = desktop_visitor(
            url,
            viewport=viewport,
            wait_selector=wait_selector,
            actions=actions,
            critical_selectors=critical_selectors,
            forbidden_domains=forbidden_domains,
            check_selectors=check_selectors,
            headers=headers,
            read_boundary=read_boundary,
            read_api=read_api,
            timeout_seconds=timeout_seconds,
        )
        obs.setdefault(
            "client_evidence",
            {
                "client_kind": "desktop_chromium",
                "real_device": False,
                "device_id": "desktop_chromium",
                "device_model": "Desktop Playwright Chromium",
                "os_version": os.name,
                "browser_name": "Chromium",
                "browser_version": "",
                "connection_mode": "local_playwright",
            },
        )
        return obs

    device = resolve_device(target)
    if device is None:
        raise RuntimeError(
            f"目标真机客户端 '{target}' 当前未连接或不可用（严禁静默降级为桌面模拟浏览器，请连接真机后重试）"
        )
    if device.platform == "android":
        return visit_android_real_chrome(
            url,
            device=device, news=news,
            owner=owner,
            wait_selector=wait_selector,
            actions=actions,
            critical_selectors=critical_selectors,
            forbidden_domains=forbidden_domains,
            check_selectors=check_selectors,
            headers=headers,
            timeout_seconds=timeout_seconds,
        )
    return visit_ios_real_safari(
        url,
        device=device, news=news,
        owner=owner,
        wait_selector=wait_selector,
        actions=actions,
        timeout_seconds=timeout_seconds,
    )
