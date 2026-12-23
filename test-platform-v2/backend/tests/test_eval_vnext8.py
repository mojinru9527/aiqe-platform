"""The 200 inherited fixtures and these 100 independent scenarios run together in CI."""

import json
from types import SimpleNamespace
from pathlib import Path

import pytest
from app.services.eval import care, care_contract as oracle, care_review, care_events, care_scope
from app.services.eval.evidence import check
from app.services.eval.news_evidence import digest
from app.services.eval.planning import CHANNELS

ROOT = Path(__file__).parent / "fixtures"
FIXED = json.loads((ROOT / "vnext8.json").read_text("utf8"))
CASES = json.loads((ROOT / "vnext8_cases.json").read_text("utf8"))
WEB = care.WEB


def plan(text):
    refs = {"requested_clients": list(CHANNELS)}
    _, items, questions = care.plan("demo-webapp", "Test5 客服，" + text, list(CHANNELS), refs)
    return refs["care"], {x["source_trace"]["care_id"]: x for x in items}, questions


def receipt(key, details, client=WEB):
    device = {"binding": oracle.binding(key, client, "unit", "batch"), "timeline": ["unit"], "run": "unit", **details}
    assertions = [check(k, None if k == "语义复核" else True, True) for k in oracle.CHECKS[key]]
    return care.result(client, assertions, device)


def sample():
    es = SimpleNamespace(id=7, approved_by=2, created_by=1, status="completed", eval_set_hash="batch")
    key = "TR-01"
    lang, _, word, incoming, draft, out, _ = oracle.TRANSLATION["pairs"][key]
    proof = dict(
        language=lang,
        member=False,
        source=word,
        incoming=incoming,
        draft=draft,
        preview=out,
        targets=["英语"],
        delivered=1,
        reloaded=1,
        received=[word, out],
        restored=[word, out],
    )
    row = receipt(key, {"translation": proof})
    row["gap"] = "NEEDS_REVIEW"
    item = SimpleNamespace(
        latest_run_id=None,
        oracle_json="{}",
        eval_set_id=7,
        execution_mode="care_evidence",
        item_code="EV-006",
        review_action="accepted",
        execution_outcome="BLOCKED",
        target_clients_json=json.dumps([WEB]),
        executable_spec_json=json.dumps({"case": key, "care": "dependency"}),
    )
    return es, item, row


def seal(item, row):
    row["proof"] = digest(["batch", item.item_code, row])
    item.execution_summary_json = json.dumps(dict(verified_hash="batch", records=[row]))
    return row["proof"]


def adjudicate(scenario):
    from app.services.eval.eval_service import _sync_records

    es, item, row = sample()
    if scenario == "missing":
        row["assertions"].pop(0)
    if scenario == "failure":
        row["outcome"] = "FAIL"
    if scenario == "other_batch":
        es.eval_set_hash = "new"
    if scenario == "waived":
        item.execution_outcome = "WAIVED_FAIL"
    proof = seal(item, row)
    if scenario == "altered":
        item.execution_summary_json = item.execution_summary_json.replace("unit", "other")

    def run(proof, decision):
        care_review.apply(
            es,
            item,
            {"author": 1, "dispatcher": 2}.get(scenario, 3),
            "api" if scenario == "wrong_client" else WEB,
            "bad" if scenario == "stale" else proof,
            decision,
            "核对两次刷新与否定语义",
        )

    if scenario not in ("accept", "reject", "revoke"):
        with pytest.raises((PermissionError, ValueError)):
            run(proof, "approve")
        return
    run(proof, "reject" if scenario == "reject" else "approve")
    current = _sync_records(item, {})[0]
    assert current["outcome"] == ("FAIL" if scenario == "reject" else "PASS")
    assert current["proof"] != proof
    with pytest.raises(ValueError):
        run(proof, "approve")
    if scenario == "revoke":
        run(current["proof"], "revoke")
        revoked = _sync_records(item, {})[0]
        assert revoked["outcome"] == "BLOCKED" and len(revoked["review_history"]) == 2


