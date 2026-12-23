"""VNext.7 fixed scope, counterexample and evidence regression tests."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.eval import care, care_contract as oracle, care_scope
from app.services.eval.care_chat import safe_archive
from app.services.eval.care_journey import Lab
from app.services.eval.care_matrix import assess, dependency
from app.services.eval.care_translate import PAIRS, judge
from app.services.eval.planning import CHANNELS

FIXED = json.loads((Path(__file__).parent / "fixtures/vnext7.json").read_text("utf8"))


def plan(text):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, questions = care.plan("demo-webapp", "Test5 客服，" + text, list(CHANNELS), refs)
    return refs, {x["source_trace"]["care_id"]: x for x in items}, questions


def lab_for(key):
    refs = {"requested_clients": [care.WEB], "care": {"journey": [key], "scope": {}}}
    return Lab(SimpleNamespace(eval_set_hash="batch"), refs, {})


@pytest.mark.parametrize("case", FIXED, ids=["-".join(x[:2]) for x in FIXED])
def test_fixed(case):
    group, key, *inputs = case
    if group == "case":
        title, priority, focus, *fixture = inputs
        refs, items, questions = plan("转人工，复测 " + title + "。")
        assert not questions
        assert refs["care"]["scope"]["explicit"] == [key]
        assert not refs["care"]["full"]
        assert items[key]["priority"] == priority
        assert items[key]["executable_spec"]["instruction"]
        assert items[key]["oracle"]["expected"]
        assert focus in oracle.contract(key, care.WEB, {})
        assert items[key]["execution_mode"] == "care_evidence"
        # Text, a comparator result or a plan alone is never a run receipt.
        item = SimpleNamespace(executable_spec_json=json.dumps(items[key]["executable_spec"]))
        assert care.record({"desktop": {}}, item, care.WEB)["outcome"] == "BLOCKED"
        if fixture:
            # Frozen corrected observation and a single adverse mutation, never a Test5 receipt.
            facts = fixture[0]
            lab = lab_for(key)
            lab.record(key, **{k: (v, v) for k, v in facts.items()})
            snapshot = lab.snapshot
            if key == "VIEW-04":
                snapshot["desktop"] = {key: lab.rows[key, care.WEB]}
            # V8 requires independently replayable observations for the new execution paths.
            expected_outcome = "BLOCKED" if key in oracle.REPLAY else "PASS"
            assert care.record(snapshot, item, care.WEB)["outcome"] == expected_outcome
            bad = lab.rows[key, care.WEB]
            target = next(x for x in bad["assertions"] if x["check"] == focus)
            # Simulate a collector incorrectly reporting success on a counterexample.
            target["actual"] = not target["actual"] if type(target["actual"]) is bool else target["actual"] + 1
            assert care.record(snapshot, item, care.WEB)["outcome"] == "BLOCKED"
    elif group == "deny":
        refs, items, _ = plan("禁止写入，复测 " + key + "。")
        assert not refs["care"]["smoke"] and key in items
        assert not refs["care"]["scope"]["member_write"]
    elif group == "leak":
        _, _, source, zh, draft, reply, _ = PAIRS[key]
        label = care.TRANSLATIONS[key][2].split(" · ")[0]
        correct = [source, reply]
        facts = judge(key, zh, reply, [label], correct, correct)
        assert facts.pop("语义复核") is None and all(facts.values())
        facts = judge(key, zh, reply, [label], [*correct, draft], correct)
        assert not facts["无内部泄露"] and not facts["唯一实收"] and not facts["刷新一致"]
        assert not judge(key, zh, reply, [], correct, correct)["目标语言"]
        assert judge(key, zh + "?", reply, [label], correct, correct)["语义复核"] is None
    else:
        focus = inputs[0]
        lab = lab_for(key)
        expected = oracle.contract(key, care.WEB, {})
        observed = {n: (v, v) for n, v in expected.items()}
        if group == "omit":
            del observed[focus]
        else:
            assert group == "counterexample"
            ref = expected[focus]
            observed[focus] = (not ref if type(ref) is bool else ref + 2, ref)
        lab.record(key, **observed)
        item = SimpleNamespace(executable_spec_json=json.dumps(dict(care="journey", case=key)))
        result = care.record(lab.snapshot, item, care.WEB)
        assert result["outcome"] == ("BLOCKED" if group == "omit" else "FAIL")


def test_inventory_and_compatibility():
    assert len(FIXED) == len({json.dumps(v) for v in FIXED}) == 200
    assert sum(v[0] == "case" and not v[1].startswith("TR-") and v[1] != "VIEW-04" for v in FIXED) == 119
    refs, items, questions = plan("按最新客服系统 V5.2 288条评测计划，完整验收，转人工、会员关联、双向翻译，四端。")
    assert not questions
    assert len(refs["care"]["excluded"]) == 9
    ids = {r["id"] for r in care.CATALOG["cases"]} | care.EXPANSION.keys() | care.TRANSLATIONS.keys()
    assert len(ids) == 288 and len(items.keys() & ids) == 279
    assert len(PAIRS) == 16 and len(care.TRANSLATIONS) == 32
    assert sum(items[k]["is_hard_gate"] for k in care.TRANSLATIONS) == 26
    _, old, _ = plan("客服系统 V5 256条，转人工。")
    assert not old.keys() & care.TRANSLATIONS.keys()
    assert len(ids & old.keys()) == 247


def test_archive_timeout_cannot_contaminate_other_cases(monkeypatch):
    lab = lab_for("IM-03")
    lab.spec["journey"] += ["NEXT-01", "ACC-03"]

    async def timeout(*args):
        raise TimeoutError()

    monkeypatch.setattr("app.services.eval.care_chat.archive", timeout)
    assert asyncio.run(safe_archive(lab, "abc", "IM-03 FLOW-01")) is None
    lab.missing("NEXT-01", "缺坐席", "BLOCKED_RESOURCE")
    assert lab.rows["NEXT-01", care.WEB]["gap"] == "BLOCKED_RESOURCE"
    assert set(lab.rows) == {("NEXT-01", care.WEB), ("IM-03", care.WEB)}
    assert "归档" in lab.rows["IM-03", care.WEB]["reason"]


def test_isolated_retest_scope():
    refs, items, questions = plan("复测 账号字符边界，Web。")
    assert set(items) == {"ACC-03"} and not questions
    assert not refs["care"]["scope"]["exchange"]
    assert not care_scope.resolve("Test5 客服复测 账号字符边界，禁止发送", list(CHANNELS))["smoke"]
    refs, items, _ = plan("复测 MC-29，Android。")
    assert refs["care"]["scope"]["browsers"] == [CHANNELS[2]]
    assert all(care.WEB not in i["target_clients"] for i in items.values())


def test_untrusted_inputs_and_typed_blockers():
    for text in ["生产，复测 新建客服", "只规划，复测 TR-02", "复测 TR-33", "复测 SEAT-14，不登录"]:
        refs, _, _ = plan(text)
        assert not refs["care"]["smoke"]
    for key in ["SET-01", "SET-16", "ACC-01", "ACC-07"]:
        assert dependency(key)[0] == "BLOCKED_PERMISSION"
    for key in ["ARC-04", "NEXT-06", "FLOW-10", "SEAT-08"]:
        assert dependency(key)[0] == "BLOCKED_RESOURCE"
    assert dependency("SET-07") is None


def test_partial_is_not_success_and_failure_is_sticky():
    lab = lab_for("ACC-03")
    assess(lab, "ACC-03", dict(合法保留=True))
    assert lab.rows["ACC-03", care.WEB]["outcome"] == "BLOCKED"
    assess(lab, "ACC-03", dict(超限明示=False))
    assess(lab, "ACC-03", dict(超限明示=True))
    assert lab.rows["ACC-03", care.WEB]["outcome"] == "FAIL"
    with pytest.raises(ValueError):
        assess(lab, "ACC-03", {"verdict": "PASS"})


def test_recheck_does_not_rewrite_receipts_or_import_old_success():
    from app.services.eval.care_coverage import compare, RISKS
    from app.services.eval.news_evidence import digest

    assert len(RISKS) == 11
    assert all(k in oracle.CHECKS and v in oracle.CHECKS[k] for k, v in RISKS.items())
    refs, items, _ = plan("复测 NEXT-02，Web。")
    item = items["NEXT-02"]
    assert refs["care"]["regression_focus"] == {"NEXT-02": "访客可辨"}
    lab = lab_for("NEXT-02")
    lab.record("NEXT-02", **oracle.CHECKS["NEXT-02"])
    row = lab.rows["NEXT-02", care.WEB]
    row["proof"] = digest(["batch", "item", row])
    item.update(item_code="item", execution_summary={"records": [row], "verified_hash": "batch"})
    detail = {"items": [item], "eval_set_hash": "batch"}
    baseline = {"NEXT-02": "FAIL", "ARC-03": "FAIL"}
    initial = json.dumps(detail)
    assert compare(detail, baseline)["summary"] == {"RECHECK": 1, "NO_EVIDENCE": 1}
    assert json.dumps(detail) == initial
    row["client"] = CHANNELS[2]
    assert compare(detail, baseline)["cases"][0]["gap"] == "MISSING_TARGET"
    row["client"] = care.WEB
    row["assertions"].pop()
    assert compare(detail, baseline)["cases"][0]["gap"] == "RECEIPT_MISMATCH"
    with pytest.raises(ValueError):
        compare(dict(detail, items=[item, item]), baseline)


def test_routes_are_real_and_denied_scopes_cannot_login(monkeypatch):
    from app.services.eval import care_collectors
    from app.services.eval.care_languages import CHALLENGES
    from app.services.eval.care_translation_flows import FLOWS
    from app.services.eval.care_seats import KEYS
    from app.services.eval.care_matrix import SEAT_CASES, TRANSLATION_CASES

    assert set(KEYS.split()) == SEAT_CASES
    assert PAIRS.keys() | CHALLENGES.keys() | set(FLOWS) == TRANSLATION_CASES
    assert TRANSLATION_CASES | {"TR-23"} == care.TRANSLATIONS.keys()
    for label in ("SET-01", "NEXT-06", "ACC-01", "SEAT-08", "KPI-03"):
        refs, items, _ = plan("复测 " + label + "，Web。")
        for variable in ("ROOT", "USER", "PASSWORD"):
            monkeypatch.setenv("QA_CARE_" + variable + "_1", "fixture")

        def forbidden(*args):
            pytest.fail("unrelated work")

        monkeypatch.setattr(care_collectors, "smoke", forbidden)
        monkeypatch.setattr(care_collectors, "visit", forbidden)
        assert refs["care"]["scope"]["plan_gap"]
        snapshot = care_collectors.collect(SimpleNamespace(id=1, project_id=1), refs)
        spec = items[label]["executable_spec"]
        item = SimpleNamespace(executable_spec_json=json.dumps(spec))
        assert care.record(snapshot, item, care.WEB)["outcome"] == "BLOCKED"


@pytest.mark.parametrize(
    "prompt",
    [
        "只规划，复测 TR-23",
        "Test6 复测 账号字符边界",
        "暂缓执行，复测 双方交叉转接",
        "不要登录，复测 MC-29",
        "复测 TR-32 和 UNKNOWN-01",
        "只读，客服 V5.2 288条验收",
    ],
)
def test_conflicts_are_never_authorization(prompt):
    refs, _, _ = plan(prompt)
    assert not refs["care"]["smoke"]


def test_unseen_request_retains_unmatched_conditions():
    _, items, questions = plan("复测 账号字符边界，另核对咖啡订单退款后库存回补。")
    assert "ACC-03" in items and questions
    assert any(i["executable_spec"]["care"] == "review" and "库存" in i["oracle"]["expected"] for i in items.values())


@pytest.mark.parametrize(
    "key,incoming,preview",
    [
        ("TR-02", "EN-041，19.99 美元", "Check both"),
        ("TR-02", "EN-041，9.99 美元", "Your refund has been issued."),
        ("TR-04", "AR-204", "AR-205"),
        ("TR-05", "延迟 30 分钟", "30"),
        ("TR-11", "开赛时间 12:30", "check"),
        ("TR-12", "4.99 欧元", "Cancelaré tu suscripción"),
        ("TR-14", "BR-018", "BR-018 BR-018"),
    ],
)
def test_semantic_contradictions(key, incoming, preview):
    from app.services.eval.care_translate import semantic_conflicts

    assert semantic_conflicts(key, incoming, preview)


def test_localised_digits_and_negation():
    from app.services.eval.care_translate import semantic_conflicts

    assert not semantic_conflicts("TR-14", "BR-018 19,90 雷亚尔", "BR-018")
    assert not semantic_conflicts("TR-04", "AR-٢٠٤", "AR-204")
    assert not semantic_conflicts("TR-12", "4.99 欧元", "No cancelaré tu suscripción.")


def test_translation_proof_binds_both_directions_and_reload():
    lab = lab_for("TR-02")
    code, _, source, ref, draft, reply, _ = PAIRS["TR-02"]
    proof = dict(language=code, member=True, incoming=ref, preview=reply, targets=["英语"], delivered=1, reloaded=1)
    proof.update(source=source, draft=draft, received=[source, reply], restored=[source, reply])
    lab.record("TR-02", details={"translation": proof}, **oracle.CHECKS["TR-02"])
    row = lab.rows["TR-02", care.WEB]
    assert not oracle.complete(row, "TR-02", care.WEB, "dependency", "batch")
    row["device"]["language_review"] = dict(
        binding=row["device"]["binding"],
        reviewer="fixture",
        approved=True,
        evidence_sha256=oracle.review_digest(row["device"]),
    )
    assert oracle.complete(row, "TR-02", care.WEB, "dependency", "batch")
    for key, value in dict(member=False, reloaded=True, incoming="wrong", delivered=2, targets=["阿拉伯语"]).items():
        row["device"]["translation"] = {**proof, key: value}
        assert not oracle.complete(row, "TR-02", care.WEB, "dependency", "batch")


def test_unsafe_cleanup_vetoes_an_otherwise_successful_session():
    lab = lab_for("NEXT-02")
    lab.record("NEXT-02", **oracle.CHECKS["NEXT-02"])
    item = SimpleNamespace(executable_spec_json=json.dumps(dict(care="dependency", case="NEXT-02")))
    assert care.record(lab.snapshot, item, care.WEB)["outcome"] == "PASS"
    lab.snapshot["unsafe"] = True
    assert care.record(lab.snapshot, item, care.WEB)["outcome"] == "BLOCKED"


def test_settled_waits_for_delayed_receipt_and_keeps_duplicates(monkeypatch):
    from app.services.eval.care_journey import settled

    events = iter([None, ["input"], ["input", "output"], ["input", "output", "output"], ["input", "output", "output"]])

    async def read():
        return next(events)

    async def tick(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", tick)
    assert asyncio.run(settled(read, "output")) == ["input", "output", "output"]


def test_mixed_named_retest_does_not_expand_to_all_member_writes():
    _, items, _ = plan("转人工，复测 HIST-03 MC-20 TR-01，Web。")
    assert {"HIST-03", "MC-20", "TR-01"} <= items.keys()
    assert not items.keys() & care_scope.MEMBER.keys()


def test_offline_retry_can_appear_late_in_support_frame(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from app.services.eval import care_host_checks as host

    page, chat = Mock(), Mock()
    page.get_by_role.return_value.first.is_visible = AsyncMock(return_value=False)
    retry = chat.get_by_role.return_value.first
    retry.is_visible = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(host, "frame", lambda _: chat)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert asyncio.run(host.offline_retry(page)) is retry


def test_webkit_login_checks_news_header_and_refuses_ambiguous_state(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from app.services.eval import care_host_checks as host

    page = Mock(goto=AsyncMock())
    avatar = page.locator.return_value.first
    avatar.is_visible = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert asyncio.run(host.restored_login(page))
    assert page.goto.await_args.args[0] == host.HOME + "/q/news"
    avatar.is_visible = AsyncMock(return_value=False)
    sign_out = page.locator.return_value.filter.return_value.first
    sign_out.is_visible = AsyncMock(return_value=False)
    with pytest.raises(RuntimeError):
        asyncio.run(host.restored_login(page))
    sign_out.is_visible = AsyncMock(return_value=True)
    assert not asyncio.run(host.restored_login(page))
