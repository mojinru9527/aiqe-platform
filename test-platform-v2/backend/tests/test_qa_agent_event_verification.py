"""Replay only. These fixtures must never be counted as a live product acceptance."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from app.qa_agent import service
from app.qa_agent.nl_planner import _deterministic_nl_plan
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.runner import DeclarativeScenarioRunner
from app.qa_agent.verification.checks import now_ms
from app.qa_agent.verification.history import summarize
from app.qa_agent.verification.planning import dependency_steps
from app.qa_agent.verification.sources import Unavailable, configured_reader

CHAT = "chat-recall-reconnect"
HALF = "halftime-ad-recovery"
NEWS = "cross-end-sync"


@pytest.fixture(scope="module")
def pack():
    return discover_packs()["demo-webapp"]


@pytest.fixture
def replay(pack, tmp_path):
    at = now_ms() - 5000
    params = {
        "event_id": "ev1",
        "room_id": "room-a",
        "message_id": "msg",
        "control_room_id": "room-b",
        "control_message_id": "msg-b",
        "match_id": "game",
        "activity_id": "act",
        "activity_version": "v1",
        "slot_id": "half-slot",
        "phase": "halftime",
        "stream_id": "channel-1",
        "form_key": "cfg",
        "config_version": "v1",
        "channel": "web",
        "locale": "en",
        "user_alias": "viewer",
        "trace_id": "trace9",
        "service": "room",
    }
    device = {
        "event_ms": at,
        "displayed_ms": at - 500,
        "removed_ms": at + 200,
        "history_ms": at + 400,
        "reconnected_ms": at + 600,
        "switched_ms": at + 900,
        "locally_muted": False,
        "history_visible": False,
        "reconnect_visible": False,
        "switch_visible": False,
        "ad_start_ms": at - 10000,
        "last_ad_ms": at + 200,
        "first_live_ms": at + 350,
        "next_live_ms": at + 700,
        "foreground_ms": at + 800,
        "video_visible": True,
        "foreground_ad": False,
        "position_ms": 71000,
        "next_position_ms": 71400,
        "live_stream_id": params["stream_id"],
    }
    event = {"event_ms": at, "confirmed": True, "sent_ms": at - 1000, "budget_ms": 1000, "material_present": True}
    data = {
        "moderator": {**event, "action": "global_recall"},
        "operator": {**event, "action": "close_halftime"},
        "control": {"event_ms": at, "visible": True, "checked_ms": at + 800},
        "konfi": {"active": True, "effective_ms": at - 100},
        "db": {"entity_matches": True, "persisted_ms": at + 20},
        "log": {"consumed": True, "consumed_ms": at + 30},
    }
    for client in ("pc", "h5", "ios", "android"):
        data[f"viewer:{client}"] = {
            **device,
            "platform": client,
            "viewer_alias": "user-" + client,
            "device_id": "device-" + client,
            "native": client in {"ios", "android"},
        }
    modifications = {}

    def read(source, scope):
        role = scope["role"] if source in {"event", "device"} else source
        if role not in data:
            raise TimeoutError("private credential, not for display")
        summary = deepcopy(data[role])
        payload = {
            "observed_ms": now_ms(),
            "scope": dict(scope),
            "complete": True,
            "summary": summary,
            "ref": "private-ref-" + role,
            "service_version": "v1",
        }
        mutation = modifications.get(role)
        if mutation:
            mutation(payload)
        return payload

    runner = DeclarativeScenarioRunner(evidence_reader=read, artifacts_root=tmp_path)

    def execute(suite_id, **updates):
        result = runner.run_suite(
            pack,
            pack.suites[suite_id],
            run_id="replay1",
            project_id=1,
            extra_vars={**params, **updates},
        )
        assert result.summary["evidence_mode"] == "replay"
        assert "private-ref-" not in str(result)
        assert "private credential" not in str(result)
        return result

    return execute, data, modifications, params, runner


@pytest.mark.parametrize("suite", [CHAT, HALF])
@pytest.mark.parametrize("scenario", ["valid", "wrong", "absent", "late", "stale", "duplicate", "ref", "native"])
def test_event_identity_time_and_device_barrier(replay, suite, scenario):
    run, data, modifications, _, _ = replay
    expected = "BLOCKED"
    if scenario == "valid":
        expected = "PASS"
    elif scenario == "wrong":
        modifications["viewer:ios"] = lambda row: row["scope"].update(object_key="another")
    elif scenario == "absent":
        del data["viewer:ios"]
    elif scenario == "late":
        item = data["viewer:ios"]
        at = item["event_ms"]
        item.update(
            removed_ms=at + 1200,
            history_ms=at + 1300,
            reconnected_ms=at + 1400,
            switched_ms=at + 1500,
            first_live_ms=at + 1200,
            next_live_ms=at + 1300,
            foreground_ms=at + 1500,
        )
        expected = "FAIL"
    elif scenario == "stale":
        modifications["viewer:ios"] = lambda row: row.update(observed_ms=1)
    elif scenario == "duplicate":
        data["viewer:ios"]["device_id"] = data["viewer:android"]["device_id"]
    elif scenario == "ref":
        modifications["viewer:ios"] = lambda row: row.update(ref="private-ref-viewer:android")
    elif scenario == "native":
        data["viewer:ios"]["native"] = False
    result = run(suite, clients=["android", "ios"])
    assert result.outcome == expected, result.cases
    assert {"IOS", "ANDROID"}.issubset(a["path"] for a in result.cases[0]["assertions"])


@pytest.mark.parametrize(
    ("suite", "role", "field", "value"),
    [
        (CHAT, "viewer:pc", "locally_muted", True),
        (CHAT, "viewer:pc", "history_visible", True),
        (CHAT, "viewer:h5", "reconnect_visible", True),
        (CHAT, "viewer:pc", "switch_visible", True),
        (CHAT, "viewer:h5", "removed_ms", 1),
        (CHAT, "moderator", "action", "private_hide"),
        (CHAT, "control", "visible", False),
        (HALF, "viewer:pc", "video_visible", False),
        (HALF, "viewer:h5", "foreground_ad", True),
        (HALF, "viewer:h5", "live_stream_id", "different"),
        (HALF, "viewer:h5", "next_position_ms", 71000),
        (HALF, "operator", "material_present", False),
    ],
)
def test_event_business_counterexamples(replay, suite, role, field, value):
    run, data, _, _, _ = replay
    data[role][field] = value
    assert run(suite).outcome == "FAIL"


@pytest.mark.parametrize("source", ["konfi", "db", "log"])
@pytest.mark.parametrize("scenario", ["ok", "wrong", "unavailable", "late", "aggregate"])
def test_external_read_requires_authorized_same_object(replay, source, scenario):
    run, data, modifications, _, _ = replay
    if scenario == "wrong":
        modifications[source] = lambda row: row["scope"].update(object_key="another")
    elif scenario == "unavailable":
        del data[source]
    elif scenario == "late":
        modifications[source] = lambda row: row.update(observed_ms=now_ms() + 60000)
    elif scenario == "aggregate":
        data[source] = {"total": 6000}
    result = run(CHAT, sources=[source])
    assert result.outcome == ("PASS" if scenario == "ok" else "BLOCKED")


def test_replay_payload_and_endpoint_in_request_cannot_grant_live_proof(monkeypatch, tmp_path, pack):
    monkeypatch.delenv("QA_AGENT_EVIDENCE_REGISTRY_JSON", raising=False)
    with pytest.raises(Unavailable):
        configured_reader(1, "demo-webapp", "test")("device", {})
    result = DeclarativeScenarioRunner(artifacts_root=tmp_path).run_suite(
        pack,
        pack.suites[CHAT],
        run_id="not-replay",
        project_id=1,
        extra_vars={
            "event_id": "e",
            "room_id": "r",
            "message_id": "m",
            "evidence": {"outcome": "PASS"},
            "url": "https://not-a-registered-source.invalid",
        },
    )
    assert result.outcome == "BLOCKED"
    assert result.summary["evidence_mode"] == "live"
    assert "url" not in result.summary["targets"]


def test_compound_natural_language_keeps_failed_child_and_missing_news_account(db_session, replay):
    _, _, _, params, runner = replay
    prompt = "检查主站足球资讯跨端同步、聊天室撤回重连和中场广告关闭后多设备恢复 " + " ".join(
        f"{k}={v}" for k, v in params.items()
    )
    result = service.nl_dispatch(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        instruction=prompt,
        execute=True,
        runner=runner,
    )
    assert result["plan"]["selected_suite_ids"] == [NEWS, CHAT, HALF]
    assert len(result["runs"]) == 1
    run = result["runs"][0]
    assert run["outcome"] == "PARTIAL", run["cases"]
    assert [c["outcome"] for c in run["cases"]] == ["BLOCKED", "PASS", "PASS"]
    assert len(run["summary"]["goals"]) == 3
    assert run["summary"]["targets"]["sites"] == ["g3_tv"]
    assert run["summary"]["targets"]["sports"] == ["football"]
    assert run["summary"]["targets"]["event_id"] == "ev1"
    retest = service.retest_failed_cases(db_session, project_id=1, user_id=1, run_id=run["id"], runner=runner)
    assert retest["run"]["summary"]["targets"] == run["summary"]["targets"]
    assert retest["run"]["outcome"] == "PARTIAL"


def test_objective_pruning_keeps_dependency_and_no_default_dispatch(pack):
    suite = pack.suites["sports-extended-27"]
    plan = _deterministic_nl_plan(pack, "核验球员资料的前东家和转会")
    assert plan["selected_suite_ids"] == [suite.suite_id]
    assert plan["coverage"] == "partial"
    assert plan["suite_steps"][suite.suite_id] == ["EXT-B03", "EXT-B07-PLAYER-BASIC"]
    assert [s.id for s in dependency_steps(suite, {"EXT-B06-TEAM-LINEUP"})] == ["EXT-B02", "EXT-B06-TEAM-LINEUP"]
    smoke = pack.suites["smoke-core"]
    assert [s.id for s in dependency_steps(smoke, {"S07"})] == ["R01", "S07-DETAIL", "S07"]
    assert not _deterministic_nl_plan(pack, "帮我看看公司首页招聘信息")["selected_suite_ids"]
    assert not _deterministic_nl_plan(pack, "PC 和 H5 核对酒店订单")["selected_suite_ids"]
    plan = _deterministic_nl_plan(pack, "核对主站和 bball1 篮球资讯 news_id=abc123，PC H5 Android iOS")
    assert plan["selected_suite_ids"] == [NEWS]
    assert set(plan["targets"]["sites"]) == {"g3_tv", "bball1"}
    assert plan["targets"]["news_id"] == "abc123"
    assert len(plan["targets"]["clients"]) == 4


@pytest.mark.parametrize("clients", [["pc", "android"], ["h5", "ios"]])
def test_web_and_app_are_never_each_others_second_chat_viewer(replay, clients):
    run, _, modifications, _, _ = replay
    modifications["moderator"] = lambda _: pytest.fail("must not read a shared event")
    result = run(CHAT, clients=clients)
    assert result.outcome == "BLOCKED"
    assertions = result.cases[0]["assertions"]
    assert [r["scope"]["account_scope"] for r in assertions] == ["web", "app"]
    assert [r["path"] for r in assertions] == [c.upper() for c in clients]


@pytest.mark.parametrize("problem", ["none", "no_native_ids", "web_reused", "wrong_source", "no_alias", "web_native"])
def test_chat_requires_separate_moderation_devices_controls_and_audit_per_system(replay, problem):
    run, data, modifications, params, _ = replay
    seen = []

    def record(row):
        scope = row["scope"]
        seen.append(dict(scope))
        if problem != "web_reused":
            row["ref"] += "-" + scope["account_scope"]
        if problem == "wrong_source" and scope["account_scope"] == "app" and scope["role"] == "control":
            row["summary"]["account_scope"] = "web"

    modifications.update({role: record for role in data})
    if problem == "web_native":
        data["viewer:h5"]["native"] = True
    app = {"app_" + key: "native-" + value for key, value in params.items() if key in {
        "event_id", "room_id", "message_id", "control_room_id", "control_message_id", "user_alias",
    }}
    if problem == "no_native_ids":
        app = {}
    elif problem == "no_alias":
        app.pop("app_user_alias")
    result = run(CHAT, clients=["pc", "h5", "android", "ios"], sources=["db"], **app)
    assert result.outcome == ("PASS" if problem == "none" else "BLOCKED"), result.cases
    for scope in seen:
        prefix = "native-" if scope["account_scope"] == "app" else ""
        for field in ("event_id", "room_id", "message_id", "control_room_id", "control_message_id", "user_alias"):
            if field in scope:
                assert scope[field] == prefix + params[field]
    if problem == "none":
        assert len(seen) == 10
        assert {r["scope"]["account_scope"] for r in result.cases[0]["assertions"]} == {"web", "app"}
    elif problem == "no_native_ids":
        assert all(s["account_scope"] == "web" for s in seen)


def test_chat_history_tracks_each_moderator_separately():
    def row(scope, outcome):
        return {"kind": "business_observation", "path": "管理端", "expected": "全局撤回",
                "role": "moderator", "scope": {"account_scope": scope}, "status": outcome}

    cases = [{"case_id": "CHAT", "assertions": [row("web", "FAIL"), row("app", "FAIL")]}]
    changes, ledger = summarize("initial", cases, {})
    assert len(changes) == 2
    cases[0]["assertions"] = [row("web", "PASS"), row("app", "BLOCKED")]
    changes, _ = summarize("repeat", cases, ledger)
    assert {item["label"].split(" / ")[0]: item["state"] for item in changes} == {
        "Web": "recovered", "App": "unverified",
    }


def test_app_reader_cannot_fall_back_to_web_authorization(monkeypatch):
    endpoint = {"url": "https://web.invalid/summary", "token_env": "QA_AGENT_EVIDENCE_WEB"}
    monkeypatch.setenv("QA_AGENT_EVIDENCE_WEB", "web-only")
    monkeypatch.setenv("QA_AGENT_EVIDENCE_REGISTRY_JSON", json.dumps({
        "1/demo-webapp/test": {"device": endpoint, "web": {"device": endpoint}},
    }))
    monkeypatch.setattr("httpx.Client", lambda **kw: pytest.fail("web access attempted"))
    for system in ("app", "unknown"):
        with pytest.raises(Unavailable):
            configured_reader(1, "demo-webapp", "test")("device", {"account_scope": system})


def test_native_account_request_cannot_launch_a_web_user_suite(pack):
    for instruction in ("APP登录收藏", "安卓弹幕发言", "iOS 注册用户", "Android 用户 l1-test5-live-write-rollback"):
        plan = _deterministic_nl_plan(pack, instruction)
        assert not plan["selected_suite_ids"]
        assert any("独立账号" in reason for reason in plan["review"])
    mobile = _deterministic_nl_plan(pack, "PC 和 Android 真机上的 Chrome 聊天室撤回")
    assert mobile["targets"]["clients"] == ["pc", "h5"]
    assert mobile["coverage"] == "planned"
    mixed = _deterministic_nl_plan(pack, "Web 和 App 聊天室撤回，event_id=e app_event_id=other")
    assert set(mixed["targets"]["clients"]) == {"pc", "h5", "android"}
    assert mixed["targets"]["event_id"] == "e" and mixed["targets"]["app_event_id"] == "other"
    assert mixed["coverage"] == "partial"


def test_earlier_than_send_cannot_count_as_displayed(replay):
    run, data, _, _, _ = replay
    data["viewer:pc"]["displayed_ms"] = data["moderator"]["sent_ms"] - 1
    assert run(CHAT).outcome == "FAIL"


def test_added_caller_evidence_cannot_convert_valid_case_to_accepted_submission(replay):
    run, _, _, _, _ = replay
    assert run(CHAT, supplied_client_results={"pc": True}).outcome == "BLOCKED"


def test_a_missing_control_event_names_each_unobserved_client(replay):
    run, data, _, _, _ = replay
    del data["operator"]
    result = run(HALF, clients=["pc", "h5", "android", "ios"])
    assert result.outcome == "BLOCKED"
    assert {a["path"] for a in result.cases[0]["assertions"]} == {"管理端", "PC", "H5", "ANDROID", "IOS"}


@pytest.mark.parametrize("suite", [CHAT, HALF])
def test_native_receipt_cannot_stand_in_for_a_web_viewer(replay, suite):
    run, data, _, _, _ = replay
    data["viewer:h5"]["native"] = True
    result = run(suite, clients=["pc", "h5"])
    assert result.outcome == "BLOCKED"
    statuses = {a["path"]: a["status"] for a in result.cases[0]["assertions"]}
    assert statuses["PC"] == "PASS" and statuses["H5"] == "BLOCKED"


@pytest.mark.parametrize(
    ("suite", "role", "field"),
    [(s, r, field) for s, r in [(CHAT, "moderator"), (HALF, "operator")] for field in ("action", "confirmed")]
    + [(CHAT, "moderator", "sent_ms"), (HALF, "operator", "material_present")],
)
def test_incomplete_management_receipt_lists_each_unobserved_web_client(replay, suite, role, field):
    run, data, _, _, _ = replay
    del data[role][field]
    result = run(suite, clients=["pc", "h5"])
    assert result.outcome == "BLOCKED"
    assert [(a["path"], a["status"]) for a in result.cases[0]["assertions"]] == [
        ("管理端", "BLOCKED"), ("PC", "BLOCKED"), ("H5", "BLOCKED")
    ]


@pytest.mark.parametrize(("suite", "role"), [(CHAT, "moderator"), (HALF, "operator")])
def test_rejected_action_fails_while_dependent_views_remain_unobserved(replay, suite, role):
    run, data, _, _, _ = replay
    data[role]["confirmed"] = False
    result = run(suite, clients=["pc", "h5"])
    assert result.outcome == "FAIL"
    assert [(a["path"], a["status"]) for a in result.cases[0]["assertions"]] == [
        ("管理端", "FAIL"), ("PC", "BLOCKED"), ("H5", "BLOCKED")
    ]


@pytest.mark.parametrize("field", ["position_ms", "next_position_ms", "live_stream_id"])
def test_absent_playback_measurement_is_incomplete_not_a_playback_failure(replay, field):
    run, data, _, _, _ = replay
    del data["viewer:pc"][field]
    result = run(HALF, clients=["pc", "h5"])
    assert result.outcome == "BLOCKED"
    statuses = {a["path"]: a["status"] for a in result.cases[0]["assertions"]}
    assert statuses["PC"] == "BLOCKED" and statuses["H5"] == "PASS"


@pytest.mark.parametrize("suite", [CHAT, HALF])
def test_a_missing_event_id_keeps_each_requested_client_blocked(replay, suite):
    run, _, _, _, _ = replay
    result = run(suite, event_id="", clients=["pc", "h5", "android"])
    assert result.outcome == "BLOCKED"
    records = result.cases[0]["assertions"]
    assert [item["path"] for item in records] == ["管理端", "PC", "H5", "ANDROID"]
    assert all(item["status"] == "BLOCKED" for item in records)
    assert "event_id" in records[0]["actual"]


@pytest.mark.parametrize(
    ("prompt", "refs"),
    [
        ("英文稿在电脑比手机早出现，帮我看一下置顶", {"CT-NEWS"}),
        ("跨端对比新闻标题和关联球队", {"CT-NEWS", "CT-NEWS-RELATED"}),
        ("房管撤回一条发言，重新进房又看到了，查服务日志", {"CT-CHAT-RECALL", "CT-TRACE"}),
        ("中场短片关掉以后一台手机有画面，另一台还在播广告", {"CT-ADS-HALF", "CT-SYNC"}),
        ("CT-NEWS CT-CHAT-RECALL CT-ADS-HALF", {"CT-NEWS", "CT-CHAT-RECALL", "CT-ADS-HALF"}),
    ],
)
def test_rule_priority_and_compound_coverage(pack, prompt, refs):
    plan = _deterministic_nl_plan(pack, prompt)
    assert refs.issubset(plan["knowledge_refs"])
    assert len(plan["knowledge_refs"]) <= 3
    assert not plan["ai_used"]


@pytest.mark.parametrize(
    "prompt",
    [
        "查看酒店订单的多语言显示",
        "核对科技资讯的广告位置",
        "查一下天气预报隐藏了吗",
        "帮我看看财经新闻里的热门股票行情",
        "查一下公司的招聘信息和广告",
        "生产汽车资讯",
    ],
)
def test_unrelated_domain_cannot_trigger_sports_automation(prompt, pack):
    plan = _deterministic_nl_plan(pack, prompt)
    assert not plan["selected_suite_ids"] and not plan.get("explore_url")


def test_no_silent_fallback_for_instructions_with_specific_targets(pack):
    plan = _deterministic_nl_plan(pack, "核验资讯news_id=abc 站点=unknown 球类=2 安卓")
    assert plan["targets"] == {"news_id": "abc", "site": "unknown", "sports": ["2"], "clients": ["android"]}
    assert _deterministic_nl_plan(pack, "核对这篇资讯和关联球员")["coverage"] == "partial"


def test_two_handsets_cannot_default_to_pc_and_mobile_web(pack):
    prompt = "中场广告关闭以后，一台手机已恢复，另一台还在放广告"
    plan = _deterministic_nl_plan(pack, prompt)
    assert plan["coverage"] == "partial" and "两台手机" in plan["review"][0]
    named = _deterministic_nl_plan(pack, prompt + "，分别是 Android 和 iOS")
    assert named["coverage"] == "planned" and named["targets"]["clients"] == ["android", "ios"]


def test_site_mentions_are_ordered_and_sports_or_sites_in_article_keys_are_not_targets(pack):
    both = _deterministic_nl_plan(pack, "内容管理的资讯列表，上线网站：bball1、主站(www.example.com)，篮球")
    assert both["targets"] == {"sites": ["bball1", "g3_tv"], "sports": ["basketball"]}
    one = _deterministic_nl_plan(pack, "核对主站资讯 news_id=bball1 node=camel，PC H5")
    assert one["targets"] == {"sites": ["g3_tv"], "node": "camel", "news_id": "bball1", "clients": ["pc", "h5"]}
    opaque = _deterministic_nl_plan(pack, "新闻编号 football 查一下")
    assert opaque["targets"] == {"news_id": "football"}


def test_compound_plan_with_review_survives_retest(db_session, tmp_path):
    import httpx

    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"status": 200, "data": []})

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(respond)),
        artifacts_root=tmp_path,
    )
    task = service.nl_dispatch(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        instruction="核验球员资料及转会",
        execute=True,
        runner=runner,
    )
    first = task["runs"][0]
    assert first["outcome"] != "PASS"
    assert len(calls) == 1
    repeated = service.retest_failed_cases(
        db_session,
        project_id=1,
        user_id=1,
        run_id=first["id"],
        runner=runner,
    )["run"]
    assert repeated["outcome"] != "PASS"
    assert len(calls) == 2
    assert [c["case_id"] for c in repeated["cases"]] == ["EXT-B03", "EXT-B07-PLAYER-BASIC", "REVIEW-1"]


def test_an_empty_collection_cannot_inherit_a_caller_supplied_player_id(pack, tmp_path):
    import httpx

    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"status": 200, "data": []})

    source = pack.suites["sports-extended-27"]
    suite = source.model_copy(update={"steps": dependency_steps(source, {"EXT-B07-PLAYER-BASIC"})})
    result = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(respond)), artifacts_root=tmp_path
    ).run_suite(pack, suite, run_id="empty-sample", extra_vars={"player_id": "old-id"})
    assert len(paths) == 1 and paths[0].endswith("/player/hot-players")
    assert result.cases[1]["error_code"] == "MISSING_DEPENDENCY"
    assert "player_id" in result.cases[1]["reasons"][0]


@pytest.mark.parametrize(
    ("prompt", "goal", "path"),
    [
        ("核验球队阵容", "EXT-B06-TEAM-LINEUP", "/team_lineup"),
        ("检查球员基本资料", "EXT-B07-PLAYER-BASIC", "/player/basic"),
        ("检查联赛名称", "EXT-B05-COMP-BY-NAME", "/get_competition_by_name"),
    ],
)
def test_scoped_plan_preserves_requests_and_target_verdict_across_recovery(pack, tmp_path, prompt, goal, path):
    import httpx

    calls = []
    plan = _deterministic_nl_plan(pack, prompt)
    scoped = service._planned_suite(pack, plan)
    assert not plan["ai_used"] and len(scoped.steps) == 2
    full = pack.suites["sports-extended-27"]

    def respond(request):
        calls.append(("http", request.method, str(request.url), request.content))
        endpoint = request.url.path
        if failed and endpoint.endswith(path):
            return httpx.Response(503, json={"status": 503})
        entity = {"id": 16, "playerId": 27, "name": "team"}
        data = [entity]
        if endpoint.endswith(("/list_competition", "/faq/list")):
            data = {"records": [entity]}
        if endpoint.endswith("/search/query"):
            data = {"team": {"records": [entity]}}
        return httpx.Response(200, json={"status": 200, "data": data})

    def visit(url, **kwargs):
        calls.append(("browser", url))
        return {"final_url": url, "http_status": 200, "text": "Sport", "visible_selectors": {}}

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(respond), timeout=t),
        browser_visitor=visit,
        artifacts_root=tmp_path,
    )
    for index, failed in enumerate((False, True, False)):
        paired = []
        for kind, suite in (("full", full), ("scoped", scoped)):
            calls.clear()
            result = runner.run_suite(pack, suite, run_id=f"{kind}-{index}")
            outcomes = {case["case_id"]: case["outcome"] for case in result.cases}
            assert result.outcome == outcomes[goal] == ("FAIL" if failed else "PASS")
            assert all(v == "PASS" for k, v in outcomes.items() if k != goal)
            paired.append(calls.copy())
        baseline, filtered = paired
        assert filtered == [item for item in baseline if item in filtered]
        assert len(filtered) == 2 < len(baseline)
        assert all(item[0] == "http" for item in filtered)
