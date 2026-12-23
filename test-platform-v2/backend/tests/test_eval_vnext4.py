"""VNext.4. Exercise real planning, evidence and decision code with local observations."""

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.eval import care, care_collectors, collectors, eval_generator, mobile_h5
from app.services.eval import eval_service as ev
from app.services.eval.change_sources import contracts
from app.services.eval.diagnosis import explain
from app.services.eval.planning import CHANNELS
from tests.eval_proof import proof
from tests.test_eval_trust import dispatch, sample
from tests.test_eval_vnext2 import browser, fixture_data
from tests.test_eval_vnext3 import title_record

CASES = json.loads(Path(__file__).with_name("fixtures").joinpath("eval_vnext4.json").read_text("utf8"))
BASE = "请验证英文资讯默认展示足球，切换到篮球后只展示篮球，切回足球后恢复正确列表，四端核对标题与接口一致。"
PACK = "demo-webapp"


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    data = fixture_data("")
    monkeypatch.setattr(collectors, "api_snapshot", lambda *_: data)
    monkeypatch.setattr(collectors, "browser_snapshot", lambda client, url, owner: browser(data, "", client, url))
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))


def test_fixed_suite():
    assert len({x["case"] for x in CASES}) == 60
    assert Counter(x["group"] for x in CASES) == dict(requirements=20, proof=15, impact=10, care=10, diagnosis=5)


def requirements(db, case):
    text = BASE + case
    kwargs = {}
    if case == "极简":
        text = "英文资讯默认展示足球，四端核验。"
    if case == "缺文档":
        kwargs["requirement_id"] = 88888
    if case == "缺蓝湖":
        kwargs["lanhu_job_id"] = 88888
    es = eval_generator.generate_eval_set(db, 1, user_id=1, requirement_text=text, **kwargs)
    res = dispatch(db, es)
    if case.startswith("Android"):
        assert [r["client"] for r in res["dispatched_runs"] if r["outcome"] == "FAIL"] == ["android_real_chrome"] * 3
    if case != "极简":
        assert case in res["source_refs"]["source_clauses"]
        assert any(case == ac["text"] for ac in res["source_refs"]["acs"])
    return res["release_verdict"]


def manual_case(db, case):
    if case == "修复复测":
        es = eval_generator.generate_eval_set(
            db, 1, user_id=1, requirement_text=BASE + "必须核对版权。", target_clients=["desktop_chromium"]
        )
        original = dispatch(db, es)
        item = original["items"][-1]
        assert item["execution_mode"] == "manual_only" and item["is_hard_gate"]
        res = ev.record_item_outcome(
            db,
            1,
            es.id,
            item["id"],
            user_id=1,
            outcome="FAIL",
            summary={"client": item["target_clients"][0], "note": "版权缺失"},
        )
        assert res["release_verdict"] == "NO_GO"
        draft = ev.create_retest_draft(db, 1, es.id, user_id=1)
        res = ev.approve_and_dispatch_eval_set(db, 1, draft["id"], user_id=1)
        for channel in item["target_clients"]:
            res = ev.record_item_outcome(
                db,
                1,
                draft["id"],
                draft["items"][-1]["id"],
                user_id=1,
                outcome="PASS",
                summary={"client": channel, "note": "版权标识已显示", **proof(channel)},
            )
        assert ev.get_eval_set_detail(db, 1, es.id)["release_verdict"] == "NO_GO"
        return res["release_verdict"]
    es, it = sample(db, "manual_only")
    dispatch(db, es)

    def record(status, summary):
        return ev.record_item_outcome(db, 1, es.id, it.id, user_id=1, summary=summary, outcome=status)

    evidence = {"note": "比分显示 1 比 0", **proof(case)}
    field = {"缺构建": "build", "缺环境": "environment", "缺角色": "role", "无证据": "evidence_png"}.get(case)
    if field:
        evidence.pop(field)
    if case == "错误环境":
        evidence["environment"] = "prod"
    if case == "OK":
        evidence["note"] = "OK"
    if case == "伪PNG":
        evidence["evidence_png"] = "aW1hZ2U="
    if case == "破损文件":
        evidence["evidence_png"] = evidence["evidence_png"][:-4]
    if case == "错端":
        evidence["client"] = "api"
    if case in ("改填阻塞", "覆盖红线"):
        assert record("FAIL", {"note": "比分相反"})["release_verdict"] == "NO_GO"
    if case == "复用截图":
        assert record("PASS", evidence)["release_verdict"] == "GO"
    result = record("BLOCKED" if case == "改填阻塞" else "PASS", evidence)
    if case == "删除附件":
        next(mobile_h5._directory(1, es.id).glob("*.png")).unlink()
        return ev.get_eval_set_detail(db, 1, es.id)["release_verdict"]
    return result["release_verdict"]


