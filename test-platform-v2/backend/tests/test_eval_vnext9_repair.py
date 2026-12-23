"""VNext.9 retest. Keep every receipt attached to the right device and conversation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.qa_agent import safari_access, care_android_input
from app.services.eval import care_journey as journey
from app.services.eval import care_members, care_semantics, care_desk, care_archive, care_inbox_switch
from app.services.eval.care_contract import TRANSLATION


@pytest.mark.parametrize("trusted,frame", [(True, True), (False, True), (True, False), (False, False)])
def test_ios_requires_trusted_activation_and_bound_frame(monkeypatch, trusted, frame):
    async def press(device, evaluate, obs):
        return frame

    monkeypatch.setattr(safari_access, "press_support", press)
    evaluate = AsyncMock(side_effect=[True, True, trusted])
    obs = {}
    assert asyncio.run(safari_access.native_entry(None, evaluate, obs)) is (trusted and frame)
    assert obs["automation_diagnostic"]["trusted_entry_click"] is trusted
    assert ".stop()" in evaluate.await_args.args[0]


def test_ios_cleans_up_observer_on_disconnect(monkeypatch):
    monkeypatch.setattr(safari_access, "press_support", AsyncMock(side_effect=TimeoutError()))
    evaluate = AsyncMock(side_effect=[True, True, None])
    with pytest.raises(TimeoutError):
        asyncio.run(safari_access.native_entry(None, evaluate, {}))
    assert ".stop()" in evaluate.await_args.args[0]


@pytest.mark.parametrize(
    "value,match",
    [("QA-M-排队补充", True), ("QA-M", True), ("QA-MA", False), ("QA-MI", False), ("QA-N", False), ("QA-M1", False)],
)
def test_web_marker_never_selects_same_batch_phone(value, match):
    assert bool(journey.conversation_marker("QA-M").search(value)) is match


@pytest.mark.parametrize(
    "matches,keys,selected", [(1, 0, "marker"), (1, 1, "marker"), (0, 1, "key"), (2, 1, None), (0, 2, None)]
)
def test_member_relocation_is_unique(matches, keys, selected):
    page = Mock(url=journey.PORTAL + "staff/inbox/")
    marker = SimpleNamespace(count=AsyncMock(return_value=matches), click=AsyncMock())
    key = SimpleNamespace(count=AsyncMock(return_value=keys), click=AsyncMock())
    page.locator.return_value.filter.side_effect = [marker, key]
    run = journey.select_conversation(page, "QA-M", "notshown")
    if selected:
        asyncio.run(run)
    else:
        with pytest.raises(ValueError, match="ambiguous"):
            asyncio.run(run)
    assert marker.click.await_count == int(selected == "marker")
    assert key.click.await_count == int(selected == "key")


def test_cleanup_restores_first_conversation_even_after_secondary_pick_failure(monkeypatch):
    monkeypatch.setattr(care_inbox_switch, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    role = SimpleNamespace(pick=AsyncMock(side_effect=[ValueError(), ValueError(), None]), opened={"A": "", "B": ""})
    with pytest.raises(ValueError):
        asyncio.run(care_inbox_switch.exchange(role, "A", "B", "late"))
    assert [c.args[0] for c in role.pick.await_args_list] == ["B", "B", "A"]


def test_uncertain_close_keeps_quarantine_only_for_owned_marker():
    role = SimpleNamespace(
        opened={"QA-N": "guest-code"}, tag="QA", pick=AsyncMock(side_effect=ValueError()), snapshot={}, note=Mock()
    )
    role.recover_owned = AsyncMock(side_effect=ValueError())
    asyncio.run(journey.Lab.finish_guests(role))
    assert role.snapshot == {"unresolved": ["QA-N"], "unsafe": True}


@pytest.mark.parametrize("enabled,aria,expected", [(True, None, 1), (False, None, 0), (True, "true", 0)])
def test_archive_observes_without_registering(enabled, aria, expected):
    row = Mock()
    button = row.locator.return_value.filter.return_value
    button.count = AsyncMock(return_value=1)
    button.is_enabled = AsyncMock(return_value=enabled)
    button.get_attribute = AsyncMock(return_value=aria)
    assert asyncio.run(care_archive.registration_control(row)) == expected
    button.click.assert_not_called()


@pytest.mark.parametrize("text", ["无 VIP 购买登记", "未登记成交", "已登录", "已登录 VIP状态：已开通"])
def test_no_registration_does_not_mean_nonvip(text):
    assert (
        care_members.membership_evidence(text, dict(logged=False), dict(uid="my", logged=True, owner=True), True)[
            "登录非VIP"
        ]
        is None
    )


@pytest.mark.parametrize(
    "label,expected", [("普通 · 访客", "普通"), ("较高", "较高"), ("普通 高", None), ("客服高兴", None)]
)
def test_visitor_evidence_only_includes_a_unique_allowed_level(label, expected):
    assert care_desk.intent_label(label) == expected


@pytest.mark.parametrize(
    "original,status",
    [
        (None, "MATCH"),
        ("Por favor, troque a transmissão ao vivo para outra rede no celular e me diga se a imagem voltou.", "FAIL"),
    ],
)
def test_translation_correction_cannot_hide_wrong_network_instruction(original, status):
    ref = TRANSLATION["pairs"]["TR-13"]
    proof = {
        "source": ref[2],
        "draft": ref[4],
        "incoming": "我的手机只有声音，但屏幕一直是黑的。我已经换过网络了，但没有用。",
        "preview": "No celular, troque a rota da transmissão ao vivo e depois me diga se a imagem voltou.",
        "manual_correction": bool(original),
        "initial_preview": original,
    }
    assert care_semantics.assess("TR-13", proof)["verdict"] == status


def test_android_does_not_type_after_losing_focus():
    evaluate = AsyncMock(return_value=False)
    cdp = Mock()
    care_android_input.attach(evaluate, cdp)
    assert asyncio.run(evaluate.test_composition(AsyncMock(), "QAabc")) is None
    cdp.assert_not_called()


def test_android_cancels_own_ime_composition_on_failed_read(monkeypatch):
    monkeypatch.setattr(care_android_input, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    evaluate = AsyncMock(return_value=True)
    cdp = Mock()
    care_android_input.attach(evaluate, cdp)
    chat = AsyncMock(side_effect=[True, ValueError(), True, True])
    with pytest.raises(ValueError):
        asyncio.run(evaluate.test_composition(chat, "QAabc"))
    assert [call.args[1]["text"] for call in cdp.call_args_list] == ["QAabc", ""]


def test_rotation_restores_orientation_even_if_measurement_fails(monkeypatch):
    monkeypatch.setattr(care_android_input, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    evaluate = AsyncMock(side_effect=[True, True, True, True])
    care_android_input.attach(evaluate, Mock())
    with pytest.raises(ValueError):
        asyncio.run(evaluate.test_rotation(AsyncMock(side_effect=[True, ValueError()])))
    assert "exitFullscreen" in evaluate.await_args_list[-2].args[0]


def test_cleanup_can_recover_only_project_member_after_relocation_failure():
    role = SimpleNamespace(
        opened={"QA-N": "stale"}, tag="QA", pick=AsyncMock(side_effect=ValueError()), snapshot={}, note=Mock()
    )
    role.recover_owned = AsyncMock(side_effect=lambda key: role.opened.pop(key))
    asyncio.run(journey.Lab.finish_guests(role))
    role.recover_owned.assert_awaited_once_with("QA-N")
    assert not role.opened and not role.snapshot


def test_fresh_tab_recovery_rejects_unowned_conversations():
    role = SimpleNamespace(opened={"other-N": "stale"}, tag="QA")
    with pytest.raises(ValueError, match="unowned"):
        asyncio.run(journey.Lab.recover_owned(role, "other-N"))


def test_inbox_reset_clears_selected_conversation_route(monkeypatch):
    monkeypatch.setattr(journey, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    page = Mock(url=journey.PORTAL + "staff/inbox/")
    page.goto = AsyncMock()
    page.get_by_role.return_value.wait_for = AsyncMock()
    rows = page.get_by_text.return_value
    rows.wait_for = AsyncMock()
    rows.click = AsyncMock()
    asyncio.run(journey.reset_inbox(page))
    page.goto.assert_awaited_once_with(journey.PORTAL + "staff/inbox/", wait_until="domcontentloaded")
    rows.click.assert_awaited_once()


@pytest.mark.parametrize("tag", ["QA-MA", "QA-MI"])
def test_phone_reselects_once_without_replaying_a_handoff(monkeypatch, tag):
    from app.services.eval import care_identity

    role = SimpleNamespace(
        tag="QA", opened={tag: ""}, guard=AsyncMock(side_effect=[ValueError(), None, None, None]), pick=AsyncMock()
    )
    linked = dict(logged=True, owner=True)
    monkeypatch.setattr(care_identity, "identity", AsyncMock(side_effect=[dict(logged=False, owner=True), linked]))
    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    assert asyncio.run(care_identity.linked_identity(role, tag)) == (linked, True, 1)
    role.pick.assert_awaited_once_with(tag)


def test_reselection_does_not_bind_another_batch():
    from app.services.eval.care_identity import linked_identity

    role = SimpleNamespace(
        tag="QA", opened={"OTHER-MA": ""}, guard=AsyncMock(side_effect=ValueError()), pick=AsyncMock()
    )
    with pytest.raises(ValueError):
        asyncio.run(linked_identity(role, "OTHER-MA"))
    role.pick.assert_not_awaited()


@pytest.fixture(scope="module")
def chromium():
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists() and not list(
            Path(pw.chromium.executable_path).parents[2].glob("chromium_headless_shell-*")
        ):
            pytest.skip("Playwright Chromium unavailable")
        browser = pw.chromium.launch()
        try:
            yield browser.new_page()
        finally:
            browser.close()


@pytest.mark.parametrize(
    "markup,count",
    [
        ('<span data-unread-count="0">未读</span>', 0),
        ('<span aria-label="未读消息 2">2</span>', 2),
        ('<span role="status">3 unread messages</span>', 3),
        ('<span title="未读">无未读消息</span>', 0),
        ('<span class="unread" hidden>0</span>', None),
        ('<article><i class="unread">3</i></article>', None),
        ('<span class="unread" aria-label="4 unread">5</span>', None),
        ('<span data-unread-count="1">1</span><span class="unread">2</span>', None),
        ('<span class="unread">99+</span>', None),
        ('<span role="status">0</span>', None),
        ("<div>没有数字</div>", None),
    ],
)
def test_counters_require_explicit_unambiguous_evidence(chromium, markup, count):
    from app.services.eval.care_readouts import UNREAD

    chromium.set_content(markup)
    assert chromium.locator("body").evaluate(UNREAD) == count


@pytest.mark.parametrize(
    "source,display,expected",
    [
        ("https://care.example.test/support/", "block", True),
        ("https://care.example.test/support/", "none", False),
        ("https://unrelated.invalid/support/", "block", False),
        ("https://care.example.test/support-other/", "block", False),
    ],
)
def test_new_frame_must_be_visible_and_bound_to_support(chromium, source, display, expected):
    from app.qa_agent.safari_care import ENTRY

    chromium.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<body></body>"))
    try:
        chromium.goto(ENTRY)
        chromium.set_content(f'<iframe src="{source}" style="display:{display}"></iframe>')
        assert chromium.evaluate(safari_access.FRAME) is expected
    finally:
        chromium.unroute("**/*")


@pytest.mark.parametrize("suffix", ["1", "14:45", "VIP"])
def test_inbox_matches_the_preview_not_an_adjacent_badge(chromium, suffix):
    tag = "QA5-abc-N"
    chromium.set_content(
        f'<a class="queue-item"><span>{tag}</span><span>{suffix}</span></a>'
        f'<a class="queue-item"><span>{tag}A</span></a>'
        f'<section class="agent-chat"><article>{tag}</article></section>'
    )
    rows = chromium.locator("a.queue-item:visible")
    pattern = journey.conversation_marker(tag)
    assert rows.filter(has_text=pattern).count() == 0
    assert rows.filter(has=chromium.get_by_text(pattern)).count() == 1


@pytest.mark.parametrize(
    "label,expected",
    [("1 条新消息", 1), ("2 new messages", 2), ("1 new message", 1), ("最新消息", None), ("99+ new messages", None)],
)
def test_control_is_bound_to_one_scrolled_transcript(chromium, label, expected):
    from app.services.eval.care_readouts import reader

    chromium.set_content(f"""<div class="transcript" style="height:100px;overflow:auto">
        <article style="height:320px">B-control</article></div><button>{label}</button>""")
    assert chromium.evaluate(reader("B-control")) == expected
    assert chromium.evaluate(reader("wrong-marker")) is None
    chromium.locator(".transcript").evaluate("e=>e.scrollTop=e.scrollHeight")
    assert chromium.evaluate(reader("B-control")) is None


@pytest.mark.parametrize(
    "title,expected",
    [
        ("(2 new messages) - Service", 2),
        ("【3条未读消息】", 3),
        ("Support (2)", None),
        ("9 unread messages 10", None),
        ("客服系统", None),
    ],
)
def test_transcript_title_requires_an_explicit_unread_quantity(chromium, title, expected):
    from app.services.eval.care_readouts import UNREAD

    chromium.set_content("<body><article>8 new messages</article></body>")
    chromium.evaluate("t=>document.title=t", title)
    assert chromium.locator("body").evaluate(UNREAD) == expected
    chromium.evaluate("document.title=''")


@pytest.mark.parametrize(
    "src,hidden,ignore",
    [
        ("https://mc.yandex.ru/metrika/match.html?tag=1", True, True),
        ("https://mc.yandex.ru/metrika/match.html", False, False),
        ("https://mc.yandex.ru/metrika/match.html.other", True, False),
        ("https://unrelated.invalid/", True, False),
        ("https://care.example.test/support/", True, False),
    ],
)
def test_webkit_only_ignores_invisible_analytics_frame(chromium, src, hidden, ignore):
    from app.qa_agent.safari_care import EMPTY, VISIBLE, SUPPORT

    chromium.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<body></body>"))
    try:
        chromium.set_content(f'<iframe src="{src}" style="display:{"none" if hidden else "block"}"></iframe>')
        assert chromium.evaluate("()=>{" + EMPTY + "}") is ignore
        chromium.evaluate("url=>{const f=document.createElement('iframe');f.src=url;document.body.append(f)}", SUPPORT)
        assert chromium.evaluate("()=>{" + VISIBLE + "}") is ignore
        assert chromium.evaluate("()=>{" + EMPTY + "}") is False
    finally:
        chromium.unroute("**/*")
