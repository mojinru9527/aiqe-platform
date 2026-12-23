"""Regression coverage for the Test5 English visitor UI and observable delivery status."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from app.services.eval import care_chat, care_cross, care_retest
from app.services.eval.care_readouts import PENDING_LABELS


def test_visible_status_ignores_transcripts_ambiguous_labels_and_hidden_state():
    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            active = '<p class="text-success">Agent connected</p>'
            waiting = '<p class="text-warning">Waiting for an agent</p>'
            for html, expected in [
                (active, "active"),
                (waiting, "waiting"),
                (active.replace("Agent connected", "人工客服已接入"), "active"),
                (waiting.replace("Waiting for an agent", "等待人工客服"), "waiting"),
                (active + waiting, None),
                (active * 2, None),
                ("<article>" + active + "</article>" + waiting, "waiting"),
                ('<div aria-hidden="true">' + active + "</div>", None),
                ("<div inert>" + waiting + "</div>", None),
                ("<div hidden>" + active + "</div>", None),
                (active.replace("text-success", "text-warning"), None),
                (active.replace("text-success", "text-warning text-success"), None),
                (active.replace("connected", "connected yesterday"), None),
            ]:
                await page.set_content(html)
                assert await care_chat.visitor_state(page) == expected
            await page.set_content(
                '<article><p>QA-pending</p><p>Retry</p><div class="chat-bubble"><span>failed</span></div></article>'
                "<span hidden>Retry</span><textarea>offline</textarea><p>sending a message</p>"
            )
            assert await page.evaluate(PENDING_LABELS) == 0
            for label in ["Pending", "Retry", "发送中…", "发送失败"]:
                await page.set_content(f'<article><small role="status">{label}</small></article>')
                assert await page.evaluate(PENDING_LABELS) == 1
            await browser.close()

    asyncio.run(run())


@pytest.mark.parametrize("connected", [True, False])
def test_handoff_waits_for_guest_socket_without_resending(monkeypatch, connected):
    lab = SimpleNamespace(pick=AsyncMock(), take=AsyncMock())
    monkeypatch.setattr(care_retest, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    for method in ["send", "queue", "waiting"]:
        monkeypatch.setattr(care_retest, method, AsyncMock(return_value=True))
    monkeypatch.setattr(care_retest, "active", AsyncMock(side_effect=[False] * 11 + [connected]))
    task = care_retest.accept(lab, object(), "round")
    if connected:
        assert asyncio.run(task)
    else:
        with pytest.raises(RuntimeError, match="handoff"):
            asyncio.run(task)
    for action in (care_retest.send, care_retest.queue, lab.pick, lab.take):
        action.assert_awaited_once()


@pytest.mark.parametrize("offline", [True, False])
def test_unconfirmed_network_never_passes_or_resends(monkeypatch, offline):
    ctx = SimpleNamespace(set_offline=AsyncMock())
    page = SimpleNamespace(context=ctx)
    frame = SimpleNamespace(page=page, evaluate=AsyncMock(side_effect=[offline, 0, False]))
    box = SimpleNamespace(fill=AsyncMock(), press=AsyncMock(), input_value=AsyncMock(return_value=""))
    monkeypatch.setattr(care_cross, "field", lambda _: box)
    monkeypatch.setattr(care_cross, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    with pytest.raises(ValueError, match="not confirmed"):
        asyncio.run(care_cross.offline(None, "round", frame))
    assert box.press.await_count == int(offline)
    assert "pending" not in box.fill.await_args.args[0]
    assert [c.args[0] for c in ctx.set_offline.await_args_list] == [True, False]


@pytest.mark.parametrize(
    "states,expected",
    [([None, True, None, True, True], True), ([True, False], False), ([None] * 10, False)],
)
def test_profile_needs_two_stable_anonymous_observations(monkeypatch, states, expected):
    from app.services.eval import care_identity

    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    read = AsyncMock(side_effect=states)
    assert asyncio.run(care_identity.anonymous_profile(read)) is expected
    assert read.await_count == len(states)


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"old_body": 1}, False),
        ({"old_summary": 1}, False),
        ({"old_draft": 1, "nonempty": 1}, False),
        ({"old_draft": None, "old_body": 1}, False),
        ({"nonempty": 1}, None),
        ({"own": 2}, None),
        ({"own": "1"}, None),
        ({"old_draft": None}, None),
        ({}, True),
    ],
)
def test_account_switch_never_retries_away_foreign_content(monkeypatch, change, expected):
    from app.services.eval import care_identity

    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    clean = dict(old_body=0, old_summary=0, old_draft=0, nonempty=0, own=1)
    read = AsyncMock(side_effect=[dict(clean, own=0), dict(clean, **change, extra="private"), clean])
    verdict, counts = asyncio.run(care_identity.verify_switch(read, "A", "B"))
    assert verdict is expected
    assert read.await_count == 2
    assert "extra" not in counts
