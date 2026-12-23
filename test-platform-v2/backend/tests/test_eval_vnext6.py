"""VNext.6 fixed scenarios exercise production planning, collection and verdicts offline."""

import asyncio
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
import json
import pytest

from app.services.eval import care, care_contract, care_scope
from app.services.eval.planning import CHANNELS
from app.services.eval.care_journey import Lab
from app.services.eval.care_collectors import collect

CASES = json.loads((Path(__file__).parent / "fixtures/vnext6.json").read_text("utf8"))


def run_async(fn):
    """Run asynchronous fixtures under the repository's standard pytest install."""

    @wraps(fn)
    def invoke(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return invoke


def plan(text):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, questions = care.plan("demo-webapp", "Test5 客服，" + text, list(CHANNELS), refs)
    return refs, {i["source_trace"]["care_id"]: i for i in items}, questions


def report(key, client, facts, mutate=None):
    snap = {}
    refs = {"care": {"journey": [key], "scope": {}}, "requested_clients": [client]}
    lab = Lab(SimpleNamespace(eval_set_hash="batch"), refs, snap)
    lab.record(
        key,
        client=client,
        details={"model": "fixture", "conversation": "visitor", "messages": [lab.tag + "a", lab.tag + "b"]},
        **facts,
    )
    row = lab.rows[key, client]
    if mutate:
        mutate(row)
    item = SimpleNamespace(executable_spec_json=json.dumps(dict(case=key, care="journey")))
    return care.record(snap, item, client)["outcome"]


@pytest.mark.parametrize("case", CASES, ids=[f"{r[0]}-{r[1]}" for r in CASES])
def test_fixed(case):
    group, key, data, expected = case
    if group in ("scope", "roles"):
        refs, items, issues = plan(data)
        assert expected in items
        scope = refs["care"]["scope"]
        if group == "scope":
            assert not issues and scope["smoke"]
            if key in care_scope.PAIR | care_scope.FAULT:
                assert scope["controlled"]
            if key == "DESK-05":
                assert scope["exchange"] and scope["extended"]
        if key == "CARE-E2E":
            assert items[key]["target_clients"] == [CHANNELS[2 if "Android" in data else 3]]
        if key == "CARE-PLAN":
            assert collect(None, refs)["stop"]
        return
    if group in ("positive", "defect"):
        facts = dict.fromkeys(data, True)
        if expected is not None:
            facts[data[expected]] = False
        assert report(key, care.WEB, facts) == ("PASS" if expected is None else "FAIL")
        facts.pop(data[-1])
        assert report(key, care.WEB, facts) == "BLOCKED"
    elif group == "fault":

        def mutate(row):
            if data == "missing":
                row["assertions"].pop()
            elif data == "unrelated":
                row["assertions"] = [dict(check="登录", status="PASS", actual=True, expected=True)]
            elif data == "device":
                row["device"] = {}
            elif data == "client":
                row["client"] = CHANNELS[2]
            else:
                row["device"]["binding"]["roles" if data == "role" else data] = "wrong"

        assert report(key, care.WEB, care_contract.CHECKS[key], mutate) == expected
    else:
        assert group == "device"
        facts = {k: (v, v) for k, v in care_contract.contract(key, data, {}).items()}
        assert report(key, data, facts) == expected
        facts.pop("实机")
        assert report(key, data, facts) == "BLOCKED"


def test_inventory_and_variants():
    assert len(CASES) == 140 and len({json.dumps(r) for r in CASES}) == 140
    ids = {i["id"] for i in care.CATALOG["cases"]} | set(care.EXPANSION)
    assert len(ids) == 256
    for prefix in ("", "复测", "复测 "):
        for key in ids:
            _, items, _ = plan("转人工，" + prefix + key)
            assert (key in items) != ("REVIEW-" + key in items)


def test_unbound_cannot_pass():
    for text in ("复测MC-06", "复测 MC-06", "MEM-03", "RBA-01", "ZZZ-99"):
        _, items, _ = plan("转人工，" + text)
        assert set(items) - {"CARE-UI", "CARE-ACCESS", "CARE-QUEUE", "CARE-CHAT", "CARE-CLOSE", "CARE-E2E", "CARE-HOST"}


def test_negative_requests(monkeypatch):
    for text in ("复测ZZZ-99，转人工", "转人工，先生成计划", "转人工，只读", "不允许发消息，转人工"):
        refs, _, _ = plan(text)
        assert not refs["care"]["smoke"]
    refs, items, _ = plan("复测 DESK-05")
    assert refs["care"]["scope"]["draft_only"] and "CARE-E2E" not in items
    refs, items, _ = plan("复测 OPEN-06 VIEW-03")
    assert {"OPEN-06", "VIEW-03"} <= items.keys() and not refs["care"]["scope"]["exchange"]
    refs, items, _ = plan("复测 MSG-05")
    assert refs["care"]["scope"]["controlled"] and "CARE-E2E" not in items
    refs, items, _ = plan("转人工，复测MC-06")
    assert {"MEM-03", "MC-06"} <= items.keys()


def test_passing_stale_proof_not_reusable():
    from app.services.eval.eval_service import _verified_probe
    from app.services.eval.news_evidence import digest

    key = "CARE-E2E"
    snap = {}
    lab = Lab(
        SimpleNamespace(eval_set_hash="current"),
        {"care": {"scope": {}, "journey": [key]}, "requested_clients": [care.WEB]},
        snap,
    )
    lab.record(
        key, details={"conversation": "test", "messages": [lab.tag + "1", lab.tag + "2"]}, **care_contract.CHECKS[key]
    )
    row = lab.rows[key, care.WEB]
    item = SimpleNamespace(
        item_code="EV-001",
        execution_mode="care_evidence",
        executable_spec_json=json.dumps({"case": key, "care": "journey"}),
    )

    def verify():
        sealed = dict(row, proof=digest(["current", item.item_code, row]))
        return _verified_probe(item, sealed, {"verified_hash": "current"})

    assert verify()
    row["assertions"].pop()
    assert not verify()


@run_async
async def test_stale_snapshot_not_released_before_increment(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.eval import care_timing

    calls = []

    class Response:
        async def json(self):
            return dict(messages=[1, 2], revision=12)

    class Route:
        request = SimpleNamespace(method="GET")

        async def fetch(self):
            return Response()

        async def fulfill(self, **kwargs):
            calls.append("released")

    class Page:
        async def route(self, pattern, handler):
            self.handler = handler

        async def unroute(self, *args):
            assert calls[-1] == "released"

        def locator(self, *args):
            return SimpleNamespace(all_inner_texts=AsyncMock(return_value=["x-old1", "x-old2", "x-new3"]))

    page = Page()
    wire = care_timing.Wire()

    async def cut():
        page.pending = asyncio.create_task(page.handler(Route()))

    wire.cut = cut

    async def say(_, msg):
        calls.append(msg)
        if msg == "x-new3":
            wire.delivery_revision = 13
            wire.revisions.append(13)

    lab = SimpleNamespace(say=say, guard=AsyncMock(), panel=page, record=lambda key, **facts: calls.append(facts))
    monkeypatch.setattr(care_timing, "body", AsyncMock(return_value=""))
    monkeypatch.setattr(care_timing, "active", AsyncMock(return_value=True))
    await care_timing.stale(lab, page, "x", wire)
    await page.pending
    assert calls[:-1] == ["x-old1", "x-old2", "x-new3", "released"]
    assert calls[-1]["旧快照晚到"] and calls[-1]["顺序唯一"]


@run_async
@pytest.mark.parametrize(
    "client,approved,resume,idle",
    [
        (CHANNELS[2], "0", True, True),
        (CHANNELS[2], "1", False, True),
        (CHANNELS[2], "1", True, False),
        (CHANNELS[3], "1", True, True),
    ],
)
async def test_member_history_requires_idle_device_specific_consent(monkeypatch, client, approved, resume, idle):
    from app.services.eval import care_identity

    monkeypatch.setattr(care_identity, "fixtures", lambda _: [{}, {}])
    monkeypatch.setenv("QA_CARE_MERGE_IDLE_1", approved)
    refs = {"requested_clients": [client], "care": {"scope": {"resume": resume}, "journey": ["MEM-01"]}}
    lab = Lab(SimpleNamespace(project_id=1, eval_set_hash="abc"), refs, {})
    actions = []

    async def evaluate(_):
        return True

    async def frame(script):
        if "return !!box&&!box.value" in script:
            return idle
        if "return rows.length>1" in script:
            return True
        actions.append(script)
        return False

    proof = {"real_device": True, "client_kind": client}
    await care_identity.member_phone(lab, client, None, evaluate, frame, proof)
    assert not actions
    assert lab.rows["MEM-01", client]["gap"] == "BLOCKED_RESOURCE"


@run_async
async def test_two_seats_cannot_share_an_account(monkeypatch):
    from app.services.eval.care_seats import seats

    for role in ("A", "B"):
        monkeypatch.setenv(f"QA_CARE_{role}_USER_1", "Seat" if role == "A" else "seat")
        monkeypatch.setenv(f"QA_CARE_{role}_PASSWORD_1", "fixture")
    refs = {"requested_clients": [care.WEB], "care": {"scope": {"smoke": True}, "journey": ["NEXT-01"]}}
    lab = Lab(SimpleNamespace(project_id=1, eval_set_hash="abc"), refs, {})
    await seats(lab)
    assert lab.rows["NEXT-01", care.WEB]["gap"] == "BLOCKED_RESOURCE"


@run_async
async def test_existing_member_is_not_a_guest(monkeypatch):
    from app.services.eval import care_identity
    from unittest.mock import AsyncMock

    monkeypatch.setattr(care_identity, "fixtures", lambda _: [{}, {}])
    monkeypatch.setattr(care_identity.asyncio, "sleep", AsyncMock())
    client = CHANNELS[2]
    refs = {"requested_clients": [client], "care": {"scope": {"resume": True}, "journey": ["MEM-01"]}}
    lab = Lab(SimpleNamespace(project_id=1, eval_set_hash="abc"), refs, {})
    evaluate = AsyncMock(side_effect=[True, True, False])
    frame = AsyncMock(side_effect=[True, False])
    proof = {"real_device": True, "client_kind": client}
    await care_identity.member_phone(lab, client, None, evaluate, frame, proof)
    assert lab.rows["MEM-01", client]["gap"] == "BLOCKED_RESOURCE"
    assert frame.await_count == 2
    assert evaluate.await_count == 3
    assert report("MEM-01", client, dict(实机=True, 目标端=True, 工作台可追溯=True, 访客可追溯=True)) == "BLOCKED"


@run_async
async def test_shortcut_counts_question_bubbles_not_caption_or_bot():
    from playwright.async_api import async_playwright
    from app.services.eval.care_desktop import exercise

    async with async_playwright() as api:
        browser = await api.chromium.launch()
        try:
            page = await browser.new_page()
            await page.set_content("""
                <textarea></textarea>
                <button>购买方式</button>
                <script>
                document.querySelector('button').onclick=()=>{
                    for(const side of ['start','end']){
                        document.body.insertAdjacentHTML('beforeend',
                          '<article class="chat-'+side+'"><div class="chat-bubble"><p>怎么买 VIP？</p></div></article>')
                    }
                };
                </script>
            """)
            checks = await exercise(page, "OPEN-07")
            assert [c["actual"] for c in checks] == [2, 1, 0]
            assert [c["status"] for c in checks] == ["FAIL", "PASS", "PASS"]
        finally:
            await browser.close()
