"""Real-device execution boundaries for the 43-case Test5 follow-up."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.qa_agent import safari_fault, safari_remote
from app.qa_agent.care_faults import TICKET
from app.qa_agent.care_tabs import safari_tab
from app.services.eval import care, care_contract, care_events, care_routes
from app.services.eval.care_live import candidates
from app.services.eval.care_match import configured
from app.services.eval.care_scope import WEB, HOME, ENTRY
from app.services.eval.change_sources import digest
from app.services.eval.planning import CHANNELS


def plan(text):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, _ = care.plan("demo-webapp", "Test5 客服 " + text, list(CHANNELS), refs)
    return refs["care"], {i["source_trace"]["care_id"] for i in items}


def test_group_protocol_is_explicit():
    info, items = plan("四端复测剩余43条Agent能力缺口，跨端竞争稳定性")
    assert set(info["scope"]["explicit"]) == care_routes.RETEST
    assert all("CARE-" + k.upper() in items for k in care.PROTOCOL)
    assert "CARE-E2E" not in items
    assert info["scope"]["race_repeats"]
    for request in ("Web 复测剩余43条Agent能力缺口", "四端只读复测剩余43条Agent能力缺口", "四端复测 HOST-03"):
        info, items = plan(request)
        assert "CARE-QUEUE" not in items
        if "只读" in request:
            assert not info["scope"]["member_write"]


@pytest.mark.parametrize("key", ["HOST-01", "HOST-02", "LINK-01", "LINK-06", "RBA-07"])
def test_boolean_only_or_partial_observations_cannot_release(key):
    expected = care_contract.CHECKS[key]
    events = {name: care_events.count(1) for name in expected}
    device = {"observations": events, "observation_binding": digest([None, events])}
    assert not care_events.checked(key, device, expected)
    assert key in care_routes.REPLAY


def test_config_replay_requires_actual_variants():
    expected = care_contract.CHECKS["LINK-01"]
    events = {name: care_events.count(n, n) for name, n in zip(expected, [1, 0, 0, 1], strict=True)}
    device = {
        "observations": events,
        "observation_binding": digest([None, events]),
        "modes": ["on", "off", "empty"],
        "live_match": True,
    }
    assert care_events.checked("LINK-01", device, expected)
    assert not care_events.checked("LINK-01", {**device, "modes": ["on"] * 3}, expected)
    events["关闭隐藏"] = care_events.count(1)
    device["observation_binding"] = digest([None, events])
    assert not care_events.checked("LINK-01", device, expected)


def test_live_fixture_priority_and_configuration_binding():
    root = HOME + "/football/match-home-vs-away/"
    rows = [(root + str(i), False) for i in range(6)]
    assert candidates([*rows, (root + "7", True), (root + "7", True), ("https://example.com", True)]) == [
        root + "7",
        root + "0",
        root + "1",
        root + "2",
    ]
    row = {"link_url": "/customer-service", "enable_link": "1"}
    assert configured({"data": [row]}) is row
    for data in (
        None,
        [],
        [row, row],
        [{"link_url": ENTRY + "-extra", "enable_link": True}],
        [{"link_url": ENTRY, "enable_link": "0"}],
        [{"link_url": "//example.com/customer-service", "enable_link": True}],
    ):
        assert configured({"data": data}) is None


CAPS = {"platformName": "iOS", "browserName": "Safari", "safari:deviceUDID": "phone", "safari:useSimulator": False}


@pytest.mark.parametrize(
    "override",
    [
        {"safari:deviceUDID": "other"},
        {"safari:useSimulator": True},
        {"appium:udid": "other"},
        {"browserName": "Chrome"},
        {"platformName": "macOS"},
    ],
)
def test_remote_phone_binding(override):
    assert safari_remote.bound(CAPS, "phone")
    assert not safari_remote.bound({**CAPS, **override}, "phone")
    assert not safari_remote.bound({k: v for k, v in CAPS.items() if k != "safari:useSimulator"}, "phone")


def test_webkit_fault_is_target_bound_and_removed_on_error():
    async def run():
        methods = {}
        evaluate = AsyncMock(return_value=True)
        send = AsyncMock()
        safari_fault.attach(evaluate, send, methods)
        with pytest.raises(ValueError):
            async with evaluate.care_fault("offline"):
                pytest.fail("no page scoped Safari offline support")
        assert not send.await_count
        with pytest.raises(RuntimeError):
            async with evaluate.care_fault("ticket") as hits:
                receive = methods["Network.requestIntercepted"]
                for key, url in enumerate([TICKET + "?v=1", TICKET + "-other"]):
                    receive({"params": {"requestId": str(key), "request": {"url": url}}})
                await asyncio.sleep(0)
                assert hits() == 1
                raise RuntimeError()
        assert not methods
        assert [c.args[0] for c in send.await_args_list] == [
            "Network.setInterceptionEnabled",
            "Network.addInterception",
            "Network.interceptRequestWithError",
            "Network.interceptContinue",
            "Network.removeInterception",
            "Network.setInterceptionEnabled",
        ]
        assert send.await_args_list[-1].kwargs == {"enabled": False}
        evaluate.return_value = False
        with pytest.raises(ValueError):
            async with evaluate.care_fault("ticket"):
                pytest.fail("wrong target")

    asyncio.run(run())


def test_safari_closes_only_owned_tab_even_on_error():
    async def run():
        driver = SimpleNamespace(
            get_current_window_handle=AsyncMock(side_effect=["original", "new", "new"]),
            switch_to=SimpleNamespace(window=AsyncMock(), new_window=AsyncMock()),
            get=AsyncMock(),
            close=AsyncMock(),
        )
        with pytest.raises(RuntimeError):
            async with safari_tab(driver, AsyncMock(), AsyncMock(side_effect=[True, [1, 0, 0]]), "marker") as read:
                await read("true")
                raise RuntimeError("stop")
        driver.close.assert_awaited_once()
        assert driver.switch_to.window.await_args.args == ("original",)
        driver.get_current_window_handle = AsyncMock(side_effect=["original", "original"])
        with pytest.raises(ValueError):
            async with safari_tab(driver, AsyncMock(), AsyncMock(), "marker"):
                pytest.fail("no second tab")
        driver.close.assert_awaited_once()

    asyncio.run(run())


def test_phone_old_tab_is_not_desktop_evidence():
    expected = care_contract.CHECKS["HOST-03"]
    events = {name: care_events.count(n, n) for name, n in zip(expected, [1, 0, 0], strict=True)}

    def proof(client):
        binding = care_contract.binding("HOST-03", client, "run", "batch")
        return {"binding": binding, "observations": deepcopy(events), "observation_binding": digest([binding, events])}

    assert not care_events.checked("HOST-03", proof(WEB), expected)
    assert care_events.checked("HOST-03", {**proof(WEB), "before_after_unread": [0, 0]}, expected)
    for client in CHANNELS[2:]:
        assert not care_events.checked("HOST-03", proof(client), expected)
        assert care_events.checked(
            "HOST-03",
            {**proof(client), "prior_tab_bound": True, "owner_copies": 1, "before_after_unread": [0, 0]},
            expected,
        )


def test_test5_guest_socket_only():
    from app.services.eval.care_live import Monitor

    def socket(path):
        return SimpleNamespace(url="wss://care-api.example.test" + path, on=lambda *_: None)

    probe = Monitor(SimpleNamespace(on=lambda *_: None))
    for path in ("/ws/guest", "/api/ws/staff", "/api/ws/guest2"):
        probe.socket(socket(path))
    assert not probe.opens
    probe.socket(socket("/api/ws/guest?test"))
    assert probe.opens == 1


def test_remote_requires_explicit_trusted_project(monkeypatch):
    monkeypatch.setenv("QA_CARE_SAFARI_UDID_27", "test-phone-1")
    for value in ("", "http://example.com", "https://untrusted@example.com", "https://example.com/?token=1"):
        monkeypatch.setenv("QA_CARE_SAFARI_ENDPOINT_27", value)
        with pytest.raises(ValueError):
            safari_remote.project_target(27)
    monkeypatch.setenv("QA_CARE_SAFARI_ENDPOINT_27", "http://127.0.0.1:4444/")
    assert safari_remote.project_target(27) == ("test-phone-1", "http://127.0.0.1:4444")


@pytest.mark.parametrize("key", ["RBA-08", "ACC-14", "NEXT-05", "UX-02"])
def test_partial_checks_do_not_release(key):
    client = CHANNELS[2] if key == "NEXT-05" else WEB
    device = {
        "run": "round",
        "model": "sample",
        "real_device": True,
        "timeline": ["checked"],
        "binding": care_contract.binding(key, client, "round", "batch"),
    }
    row = {
        "client": client,
        "device": device,
        "assertions": [
            {"check": k, "actual": True, "expected": True, "status": "PASS"} for k in care_contract.CHECKS[key]
        ],
    }
    assert not care_contract.complete(row, key, client, "dependency", "batch")


def test_remote_refuses_to_navigate_when_phone_unbound():
    async def run():
        client = SimpleNamespace(request=AsyncMock())
        with pytest.raises(ValueError):
            await safari_remote.visit(
                client, "https://example.com/session/fixture", CAPS, {"client_evidence": {"device_id": "another"}}
            )
        client.request.assert_not_awaited()

    asyncio.run(run())


def test_permission_denial_cannot_be_its_own_positive_control():
    expected = care_contract.CHECKS["RBA-07"]
    events = dict(
        页签一致=care_events.same([[1], [0]], [[1], [0]]),
        拒绝可恢复=care_events.same(["denied"] * 2, ["denied"] * 2),
        聊天正常=care_events.count(1),
    )
    denied = {
        "prior_denied": True,
        "transferred": True,
        "sound_states": [[1], [0]],
        "permissions": [["denied"] * 2, ["denied"] * 2],
        "observations": events,
        "observation_binding": digest([None, events]),
    }
    assert not care_events.checked("RBA-07", denied, expected)
    events["拒绝可恢复"] = care_events.same(["granted"] * 2, ["granted"] * 2)
    denied["observation_binding"] = digest([None, events])
    assert not care_events.checked("RBA-07", denied, expected)
    denied["permissions"][1] = ["granted"] * 2
    assert care_events.checked("RBA-07", denied, expected)


def test_android_keyboard_does_not_tap_after_target_change():
    from app.qa_agent.care_faults import attach

    async def run():
        calls = []
        evaluate = AsyncMock(return_value=False)
        attach(evaluate, lambda *args: calls.append(args), None)
        with pytest.raises(ValueError):
            await evaluate.tap_field(123, 44)
        assert not calls
        evaluate.return_value = True
        await evaluate.tap_field(123, 44)
        assert [args[1]["type"] for args in calls] == ["touchStart", "touchEnd"]

    asyncio.run(run())


def test_owned_android_tab_only(monkeypatch):
    from app.qa_agent import care_tabs

    base = "http://127.0.0.1:4587"
    invoked = []
    response = {"targetId": "existing"}

    def call(_http, _base, method, **params):
        invoked.append((method, params))
        return response

    monkeypatch.setattr(care_tabs, "browser_command", call)
    monkeypatch.setattr("time.sleep", lambda _n: None)
    page = {"id": "fresh", "type": "page", "webSocketDebuggerUrl": "ws://another-host/devtools/page/fresh"}
    http = SimpleNamespace(get=lambda _url: SimpleNamespace(json=lambda: [page]))
    with pytest.raises(ValueError):
        care_tabs.new_tab(http, base, {"existing"}, True)
    assert [c[0] for c in invoked] == ["createTarget"]
    response["targetId"] = "fresh"
    with pytest.raises(RuntimeError):
        care_tabs.new_tab(http, base, {"existing"}, True)
    assert invoked[-1] == ("closeTarget", {"targetId": "fresh"})
    page["webSocketDebuggerUrl"] = "ws://127.0.0.1:4587/devtools/page/fresh"
    assert care_tabs.new_tab(http, base, {"existing"}, True) == page


def test_ambiguous_browser_endpoint_does_not_open_page():
    from app.qa_agent.care_tabs import browser_command

    http = SimpleNamespace(
        get=lambda _url: SimpleNamespace(json=lambda: {"webSocketDebuggerUrl": "ws://example.com/devtools/browser"})
    )
    with pytest.raises(ValueError):
        browser_command(http, "http://127.0.0.1:8222", "createTarget", url="about:blank")


def test_old_tab_stops_at_first_leak_and_reopens_only_if_closed(monkeypatch):
    from app.qa_agent.care_tabs import read_previous

    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    async def run():
        tap = AsyncMock()
        frame = AsyncMock(side_effect=[[0, 1, 0], [1, 0, 0]])
        assert await read_previous(frame, tap, "script") == [0, 1, 0]
        frame.assert_awaited_once()
        tap.assert_not_awaited()
        frame = AsyncMock(side_effect=[None, None, None, [0, 0, 0], [1, 0, 0]])
        assert await read_previous(frame, tap, "script") == [1, 0, 0]
        tap.assert_awaited_once()

    asyncio.run(run())


def test_queue_requires_fresh_broadcast_and_stable_negative():
    from app.services.eval.care_access import queue_signal

    idle = dict(waiting=False, matches=0)
    queued = dict(waiting=True, matches=0)
    live = dict(waiting=True, matches=1)
    assert queue_signal(idle, [queued] * 3) is False
    assert queue_signal(idle, [queued, live, queued]) is True
    assert queue_signal(idle, [idle, queued, queued]) is None
    assert queue_signal(queued, [live] * 3) is None
    assert queue_signal(dict(idle, matches=1), [live] * 3) is None
    assert queue_signal(idle, [queued]) is None


def test_aria_references_are_independent_of_focus():
    from app.services.eval.care_access import error_signal

    idle = dict(hint=False)
    shown = dict(hint=True, linked=False, focused=True)
    valid = dict(shown, linked=True)
    assert error_signal(idle, [shown] * 3) == (False, True)
    assert error_signal(idle, [shown, valid, dict(valid, focused=False)]) == (True, False)
    assert error_signal(idle, [idle, shown, shown]) == (None, True)
    for before, samples in [(shown, [valid] * 3), (idle, [idle] * 3), (idle, [valid])]:
        assert error_signal(before, samples) == (None, None)


def test_old_tab_retention_does_not_imply_post_switch_exposure():
    from app.services.eval.care_alerts import privacy_facts

    clear = dict(reply=False, alert=False, draft=False, panel=False)
    a = dict(clear, panel=True, draft=True, reply=True)
    stale = dict(clear, panel=True, reply=True)
    facts = privacy_facts(a, [stale, clear, clear], [clear, clear], clear, True)
    assert facts == dict(旧页签隔离=False, 草稿隔离=None, 旧通知无泄露=None)
    assert privacy_facts(a, [clear], [stale], stale, True)["旧页签隔离"] is None
    assert privacy_facts(a, [clear], [stale], clear, True)["旧页签隔离"] is False
    assert privacy_facts(a, [clear], [clear], clear, False)["旧页签隔离"] is True
    late = dict(clear, alert=True, draft=True)
    assert privacy_facts(a, [clear], [late], clear, True) == dict(旧页签隔离=True, 草稿隔离=False, 旧通知无泄露=False)
    assert privacy_facts(a, [clear], [late], clear, False)["旧通知无泄露"] is None
    assert privacy_facts(a, [clear], [late], late, True)["旧通知无泄露"] is None
    for before, exit_samples, after in [(clear, [clear], [clear]), (a, [], [clear]), (a, [clear], [])]:
        with pytest.raises(ValueError, match="baseline"):
            privacy_facts(before, exit_samples, after, clear, True)


@pytest.mark.parametrize("foreground", [True, False])
def test_safari_skips_busy_background_and_redirected_tabs(foreground):
    from app.qa_agent.webkit_driver import detach, find_page

    async def probe():
        target = "https://test5.example/news"
        pages = {
            i: SimpleNamespace(id_=i, web_url=target, web_connection_id="busy" if i == 4 else "") for i in range(1, 5)
        }
        calls = []
        sessions = {}

        async def connect(safari, page):
            i = page.id_
            calls.append(i)
            state = [
                "hidden" if i == 3 or not foreground else "visible",
                "https://elsewhere.example/" if i == 2 else target,
            ]
            sessions[i] = SimpleNamespace(
                runtime_evaluate=AsyncMock(return_value=state), _receive_task=asyncio.create_task(asyncio.sleep(60))
            )
            return sessions[i]

        inspector = SimpleNamespace(
            get_open_pages=AsyncMock(), application_pages={"safari": pages}, inspector_session=connect
        )
        operation = find_page(inspector, SimpleNamespace(id_="safari"), target, attach=True)
        if foreground:
            selected = await operation
            assert selected is sessions[1] and not selected._receive_task.done()
            await detach(selected)
        else:
            with pytest.raises(RuntimeError, match="前台"):
                await operation
        assert calls == [3, 2, 1]
        assert all(s._receive_task.cancelled() for s in sessions.values())

    asyncio.run(probe())


@pytest.mark.parametrize("key", ["HOST-03", "MC-08", "INB-07"])
def test_switch_requires_comparable_badges_and_avatars(key):
    expected = care_contract.CHECKS[key]
    bound = care_contract.binding(key, WEB, "run", "batch")
    events = {name: care_events.count(n, n) for name, n in zip(expected, care_events.RULES[key], strict=True)}
    proof = dict(binding=bound, observations=events, observation_binding=digest([bound, events]), avatar_counts=[1, 2])
    for values in [None, [None, None], [0, None], [True, True], [1, 0], [0, 1], [-1, -1], []]:
        assert not care_events.checked(key, dict(proof, before_after_unread=values), expected)
    proof["before_after_unread"] = [2, 2]
    assert care_events.checked(key, proof, expected)
    if key == "INB-07":
        for avatars in [None, [0, 1], [1, 1, 1], [1, True]]:
            assert not care_events.checked(key, dict(proof, avatar_counts=avatars), expected)


def test_old_draft_is_observed_before_reopening(monkeypatch):
    from app.services.eval import care_cross as cross

    async def run():
        stale = SimpleNamespace(bring_to_front=AsyncMock(), close=AsyncMock())
        baseline = dict(body=0, summary=0, unread=None)
        probe = AsyncMock(side_effect=[baseline, baseline, dict(baseline, summary=1)])
        monkeypatch.setattr(cross, "asyncio", SimpleNamespace(sleep=AsyncMock()))
        monkeypatch.setattr(cross, "messages", AsyncMock(return_value=["B"]))
        monkeypatch.setattr(cross, "surface", probe)
        monkeypatch.setattr(cross, "frame", lambda page: object())
        monkeypatch.setattr(cross, "field", lambda pane: SimpleNamespace(is_visible=AsyncMock(return_value=True)))
        reopen = AsyncMock()
        monkeypatch.setattr(cross, "open_chat", reopen)
        logged = []
        monkeypatch.setattr(cross, "observe", lambda lab, key, events, **kw: logged.append((key, events)))

        async def attempt(key, fn):
            await fn()

        lab = SimpleNamespace(say=AsyncMock(), spec={"journey": ["HOST-03"]}, attempt=attempt)
        await cross.switched(lab, "A", object(), object(), "B", None, stale)
        assert len(logged) == 1 and logged[0][0] == "HOST-03"
        assert care_events.compare(logged[0][1]["摘要草稿隔离"]) is False
        reopen.assert_not_awaited()
        stale.close.assert_awaited_once()

    asyncio.run(run())


def test_hidden_support_frame_can_be_reopened_once(monkeypatch):
    from app.services.eval import care_members as members

    async def run():
        button = SimpleNamespace(
            is_visible=AsyncMock(return_value=True), is_enabled=AsyncMock(return_value=True), click=AsyncMock()
        )
        pane = object()
        page = SimpleNamespace(
            url=members.ENTRY,
            bring_to_front=AsyncMock(),
            get_by_role=lambda *args, **kw: SimpleNamespace(first=button),
            locator=lambda selector: SimpleNamespace(count=AsyncMock(return_value=int(selector != "iframe:visible"))),
        )
        visible = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr(members, "asyncio", SimpleNamespace(sleep=AsyncMock()))
        monkeypatch.setattr(members, "frame", lambda p: pane)
        monkeypatch.setattr(members, "field", lambda p: SimpleNamespace(is_visible=visible))
        assert await members.open_chat(page) is pane
        button.click.assert_awaited_once()

    asyncio.run(run())


def test_portuguese_has_independent_locale_and_semantic_checks():
    from app.services.eval.care_translate import preview_labels, PAIRS
    from app.services.eval.care_semantics import assess

    assert preview_labels(["葡萄牙语", "自动识别", "访客消息 巴西葡萄牙语"]) == []
    assert preview_labels(["目标语言：巴西葡萄牙语", "巴西葡萄牙语"]) == ["巴西葡萄牙语"]
    assert len(preview_labels(["欧洲葡萄牙语", "巴西葡萄牙语"])) == 2
    ref = PAIRS["TR-13"]
    proof = dict(
        source=ref[2],
        draft=ref[4],
        incoming="我的手机只有声音，屏幕却一片黑。我已经换过网络了，但还是不行。",
        preview="Por favor, alterne a rota da transmissão ao vivo no celular e depois me diga se a imagem voltou.",
    )
    assert assess("TR-13", proof)["verdict"] == "MATCH"
    assert assess("TR-13", dict(proof, preview="Por favor, mude de rede."))["verdict"] == "FAIL"
    assert assess("TR-13", dict(proof, preview=proof["preview"] + " Obrigado."))["verdict"] == "REVIEW"
    assert (
        assess("TR-13", dict(proof, incoming="我的手机只有声音，屏幕却一片黑。我已经换过网络了，问题解决了。"))[
            "verdict"
        ]
        == "REVIEW"
    )


def test_only_known_safari_session_errors_propagate_to_dependents():
    from app.services.eval.care_phone import ios_session_blocked

    assert ios_session_blocked(RuntimeError("未找到可独占的前台 Safari 测试页，请解锁并打开目标站点或空白页"))
    assert not ios_session_blocked(RuntimeError("script evaluation failed"))
    assert not ios_session_blocked(ValueError("目标 Safari 标签页未在前台"))


def test_password_correction_requires_an_isolated_no_request_trace():
    key = "PWD-03"
    expected = care_contract.CHECKS[key]
    bound = care_contract.binding(key, WEB, "run", "batch")
    events = {n: care_events.count(i, i) for n, i in zip(expected, [1, 1, 0], strict=True)}
    evidence = dict(
        binding=bound,
        observations=events,
        observation_binding=digest([bound, events]),
        client_only=True,
        offline_requests=0,
        matching_field=True,
        correction=True,
    )
    assert care_events.checked(key, evidence, expected)
    for k, v in [
        ("client_only", False),
        ("offline_requests", 1),
        ("offline_requests", False),
        ("matching_field", False),
        ("correction", None),
    ]:
        assert not care_events.checked(key, {**evidence, k: v}, expected)


@pytest.mark.parametrize("online", [True, None, False])
def test_password_probe_refuses_unconfirmed_network_isolation(monkeypatch, online):
    from app.services.eval import care_inspect as mod, care

    async def run():
        element = SimpleNamespace(
            wait_for=AsyncMock(),
            fill=AsyncMock(),
            press=AsyncMock(),
            count=AsyncMock(return_value=1),
            click=AsyncMock(),
        )
        element.first = element
        element.nth = lambda idx: element if idx == 2 else None
        page = SimpleNamespace(
            set_default_timeout=lambda _: None,
            goto=AsyncMock(),
            wait_for_load_state=AsyncMock(),
            url=care.PORTAL + "staff/",
            locator=lambda _: element,
            evaluate=AsyncMock(return_value=online),
        )
        context = SimpleNamespace(
            route_web_socket=AsyncMock(),
            new_page=AsyncMock(return_value=page),
            route=AsyncMock(),
            set_offline=AsyncMock(),
            close=AsyncMock(),
        )
        lab = SimpleNamespace(browser=SimpleNamespace(new_context=AsyncMock(return_value=context)))
        probe = AsyncMock()
        monkeypatch.setattr(mod, "passwords", probe)
        monkeypatch.setattr(mod, "button", lambda *_: element)
        task = mod.isolated_password(lab, ("temp", "test-only"))
        if online is False:
            await task
            probe.assert_awaited_once_with(lab, page, [])
        else:
            with pytest.raises(ValueError, match="not offline"):
                await task
            probe.assert_not_awaited()
        lab.browser.new_context.assert_awaited_once_with(locale="zh-CN", service_workers="block")
        page.wait_for_load_state.assert_awaited_once_with("networkidle", timeout=5000)
        context.set_offline.assert_awaited_once_with(True)
        context.route_web_socket.assert_awaited_once()
        context.close.assert_awaited_once()
        blocked = SimpleNamespace(request=SimpleNamespace(method="POST"), abort=AsyncMock())
        await context.route.await_args.args[1](blocked)
        blocked.abort.assert_awaited_once()

    asyncio.run(run())


def test_independent_peer_failure_does_not_discard_phone_observations(monkeypatch):
    from app.services.eval import care_switch_phone as mod

    async def run():
        surface = dict(self=1, unread=0, draft=0, old=0, avatars=["account-b"])
        chat = AsyncMock(return_value=surface)
        lab = SimpleNamespace(say=AsyncMock())
        monkeypatch.setattr(mod, "peer", AsyncMock(side_effect=TimeoutError()))
        monkeypatch.setattr(mod, "asyncio", SimpleNamespace(sleep=AsyncMock()))
        results = {}

        def observe(lab, key, events, **kw):
            results[key] = events

        async def operator(task):
            return await task

        monkeypatch.setattr(mod, "observe", observe)
        await mod.switched(lab, CHANNELS[2], "A", "B", {}, None, chat, operator)
        assert all(care_events.compare(v) for v in results["MC-08"].values())
        assert results["INB-07"]["迟到回复归原人"] is None
        assert results["INB-07"]["无草稿摘要头像"] is None
        assert chat.await_count == 2
        lab.say.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    "title,guard,frame,pressed",
    [
        ("Online support", True, True, True),
        ("在线客服，按钮", True, True, True),
        ("Online support", True, False, True),
        ("Other Online support", True, True, False),
        ("Online support", False, True, False),
    ],
)
def test_accessibility_press_requires_visible_unique_support(monkeypatch, title, guard, frame, pressed):
    from app.qa_agent import safari_access as ax

    async def elements():
        yield SimpleNamespace(caption=title, spoken_description="", element=SimpleNamespace(identifier=b"test"))

    async def run():
        audit = SimpleNamespace(
            iter_elements=elements, perform_press=AsyncMock(), set_app_monitoring_enabled=AsyncMock()
        )
        evaluate = AsyncMock(side_effect=[True, guard] + [frame] * 8)
        monkeypatch.setattr(ax, "asyncio", SimpleNamespace(sleep=AsyncMock(), wait_for=asyncio.wait_for))
        diag = {}
        assert await ax.activate(audit, evaluate, diag) is (pressed and frame)
        assert audit.perform_press.await_count == int(pressed)
        audit.set_app_monitoring_enabled.assert_awaited_once_with(False)
        assert bool(diag.get("frame_seen")) is (pressed and frame)

    asyncio.run(run())


def test_accessibility_rejects_non_test_page_before_focus():
    from app.qa_agent.safari_access import activate

    assert not asyncio.run(activate(None, AsyncMock(return_value=False), {}))


@pytest.mark.parametrize(
    "label,age,want",
    [
        ("普通", 12, 1),
        ("普通 请求人工", 29.95, 1),
        ("高", 2, 0),
        ("较高", 12, 0),
        ("有兴趣", 3, 0),
        ("", 11, None),
        ("无", 20, None),
        ("普通", 30, None),
        ("普通", None, None),
        ("普通 高", 1, None),
    ],
)
def test_purchase_intent_needs_observed_tier_and_bounded_session(label, age, want):
    from app.services.eval.care_desk import personal_intent

    assert personal_intent(label, age) == want


def test_status_needs_correlated_active_card_and_no_owner_conflict():
    from app.services.eval.care_desk import visitor_owner

    assert visitor_owner("接待中", "", "a", True, True) == 1
    assert visitor_owner("接待中", "b", "a", True, True) == 0
    assert visitor_owner("接待中\n客服：b", "", "a", True, True) == 0
    assert visitor_owner("接待中 客服：b", "a", "a", True, True) == 0
    assert visitor_owner("非接待中", "", "a", True, True) is None
    assert visitor_owner("服务中", "a", "a", True, False) == 0
    assert visitor_owner("", "a", "a", True, True) is None


def test_login_does_not_imply_vip_and_registration_does_not_prove_entitlement():
    from app.services.eval.care_members import membership_evidence

    def read(text, guest=False):
        return membership_evidence(text, dict(logged=guest), dict(uid="member", logged=True, owner=True), True)

    assert read("已登录")["登录非VIP"] is None
    assert read("普通会员 VIP状态：已开通")["登录非VIP"] is None
    assert care_events.compare(read("VIP状态：未开通")["登录非VIP"]) is True
    assert care_events.compare(read("普通会员 已登记成交")["未登记"]) is False
    assert care_events.compare(read("非 VIP", True)["仍为会员"]) is False


def test_target_locale_requires_same_preview_and_explicit_region():
    from app.services.eval.care_translate import response_language

    payload = {"translatedText": "abc", "targetLanguage": "pt_BR", "source": "pt-PT"}
    assert response_language({"data": payload}, "abc") == ["巴西葡萄牙语"]
    for invalid in [
        dict(payload, translatedText="abc2"),
        dict(payload, targetLanguage="pt"),
        dict(payload, target="pt-PT"),
        None,
    ]:
        assert response_language(invalid, "abc") == []


def test_inbox_switch_separates_incomplete_from_exposure():
    from app.services.eval.care_inbox_switch import compare_rows, isolation

    def member(uid, **kwargs):
        row = dict(
            uid=uid,
            avatar=["https://test.invalid/" + uid],
            summary=dict(foreign=False, unread=0),
            draft=False,
            body=False,
        )
        return {**row, **kwargs}

    a, b = member("a"), member("b")
    result = compare_rows(a, b, b)
    assert isolation(result) is True and "https" not in str(result)
    for replacement in [dict(avatar=[]), dict(summary=None), dict(summary=dict(foreign=False, unread=None))]:
        assert isolation(compare_rows(a, b, member("b", **replacement))) is None
    for other in [
        a,
        member("b", draft=True),
        member("b", body=True),
        member("b", summary=dict(foreign=True, unread=0)),
        member("b", summary=dict(foreign=False, unread=1)),
    ]:
        assert isolation(compare_rows(a, b, other)) is False
    assert isolation(dict(result, unread=[False, False])) is None


def test_new_inbox_receipt_needs_correlated_rows():
    key = "INB-07"
    expected = care_contract.CHECKS[key]
    bound = care_contract.binding(key, WEB, "run", "batch")
    events = {n: care_events.count(i, i) for n, i in zip(expected, [1, 0, 0], strict=True)}
    compare = dict(
        distinct=True,
        avatar_stable=True,
        summary_clean=True,
        body_clean=True,
        draft_clean=True,
        unread=[0, 0],
        avatar_counts=[1, 1, 1],
    )
    proof = dict(
        binding=bound,
        observations=events,
        observation_binding=digest([bound, events]),
        avatar_counts=[1, 1, 1],
        before_after_unread=[0, 0],
        inbox_switch=compare,
    )
    assert care_events.checked(key, proof, expected)
    for change in [
        dict(unread=[3, 3]),
        dict(avatar_counts=[1, 2, 1]),
        dict(body_clean=False),
        dict(summary_clean=None),
    ]:
        assert not care_events.checked(key, dict(proof, inbox_switch={**compare, **change}), expected)


def test_idle_keyboard_never_runs_on_unbound_device_or_with_draft(monkeypatch):
    from app.services.eval import care_keyboard

    async def run():
        keyboard = AsyncMock()
        monkeypatch.setattr(care_keyboard, "keyboard", keyboard)
        missing = []
        lab = SimpleNamespace(scope={"resume": True}, missing=lambda *args: missing.append(args))
        proof = dict(real_device=True, client_kind=CHANNELS[2])
        frame = AsyncMock(return_value=False)
        await care_keyboard.idle_probe(lab, CHANNELS[3], None, frame, proof)
        frame.assert_not_awaited()
        await care_keyboard.idle_probe(lab, CHANNELS[2], None, frame, proof)
        keyboard.assert_not_awaited()
        assert len(missing) == 2
        frame.return_value = True
        await care_keyboard.idle_probe(lab, CHANNELS[2], None, frame, proof)
        keyboard.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    "key,fields,bad",
    [
        ("INB-08", dict(confirmed_response=True, first_visible=False, retry=True, collapsed=True), dict(retry=False)),
        ("CHAT-05", dict(matched_old_round=True, owner_action=1, peer_action=0), dict(peer_action=None)),
        ("NTF-02", dict(bound_notice=True, transfer_confirmed=True), dict(bound_notice=False)),
        (
            "NTF-03",
            dict(counts=[[1, 1]] * 4, offline_ms=16900, presence_changes=[[16900, [1, 0]]]),
            dict(presence_changes=[[16900, [0, 0]]]),
        ),
    ],
)
def test_secondary_evidence_rechecked_on_sync(key, fields, bad):
    expected = care_contract.CHECKS[key]
    bound = care_contract.binding(key, WEB, "run", "batch")
    events = {n: care_events.count(1) for n in expected}
    if key == "NTF-03":
        events["离线延迟"] = care_events.present([16900])
    proof = dict(binding=bound, observations=events, observation_binding=digest([bound, events]), **fields)
    assert care_events.checked(key, proof, expected)
    assert not care_events.checked(key, {**proof, **bad}, expected)


def test_inbox_failure_closes_only_our_second_conversation(monkeypatch):
    from app.services.eval import care_inbox_switch as inbox

    async def run():
        lab = SimpleNamespace(
            opened={"qa-A": "first", "qa-B": "second"},
            pick=AsyncMock(),
            take=AsyncMock(),
            say=AsyncMock(),
            end=AsyncMock(),
            staff=object(),
        )
        monkeypatch.setattr(inbox, "asyncio", SimpleNamespace(sleep=AsyncMock()))
        monkeypatch.setattr(
            inbox, "button", lambda *_: SimpleNamespace(first=SimpleNamespace(is_visible=AsyncMock(return_value=False)))
        )
        monkeypatch.setattr(inbox, "sample", AsyncMock(return_value=dict(uid="same")))
        with pytest.raises(ValueError, match="two members"):
            await inbox.exchange(lab, "qa-A", "qa-B", "reply")
        lab.say.assert_not_awaited()
        lab.end.assert_awaited_once_with("qa-B")
        lab.pick.assert_awaited_with("qa-A")

    asyncio.run(run())


def test_dual_handoff_refuses_to_repeat_or_apply_before_same_member(monkeypatch):
    from contextlib import asynccontextmanager
    from app.services.eval import care_seat_phone as seat

    @asynccontextmanager
    async def sessions(*args):
        yield

    async def run():
        lab = SimpleNamespace(tag="run", es=None, browser=None, missing=lambda *args: missing.append(args))
        missing = []

        def new_role(*args):
            return SimpleNamespace(staff=None, login=AsyncMock())

        control = SimpleNamespace(is_visible=AsyncMock(return_value=True), click=AsyncMock())
        pc = SimpleNamespace(get_by_role=lambda *a, **kw: SimpleNamespace(first=control))
        ctx = SimpleNamespace(close=AsyncMock())
        monkeypatch.setattr(seat, "Lab", new_role)
        monkeypatch.setattr(seat, "tabs", AsyncMock(return_value=[1, 0, 0, 0]))
        monkeypatch.setattr(seat, "sessions", sessions)
        monkeypatch.setattr(seat, "peer", AsyncMock(return_value=(ctx, pc)))
        monkeypatch.setattr(seat, "field", lambda page: SimpleNamespace(input_value=AsyncMock(return_value="")))
        monkeypatch.setattr(seat, "converge", AsyncMock(return_value=([], 0)))

        async def phone(task):
            return await task

        submit = AsyncMock()
        await seat.run(
            lab,
            CHANNELS[2],
            "run-seat",
            {},
            None,
            [("A", "a"), ("B", "b")],
            phone,
            AsyncMock(return_value=True),
            submit,
            AsyncMock(),
        )
        submit.assert_awaited_once_with("run-seat")
        control.click.assert_not_awaited()
        assert missing[0][0] == "SEAT-15"
        assert ctx.close.await_count == 2

    asyncio.run(run())


def test_android_background_probe_restores_only_owned_tab(monkeypatch):
    from app.qa_agent import care_tabs as tabs
    from contextlib import nullcontext
    from unittest.mock import Mock

    client = SimpleNamespace(get=lambda *_: SimpleNamespace(json=lambda: [dict(id="a"), dict(id="other")]))
    monkeypatch.setattr(tabs, "httpx", SimpleNamespace(Client=lambda **kw: nullcontext(client)))
    monkeypatch.setattr(tabs, "new_tab", lambda *args: dict(id="b"))
    command = Mock()
    monkeypatch.setattr(tabs, "browser_command", command)
    monkeypatch.setattr(tabs, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    probe = tabs.background_probe("base", "ws://localhost/a")
    with pytest.raises(RuntimeError, match="read failed"):
        asyncio.run(probe(AsyncMock(side_effect=[True, RuntimeError("read failed")])))
    assert [(c.args[-1], c.kwargs["targetId"]) for c in command.call_args_list] == [
        ("activateTarget", "b"),
        ("activateTarget", "a"),
        ("closeTarget", "b"),
    ]