@pytest.mark.parametrize("case", FIXED, ids=["-".join(x[:2]) for x in FIXED])
def test_fixed(case):
    group, key, *args = case
    if group in {"receipt", "counterexample"}:
        events, attrs = args
        client = CHANNELS[2] if key == "MC-11" else WEB
        row = receipt(key, dict(**attrs, model="fixture", real_device=client != WEB), client)
        device = row["device"]
        device.update(observations=events, observation_binding=care_events.digest([device["binding"], events]))
        assert oracle.complete(row, key, client, "dependency", "batch") is (group == "receipt")
        assert not oracle.complete(row, key, client, "dependency", "other")
        device["observations"] = {}
        assert not oracle.complete(row, key, client, "dependency", "batch")
    elif group == "review":
        adjudicate(key)
    elif group == "scope":
        text, want = args
        info, items, _ = plan(text)
        scope = info["scope"]
        if want == "denied":
            assert not scope["smoke"]
        elif want == "full":
            assert info["full"] and scope["focus"] and {"MC-10", "SEAT-03", "TR-32", "AUTH-01"} <= items.keys()
        elif want == "mobile":
            assert items["MC-11"]["target_clients"] == list(CHANNELS[2:])
        elif want == "ios":
            assert items["TR-25"]["target_clients"] == [CHANNELS[3]]
        else:
            assert scope["explicit"] == [want] and not info["full"] and want in items
    else:
        assert group == "blind"
        info, items, questions = plan("复测" + args[0])
        assert not info["scope"]["smoke"] and questions
        assert any(i["executable_spec"]["care"] == "review" for i in items.values())


def test_suite_size():
    assert len(json.loads((ROOT / "vnext7.json").read_text("utf8"))) == 200
    assert len(set(tuple(x[:2]) for x in FIXED)) == len(FIXED) == 100
    assert {k for g, k, *_ in FIXED if g == "receipt"} == set(care_events.P0)
    assert len(CASES) == 85


@pytest.mark.parametrize("key", CASES)
def test_comparator(key):
    for phrase in [key, CASES[key], json.loads((ROOT / "vnext8_phrases.json").read_text("utf8"))[key]]:
        info, items, _ = plan("复测 " + phrase + "，Web。")
        assert key in items and info["scope"]["explicit"] == [key]
        assert not info["full"] and items[key]["target_clients"] == [WEB]
        assert (
            care.record(
                {"desktop": {}}, SimpleNamespace(executable_spec_json=json.dumps(items[key]["executable_spec"])), WEB
            )["outcome"]
            == "BLOCKED"
        )
        assert not care_scope.resolve("只规划，复测 " + phrase, list(CHANNELS))["smoke"]


@pytest.mark.parametrize("number", [9, 17, 18, 19, 21, 22, 23, 24, 25, 26, 27, 28, 29, 31, 32])
def test_no_automatic_language_pass(number):
    key = f"TR-{number:02}"
    info, items, _ = plan("复测 " + key + "，Web。")
    assert key in info["journey"] and key in items
    row = receipt(key, {})
    for a in row["assertions"]:
        a.update(actual=True, status="PASS")
    assert not oracle.complete(row, key, WEB, "dependency", "batch")


@pytest.mark.parametrize("key", ["TR-02", "TR-06", "TR-12", "TR-14"])
def test_price_and_currency_required(key):
    from app.services.eval.care_translate import semantic_conflicts

    assert "金额改变或缺失" in semantic_conflicts(key, "已付款", "ok")
    assert "币种改变或缺失" in semantic_conflicts(key, "已付款", "ok")


def test_language_context():
    from app.services.eval.care_translate import semantic_conflicts

    assert semantic_conflicts("TR-09", "游戏暂停了", "ok")
    assert not semantic_conflicts("TR-09", "足球比赛暂停了", "ok")


def test_language_review_api_locks_and_rescores(client, auth_headers, db_session):
    from app.models.eval_set import EvalSet, EvalItem

    es = EvalSet(
        project_id=1,
        title="双语复核",
        created_by=96,
        approved_by=97,
        status="completed",
        eval_set_hash="batch",
        quality_score=95,
    )
    db_session.add(es)
    db_session.flush()
    _, sample_item, row = sample()
    sample_item.eval_set_id = es.id
    proof = seal(sample_item, row)
    item = EvalItem(
        **vars(sample_item),
        title="TR-01",
        priority="P0",
        is_hard_gate=True,
        source_trace_json=json.dumps({"care_id": "TR-01"}),
    )
    db_session.add(item)
    db_session.commit()
    url = f"/api/v1/eval-sets/{es.id}/items/{item.id}/language-review"

    def post(decision, token):
        return client.post(
            url, headers=auth_headers, json=dict(client=WEB, decision=decision, proof=token, note="核对本轮原文与语义")
        )

    result = post("approve", proof)
    assert result.status_code == 200, result.text[:240]
    current = result.json()["data"]["items"][0]
    assert current["execution_outcome"] == "PASS"
    assert post("reject", proof).status_code == 409
    current_proof = current["execution_summary"]["records"][0]["proof"]
    after = post("revoke", current_proof).json()["data"]
    assert after["items"][0]["execution_outcome"] == "BLOCKED"
    assert after["release_verdict"] != "GO"
    stored = after["items"][0]["execution_summary"]["records"][0]
    assert len(stored["review_history"]) == 2
    failed = post("reject", stored["proof"]).json()["data"]
    assert failed["release_verdict"] == "NO_GO"
    assert failed["items"][0]["execution_outcome"] == "FAIL"


