"""Frozen VNext.5 acceptance boundaries, no Test5 connection in CI."""

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.eval import care, care_scope, care_collectors, care_contract
from app.services.eval.care_journey import Lab, ledger
from app.services.eval.care_pair import aligned
from app.services.eval.evidence import check
from app.services.eval.planning import CHANNELS

CASES = json.loads((Path(__file__).parent / "fixtures/vnext5.json").read_text("utf8"))
REQUEST = "Test5 客服 V3 对照基准，完整验收转人工、排队、双向消息、坐席退出、多标签、会员关联、换号、受控专项，四端"


def item(key, kind="journey"):
    return SimpleNamespace(executable_spec_json=json.dumps(dict(care=kind, case=key)), title=key)


def plan(text=REQUEST):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, _ = care.plan("demo-webapp", text, refs["requested_clients"], refs)
    return refs, {i["source_trace"]["care_id"]: i for i in items}


@pytest.mark.parametrize("row", CASES, ids=[r["group"] + "-" + r["case"] for r in CASES])
def test_fixed(row):
    group, key, expected = row.values()
    if group == "scope":
        assert care_scope.resolve("客服" + key, CHANNELS)["smoke"] is expected
    elif group == "role":
        code, client = key.split("/")
        refs, items = plan()
        assert code in items
        snapshot = {}
        lab = Lab(SimpleNamespace(eval_set_hash="current"), refs, snapshot)
        lab.record(
            code,
            details={"conversation": lab.tag, "messages": [lab.tag + "-1", lab.tag + "-2"]},
            **care_contract.CHECKS[code],
        )
        assert care.record(snapshot, item(code), client)["outcome"] == expected
        lab.record(code, client=CHANNELS[2], 终端证据=None)
        assert care.record(snapshot, item(code), CHANNELS[2])["gap"] == "CAPABILITY_GAP"
    elif group == "delivery":
        assert ledger(list(key), list("AAB")) is expected
    elif group == "protocol":
        rows = [
            dict(sender=s, id_hash=str(i), body_hash=hashlib.sha256(w.encode()).hexdigest()[:12])
            for i, (s, w) in enumerate(zip(("visitor", "agent", "visitor"), "ABC", strict=True))
        ]
        if key == "sender":
            rows[0]["sender"] = "agent"
        if key == "order":
            rows.reverse()
        if key == "id":
            rows[1]["id_hash"] = "0"
        assert aligned(rows, list("ABC")) is expected
    elif group == "history":
        refs, items = plan()
        assert key in refs["care"]["history"] and key in items
        kind = items[key]["executable_spec"]["care"]
        for value, outcome in ((False, expected), (True, "PASS"), (None, "BLOCKED")):
            snapshot = {"desktop": {}}
            lab = Lab(SimpleNamespace(eval_set_hash="current"), refs, snapshot)
            required = care_contract.contract(key, care.WEB, {})
            checks = [check(k, v, v) for k, v in required.items()]
            if value is not True:
                checks[0] = check(checks[0]["check"], value, True)
            observed = care.result(
                care.WEB,
                checks,
                {
                    "run": lab.tag,
                    "timeline": [key],
                    "binding": care_contract.binding(key, care.WEB, lab.tag, "current"),
                },
            )
            snapshot["desktop"][key] = observed
            lab.rows[key, care.WEB] = observed
            assert care.record(snapshot, item(key, kind), care.WEB)["outcome"] == outcome
        assert care.record({"desktop": {}}, item(key, kind), care.WEB)["outcome"] == "BLOCKED"
    else:
        refs, _ = plan()
        snapshot = {}
        lab = Lab(None, refs, snapshot)
        reason = {
            "ENV": "BLOCKED_ENV",
            "RESOURCE": "BLOCKED_RESOURCE",
            "PERMISSION": "BLOCKED_PERMISSION",
            "HUMAN": "NEEDS_REVIEW",
        }.get(key, "CAPABILITY_GAP")
        lab.missing("CARE-E2E", "前置缺失", reason)
        old = care.record(snapshot, item("CARE-E2E"), care.WEB)
        if key == "RETEST":
            new = {}
            lab = Lab(SimpleNamespace(eval_set_hash="current"), refs, new)
            lab.record(
                "CARE-E2E",
                details={"conversation": lab.tag, "messages": [lab.tag + "-1", lab.tag + "-2"]},
                **care_contract.CHECKS["CARE-E2E"],
            )
            assert care.record(new, item("CARE-E2E"), care.WEB)["outcome"] == expected
            assert old["outcome"] == "BLOCKED"
        else:
            assert old["gap"] == expected and old["outcome"] == "BLOCKED"


def test_denied_has_no_external_actions(monkeypatch):
    refs, _ = plan("Test4 完整验收客服转人工")
    monkeypatch.setattr(care_collectors, "visit", lambda *_: pytest.fail("visit"))
    monkeypatch.setattr(care_collectors, "smoke", lambda *_: pytest.fail("smoke"))
    assert care_collectors.collect(None, refs)["stop"]


def test_role_guard_and_cleanup():
    refs, _ = plan()
    lab = Lab(None, refs, {})
    with pytest.raises(ValueError):
        asyncio.run(lab.guard("other"))
    lab.opened["other"] = "stale"
    asyncio.run(lab.cleanup())
    assert lab.snapshot["unsafe"]


