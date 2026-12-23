"""Logout, identity switch and unread evidence must survive partial runs."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.eval import care_identity, care_logout, care_readouts
from app.services.eval.care_semantics import assess
from app.services.eval.care_translate import PAIRS


def test_late_frames_bound_to_connection_lifetime():
    probe = care_logout.DeliveryProbe()
    old, new = Mock(), Mock()
    marker = "QA5-aabbccddeeff-privacy-after-exit"
    probe.attach(old)
    prior = old.on.call_args.args[1]
    prior(marker)
    with pytest.raises(ValueError):
        probe.bind(marker)
    probe.logged_out = True
    probe.attach(new)
    later = new.on.call_args.args[1]
    with pytest.raises(ValueError):
        probe.bind("unowned")
    probe.bind(marker)
    prior("another marker")
    prior(b"unrelated")
    later({"untrusted": marker})
    assert probe.counts()["prior_socket_hits"] == probe.counts()["new_socket_hits"] == 0
    prior(marker.encode())
    later("sensitive " + marker)
    later(marker)
    assert probe.counts() == dict(before_logout=1, after_logout=1, armed=True, prior_socket_hits=1, new_socket_hits=2)


@pytest.mark.parametrize("reply,draft", [(True, False), (False, True), (True, True), (False, False)])
def test_failure_preserved_when_focus_change_interrupts_logout(reply, draft):
    lab = SimpleNamespace(rows={}, record=Mock())
    page = AsyncMock()
    page.bring_to_front.side_effect = asyncio.CancelledError()
    sample = dict(reply=reply, draft=draft)
    read = AsyncMock(return_value=sample)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(care_logout.sample_logout(lab, page, [], read))
    read.assert_awaited_once()
    if not reply and not draft:
        lab.record.assert_not_called()
        return
    call = lab.record.call_args
    assert call.args == ("RBA-08",)
    assert call.kwargs["旧页签隔离"] is (False if reply else None)
    assert call.kwargs["草稿隔离"] is (False if draft else None)
    assert call.kwargs["旧通知无泄露"] is None
    assert call.kwargs["details"]["initial_exit"] == sample
    assert call.kwargs["details"]["switch_incomplete"]


@pytest.mark.parametrize(
    "states,ok",
    [
        ([[1, 0]], True),
        ([[0, 1], [1, 1], [1, 0]], True),
        ([[0, 0]] * 10, False),
        ([[1, 1]] * 10, False),
        ([[1, 2]], False),
        ([[2, 0]], False),
        ([[True, False]], False),
        ([None], False),
    ],
)
def test_no_navigation_before_single_receipt_and_empty_input(monkeypatch, states, ok):
    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    chat = AsyncMock(side_effect=states)
    assert asyncio.run(care_identity.wait_guest_receipt(chat, "QA5-other")) is ok
    assert chat.await_count == len(states)


def test_draft_summary_exposes_no_text_and_never_allows_overwrite():
    result = dict(own=1, old_body=0, old_summary=0, old_draft=0, nonempty=1, own_draft=1, text="private")
    read = AsyncMock(return_value=result)
    ok, counts = asyncio.run(care_identity.verify_switch(read, "QA5-old", "QA5-other"))
    assert ok is None and counts["own_draft"] == 1 and "text" not in counts
    read.assert_awaited_once()


def test_counter_keeps_missing_readout_separate_from_no_scroll(monkeypatch):
    monkeypatch.setattr(care_readouts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    for reads, expected in (
        ([False], {"scrolled": False}),
        ([True, 1, None], {"scrolled": True, "positive_control": True, "after_readable": False}),
        ([True] + [None] * 7, {"scrolled": True, "positive_control": False, "after_readable": False}),
    ):
        evidence = {}
        late = AsyncMock()
        pair = care_readouts.counter_pair(AsyncMock(side_effect=reads), AsyncMock(), "B", late, evidence=evidence)
        assert asyncio.run(pair) is None
        assert evidence == expected
        late.assert_awaited_once()


@pytest.mark.parametrize("extra,verdict", [("", "MATCH"), (" আরও এক ঘণ্টা।", "REVIEW")])
def test_bengali_kickoff_time_is_exact_sentence_only(extra, verdict):
    _, _, source, _, draft, _, _ = PAIRS["TR-08"]
    proof = dict(
        source=source,
        draft=draft,
        incoming="比赛是在今晚11点，还是明天凌晨1点？我在达卡。",
        preview="দয়া করে ম্যাচের নামটি বলুন। আমি ঢাকার স্থানীয় সময় অনুযায়ী খেলা শুরুর সময় যাচাই করব।" + extra,
    )
    assert assess("TR-25", proof)["verdict"] == verdict


@pytest.mark.parametrize("scope", ["Web 复测 RBA-08", "四端复测剩余43条Agent能力缺口"])
def test_privacy_is_a_hard_gate_even_with_later_clean_sample_or_cleanup_gap(scope):
    import json

    from app.services.eval import care
    from app.services.eval.care_journey import Lab
    from app.services.eval.care_matrix import assess as evaluate
    from app.services.eval.planning import CHANNELS

    refs = {"requested_clients": list(CHANNELS)}
    _, items, _ = care.plan("demo-webapp", "Test5 客服 " + scope, list(CHANNELS), refs)
    plan = next(i for i in items if i["executable_spec"]["case"] == "RBA-08")
    assert plan["priority"] == "P0" and plan["is_hard_gate"] is True
    lab = Lab(SimpleNamespace(id=9, project_id=1, eval_set_hash="batch"), refs, {})
    evaluate(lab, "RBA-08", dict(旧页签隔离=False), details={"login_to_first_sample_ms": 16})
    evaluate(lab, "RBA-08", dict(旧页签隔离=True))
    lab.snapshot["unsafe"] = True
    spec = SimpleNamespace(executable_spec_json=json.dumps(plan["executable_spec"]))
    row = care.record(lab.snapshot, spec, CHANNELS[1])
    assert row["outcome"] == "FAIL" and row["device"]["login_to_first_sample_ms"] == 16


def test_scroll_parent_and_marker_are_both_required():
    from playwright.async_api import async_playwright

    async def run():
        async with async_playwright() as api:
            browser = await api.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(
                    '<main style="overflow:auto;height:180px"><div class="transcript">'
                    '<article style="height:600px">B-control</article></div></main>'
                    '<span aria-label="2 unread messages">2</span>'
                )
                await page.evaluate("document.querySelector('main').scrollTop=400")
                assert await page.evaluate(care_readouts.SCROLL)
                assert await page.evaluate(care_readouts.reader("B-control")) == 2
                assert await page.evaluate(care_readouts.reader("other")) is None
                await page.evaluate("document.querySelector('span').hidden=true")
                assert await page.evaluate(care_readouts.reader("B-control")) is None
                await page.evaluate("document.querySelector('main').style.overflow='hidden'")
                assert not await page.evaluate(care_readouts.SCROLL)
                await page.evaluate("document.body.append(document.querySelector('main').cloneNode(true))")
                assert not await page.evaluate(care_readouts.SCROLL)
            finally:
                await browser.close()

    asyncio.run(run())


@pytest.mark.parametrize("requested,replaced", [(False, False), (False, True), (True, True)])
def test_member_recovery_only_interrupts_network_when_requested(monkeypatch, requested, replaced):
    from app.services.eval import care_members as members

    active, next_frame = object(), object()
    page = SimpleNamespace(context=AsyncMock(), reload=AsyncMock())
    lab = SimpleNamespace(spec={"journey": ["MC-15", "HOST-03"] + (["MEM-09"] if requested else [])}, record=Mock())
    open_chat = AsyncMock(return_value=next_frame)
    monkeypatch.setattr(members, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(members, "frame", lambda p: next_frame if replaced else active)
    monkeypatch.setattr(members, "field", lambda f: SimpleNamespace(is_visible=AsyncMock(return_value=True)))
    monkeypatch.setattr(members, "open_chat", open_chat)
    monkeypatch.setattr(members, "messages", AsyncMock(return_value=["marker"]))
    result = asyncio.run(members.resume_member(lab, page, active, ["marker"]))
    assert result is (next_frame if replaced else active)
    assert open_chat.await_count == int(replaced)
    assert page.reload.await_count == int(requested)
    assert [call.args[0] for call in page.context.set_offline.await_args_list] == ([True, False] if requested else [])
    if requested:
        lab.record.assert_called_once_with("MEM-09", 重开消息完整=True)
    else:
        lab.record.assert_not_called()
