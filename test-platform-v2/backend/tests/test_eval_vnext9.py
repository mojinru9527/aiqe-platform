"""VNext.9. Reproduce the 43 unresolved cases without borrowing historical verdicts."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.qa_agent.care_faults import TICKET, attach
from app.qa_agent.mobile_page import BrowserEvents
from app.qa_agent import safari_care
from app.services.eval import care, care_contract, care_race, care_routes, care_semantics
from app.services.eval.care_journey import Lab
from app.services.eval.care_scope import WEB, ENTRY
from app.services.eval.planning import CHANNELS
from app.services.eval.change_sources import digest

CASES = json.loads(Path(__file__).with_name("fixtures").joinpath("vnext9_gaps.json").read_text("utf8"))
PAIRS = care_contract.TRANSLATION["pairs"]


def plan(text):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, questions = care.plan("demo-webapp", "Test5 客服 " + text, list(CHANNELS), refs)
    return refs, {i["executable_spec"]["case"]: i for i in items}, questions


def lab_for(text):
    refs, items, _ = plan(text)
    lab = Lab(SimpleNamespace(id=9, project_id=1, eval_set_hash="batch"), refs, {})
    return lab, items


def result(lab, item, client=WEB):
    return care.record(lab.snapshot, SimpleNamespace(executable_spec_json=json.dumps(item["executable_spec"])), client)


@pytest.mark.parametrize("key", CASES)
def test_planned_scope_and_absent_evidence(key):
    refs, items, _ = plan("四端复测 " + key)
    assert refs["care"]["scope"]["explicit"] == [key]
    assert key in care_contract.CHECKS and items[key]["oracle"]["expected"] == CASES[key][1]
    assert not plan("只规划 四端复测 " + key)[0]["care"]["smoke"]
    lab, batch = lab_for("四端复测剩余43条Agent能力缺口，跨端竞争稳定性")
    assert set(lab.scope["explicit"]) == set(CASES) == care_routes.RETEST
    assert len(CASES) == 43
    assert key in lab.spec["readiness"]
    for target in batch[key]["target_clients"]:
        assert result(lab, batch[key], target)["outcome"] == "BLOCKED"
    for name, target in zip(("Web", "Android", "iOS"), CHANNELS[1:], strict=True):
        if name in CASES[key][2] and key != "NEXT-05":
            assert target in batch[key]["target_clients"]
    if key == "NEXT-05":
        assert batch[key]["target_clients"] == list(CHANNELS[2:])


@pytest.mark.parametrize("key", sorted(care_routes.PARTIAL_ONLY))
def test_unimplemented_case_cannot_pass_on_booleans(key):
    lab, items = lab_for("Web 复测 " + key)
    lab.record(key, **care_contract.CHECKS[key])
    assert result(lab, items[key])["outcome"] == "BLOCKED"


def test_minimal_scope():
    for key in ["HOST-04", "LINK-05", "LINK-02", "TR-25"]:
        refs, items, _ = plan("四端复测 " + key)
        assert "CARE-E2E" not in items and "CARE-QUEUE" not in items
        assert refs["care"]["scope"]["host"]
        assert refs["care"]["scope"]["member_write"] == (key != "LINK-02")
    assert not plan("只读 四端复测剩余43条Agent能力缺口")[0]["care"]["smoke"]
    assert not plan("不允许发送 四端复测剩余43条Agent能力缺口")[0]["care"]["smoke"]
    assert not plan("只规划 iOS 复测跨端竞争稳定性")[0]["care"]["smoke"]


def race_fixture(monkeypatch, defect=""):
    lab, items = lab_for("Web 复测跨端竞争稳定性")
    assert not lab.scope["extra"]
    assert items["MC-19"]["executable_spec"]["race_trials"] == 3
    tag = lab.tag + "-parallel"
    sent = []
    original = asyncio.sleep

    async def tick(_):
        await original(0)

    monkeypatch.setattr(asyncio, "sleep", tick)

    async def send(mark):
        sent.append(mark)
        await tick(0)

    async def desk(marks):
        return [marks.index(m) for m in sent if m in marks]

    async def read(marks):
        rows = await desk(marks)
        peer = rows[:]
        if defect == "duplicate" and 2 in rows:
            peer.append(2)
        if defect == "out_of_order" and 2 in rows:
            peer.reverse()
        if defect == "missing" and 2 in rows:
            peer.pop()
        return dict(staff=rows, peer=peer, pc=rows)

    asyncio.run(care_race.collect(lab, tag, WEB, AsyncMock(), send, send, desk, read, send, {}))
    return lab, items["MC-19"], sent


def test_three_schedulings_and_tamper(monkeypatch):
    lab, item, sent = race_fixture(monkeypatch)
    row = result(lab, item)
    assert row["outcome"] == "PASS"
    assert len(sent) == len(set(sent)) == 9
    data = row["device"]
    assert data["trials"][2]["order"]["staff"] == [1, 0, 2]
    data["trials"].pop()
    data["trial_digest"] = digest([data["binding"], data["trials"]])
    assert result(lab, item)["outcome"] == "BLOCKED"


@pytest.mark.parametrize("defect,outcome", [("duplicate", "FAIL"), ("out_of_order", "FAIL"), ("missing", "BLOCKED")])
def test_no_write_retries(monkeypatch, defect, outcome):
    lab, item, sent = race_fixture(monkeypatch, defect)
    assert result(lab, item)["outcome"] == outcome
    assert len(set(sent)) == len(sent) == 3


@pytest.mark.parametrize("span", [None, ["overlap", 0, 1, 1, 2], ["overlap", 1, 0, 1, 0], ["overlap", True, 2, 1, 3]])
def test_disjoint_spans_are_not_parallel(span):
    assert not care_race.valid_span(span, "parallel")


def material(key):
    code, role, source, incoming, draft, preview, _ = PAIRS[key]
    turns = [
        dict(source=v[0], incoming=v[1], draft=v[2], preview=v[3])
        for v in care_contract.TRANSLATION["followups"].get(key, [])
    ]
    return dict(
        language=code,
        source=source,
        member="会员" in role,
        incoming=incoming,
        draft=draft,
        preview=preview,
        turns=turns,
    )


@pytest.mark.parametrize("key", PAIRS)
def test_semantic_reference_is_not_release(key):
    proof = material(key)
    assessment = care_semantics.assess(key, {"translation": proof})
    assert assessment["verdict"] == "MATCH"
    proof["preview"] += " Additional promise."
    assert care_semantics.assess(key, {"translation": proof})["verdict"] == "REVIEW"
    proof["source"] = "unbound"
    assert care_semantics.assess(key, {"translation": proof})["verdict"] == "REVIEW"
    lab, items = lab_for("Web 复测 " + key)
    lab.record(key, details={"translation": material(key)}, **care_contract.CHECKS[key])
    assert result(lab, items[key])["outcome"] == "BLOCKED"


@pytest.mark.parametrize(
    "key,field,text",
    [
        ("TR-02", "preview", "We will refund both transactions."),
        ("TR-04", "incoming", "订单 AR-204 已支付 12 欧元。"),
        ("TR-05", "preview", "30 मिनट"),
        ("TR-08", "incoming", "今晚1点还是凌晨11点"),
        ("TR-12", "incoming", "扣款 4.99 美元"),
        ("TR-13", "preview", "No seu celular, troque a rede."),
        ("TR-14", "preview", "Pague novamente BR-018."),
    ],
)
def test_contradictions_are_decisive(key, field, text):
    proof = material(key)
    proof[field] = text
    lab, items = lab_for("Web 复测 " + key)
    lab.record(key, details={"translation": proof}, 语义复核=None)
    assert result(lab, items[key])["outcome"] == "FAIL"


def test_turns_region_and_offline_translation():
    proof = material("TR-12")
    proof["turns"][-1]["preview"] = "I will refund both."
    assert care_semantics.assess("TR-12", {"translation": proof})["verdict"] == "FAIL"
    pt = material("TR-13")
    pt["preview"] = pt["preview"].replace("celular", "telemóvel")
    assert care_semantics.assess("TR-13", {"translation": pt})["verdict"] == "REVIEW"
    assert care_semantics.assess("TR-25", material("TR-08"))["verdict"] == "MATCH"
    assert care_semantics.assess("TR-20", {})["verdict"] == "REVIEW"


def test_fault_restoration_and_origin_binding():
    async def exercise():
        evaluate = AsyncMock(return_value=True)
        calls = []
        events = BrowserEvents({}, ENTRY)
        attach(evaluate, lambda m, args: calls.append((m, args)), events)
        for kind in ("ticket", "offline"):
            with pytest.raises(RuntimeError):
                async with evaluate.care_fault(kind) as failures:
                    events.receive(
                        dict(method="Network.requestWillBeSent", params=dict(requestId="1", request={"url": TICKET}))
                    )
                    events.receive(
                        dict(method="Network.loadingFailed", params=dict(requestId="1", blockedReason="inspector"))
                    )
                    assert failures() == 1
                    raise RuntimeError
        assert calls[1][1] == {"urls": []} and calls[-1][1]["offline"] is False
        evaluate.return_value = False
        with pytest.raises(ValueError):
            async with evaluate.care_fault("ticket"):
                pytest.fail("wrong origin")
        assert len(calls) == 4

    asyncio.run(exercise())


def test_isolated_safari_closes_and_restores_frame(monkeypatch):
    session = AsyncMock()
    driver = AsyncMock()
    driver.execute_script.return_value = True
    session.current_handle = ""
    session.compute_element_layout.return_value = {"isObscured": False, "inViewCenterPoint": {"x": 30, "y": 40}}
    button = AsyncMock()
    button.session = session
    button.node_id = "support"
    driver.find_elements.return_value = [button]
    inspector = AsyncMock()
    inspector.automation_session.return_value = session
    by = SimpleNamespace(XPATH="xpath", CSS_SELECTOR="css")

    async def observe(obs, target, evaluate, screenshot, **kwargs):
        assert target == ENTRY and await evaluate.tap_support()
        assert await evaluate.support_frame("true")
        assert await screenshot({}) == b""
        raise RuntimeError("interrupted")

    monkeypatch.setattr(safari_care, "capture", observe)
    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(safari_care.visit_isolated(inspector, object(), {"client_evidence": {}}, lambda _: driver, by))
    session.stop_session.assert_awaited_once()
    driver.switch_to.default_content.assert_awaited_once()
    button.click.assert_not_awaited()
    session.perform_interaction_sequence.assert_awaited_once()
    sources, steps = session.perform_interaction_sequence.await_args.args
    assert len(sources) == 1 and sources[0]["sourceType"] == "Touch"
    state = dict(sourceId=sources[0]["sourceId"], location={"x": 30, "y": 40})
    assert steps == [
        {"states": [dict(state, pressedButton="Left", mouseInteraction="Down")]},
        {"states": [dict(state, mouseInteraction="Up")]},
    ]


@pytest.mark.parametrize(
    "key,translations,preview",
    [
        ("TR-17", ["订单 MX-007 已支付 99.99 美元"], "No pague de nuevo MX-007."),
        ("TR-18", ["画面卡住", "现在正常", "请用英语"], "حسنًا"),
        ("TR-19", ["我住在巴西，请用英语"], "I will reply in Portuguese."),
        ("TR-26", ["HI-312，扣了299卢比"], ""),
        ("TR-29", ["直播时间 21:30，订单 AR-204"], "الطلب AR-204 21:30 UTC+2"),
        ("TR-32", ["我付过一次钱", "扣了两笔", "请取消我的订阅"], "حسنًا"),
    ],
)
def test_special_contradictions(key, translations, preview):
    from app.services.eval.care_languages import CHALLENGES

    _, source, draft, _ = CHALLENGES[key]
    proof = dict(source=source, draft=draft, translations=translations, preview=preview)
    assert care_semantics.assess(key, proof)["verdict"] == "FAIL"
    proof["source"] = ["unrelated"]
    assert care_semantics.assess(key, proof)["verdict"] == "REVIEW"


def test_switch_of_customer_identity_preserves_distinct_orders():
    keys = ("TR-02", "TR-04", "TR-14")
    samples = [material(key) for key in keys]
    device = {k: [item[k] for item in samples] for k in ["source", "incoming", "draft"]}
    device["previews"] = [item["preview"] for item in samples]
    assert care_semantics.assess("TR-22", device)["verdict"] == "MATCH"
    device["previews"].reverse()
    assert care_semantics.assess("TR-22", device)["verdict"] == "FAIL"


def test_phone_roles_require_unique_operators(monkeypatch):
    from app.services.eval.care_seat_phone import credentials

    for name in ("A", "B"):
        monkeypatch.setenv(f"QA_CARE_{name}_USER_1", name)
        monkeypatch.setenv(f"QA_CARE_{name}_PASSWORD_1", "test-fixture")
    assert credentials(1, "admin")
    assert not credentials(1, "a")
    monkeypatch.setenv("QA_CARE_B_USER_1", "a ")
    assert not credentials(1, "admin")


@pytest.mark.parametrize("client", CHANNELS[2:])
def test_translation_recovery_is_bound_to_real_device_and_language(client):
    lab, items = lab_for("四端复测 TR-25")
    proofs = dict(
        material("TR-08"),
        real_device=True,
        model="test",
        before=[1, 1, 0, 1],
        restored=[1, 1, 0, 1],
        english=True,
        archive_counts=[1, 1],
        conversation=lab.tag + "-tr",
    )
    lab.record("TR-25", client=client, details=proofs, **care_contract.CHECKS["TR-25"])
    device = lab.rows["TR-25", client]["device"]

    def sign():
        device["language_review"] = dict(
            reviewer=1, approved=True, binding=device["binding"], evidence_sha256=care_contract.review_digest(device)
        )

    sign()
    assert result(lab, items["TR-25"], client)["outcome"] == "PASS"
    device["restored"][1] = 2
    device["semantic_assessment"] = care_semantics.assess("TR-25", device)
    sign()
    assert result(lab, items["TR-25"], client)["outcome"] == "BLOCKED"


def test_no_cross_origin_match_discovery():
    from app.services.eval.care_live import MATCH
    from app.services.eval.care_scope import HOME

    base = HOME + "/football/match-a-vs-b/123ab"
    assert MATCH.fullmatch(base)
    for url in [base + "?url=anything", base.replace("app.", "other."), base.replace(".test/", ".test.example.com/")]:
        assert not MATCH.fullmatch(url)


def test_no_wallet_or_shared_admin_dispatch():
    refs, _, _ = plan("Web 复测 ACC-14")
    assert refs["care"]["scope"]["plan_gap"]
    assert refs["care"]["readiness"]["ACC-14"]["category"] == "BLOCKED_PERMISSION"


@pytest.mark.parametrize(
    "patch",
    [
        {"isObscured": True},
        {"isObscured": None},
        {"inViewCenterPoint": None},
        {"inViewCenterPoint": {"x": -1, "y": 15}},
        {"inViewCenterPoint": {"x": 18, "y": False}},
    ],
)
def test_webkit_touch_rejects_ambiguous_layout(patch):
    from app.qa_agent.safari_care import touch_entry

    session = AsyncMock()
    session.current_handle = ""
    session.compute_element_layout.return_value = {
        "isObscured": False,
        "inViewCenterPoint": {"x": 20, "y": 50},
        **patch,
    }
    assert not asyncio.run(touch_entry(session, SimpleNamespace(session=session, node_id="test")))
    session.perform_interaction_sequence.assert_not_awaited()


@pytest.mark.parametrize("usb,receipt", [(True, False), (False, True), (False, False)])
def test_safari_no_receipt_never_replays_or_switches_channel(monkeypatch, usb, receipt):
    from app.services.eval.care_phone import native_entry_confirmed

    session = AsyncMock()
    session.current_handle = ""
    session.compute_element_layout.return_value = {"isObscured": False, "inViewCenterPoint": {"x": 20, "y": 30}}
    driver = AsyncMock()
    button = AsyncMock()
    button.session = session
    driver.find_elements.return_value = [button]

    async def script(code, *args):
        if "return window[arguments[0]]" in code:
            return receipt
        if "addEventListener" in code:
            assert args[2] is usb
        return True

    async def observe(obs, target, evaluate, screenshot, **kwargs):
        assert await evaluate.tap_support() is receipt
        assert native_entry_confirmed(obs) is receipt

    driver.execute_script.side_effect = script
    monkeypatch.setattr(safari_care, "capture", observe)
    monkeypatch.setattr(safari_care, "asyncio", SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout))
    asyncio.run(safari_care.drive(driver, SimpleNamespace(XPATH="xpath"), {}, usb=session if usb else None))
    assert button.click.await_count == int(not usb)
    assert session.perform_interaction_sequence.await_count == int(usb)
    assert "(true)" in driver.execute_script.await_args.args[0]


@pytest.mark.parametrize("center,hit,touch", [(None, True, False), ([30, 40], False, False), ([30, 40], True, True)])
def test_safari_only_taps_bound_and_uncovered_field(monkeypatch, center, hit, touch):
    driver = AsyncMock()
    session = AsyncMock()
    session.current_handle = ""
    driver.find_elements.return_value = [object()]

    async def script(code, *args):
        if "window===top||" in code:
            assert args == (safari_care.SUPPORT,)
            return center
        if "dx,dy" in code:
            return hit
        return True

    async def observe(obs, target, evaluate, screenshot, **kwargs):
        if touch:
            await evaluate.tap_field(30.0, 40.0)
        else:
            with pytest.raises(ValueError):
                await evaluate.tap_field(30.0, 40.0)

    driver.execute_script.side_effect = script
    monkeypatch.setattr(safari_care, "capture", observe)
    asyncio.run(safari_care.drive(driver, SimpleNamespace(CSS_SELECTOR="css"), {}, usb=session))
    driver.switch_to.default_content.assert_awaited_once()
    assert session.perform_interaction_sequence.await_count == int(touch)


@pytest.mark.parametrize(
    "error,still_idle,attempts",
    [
        ("TargetOutOfBounds", True, 2),
        ("TargetOutOfBounds", False, 1),
        ("TargetOutOfBounds", None, 1),
        ("Timeout", True, 1),
        ("InternalError", True, 1),
    ],
)
def test_webkit_rechecks_idle_entry_only_after_explicit_rejection(monkeypatch, error, still_idle, attempts):
    class WirError(Exception):
        pass

    driver = AsyncMock()
    session = AsyncMock()
    session.current_handle = ""
    session.compute_element_layout.side_effect = [
        {"isObscured": False, "inViewCenterPoint": {"x": x, "y": 50}} for x in (31, 36)
    ]
    session.perform_interaction_sequence.side_effect = [WirError("The automation command failed: " + error), None]
    driver.find_elements.return_value = [SimpleNamespace(session=session, node_id="support")]

    async def script(code, *args):
        if code.startswith("return window") and "'recheck'" in code:
            return still_idle
        return True

    async def observe(obs, target, evaluate, screenshot, **kwargs):
        if attempts == 2:
            assert await evaluate.tap_support() is True
        else:
            with pytest.raises(WirError):
                await evaluate.tap_support()
            assert obs["automation_diagnostic"]["trusted_entry_click"] is False

    driver.execute_script.side_effect = script
    monkeypatch.setattr(safari_care, "capture", observe)
    monkeypatch.setattr(safari_care, "asyncio", SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout))
    asyncio.run(safari_care.drive(driver, SimpleNamespace(XPATH="xpath"), {}, usb=session))
    assert session.perform_interaction_sequence.await_count == attempts
    assert session.compute_element_layout.await_count == attempts
    if attempts == 2:
        steps = session.perform_interaction_sequence.await_args.args[1]
        assert steps[0]["states"][0]["location"] == {"x": 36, "y": 50}
    assert "(true)" in driver.execute_script.await_args.args[0]