def test_baseline():
    refs, items = plan()
    assert len(CASES) == 60
    assert {r["id"] for r in care.CATALOG["cases"] if r["scope_v3"]} <= items.keys()
    assert set(care_scope.MEMBER) <= items.keys()
    assert len(refs["care"]["excluded"]) == 9
    assert refs["care"]["scope"]["controlled"]
    assert items["CARE-E2E"]["target_clients"] == list(CHANNELS[1:])
    assert not plan("Test5 只读客服会员关联，转人工")[0]["care"]["scope"]["member_write"]
    assert "AUTH-09" in plan("Test5 客服转人工，坐席退出，多标签")[1]
    assert "LINK-01" not in plan("Test5 客服完整验收转人工，不含主站")[1]
    assert "CARE-RULE" in plan("Test5 客服默认人工接待")[1]


def test_mismatched_channel_cannot_certify_a_phone():
    row = care.result(care.WEB, [check("桌面", True, True)])
    snap = {"journey": {("CARE-E2E", CHANNELS[2]): row}}
    assert care.record(snap, item("CARE-E2E"), CHANNELS[2])["outcome"] == "BLOCKED"
    row["client"] = CHANNELS[2]
    row["assertions"][0]["status"] = "BLOCKED"
    assert care.record(snap, item("CARE-E2E"), CHANNELS[2])["outcome"] == "BLOCKED"


def test_conflicting_scope_cannot_write(monkeypatch):
    refs, _ = plan("只读客服，禁止登录或转人工")
    for k in ("USER", "PASSWORD", "ROOT"):
        monkeypatch.setenv("QA_CARE_" + k + "_1", "fake")
    monkeypatch.setattr(care_collectors, "visit", lambda *_: {})
    monkeypatch.setattr(care_collectors, "smoke", lambda *_: pytest.fail("mutated"))
    snap = care_collectors.collect(SimpleNamespace(project_id=1, id=8), refs)
    assert not snap["smoke"]


def test_unresolved_actor_is_quarantined(monkeypatch, tmp_path):
    refs, _ = plan("Test5 客服转人工")
    for k in ("USER", "PASSWORD", "ROOT"):
        monkeypatch.setenv("QA_CARE_" + k + "_1", "fake")
    monkeypatch.setattr(care_collectors.tempfile, "gettempdir", lambda: str(tmp_path))
    calls = []
    monkeypatch.setattr(care_collectors, "visit", lambda *_: {})
    monkeypatch.setattr(care_collectors, "smoke", lambda *_: calls.append(True))
    es = SimpleNamespace(project_id=1, id=8)
    snap = care_collectors.collect(es, refs)
    assert snap["unsafe"]
    assert "占用" in care_collectors.collect(es, refs)["reason"]
    assert calls == [True]


def test_approval_binds_actors_and_action_scope():
    refs, _ = plan()
    refs["care"]["scope"]["controlled"] = False
    with pytest.raises(ValueError, match="重新生成"):
        care.validate(refs, [], [])


def test_variants():
    cases = json.loads((Path(__file__).parent / "fixtures/vnext5_variants.json").read_text("utf8"))
    assert len(cases) == 20
    for text, authorized, case in cases:
        refs, items = plan(text)
        assert refs["care"]["smoke"] is authorized, text
        assert case in items, text


def test_test_guest_reuse_requires_explicit_opt_in():
    text = "Test5 客服转人工，四端"
    assert not plan(text)[0]["care"]["scope"]["resume"]
    assert plan(text + "。允许沿用空闲测试访客复测。")[0]["care"]["scope"]["resume"]
    assert not plan(text + "。只读，允许沿用空闲测试访客复测。")[0]["care"]["scope"]["resume"]


def test_known_gap_has_no_historical_pass():
    refs, _ = plan()
    assert "LINK-01" in refs["care"]["capability_gaps"]
    for key in ("IM-01", "MEM-08"):
        assert care.record({}, item(key), care.WEB)["outcome"] == "BLOCKED"
    assert care.record({}, item("LINK-01"), care.WEB)["gap"] == "CAPABILITY_GAP"
    assert care.record({}, item("NEXT-01"), care.WEB)["gap"] == "BLOCKED_RESOURCE"


def test_care_mobile_frame_http_is_bound_to_test5():
    from app.qa_agent.mobile_page import BrowserEvents

    event = dict(
        method="Network.responseReceived",
        params=dict(type="Document", response=dict(url=care.PORTAL + "support/?token=do-not-retain", status=200)),
    )
    for target, expected in ((care_scope.ENTRY, 200), (care.PORTAL, None)):
        obs = {}
        events = BrowserEvents(obs, target)
        events.receive(event)
        assert obs.get("care_frame_http") == expected
        assert "do-not-retain" not in str(obs)


@pytest.mark.parametrize("late", [True, False])
def test_conversation_guard_retries_selection_not_mutations(late):
    from unittest.mock import AsyncMock, Mock

    refs, _ = plan()
    lab = Lab(None, refs, {})
    tag = lab.tag + "-A"
    lab.opened[tag] = "prefix"
    staff = lab.staff = Mock()
    staff.url = care.PORTAL + "staff/inbox/"
    staff.reload = AsyncMock()
    row = Mock(count=AsyncMock(return_value=1), click=AsyncMock())
    filters = Mock()
    filters.filter.return_value.count = AsyncMock(return_value=0)
    queue = Mock()
    queue.filter.return_value = row
    chat = Mock()
    staff.locator.side_effect = lambda css: (
        filters if css == "button:visible" else queue if "queue-item" in css else chat
    )
    panel = chat.first
    panel.get_by_text.return_value.first.wait_for = AsyncMock(side_effect=[TimeoutError(), None])
    panel.inner_text = AsyncMock(return_value=tag if late else "different guest")
    if late:
        asyncio.run(lab.pick(tag))
    else:
        with pytest.raises(ValueError, match="unowned"):
            asyncio.run(lab.pick(tag))
    assert row.click.await_count == 2
    assert staff.reload.await_count == 1
    staff.get_by_role.assert_not_called()
    assert tag in lab.opened