def impact(case):
    old = {
        "openapi": "3.0.3",
        "paths": {
            "/news": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {"schema": {"properties": {"description": {"type": "string"}}}}
                            },
                        }
                    }
                }
            }
        },
    }
    new = deepcopy(old)
    op = new["paths"]["/news"]["get"]
    schema = op["responses"]["200"]["content"]["application/json"]["schema"]
    if case == "remove":
        new["paths"].clear()
    elif case == "add":
        old["paths"].clear()
    elif case == "tighten":
        new["security"] = [{"description": []}]
    elif case == "loosen":
        old["security"] = [{"token": []}]
    elif case == "optional":
        schema["properties"]["locale"] = {"type": "string"}
    elif case == "type":
        schema["properties"]["description"]["type"] = "integer"
    elif case == "required":
        schema["required"] = ["description"]
    else:
        op[case] = "annotation"
    changes = contracts(old, new)["changes"]
    return changes[0]["impact"] if changes else "none"


def receipt():
    steps = [step for group in care.PROTOCOL.values() for step in group]
    return dict(
        mode="smoke",
        environment="demo-care-test",
        result="COMPLETED",
        smoke=dict(unresolved=False, checks=[dict(step=s, passed=True) for s in steps]),
    )


def support(case):
    if "客服" in case:
        refs = {}
        _, items, _ = care.plan(PACK, case, CHANNELS, refs)
        if "主站" in case:
            assert len([i for i in items if i["executable_spec"]["care"] == "host"]) == 12
            assert (
                care.record(
                    {},
                    type("Item", (), {"executable_spec_json": json.dumps({"care": "host", "case": "HOST-01"})})(),
                    care.WEB,
                )["outcome"]
                == "BLOCKED"
            )
            return "blocked"
        return "on" if refs["care"]["smoke"] else "off"
    r = receipt()
    checks = r["smoke"]["checks"]
    if case == "环境不符":
        r["environment"] = "prod"
    if case == "归档失败":
        checks[-2]["passed"] = False
    if case == "退出失败":
        checks[-1]["passed"] = False
    if case == "未清理":
        r["smoke"]["unresolved"] = True
    if case == "缺步骤":
        checks.pop()
    if case == "重排":
        checks.reverse()
    observed, _ = care_collectors.protocol(r, 0)
    return "PASS" if all(observed.values()) else "FAIL"


@pytest.mark.parametrize("row", CASES, ids=[c["case"] for c in CASES])
def test_benchmark_60(db_session, row):
    case, expected, group = row["case"], row["expected"], row["group"]
    if group == "diagnosis":
        record = title_record("normal" if case == "session" else case)
        if case == "session":
            record.update(outcome="FAIL", session_outcome="FAIL")
        diag = explain(record, "核对标题", "P0") or {}
        assert diag.get("category") == expected
        assert ("draft" in diag) == (case == "local")
        return

    def run():
        if group == "requirements":
            return requirements(db_session, case)
        if group == "proof":
            return manual_case(db_session, case)
        if group == "impact":
            return impact(case)
        return support(case)

    if expected == "reject":
        with pytest.raises(ValueError):
            run()
    else:
        assert run() == expected