def test_reconciliation_preserves_failures_and_missing_phone():
    from app.services.eval.care_reconcile import ledger

    def batch(outcome, phones=False):
        key = "MC-01"
        row = receipt(key, {})
        if outcome == "FAIL":
            row["assertions"][0] = check("匿名咨询", False, True)
            row["outcome"] = "FAIL"
        entries = [row]
        if phones:
            entries.append(care.gap(CHANNELS[2], "CAPABILITY_GAP", "phone absent"))
        for entry in entries:
            entry["proof"] = digest(["batch", "item", entry])
        return dict(
            eval_set_hash="batch",
            items=[
                dict(
                    item_code="item",
                    target_clients=[r["client"] for r in entries],
                    source_trace=dict(care_id=key),
                    executable_spec=dict(case=key, care="dependency"),
                    execution_summary=dict(verified_hash="batch", records=entries),
                )
            ],
        )

    result = ledger([("main", batch("FAIL", True)), ("retry", batch("PASS"))])["cases"]["MC-01"]
    assert result["outcome"] == "FAIL" and result["clients"][WEB]["conflict"]
    assert result["clients"][CHANNELS[2]]["outcome"] == "BLOCKED"
    bad = batch("PASS")
    bad["items"][0]["execution_summary"]["records"][0]["proof"] = "stale"
    assert ledger([("bad", bad)])["summary"] == {"BLOCKED": 1}


@pytest.mark.parametrize("order", ["first", "second", "overlap"])
@pytest.mark.parametrize("attempt", range(3))
def test_interleaved_controls_require_actual_overlap(order, attempt):
    start = attempt * 500
    a, b = {"first": (0, 25), "second": (25, 0), "overlap": (5, 8)}[order]
    event = ["overlap", start + a, start + a + 10, start + b, start + b + 10]
    assert care_events.compare(event) is (order == "overlap")


def test_temporary_template_lease(monkeypatch):
    from app.services.eval.care_templates import permitted

    actors = ["qa6aaabcdef", "qa6bbaabbcc"]
    for k, actor in zip("AB", actors, strict=True):
        monkeypatch.setenv(f"QA_CARE_{k}_USER_7", actor)
    assert not permitted(7, actors)
    monkeypatch.setenv("QA_CARE_TEMPORARY_7", "1")
    assert permitted(7, actors)
    assert not permitted(8, actors)
    assert not permitted(7, actors[::-1])
    assert not permitted(7, actors[:1] * 2)
    assert not permitted(7, ["admin", actors[1]])


def test_explicit_mix_without_unrequested_work():
    info, _, _ = plan("复测 MC-18 以及两人互转，Web。")
    assert set(info["scope"]["explicit"]) == {"SEAT-09", "MC-18"}
    assert not info["full"] and not info["scope"]["exchange"]


@pytest.mark.parametrize("key", ["SET-01", "ACC-01", "FLOW-07", "ACC-11", "SEAT-11"])
def test_unavailable_comparator_does_not_dispatch(key):
    info, _, _ = plan("复测 " + CASES[key] + "，Web。")
    assert info["scope"]["plan_gap"] and info["readiness"][key]["category"]


def test_ticket_focus_is_not_the_whole_case():
    from app.services.eval.care_coverage import TICKETS, ticket_evidence

    assert len(TICKETS) == 11 and len(set().union(*[set(c) for c in TICKETS.values()])) == 22
    key = "TR-23"
    row = receipt(key, {})
    for a in row["assertions"]:
        if a["check"] == "访客交接提示":
            a.update(check(a["check"], False, True))
    row["outcome"] = "FAIL"
    row["proof"] = digest(["batch", "code", row])
    detail = dict(
        eval_set_hash="batch",
        items=[
            dict(
                item_code="code",
                target_clients=[WEB],
                executable_spec=dict(case=key, care="dependency"),
                source_trace=dict(care_id=key),
                execution_summary=dict(verified_hash="batch", records=[row]),
            )
        ],
    )
    result = {r["ticket"]: r["condition"] for r in ticket_evidence(detail)}
    assert result == {"D11": "PASS", "D13": "FAIL"}
    row["proof"] = "stale"
    assert {r["condition"] for r in ticket_evidence(detail)} == {"BLOCKED"}


