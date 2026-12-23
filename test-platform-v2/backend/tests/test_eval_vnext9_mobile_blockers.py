"""Mobile evidence and blocker diagnoses are independent of release approval."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.eval import care_events as events
from app.services.eval import care_identity, care_keyboard, care_readouts
from app.services.eval.care_blockers import AGENT, DEFECT, ENV
from app.services.eval.care_contract import MATRIX
from app.services.eval.change_sources import digest
from app.services.eval.diagnosis import explain


@pytest.mark.parametrize(
    "key,updates,expected",
    [
        ("MC-08", dict(device={"switch_counts": {"nonempty": 1}}), ENV),
        ("HOST-03", dict(device={"counter_probe": {"before": {"single_control": True, "readable": False}}}), AGENT),
        (
            "INB-07",
            dict(device={"inbox_switch": {"counter_probe": {"before": {"single_control": True, "readable": False}}}}),
            AGENT,
        ),
        ("LINK-06", dict(gap="BLOCKED_RESOURCE", reason="赛事样本缺失"), ENV),
        ("HOST-01", dict(gap="BLOCKED_RESOURCE", reason="设备不可用"), ENV),
        ("MC-15", dict(device={"page_offline_supported": False}), AGENT),
        ("MC-15", dict(gap="BLOCKED_PERMISSION"), ENV),
        ("TR-25", dict(gap="NEEDS_REVIEW", assertions=[dict(check="语义复核", status="BLOCKED")]), ENV),
        ("TR-25", dict(gap="CAPABILITY_GAP"), AGENT),
        ("INB-05", dict(assertions=[dict(check="登录非VIP", status="BLOCKED")]), ENV),
        ("NTF-02", dict(reason="未取得提醒"), AGENT),
        ("ACC-14", dict(reason="共享 Test5"), ENV),
        ("NEXT-05", dict(device={"field_focused": True}), AGENT),
        ("RBA-08", dict(assertions=[dict(check="草稿隔离", status="BLOCKED")]), "产品风险待复核"),
        ("RBA-08", dict(outcome="FAIL", assertions=[dict(check="旧页签隔离", status="FAIL")]), DEFECT),
    ],
)
def test_finding_explains_without_changing_verdict(key, updates, expected):
    row = {"outcome": "BLOCKED", "gap": "CAPABILITY_GAP", **updates}
    before = digest(row)
    assert explain(row, key, "P0", care_id=key)["category"] == expected
    assert digest(row) == before
    if row["outcome"] == "BLOCKED":
        assert explain(row, key, "P0")["category"] == "证据不足"


@pytest.mark.parametrize(
    "key,trail,proof",
    [
        ("MC-25", [events.count(0, 0), events.count(0, 0)], dict(explicit_exit=True)),
        (
            "MC-10",
            [["sequence", list(range(7)), 7], events.count(1), events.count(1)],
            dict(logout_before_delivery=True, guest_receipt=True),
        ),
        (
            "MC-15",
            [events.present([1]), events.same([1, 1], [1, 1])],
            dict(page_offline_supported=True, offline_verified=True, restored_online=True),
        ),
        (
            "MC-18",
            [events.count(1), events.count(0, 0), events.count(1), events.count(1)],
            dict(checked_before_member_input=True, ticket_fault="network_interception", prior_marker_hits=[0, 0]),
        ),
    ],
)
def test_mobile_replay_rejects_partial_proof(key, trail, proof):
    checks = MATRIX[key].split()
    observations = dict(zip(checks, trail, strict=True))
    binding = dict(client="android_real_chrome")
    data = dict(
        binding=binding, observations=observations, observation_binding=digest([binding, observations]), **proof
    )
    assert events.checked(key, data, checks)
    for k in proof:
        assert not events.checked(key, {**data, k: None}, checks)
    if key == "MC-18":
        for altered in [[0, 1], [False, False], [0]]:
            assert not events.checked(key, {**data, "prior_marker_hits": altered}, checks)


@pytest.mark.parametrize("value,expected", [(None, None), (False, None), (2, [2, 2]), (0, None), (-1, None)])
def test_counter_distinguishes_delivery_from_readout(monkeypatch, value, expected):
    monkeypatch.setattr(care_readouts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    state = {"matches": 1, "off_bottom": True, "value": value}
    reader = AsyncMock(side_effect=[True] + [state] * 7)
    late = AsyncMock()
    evidence = {}
    assert asyncio.run(care_readouts.counter_pair(reader, AsyncMock(), "B", late, evidence=evidence)) == expected
    assert evidence["before"]["single_control"]
    assert evidence["after"]["readable"] is (type(value) is int and value >= 0)
    assert "value" not in evidence["before"]
    late.assert_awaited_once()


def test_unknown_draft_label_never_leaves_switch_probe():
    data = dict(old_body=0, old_summary=0, old_draft=0, own=1, nonempty=1, draft_kind="private text")
    safe, evidence = asyncio.run(care_identity.switch_snapshot(AsyncMock(return_value=data), "A", "B"))
    assert safe is None and "draft_kind" not in evidence


def test_delayed_keyboard_never_replays_tap_or_certifies_native_ime(monkeypatch):
    monkeypatch.setattr(care_keyboard, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    lab = SimpleNamespace(record=Mock())
    evaluate = AsyncMock(side_effect=[dict(x=0, y=0, h=700), dict(offset=0, h=700), dict(offset=0, h=410)])
    evaluate.tap_field = AsyncMock()
    evaluate.test_composition = evaluate.test_rotation = evaluate.background_cycle = None
    chat = AsyncMock(side_effect=[dict(x=3, y=4, n=1), [330, 370, True], True, True])
    asyncio.run(care_keyboard.keyboard(lab, "ios_real_safari", {}, evaluate, chat))
    evaluate.tap_field.assert_awaited_once_with(3, 4)
    args = lab.record.call_args.kwargs
    assert args["软键盘无遮挡"] and args["details"]["field_focused"]
    assert args["候选不误发"] is None