def test_latest_care_scope_through_dispatch(db_session, monkeypatch):
    text = (
        "请按最新客服系统 V3 需求，在 Test5 完整验收独立客服访客端、工作台、默认机器人、转人工、排队、"
        "双向 IM 消息、重连、结束恢复、归档、坐席退出、多标签、Camel 主站接入、Konfi 悬浮窗和受控专项。"
        "四端 API、Web、Android、iOS 实机，给出放行建议。"
    )
    calls = []

    def collect(es, refs):
        calls.append(es.id)
        observed, trace = care_collectors.protocol(receipt(), 0)
        return dict(smoke=observed, trace=trace, desktop={}, visits={},batch=es.eval_set_hash)

    monkeypatch.setattr(care_collectors, "collect", collect)
    es = eval_generator.generate_eval_set(db_session, 1, user_id=1, requirement_text=text)
    draft = dispatch(db_session, es, dry_run_dispatch=True)
    assert not calls and not draft["ambiguities"]
    refs = draft["source_refs"]["care"]
    assert len(refs["excluded"]) == 9 and len(refs["rules"]) == 8
    assert len({i["source_trace"]["care_id"] for i in draft["items"]}) == 118
    assert draft["quality_breakdown"]["blocked_dependencies"] == len(care.BLOCKERS) + 3
    first = dispatch(db_session, es)
    assert first["release_verdict"] == "BLOCKED"
    assert first["release_breakdown"]["coverage"]["observed"] == 5
    assert not dispatch(db_session, es)["dispatched_runs"]
    assert calls == [es.id]
    assert ev.sync_eval_set_runs(db_session, 1, es.id)["release_verdict"] == "BLOCKED"


@pytest.mark.parametrize(
    ("status", "active", "expected"),
    [(200, False, "PASS"), (304, False, "PASS"), (502, False, "BLOCKED"), (200, True, "BLOCKED")],
)
def test_cached_visits_and_gateway(monkeypatch, status, active, expected):
    from types import SimpleNamespace
    from app.qa_agent import mobile_devices

    monkeypatch.setattr(
        mobile_devices,
        "visit_browser_on_client",
        lambda *a, **kw: dict(
            final_url=care.PORTAL,
            http_status=status,
            visible=True,
            http_observed=True,
            network_observed=True,
            client_evidence=dict(client_kind=CHANNELS[2], real_device=True),
            care=dict(resumed=active, bot=True, handoff=True, input=2000),
            mobile_checks=dict(horizontal_overflow=False, missing_stylesheets=0),
        ),
    )

    def save(*args):
        assert not active and status != 502
        return {"initial": "captured"}

    monkeypatch.setattr(care_collectors, "store_screenshots", save)
    assert care_collectors.visit(CHANNELS[2], SimpleNamespace(project_id=1, id=2))["outcome"] == expected


def test_test5_only_tab_handoff():
    from app.qa_agent.mobile_page import test_tab_matches

    url = "https://app.example.test/q/news"
    assert test_tab_matches(url + "#football", care.PORTAL)
    assert not test_tab_matches(url + "?query=1", care.PORTAL)
    assert not test_tab_matches(url.replace("/q/news", "/account"), care.PORTAL)
    assert not test_tab_matches(url, "https://example.org/")


@pytest.mark.parametrize("wrong", [False, True])
def test_site_matrix_keeps_admin_confirmation(db_session, monkeypatch, wrong):
    from app.services.eval import site_evidence as sites

    calls = []

    def reply(self, url, headers, json):
        assert url.endswith(sites.VISIBLE_LIST)
        calls.append(headers["node"])
        values = {r["key"]: r["value1"] for r in json["queryList"]}
        row = dict(news_id="test", nodes=["another"] if wrong else [headers["node"]], **values)
        return sites.httpx.Response(200, json=dict(status=200, data=dict(records=[row], total=1, current=1, size=15)))

    monkeypatch.setattr(sites.httpx.Client, "post", reply)
    es = eval_generator.generate_eval_set(
        db_session,
        1,
        user_id=1,
        use_ai=False,
        requirement_text="验证后台英文足球资讯仅勾选 g3 站点上线，其他站点不可见。",
    )
    result = dispatch(db_session, es)
    assert len(calls) == len(sites.scope(PACK)) > 1
    assert result["release_verdict"] == ("NO_GO" if wrong else "PENDING")
    assert result["dispatched_runs"][0]["outcome"] == ("FAIL" if wrong else "PASS")
