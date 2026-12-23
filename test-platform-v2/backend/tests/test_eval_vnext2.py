"""VNext.2 regression corpus. Only I/O is substituted, including in positive controls."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote

import pytest

from app.services.eval import collectors, eval_generator, eval_service, evidence, mobile_h5, rules
from app.services.eval.planning import CHANNELS
from tests.eval_proof import proof

REQ = "请验证英文资讯页面默认展示足球资讯，切换篮球后只能展示篮球资讯，切回足球后恢复正确列表，所有资讯不得存在占位标题。请同时核对接口、Web、Android 和 iOS 的展示结果，并给出版本放行建议。"
FILE = Path(__file__).parent / "fixtures/eval_vnext2.json"
CASES = json.loads(FILE.read_text("utf8"))
PNG = b"\x89PNG\r\n\x1a\nfixture"
SHA = hashlib.sha256(PNG).hexdigest()


def dataset(fault):
    if fault == "rephrase":
        return "英语新闻首屏只显示足球，切到篮球，再切回足球，禁止占位标题。请核对四端。"
    if fault == "web-first":
        return "Web 和接口以及安卓、苹果四端，" + REQ
    if fault == "english":
        return REQ.replace("英文", "英语")
    return REQ + {
        "unknown-language": "同时支持多语。",
        "wrong-default": "默认篮球。",
        "extra-members": "非会员无权查看。",
        "ambiguous-site": "跨站展示。",
        "extra-publish": "必须核对发布延迟。",
    }.get(fault, "")


def fixture_data(fault):
    size = {"one-row": 1, "full-page": 15, "five-mixed": 15}.get(fault, 6)

    def make(sport, i):
        key = sport + {"unicode": "中文", "encoded": "+ +/"}.get(fault, "") + str(i)
        return dict(id=key, title=f"{sport} title {i}", nodes=["camel"], sport=sport, language="0")

    result = {}
    for phase, sport in mobile_h5.PHASES:
        result[phase] = dict(
            observed_ms=123,
            status=200,
            path=collectors.VISIBLE_LIST,
            node="camel",
            sha256="a" * 64,
            query_sport=sport,
            language="0",
            rows=[make(sport, i) for i in range(size)],
        )
    if fault == "five-mixed":
        result["aggregate"] = {"rows": result["switched"]["rows"][:5] + result["initial"]["rows"][5:]}
    return result


def browser(data, fault, client, url):
    if fault == "ios-offline" and client == CHANNELS[-1]:
        raise TimeoutError
    views = []
    for phase, sport in mobile_h5.PHASES:
        rows = data[phase]["rows"]
        views.append(
            dict(
                sport=sport,
                phase=phase,
                ids=[quote(r["id"], safe="") for r in rows],
                titles=[r["title"] for r in rows],
                placeholders=[],
                stable=True,
                observed_ms=456,
                locale="en",
                path="/q/news",
                nav_visible=True,
                pending_visible_images=0,
                missing_stylesheets=0,
                screenshot_sha256=SHA,
            )
        )
    visit = dict(
        final_url=url,
        client_evidence=dict(client_kind=client, real_device=client != CHANNELS[1]),
        http_status=200,
        network_observed=True,
        http_observed=True,
        console_observed=True,
        visible=True,
        failed_requests=[],
        console_errors=[],
        cancelled_requests=0,
        undefined_iframes=[],
        phase_screenshots={v["phase"]: PNG for v in views},
        news_views=views,
        mobile_checks=dict(
            horizontal_overflow=False,
            broken_image_count=0,
            nav_visible=True,
            missing_stylesheets=0,
            stylesheet_count=1,
            pending_visible_images=0,
        ),
    )
    initial, switched, returned = views
    if fault == "cancelled":
        visit["cancelled_requests"] = 4
    if fault == "wrong-path":
        initial["path"] = "/q/not-news"
    if fault == "wrong-tab":
        switched["sport"] = "football"
    if fault == "duplicate":
        initial["ids"][1] = initial["ids"][0]
    if fault == "reverse-order":
        switched["ids"].reverse()
    if fault == "wrong-title":
        initial["titles"][0] = "wrong"
    if fault == "wrong-locale":
        initial["locale"] = "zh"
    if (
        fault
        == {"desktop_chromium": "web-mixed", "android_real_chrome": "android-mixed", "ios_real_safari": "ios-mixed"}[
            client
        ]
    ):
        initial["ids"][0] = switched["ids"][0]
    if fault == "ios-return-order" and client == CHANNELS[3]:
        returned["ids"].reverse()
    if fault == "android-wrong-origin" and client == CHANNELS[2]:
        visit["final_url"] = "https://example.test/q/news"
    if fault == "screenshot-missing":
        del visit["phase_screenshots"]["switched"]
    if fault == "empty-titles":
        switched["titles"] = []
    if fault == "absent-phase":
        views.pop()
    if fault == "returned-wrong-tab":
        returned["sport"] = "basketball"
    if fault == "stale-list":
        returned["ids"] = switched["ids"]
    if fault == "unknown-id":
        initial["ids"][0] = "updated"
    if fault == "empty-ids":
        initial.update(ids=[], titles=[])
    if fault == "css-404":
        returned["missing_stylesheets"] = 2
    if fault == "websocket":
        visit["console_errors"] = ["websocket"]
    if fault == "failed-resource":
        visit["failed_requests"] = [{"type": "StyleSheet", "status": 404}]
    if fault == "pending-images":
        initial["pending_visible_images"] = 3
    if fault == "broken-images":
        visit["mobile_checks"]["broken_image_count"] = 2
    if fault in {"five-mixed", "aggregate-repaired"}:
        initial["ids"][:5] = switched["ids"][:5]
        initial["titles"][:5] = switched["titles"][:5]
    if fault == "placeholder-return":
        returned["titles"][0] = "this is title"
    if fault == "synthetic-200":
        visit["http_observed"] = False
    if fault == "unobserved-console":
        visit["console_observed"] = False
    return visit


def run_plan(db, monkeypatch, tmp_path, fault):
    data = fixture_data(fault)
    calls = []

    def api(pack):
        calls.append("api")
        result = deepcopy(data)
        row = result["initial"]["rows"][0]
        if fault == "api-sport":
            row["sport"] = "basketball"
        if fault == "api-node":
            row["nodes"] = ["another"]
        if fault == "api-language":
            row["language"] = "1"
        if fault == "api-placeholder":
            row["title"] = "this is title"
        if fault == "api-missing":
            return {}
        if fault == "permission":
            result["initial"] = {"status": 403}
        return result

    def visit(client, url, owner):
        calls.append(client)
        return browser(data, fault, client, url)

    monkeypatch.setattr(collectors, "api_snapshot", api)
    monkeypatch.setattr(collectors, "browser_snapshot", visit)
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))
    es = eval_generator.generate_eval_set(
        db, 1, user_id=1, requirement_text=dataset(fault), target_clients=["desktop_chromium"]
    )
    assert es.scope_profile == "standard"
    if fault == "repeat-approval":
        frozen = eval_service.approve_and_dispatch_eval_set(db, 1, es.id, user_id=1, dry_run_dispatch=True)
        assert frozen["status"] == "approved_frozen" and not calls
    first = eval_service.approve_and_dispatch_eval_set(db, 1, es.id, user_id=1)
    assert len(first["dispatched_runs"]) == 16
    assert all(set(i["target_clients"]) == set(CHANNELS) for i in first["items"][:4])
    sync = eval_service.sync_eval_set_runs(db, 1, es.id)
    repeat = eval_service.approve_and_dispatch_eval_set(db, 1, es.id, user_id=1)
    assert calls == CHANNELS and not repeat["dispatched_runs"]
    for later in (sync, repeat):
        assert later["release_verdict"] == first["release_verdict"]
        assert [i["execution_summary"] for i in first["items"]] == [i["execution_summary"] for i in later["items"]]
    return first


@pytest.mark.parametrize("case", CASES, ids=[c["fault"] for c in CASES])
def test_benchmark_50(db_session, monkeypatch, tmp_path, case):
    result = run_plan(db_session, monkeypatch, tmp_path, case["fault"])
    assert result["release_verdict"] == case["expected"], [
        (r["item_code"], r["client"], r["outcome"], r.get("reason"))
        for r in result["dispatched_runs"]
        if r["outcome"] != "PASS"
    ]
    if case["expected"] == "GO":
        assert result["release_breakdown"]["coverage"]["verified"] == 16
        assert all(r["outcome"] == "PASS" for r in result["dispatched_runs"])
    if case["fault"] == "five-mixed":
        r = result["dispatched_runs"][1]["device"]["news"][0]
        assert len(r["mixed"]) == 5 and r["aggregate_match"]
    if case["expected"] == "PENDING":
        assert result["ambiguities"] and any(i["execution_mode"] == "manual_only" for i in result["items"])


def test_fixed_corpus():
    assert len(set(c["fault"] for c in CASES)) == len(CASES) == 50
    assert sum(c["expected"] == "GO" for c in CASES) == 10
    assert len({c["group"] for c in CASES}) == 8


@pytest.mark.parametrize(
    "kind,actual,expected",
    [
        ("field_equals", 0, 0),
        ("list_contains", ["x"], "x"),
        ("list_excludes", ["x"], "y"),
        ("list_order_equals", ["x"], ["x"]),
        ("sport_isolation", "football", "football"),
        ("site_isolation", ["x"], "x"),
        ("locale_consistency", "en", "en"),
        ("readback_consistent", ["x"], ["x"]),
        ("cross_client_consistency", ["x"], ["x"]),
        ("state_transition_valid", ["closed"], ["closed"]),
        ("permission_denied", 403, None),
        ("no_placeholder_content", ["sport"], None),
    ],
)
def test_registered_rule_needs_real_observation(kind, actual, expected):
    assert rules.evaluate(kind, actual, expected)["status"] == "PASS"
    assert rules.evaluate(kind, None, expected)["status"] == "BLOCKED"


def test_health_only_and_unknown_rules_block():
    facts = {"http_status": 200, "failed_requests": 0, "console_errors": 0}
    checks = evidence.compare({"checks": ["HTTP 200", "no_http_errors", "no_console_errors"]}, [facts], [])
    assert evidence.aggregate([c["status"] for c in checks]) == "BLOCKED"
    assert rules.evaluate("made_up", True, True)["status"] == "BLOCKED"


def test_generic_weak_model_cannot_manufacture_a_go(db_session, monkeypatch):
    from app.services.eval.eval_scorer import ALL_7_DIMENSIONS

    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    rows = [
        dict(
            dimension=dim,
            priority="P1",
            title="检查页面",
            target_clients=["desktop_chromium"],
            ac_ref="AC-1",
            oracle_expected="只能展示足球稿",
            oracle_checks=["HTTP 200", "no_console_errors", "no_http_errors"],
        )
        for dim in ALL_7_DIMENSIONS
    ]
    monkeypatch.setattr(
        eval_generator.ai_client, "chat_completions_full", lambda *a, **k: {"content": json.dumps({"items": rows})}
    )
    es = eval_generator.generate_eval_set(
        db_session, 1, user_id=1, scope_profile="full", requirement_text="足球资讯首屏只能展示足球稿"
    )
    detail = eval_service.get_eval_set_detail(db_session, 1, es.id)
    assert detail["quality_breakdown"]["automatic_coverage"] == 0 and es.quality_score < 100
    assert detail["items"][0]["priority"] == "P0"
    result = eval_service.approve_and_dispatch_eval_set(db_session, 1, es.id, user_id=1)
    assert not result["dispatched_runs"] and result["release_verdict"] == "PENDING"
    item = result["items"][0]
    assert item["target_clients"] == CHANNELS
    with pytest.raises(ValueError, match="目标端"):
        eval_service.record_item_outcome(
            db_session, 1, es.id, item["id"], user_id=1, outcome="PASS", summary={"note": "浏览器无错误"}
        )
    partial = eval_service.record_item_outcome(
        db_session,
        1,
        es.id,
        item["id"],
        user_id=1,
        outcome="PASS",
        summary={"client": "desktop_chromium", "note": "核对足球列表", **proof("football")},
    )
    assert partial["release_verdict"] == "PENDING" and partial["release_breakdown"]["coverage"]["verified"] == 1


def test_only_contract_and_partial_results_do_not_earn_full_marks():
    from app.services.eval.eval_scorer import score_release_readiness

    row = {
        "id": 1,
        "dimension": "contract",
        "execution_outcome": "PASS",
        "execution_mode": "react_agent",
        "execution_summary": {"records": [dict(client="desktop_chromium", run_id="one", outcome="PASS")]},
    }
    result = score_release_readiness([row, dict(row, id=2, execution_outcome="BLOCKED", execution_summary={})])
    assert result["release_verdict"] == "BLOCKED" and result["release_score"] < 100
    assert result["dimensions"]["regression_stability"]["score"] is None
    assert result["dimensions"]["mobile_ux_compatibility"]["score"] is None
    assert result["coverage"]["verified"] == 1 and result["coverage"]["evidence_percent"] == 50


def test_evidence_removed_after_go_invalidates_release(db_session, monkeypatch, tmp_path):
    result = run_plan(db_session, monkeypatch, tmp_path, "baseline")
    assert result["release_verdict"] == "GO"
    next(tmp_path.rglob("*.png")).write_bytes(b"corrupt")
    assert eval_service.get_eval_set_detail(db_session, 1, result["id"])["release_verdict"] == "BLOCKED"
    assert eval_service.sync_eval_set_runs(db_session, 1, result["id"])["release_verdict"] == "BLOCKED"


def test_risk_not_order_and_compound_conditions():
    from app.services.eval.planning import priority

    assert priority("非会员禁止查看会员权益") == "P0"
    assert priority("首页背景颜色调整") == "P1"
    assert len(eval_generator.extract_atomic_acs("默认足球，切换篮球，再切回足球，所有标题无占位。")) == 4


def test_explicit_api_and_mobile_targets_cannot_collapse():
    from types import SimpleNamespace

    assert eval_service._clients(SimpleNamespace(target_clients_json=json.dumps(CHANNELS))) == CHANNELS


def test_manual_risk_does_not_turn_missing_coverage_into_auto_pass(db_session, monkeypatch):
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    es = eval_generator.generate_eval_set(
        db_session,
        1,
        user_id=1,
        scope_profile="full",
        use_ai=False,
        requirement_text="首屏颜色调整。非会员禁止查看会员专属分析。",
    )
    detail = eval_service.get_eval_set_detail(db_session, 1, es.id)
    assert detail["quality_score"] < 100 and detail["quality_breakdown"]["manual_count"] > 0
    assert [i["priority"] for i in detail["items"][:2]] == ["P1", "P0"]
    assert all(
        i["execution_mode"] == "manual_only"
        for i in detail["items"]
        if "readback_consistent" in i["oracle"].get("proposed_checks", [])
    )


def test_changed_rule_retest_keeps_other_evidence_automatic(db_session, monkeypatch, tmp_path):
    from app.models.eval_set import KnowledgePatch

    result = run_plan(db_session, monkeypatch, tmp_path, "five-mixed")
    patch = KnowledgePatch(id=1, proposed_content="重核足球首屏范围")
    draft = eval_service.create_retest_draft(
        db_session, 1, result["id"], user_id=1, revised_item=result["items"][0]["id"], patch=patch
    )
    assert draft["items"][0]["execution_mode"] == "manual_only"
    assert draft["source_refs"]["required_stages"] == ["switched", "returned", "titles"]
    assert (
        eval_service.approve_and_dispatch_eval_set(db_session, 1, draft["id"], user_id=1, dry_run_dispatch=True)[
            "status"
        ]
        == "approved_frozen"
    )


def test_unsupported_auto_assertions_fail_quality_gate():
    from app.services.eval.eval_scorer import score_eval_set_quality

    row = dict(
        item_code="AC",
        execution_mode="react_agent",
        dimension="contract",
        source_trace={"ac_ref": "AC-1"},
        target_clients=CHANNELS,
        oracle={"checks": ["readback_consistent"]},
    )
    result = score_eval_set_quality([row], ac_ids=["AC-1"])
    assert result["unsupported"] == ["AC"] and result["automatic_coverage"] == 0
    assert not result["passed_threshold"]
