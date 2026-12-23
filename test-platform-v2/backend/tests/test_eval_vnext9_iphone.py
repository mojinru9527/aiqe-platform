"""VNext.9 device receipts, Test5 scope, privacy and translation handoff."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.qa_agent import iphone_mcp, safari_care, safari_fault
from app.services.eval import care_contract, care_review, care_semantics, eval_service
from app.services.eval.care_alerts import logout_trace
from app.services.eval.care_phone import native_entry_confirmed
from app.services.eval.evidence import check
from app.services.eval.news_evidence import digest
from app.services.eval.planning import CHANNELS

STATUS = """Controls iPhone: bound (from IPHONE_MCP_UDID)
Connected via: USB (tunnel, no Xcode)
Locked: no
Foreground app: Safari (com.apple.mobilesafari)"""


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("USB", "Wi-Fi", "wda_unavailable"),
        ("bound", "bound2", "device_mismatch"),
        ("no", "yes", "locked"),
        ("mobilesafari", "other", "not_safari"),
        ("Safari", "Browser", "ready"),
    ],
)
def test_device_binding(old, new, expected):
    assert iphone_mcp.status(STATUS.replace(old, new), "bound") == expected


@pytest.mark.parametrize("ready,unique", [(True, True), (True, False), (False, False)])
def test_stdio_exact_tap(monkeypatch, tmp_path, ready, unique):
    import mcp
    from mcp.client import stdio

    @asynccontextmanager
    async def streams(config, errlog):
        assert config.env["IPHONE_MCP_UDID"] == "bound"
        assert config.env["IPHONE_MCP_AUTO_RECOVER"] == "0"
        assert "QA_CARE_PASSWORD_1" not in config.env
        yield (None, None)

    @asynccontextmanager
    async def client(*streams):
        yield SimpleNamespace(initialize=AsyncMock())

    receipt = "Tapped “Online support” at (20, 40) — match 1 of " + ("1." if unique else "2.")
    call = AsyncMock(side_effect=[STATUS, STATUS if ready else STATUS.replace("bound", "other"), receipt])
    monkeypatch.setenv("QA_IPHONE_MCP", str(tmp_path / "iphone-mcp"))
    monkeypatch.setenv("QA_CARE_PASSWORD_1", "private")
    monkeypatch.setattr(stdio, "stdio_client", streams)
    monkeypatch.setattr(mcp, "ClientSession", client)
    monkeypatch.setattr(iphone_mcp, "call", call)

    async def run():
        diag = {}
        async with iphone_mcp.connect("bound", diag) as tap:
            assert diag == {"iphone_mcp": "ready"}
            assert not await tap("arbitrary", AsyncMock())
            assert await tap("Online support", AsyncMock(return_value=True)) is unique
            assert call.await_count == 2 + int(ready)
            if ready:
                assert call.await_args.kwargs == dict(text="Online support", exact=True)

    asyncio.run(run())


@pytest.mark.parametrize("sent,trusted", [(True, True), (True, False), (False, True)])
def test_mcp_and_webkit_must_agree(monkeypatch, sent, trusted):
    driver = AsyncMock()
    button = AsyncMock()
    driver.find_elements.return_value = [button]
    session = AsyncMock()
    tap = AsyncMock(return_value=sent)

    async def script(code, *args):
        if "?.('label')" in code:
            return "Online support"
        if "?.(true)" in code or "?.(false)" in code:
            return trusted
        return True

    driver.execute_script.side_effect = script

    async def observe(obs, target, evaluate, *args, **kwargs):
        assert await evaluate.tap_support() is (sent and trusted)
        assert native_entry_confirmed(obs) is (sent and trusted)

    monkeypatch.setattr(safari_care, "capture", observe)
    monkeypatch.setattr(safari_care, "asyncio", SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout))
    asyncio.run(safari_care.drive(driver, SimpleNamespace(XPATH="xpath"), {}, usb=session, mcp_tap=tap))
    tap.assert_awaited_once()
    button.click.assert_not_awaited()
    session.perform_interaction_sequence.assert_not_awaited()


@pytest.mark.parametrize("panel,queue", [(True, False), (False, True), (False, False)])
def test_immediate_disclosure_is_not_masked(panel, queue):
    clear = dict(loaded=True, reply_panel=False, reply_queue=False, draft=False)
    trace = logout_trace([dict(clear, reply_panel=panel, reply_queue=queue), clear, clear, clear])
    assert trace["transcript_samples"] == ([0] if panel else [])
    assert trace["queue_samples"] == ([0] if queue else [])
    assert trace["complete"] and not logout_trace([clear] * 3)["complete"]


@pytest.mark.parametrize("client", CHANNELS[1:])
@pytest.mark.parametrize("damaged", [False, True])
def test_cross_device_packet(monkeypatch, client, damaged):
    ref = care_contract.TRANSLATION["pairs"]["TR-08"]
    dev = dict(
        source=ref[2],
        draft=ref[4],
        incoming=ref[3],
        preview=ref[5],
        run="owned",
        binding=care_contract.binding("TR-25", client, "owned", "batch"),
    )
    if client == CHANNELS[1]:
        dev.update(real_device=False, second_context=True, delivered=True if damaged else 1, reloaded=1)
    else:
        dev.update(
            real_device=True,
            model="phone",
            conversation="owned-private",
            english=True,
            before=[1, 1, 0, 1],
            restored=[1, 1, 0, 1],
            archive_counts=[1, int(not damaged)],
        )
    dev["semantic_assessment"] = care_semantics.assess("TR-25", dev)
    row = dict(
        client=client,
        device=dev,
        probe=True,
        outcome="BLOCKED",
        gap="NEEDS_REVIEW",
        assertions=[check(n, True, True) for n in ("离线恢复", "跨端实收", "归档一致")]
        + [check("语义复核", None, True)],
    )
    row["proof"] = digest(["batch", "EV-03", row])
    es = SimpleNamespace(id=14, eval_set_hash="batch", project_id=2, status="completed")
    item = SimpleNamespace(
        id=7,
        eval_set_id=14,
        review_action="approved",
        item_code="EV-03",
        execution_mode="care_evidence",
        executable_spec_json=json.dumps(dict(case="TR-25")),
        execution_summary_json=json.dumps(dict(verified_hash="batch", records=[row])),
    )
    monkeypatch.setattr(eval_service, "_clients", lambda _: [client])
    report = care_review.translation_packet(es, item, client)
    assert report["pending_review"] is not damaged
    assert "private" not in str(report) and "language_review" not in item.execution_summary_json


def test_abort_only_the_first_bound_fetch():
    from pathlib import Path
    from playwright.async_api import async_playwright

    async def run():
        async with async_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists() and not list(
                Path(pw.chromium.executable_path).parents[2].glob("chromium_headless_shell-*")
            ):
                pytest.skip("Playwright Chromium unavailable")
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.fulfill(body="<body>test</body>", content_type="text/html"))
            await page.goto(safari_fault.ENTRY)

            async def evaluate(code):
                return await page.evaluate(code)

            safari_fault.attach_isolated(evaluate)
            await evaluate("window.saved=window.fetch; true")
            probe = "fetch('/api/care/ticket?case=1').then(()=>true,e=>e.name)"
            async with evaluate.care_fault("ticket") as hits:
                assert await evaluate(probe.replace("ticket", "ticket-other")) is True
                assert await evaluate(probe) == "AbortError"
            assert hits() == 1
            assert await evaluate("window.fetch===window.saved")
            assert await evaluate(probe) is True
            async with evaluate.care_fault("ticket") as hits:
                assert await evaluate(probe) == "AbortError"
                assert await evaluate(probe) is True
            assert not hits()
            with pytest.raises(RuntimeError):
                async with evaluate.care_fault("ticket"):
                    raise RuntimeError("stop")
            assert await evaluate("window.fetch===window.saved")
            await page.goto(safari_fault.ENTRY + "-other")
            with pytest.raises(ValueError):
                async with evaluate.care_fault("ticket"):
                    pytest.fail("wrong page")
            await browser.close()

    asyncio.run(run())


@pytest.mark.parametrize("created,expected", [("new", True), ("same", False)])
def test_ios_restores_only_its_blank_tab(monkeypatch, created, expected):
    from app.qa_agent import care_tabs

    driver = AsyncMock()
    driver.get_current_window_handle.side_effect = ["same", created, created]
    evaluate = AsyncMock(return_value=True)
    monkeypatch.setattr(care_tabs, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    cycle = care_tabs.safari_background(driver)
    if expected:
        assert asyncio.run(cycle(evaluate))
    else:
        with pytest.raises(ValueError):
            asyncio.run(cycle(evaluate))
    assert driver.close.await_count == int(expected)
    driver.switch_to.window.assert_awaited_once_with("same")
    assert "visibilitychange" in evaluate.await_args_list[0].args[0]
    assert "?.()" in evaluate.await_args_list[-1].args[0]


@pytest.mark.parametrize(
    "marker,control,expected",
    [(1, None, False), (0, None, None), (1, True, False), (0, True, True), (0, False, False), (True, True, None)],
)
def test_missing_badge_does_not_conceal_a_draft_leak(marker, control, expected):
    from app.services.eval.care_events import compare
    from app.services.eval.care_inbox_switch import isolation_count

    assert compare(isolation_count(marker, control)) is expected


@pytest.mark.parametrize("label", ["Online support", "在线客服", "unrelated"])
@pytest.mark.parametrize(
    "sent,frame,trusted", [(True, True, True), (False, True, True), (True, False, True), (True, True, False)]
)
def test_mcp_inspector_needs_matching_tap_event_and_frame(monkeypatch, label, sent, frame, trusted):
    from app.qa_agent import safari_access

    async def evaluate(code):
        if code.endswith("?.label"):
            return label
        if code.endswith("?.stop()"):
            return trusted
        if code == safari_access.FRAME:
            return frame
        return True

    async def tap(actual, recheck):
        assert actual == label and await recheck()
        return sent

    fallback = AsyncMock()
    monkeypatch.setattr(safari_access, "press_support", fallback)
    monkeypatch.setattr(safari_access, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    mcp = AsyncMock(side_effect=tap)
    obs = {"automation": "inspector", "automation_diagnostic": {"iphone_mcp": "ready"}}
    result = asyncio.run(safari_access.native_entry(None, evaluate, obs, mcp_tap=mcp))
    assert result is (label != "unrelated" and sent and frame and trusted)
    assert mcp.await_count == int(label != "unrelated")
    fallback.assert_not_awaited()
    obs["input_method"] = "iphone_mcp" if result else "iphone_mcp_unconfirmed"
    assert native_entry_confirmed(obs) is result
    obs["automation_diagnostic"]["iphone_mcp"] = "not_safari"
    assert not native_entry_confirmed(obs)


@pytest.mark.parametrize("entry_only", [True, False])
def test_member_login_never_uses_the_regular_mcp_tab(monkeypatch, entry_only):
    from app.qa_agent import webkit_driver
    from app.qa_agent.mobile_page import care_observer
    import sys

    events = []
    usb = SimpleNamespace(close=AsyncMock())
    inspector = SimpleNamespace(
        state="WIRAutomationAvailabilityAvailable",
        close=AsyncMock(),
        connect=AsyncMock(),
        open_app=AsyncMock(return_value=SimpleNamespace(bundle="com.apple.mobilesafari")),
    )
    device = SimpleNamespace(serial_or_udid="bound", device_id=1, model="iphone", os_version="27", browser_version="27")

    @asynccontextmanager
    async def connect(udid, diagnostic):
        assert udid == "bound"
        events.append("start")
        try:
            yield AsyncMock()
        finally:
            events.append("stop")

    # CI can exercise session ownership without installing the optional USB driver.
    monkeypatch.setitem(
        sys.modules, "pymobiledevice3.lockdown", SimpleNamespace(create_using_usbmux=AsyncMock(return_value=usb))
    )
    monkeypatch.setitem(
        sys.modules,
        "pymobiledevice3.services.webinspector",
        SimpleNamespace(WebinspectorService=lambda **kw: inspector),
    )
    monkeypatch.setattr(iphone_mcp, "connect", connect)
    attach = AsyncMock(side_effect=RuntimeError("no dedicated tab"))
    isolated = AsyncMock(side_effect=RuntimeError("private session"))
    monkeypatch.setattr(webkit_driver, "find_page", attach)
    monkeypatch.setattr(safari_care, "connect_native", isolated)
    token = care_observer.set(SimpleNamespace(entry_only=entry_only))
    try:
        with pytest.raises(RuntimeError, match="no dedicated tab" if entry_only else "private session"):
            asyncio.run(webkit_driver.visit(safari_care.ENTRY, device, [], "", False))
    finally:
        care_observer.reset(token)
    assert events == (["start", "stop"] if entry_only else [])
    assert attach.await_count == int(entry_only)
    assert isolated.await_count == int(not entry_only)
    usb.close.assert_awaited_once()
    inspector.close.assert_awaited_once()
