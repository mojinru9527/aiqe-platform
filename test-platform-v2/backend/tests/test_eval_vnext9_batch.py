"""Acceptance invariants for a single four-client Test5 dispatch."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.qa_agent.safari_access import press_arguments
from app.services.eval import care_readouts as counters
from app.services.eval.care_journey import Lab
from app.services.eval.care_phone import native_entry_confirmed
from app.services.eval.care_translate import preview_labels


def test_press_corrects_only_legacy_element_field_and_keeps_action():
    key = "PlatformElementValue_v1"
    fields = {key: {"ObjectType": "passthrough"}, "Value": b"button"}
    element = {"ObjectType": "AXAuditElement_v1", "Value": {"ObjectType": "passthrough", "Value": fields}}
    args = (element, object(), 0)
    fixed = press_arguments(args)
    assert fixed[0]["Value"]["Value"] == {key: {"ObjectType": "passthrough", "Value": b"button"}}
    assert fixed[1:] == args[1:]
    assert press_arguments(fixed) is fixed
    assert fields["Value"] == b"button"
    fields["extra"] = 1
    assert press_arguments(args) is args


@pytest.mark.parametrize(
    "method,trusted,mode,expected",
    [
        ("webdriver_element_click", False, "isolated", False),
        ("webdriver_element_click", True, "isolated", True),
        ("webdriver_element_click", False, "disabled", False),
        ("ios_accessibility_press", True, "disabled", True),
        ("ios_accessibility_press", False, "disabled", False),
        ("ios_accessibility_unconfirmed", True, "disabled", False),
        ("dom_click", True, "disabled", False),
        (None, True, "isolated", False),
    ],
)
def test_native_input_gates_member_writes(method, trusted, mode, expected):
    obs = dict(input_method=method, automation=mode, automation_diagnostic=dict(trusted_entry_click=trusted))
    assert native_entry_confirmed(obs) is expected


def staff():
    return SimpleNamespace(context=SimpleNamespace(close=AsyncMock()))


def batch():
    lab = Lab(SimpleNamespace(), {"care": {"scope": {"gap_suite": True}, "journey": []}, "requested_clients": []}, {})
    lab.staff = staff()
    lab.browser = SimpleNamespace(close=AsyncMock(), contexts=[lab.staff.context])
    lab.login = AsyncMock()
    lab.cleanup = AsyncMock()
    return lab


@pytest.mark.parametrize("condition", ["active", "quarantined", "single", "signout", "clear"])
def test_phase_boundary_never_replays_or_rotates_an_uncertain_session(condition):
    lab = batch()
    browser = lab.browser
    if condition == "active":
        lab.opened["owned"] = ""
    if condition == "quarantined":
        lab.snapshot["unsafe"] = True
    if condition == "single":
        lab.scope["gap_suite"] = False
    if condition == "signout":
        lab.cleanup.side_effect = lambda: lab.snapshot.update(unsafe=True)
    engine = SimpleNamespace(chromium=SimpleNamespace(launch=AsyncMock()))
    asyncio.run(lab.next_phase(engine, "user", "pw"))
    if condition == "clear":
        browser.close.assert_awaited_once()
        engine.chromium.launch.assert_awaited_once()
        lab.login.assert_awaited_once_with("user", "pw", resume=True)
    else:
        browser.close.assert_not_awaited()
        lab.login.assert_not_awaited()
        engine.chromium.launch.assert_not_awaited()


def test_context_reclamation_keeps_staff_and_pending_visitors():
    lab, role = batch(), batch()
    stale = staff().context
    lab.browser.contexts.extend([role.staff.context, stale])
    role.opened["owned"] = ""
    asyncio.run(lab.release_idle(role))
    stale.close.assert_not_awaited()
    role.opened.clear()
    asyncio.run(lab.release_idle(role))
    stale.close.assert_awaited_once()
    lab.staff.context.close.assert_not_awaited()
    role.staff.context.close.assert_not_awaited()


@pytest.mark.parametrize(
    "reads,expected",
    [
        ([False], None),
        ([True, 1, 1], [1, 1]),
        ([True, 2, 3], [2, 3]),
        ([True, 1, None], None),
        ([True] + [None] * 7, None),
        ([True] + [0] * 7, None),
        ([True, True, 1, False], None),
    ],
)
def test_unread_requires_positive_control_and_delivers_late_reply_once(monkeypatch, reads, expected):
    monkeypatch.setattr(counters, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    evaluator, reply, late = AsyncMock(side_effect=reads), AsyncMock(), AsyncMock()
    assert asyncio.run(counters.counter_pair(evaluator, reply, "B-control", late)) == expected
    late.assert_awaited_once()
    assert reply.await_count == int(reads[0])


def test_direct_counter_change_is_not_masked():
    assert counters.select_pair([0, 1], {"client_control": [2, 2]}) == [0, 1]
    assert counters.select_pair([None, None], {"client_control": [2, 3]}) == [2, 3]
    assert counters.select_pair([None, 0], None) == [None, 0]
    assert counters.select_pair([0, 0], {"client_control": [2, 3]}) == [2, 3]


def test_portuguese_preview_locale_must_be_explicit_and_unique():
    assert preview_labels(["译文预览 · 巴西葡萄牙语"]) == ["巴西葡萄牙语"]
    assert preview_labels(["译文预览 · 葡萄牙语", "来信 · 巴西葡萄牙语"]) == []
    assert len(preview_labels(["译文预览 · 欧洲葡萄牙语", "译文预览 · 巴西葡萄牙语"])) == 2


def test_android_browser_commit_is_distinct_from_system_candidate(monkeypatch):
    from unittest.mock import Mock
    from app.qa_agent import care_android_input

    monkeypatch.setattr(care_android_input, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    evaluate = AsyncMock(return_value=True)
    cdp = Mock()
    chat = AsyncMock(
        side_effect=[True, dict(bound=True, unsent=True), True, dict(unsent=True, committed=True), False, True]
    )
    care_android_input.attach(evaluate, cdp)
    sample = asyncio.run(evaluate.test_composition(chat, "QAabc"))
    assert sample["committed"] and sample["unsent"] and not sample["native_selection"]
    assert [call.args[0] for call in cdp.call_args_list] == ["Input.imeSetComposition", "Input.insertText"]


def test_composition_does_not_commit_after_document_change(monkeypatch):
    from unittest.mock import Mock
    from app.qa_agent import care_android_input

    monkeypatch.setattr(care_android_input, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    evaluate = AsyncMock(side_effect=[True, False])
    cdp = Mock()
    chat = AsyncMock(side_effect=[True, dict(bound=True, unsent=True), False, True])
    care_android_input.attach(evaluate, cdp)
    assert asyncio.run(evaluate.test_composition(chat, "QAabc")) is None
    assert [call.args[0] for call in cdp.call_args_list] == ["Input.imeSetComposition"]


def test_visible_preview_label_excludes_menu_and_foreign_chat():
    from pathlib import Path
    from playwright.async_api import async_playwright
    from app.services.eval.care_translate import read_targets
    from app.services.eval.care_members import entitlement_text, HOME

    async def check():
        async with async_playwright() as pw:
            if not Path(pw.chromium.executable_path).exists() and not list(
                Path(pw.chromium.executable_path).parents[2].glob("chromium_headless_shell-*")
            ):
                pytest.skip("Playwright Chromium unavailable")
            browser = await pw.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content("""<section>
        <article><label>译文预览 · 欧洲葡萄牙语</label></article>
        <div role="menu"><label>译文预览 · 欧洲葡萄牙语</label></div>
        <label hidden>译文预览 · 欧洲葡萄牙语</label>
        <button>自动识别</button><label>译文预览 · 巴西葡萄牙语</label>
        </section>""")
                assert await read_targets(page.locator("section")) == ["巴西葡萄牙语"]
                member = SimpleNamespace(url=HOME + "/my", evaluate=page.evaluate)
                await page.set_content('<a class="homeHeader-avatar" title="VIP inactive">member</a>')
                assert (await entitlement_text(member)).strip() == "非VIP"
                await page.set_content('<a class="homeHeader-avatar">member</a><div title="VIP inactive">offer</div>')
                assert not await entitlement_text(member)
                member.url = "https://foreign.invalid"
                assert not await entitlement_text(member)
            finally:
                await browser.close()

    asyncio.run(check())


@pytest.mark.parametrize(
    "initial,second,expected",
    [
        (["test"], ["test"], True),
        ([], ["test"], False),
        (["test", "test"], [], False),
        (["test"], ["other"], False),
        (["test"], ["test", "test"], False),
    ],
)
def test_seat_race_requires_unique_acknowledgement_before_opening_peer(monkeypatch, initial, second, expected):
    from app.services.eval import care_actors, care_journey
    from unittest.mock import Mock

    def window():
        hand = SimpleNamespace(count=AsyncMock(return_value=1), is_visible=AsyncMock(return_value=True))
        return SimpleNamespace(get_by_role=Mock(return_value=hand))

    first, peer = window(), window()
    browser = SimpleNamespace(
        new_page=AsyncMock(return_value=SimpleNamespace(set_default_timeout=Mock(), goto=AsyncMock()))
    )
    monkeypatch.setattr(care_journey, "field", lambda f: SimpleNamespace(input_value=AsyncMock(return_value="")))
    monkeypatch.setattr(care_actors, "send", AsyncMock())
    monkeypatch.setattr(care_actors, "open_peer_chat", AsyncMock(return_value=peer))
    monkeypatch.setattr(care_actors, "messages", AsyncMock(side_effect=lambda f: initial if f is first else second))

    async def once(read, marker):
        return await read()

    monkeypatch.setattr(care_journey, "settled", once)
    result = asyncio.run(care_actors.bind_peer(first, browser, "test"))
    assert (result is peer) is expected
    care_actors.send.assert_awaited_once_with(first, "test")
    assert browser.new_page.await_count == int(initial == ["test"])


@pytest.mark.parametrize(
    "dirty,origin,frames,controls,expected",
    [
        (0, True, 1, 1, True),
        (0, True, 0, 1, True),
        (1, True, 1, 1, False),
        (0, False, 1, 1, False),
        (0, True, 2, 1, False),
        (0, True, 0, 2, False),
        (0, True, 1, 0, False),
    ],
)
def test_reconnect_is_restricted_to_one_empty_support_window(dirty, origin, frames, controls, expected):
    from app.services.eval.care_members import retry_widget, ENTRY, PORTAL
    from unittest.mock import Mock

    button = SimpleNamespace(
        is_visible=AsyncMock(return_value=True),
        is_enabled=AsyncMock(return_value=True),
        count=AsyncMock(return_value=controls),
        click=AsyncMock(),
    )

    def locator(selector):
        return SimpleNamespace(count=AsyncMock(return_value=frames if selector == "iframe" else dirty))

    def page(url):
        return SimpleNamespace(url=url, locator=locator, get_by_role=Mock(return_value=button))

    host = page(ENTRY if origin else ENTRY + ".invalid")
    host.frames = [page(PORTAL + "support/") for _ in range(frames)]
    assert asyncio.run(retry_widget(host)) is expected
    assert button.click.await_count == int(expected)


@pytest.mark.parametrize(
    "rows,draft,bound",
    [(["guest"], "", True), ([], "", False), (["guest", "guest"], "", False), (["guest"], "unsent", False)],
)
def test_merge_reuses_only_acknowledged_idle_page(monkeypatch, rows, draft, bound):
    from app.services.eval import care_cross as cross

    page = SimpleNamespace(url=cross.ENTRY, goto=AsyncMock(), set_viewport_size=AsyncMock())
    monkeypatch.setattr(cross, "field", lambda _: SimpleNamespace(input_value=AsyncMock(return_value=draft)))
    monkeypatch.setattr(cross, "settled", AsyncMock(return_value=rows))
    monkeypatch.setattr(cross, "login", AsyncMock())
    task = cross.sign_in_after_guest(page, object(), "guest", {})
    if bound:
        asyncio.run(task)
        cross.login.assert_awaited_once_with(page, {})
        assert page.goto.await_args.args[0] == cross.ENTRY
        assert page.set_viewport_size.await_args.args[0]["width"] == 390
    else:
        with pytest.raises(ValueError):
            asyncio.run(task)
        page.goto.assert_not_awaited()
        cross.login.assert_not_awaited()


@pytest.mark.parametrize("missing", [None, [0, 0, 0, 0], [1, 0, 1, 1], [5, 0, 5, False]])
def test_chat_search_baseline_waits_for_stable_unfiltered_counts(monkeypatch, missing):
    from app.services.eval import care_desk

    monkeypatch.setattr(care_desk, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    full = [5, 0, 5, 4]
    read = AsyncMock(side_effect=[missing, missing, [4, 0, 4, 4], full, full])
    assert asyncio.run(care_desk.initial_team_count(read)) == full
    assert read.await_count == 5
    assert asyncio.run(care_desk.initial_team_count(AsyncMock(return_value=missing))) is None


@pytest.mark.parametrize("same_origin,nodes,restored", [(True, 0, True), (True, 1, False), (False, 0, False)])
def test_only_new_blank_peer_can_reload(monkeypatch, same_origin, nodes, restored):
    from app.services.eval import care_cross as cross
    from app.services.eval.care_members import SupportEntryUnavailable
    from unittest.mock import Mock

    page = SimpleNamespace(
        url=cross.ENTRY if same_origin else cross.ENTRY + ".other",
        locator=Mock(return_value=SimpleNamespace(count=AsyncMock(return_value=nodes))),
        reload=AsyncMock(),
    )
    monkeypatch.setattr(cross, "open_chat", AsyncMock(side_effect=[SupportEntryUnavailable(), "ready"]))
    task = cross.open_peer_chat(page)
    if restored:
        assert asyncio.run(task) == "ready"
        page.reload.assert_awaited_once()
    else:
        with pytest.raises(SupportEntryUnavailable):
            asyncio.run(task)
        page.reload.assert_not_awaited()