@pytest.mark.parametrize("mutation", ["draft", "source", "incoming", "target", "preview", "received", "delivered"])
def test_continuation_requires_exact_per_turn_proof(mutation):
    key = "TR-12"
    code, _, word, zh, draft, reply, _ = oracle.TRANSLATION["pairs"][key]
    turns = [
        dict(source=a, incoming=b, draft=c, preview=d, received=[a, d], target="英语", delivered=1)
        for a, b, c, d, _ in oracle.TRANSLATION["followups"][key]
    ]
    proof = dict(
        language=code,
        member=True,
        source=word,
        incoming=zh,
        draft=draft,
        preview=reply,
        delivered=1,
        reloaded=1,
        received=[word, reply],
        restored=[word, reply],
        targets=["西班牙语"],
        turns=turns,
    )
    row = receipt(key, dict(translation=proof))
    for assertion in row["assertions"]:
        assertion.update(status="PASS", actual=True)
    device = row["device"]

    def validated():
        device["language_review"] = dict(
            reviewer=7, approved=True, binding=device["binding"], evidence_sha256=oracle.review_digest(device)
        )
        return oracle.complete(row, key, WEB, "dependency", "batch")

    assert validated()
    turns[-1].pop(mutation)
    assert not validated()


def test_arabic_visual_order_checks_both_widths_and_embedded_markers():
    from app.services.eval.care_languages import reading_order

    runs = {"rtl": [205, 182], "AR-204": list(range(6)), "21:30": list(range(5)), "UTC+3": list(range(5))}
    layout = [[w, True, True, runs.copy()] for w in (390, 1280)]
    assert reading_order(layout) is True
    assert reading_order(layout[:1]) is None
    layout[1][3]["UTC+3"] = [1, 2, 3, 5, 4]
    assert reading_order(layout) is False
    layout[1][3].pop("UTC+3")
    assert reading_order(layout) is None
    layout[0][3]["rtl"] = [120, 155]
    assert reading_order(layout) is False


def test_abandon_draft_runs_on_answers_only(monkeypatch):
    import asyncio
    from app.services.eval import care_admin, care_inspect

    calls = []

    async def inspect(lab):
        return None

    async def probe(lab, path, fn):
        calls.append((path, fn.__name__))

    async def attempt(keys, action):
        await action()

    monkeypatch.setattr(care_admin, "probe", probe)
    monkeypatch.setattr(care_inspect, "inspect", inspect)
    asyncio.run(care_admin.forms(SimpleNamespace(spec={"journey": ["SET-14"]}, attempt=attempt)))
    assert calls == [("answers", "abandon")]


@pytest.mark.parametrize("bound", [False, True])
def test_member_handoff_requires_observed_marker_not_anonymous_prefix(monkeypatch, bound):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from app.services.eval import care_cross, care_journey

    ctx = SimpleNamespace(close=AsyncMock())
    action = SimpleNamespace(is_visible=AsyncMock(return_value=True), click=AsyncMock())
    f = MagicMock()
    f.get_by_role.return_value.first = action
    tag = "QA-unit-parallel"
    lab = SimpleNamespace(
        tag="QA-unit", opened={}, pick=AsyncMock(), take=AsyncMock(), finish_guests=AsyncMock(), missing=MagicMock()
    )
    monkeypatch.setattr(care_cross, "peer", AsyncMock(return_value=(ctx, f)))
    monkeypatch.setattr(care_cross, "field", lambda pane: SimpleNamespace(input_value=AsyncMock(return_value="")))
    monkeypatch.setattr(care_cross, "send", AsyncMock())
    monkeypatch.setattr(care_cross, "settled", AsyncMock(return_value=[tag] if bound else []))
    monkeypatch.setattr(care_cross, "identity", AsyncMock(return_value={"logged": True}))
    monkeypatch.setattr(care_cross, "parallel", AsyncMock())
    monkeypatch.setattr(care_journey, "prefix", AsyncMock(side_effect=AssertionError))
    if bound:
        asyncio.run(care_cross.simultaneous(lab, {}))
        lab.pick.assert_awaited_once_with(tag)
        lab.take.assert_awaited_once_with(tag)
        care_cross.parallel.assert_awaited_once()
        lab.finish_guests.assert_awaited_once()
    else:
        with pytest.raises(ValueError, match="marker"):
            asyncio.run(care_cross.simultaneous(lab, {}))
        action.click.assert_not_awaited()
        lab.take.assert_not_awaited()
    ctx.close.assert_awaited_once()


@pytest.mark.parametrize("key", ["TPL-01", "TPL-02", "TPL-03"])
def test_template_control_missing_quarantines_apparent_failure(key):
    from app.services.eval.care_coverage import verify

    row = dict(client=WEB, outcome="FAIL", assertions=[check("condition", False, True)], device={})
    item = dict(
        item_code="item",
        target_clients=[WEB],
        source_trace=dict(care_id=key),
        executable_spec=dict(case=key, care="journey"),
        execution_summary=dict(verified_hash="batch", records=[row]),
    )
    row["proof"] = digest(["batch", "item", row])
    assert verify(item, "batch") == ("BLOCKED", "INCOMPLETE")
    row.pop("proof")
    row["device"]["template_menu_ready" if key == "TPL-03" else "template_distinct"] = True
    row["proof"] = digest(["batch", "item", row])
    assert verify(item, "batch")[0] == "FAIL"
