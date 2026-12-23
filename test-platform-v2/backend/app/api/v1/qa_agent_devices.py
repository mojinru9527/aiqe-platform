"""Local & Remote Real Mobile Device Management API for QA Agent.

Zero ORM imports; thin route layer delegating directly to `app.qa_agent.mobile_devices`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.deps import CurrentUser, require_permission
from app.qa_agent import mobile_devices
from app.schemas.common import R

router = APIRouter(prefix="/qa-agent", tags=["资深测试 AI Agent 移动真机"])
_read = require_permission("mission:list")
_execute = require_permission("mission:execute")
_manage = require_permission("execution:manage")


class DeviceProbeIn(BaseModel):
    test_url: str = Field(default="about:blank", max_length=500)


class RemoteDeviceIn(BaseModel):
    device_id: str = Field(min_length=2, max_length=80)
    platform: str = Field(pattern=r"^(android|ios)$")
    remote_url: str = Field(min_length=8, max_length=300)
    model: str = Field(default="", max_length=120)
    os_version: str = Field(default="", max_length=60)
    browser_version: str = Field(default="", max_length=60)


@router.get("/devices", response_model=R[dict], summary="获取本地与远程可用移动真机列表")
def list_mobile_devices(_current: CurrentUser = Depends(_read)):
    devices = mobile_devices.discover_local_devices()
    items = [d.to_public_dict() for d in devices]
    return R.ok(
        {
            "desktop_client": {
                "device_id": "desktop_chromium",
                "platform": "desktop",
                "client_kind": "desktop_chromium",
                "browser_name": "Chromium",
                "model": "Desktop Playwright Chromium",
                "status": "ready",
                "real_device": False,
            },
            "devices": items,
            "summary": {
                "total": len(items),
                "ready": sum(1 for d in items if d["status"] == "ready"),
                "android": sum(1 for d in items if d["platform"] == "android"),
                "ios": sum(1 for d in items if d["platform"] == "ios"),
            },
        }
    )


@router.post("/devices/{device_id:path}/probe", response_model=R[dict], summary="对指定真机执行实时浏览器探活")
def probe_mobile_device(
    device_id: str,
    body: DeviceProbeIn | None = None,
    _current: CurrentUser = Depends(_execute),
):
    test_url = (body.test_url if body else "about:blank").strip() or "about:blank"
    result = mobile_devices.probe_device(device_id, test_url=test_url)
    return R.ok(result)


@router.post("/devices/remote", response_model=R[dict], status_code=201, summary="注册远程移动真机 WebDriver 节点")
def register_remote_mobile_device(body: RemoteDeviceIn, _current: CurrentUser = Depends(_manage)):
    try:
        info = mobile_devices.register_remote_device(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return R.ok(info.to_public_dict())
