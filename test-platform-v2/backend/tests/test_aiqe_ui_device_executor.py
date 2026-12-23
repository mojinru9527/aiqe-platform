"""M10-347b：playwright / appium 执行器测试（mock 浏览器/设备，真实逻辑由本地实测覆盖）。"""
from __future__ import annotations

import socket
import sys
import types

import httpx
import pytest

from app.aiqe.security import ExecutionCapabilities, PolicyDecision, TargetPolicy
from app.aiqe.services import node_executor


def _allow_policy() -> TargetPolicy:
    """V16-001：网络/浏览器/设备节点只能拿服务端 ALLOW 策略执行。"""
    return TargetPolicy(
        project_id=1,
        version=1,
        source="test",
        allowed_hosts=("example.com",),
        allowed_ports=(443,),
        decision=PolicyDecision.ALLOW,
    )


class _Resp:
    def __init__(self, data):
        self._data = data
        self.status_code = 200

    def json(self):
        return self._data

    def raise_for_status(self):
        return None


class _FakeAppiumClient:
    def __init__(self, *args, **kwargs):
        self.calls: list[tuple[str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, path, json=None):
        self.calls.append(("POST", path))
        if path == "/session":
            return _Resp({"value": {"sessionId": "s-1"}})
        if path.endswith("/element"):
            return _Resp({"value": {"ELEMENT": "e-1"}})
        return _Resp({"value": None})

    def get(self, path):
        self.calls.append(("GET", path))
        return _Resp({"value": '<hierarchy><node text="CAMEL LIVE" /></hierarchy>'})

    def delete(self, path):
        self.calls.append(("DELETE", path))
        return _Resp({"value": None})


def test_playwright_is_dispatched(monkeypatch):
    monkeypatch.setattr(
        node_executor,
        "_execute_playwright",
        lambda spec, *, policy_context: node_executor.NodeExecution(
            status="PASSED", detail={"url": "x"}
        ),
    )
    node = types.SimpleNamespace(driver_key="playwright", input_ref={"url": "https://example"})
    assert (
        node_executor.execute_node(node, policy_context=_allow_policy()).status == "PASSED"
    )


def test_playwright_missing_browser_blocks(monkeypatch):
    def resolved(host, port, **kwargs):
        assert host == "example.com" and port == 443
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolved)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    out = node_executor._execute_playwright(
        {"url": "https://example.com"}, policy_context=_allow_policy()
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "BROWSER_UNAVAILABLE"


def test_playwright_resolution_failure_blocks_before_browser(monkeypatch):
    def unavailable(host, port, **kwargs):
        raise socket.gaierror("offline")

    monkeypatch.setattr(socket, "getaddrinfo", unavailable)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    out = node_executor._execute_playwright(
        {"url": "https://example.com"}, policy_context=_allow_policy()
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "DNS_RESOLUTION_FAILED"


def test_playwright_requires_url():
    out = node_executor._execute_playwright({}, policy_context=_allow_policy())
    assert out.status == "FAILED"
    assert out.error_class == "INPUT_INVALID"


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED"])
def test_browser_cleanup_attempts_every_resource_and_cannot_turn_into_a_pass(monkeypatch, status):
    from app.aiqe.drivers.playwright_driver import PlaywrightDriver

    released = []

    class Broken:
        def close(self, *args):
            released.append(True)
            raise RuntimeError("sensitive browser output")

        stop = close
        __exit__ = close

    def execute(driver, spec):
        driver._context = driver._browser = driver._cm = driver._proxy = Broken()
        return types.SimpleNamespace(status=status, data={}, evidence=[], error_class="ACTION_FAILED")

    monkeypatch.setattr(PlaywrightDriver, "execute", execute)
    out = node_executor._execute_playwright({"url": "https://example.com"}, policy_context=_allow_policy())
    assert len(released) == 4
    assert out.status == ("BLOCKED" if status == "SUCCEEDED" else "FAILED")
    assert out.error_class == ("BROWSER_CLEANUP_UNVERIFIED" if status == "SUCCEEDED" else "ACTION_FAILED")
    assert len(out.detail["cleanup_errors"]) == 4
    assert "sensitive browser output" not in repr(out)


def test_playwright_without_policy_blocks():
    out = node_executor._execute_playwright(
        {"url": "https://example.com"}, policy_context=ExecutionCapabilities.NONE
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "TARGET_POLICY_MISSING_BINDING"


def test_appium_dispatched_and_passes(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _FakeAppiumClient)
    out = node_executor._execute_appium(
        {
            "appium_url": "http://127.0.0.1:4723",
            "app_package": "com.camelrn",
            "expect_text": "CAMEL",
            "click_text": "CAMEL",
        },
        policy_context=_allow_policy(),
    )
    assert out.status == "PASSED", out
    assert out.detail["clicked"] is True
    assert out.detail["expect_text_found"] is True
    assert out.detail["source_len"] > 0


@pytest.mark.parametrize("failure", ["exception", "error_body"])
def test_device_driver_never_passes_unconfirmed_release(monkeypatch, failure):
    class Detached(_FakeAppiumClient):
        def delete(self, path):
            if failure == "exception":
                raise httpx.ReadTimeout("release not confirmed")
            return _Resp({"value": {"error": "unknown error"}})

    monkeypatch.setattr(httpx, "Client", Detached)
    out = node_executor._execute_appium(
        {"appium_url": "http://127.0.0.1:4723", "app_package": "com.camelrn", "expect_text": "CAMEL"},
        policy_context=_allow_policy(),
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "DEVICE_CLEANUP_UNVERIFIED"
    assert out.detail["session_released"] is False


def test_appium_rejects_non_local_service_url():
    out = node_executor._execute_appium(
        {"appium_url": "http://10.0.0.8:4723", "expect_text": "CAMEL"},
        policy_context=_allow_policy(),
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "DEVICE_SERVICE_NOT_LOCAL"


def test_appium_text_mismatch_fails(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _FakeAppiumClient)
    out = node_executor._execute_appium(
        {"appium_url": "http://127.0.0.1:4723", "expect_text": "NOT-THERE"},
        policy_context=_allow_policy(),
    )
    assert out.status == "FAILED"
    assert out.error_class == "TEXT_MISMATCH"


def test_appium_unavailable_blocks(monkeypatch):
    class _Refuse(_FakeAppiumClient):
        def post(self, path, json=None):
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "Client", _Refuse)
    out = node_executor._execute_appium(
        {"appium_url": "http://127.0.0.1:9"}, policy_context=_allow_policy()
    )
    assert out.status == "BLOCKED"
    assert out.error_class == "APPIUM_UNAVAILABLE"


def test_unknown_driver_blocked():
    node = types.SimpleNamespace(driver_key="iot", input_ref={})
    out = node_executor.execute_node(node, policy_context=ExecutionCapabilities.NONE)
    assert out.status == "BLOCKED"
    assert out.error_class == "UNSUPPORTED_DRIVER"
