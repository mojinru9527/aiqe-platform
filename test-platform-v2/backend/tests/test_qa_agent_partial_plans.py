"""Contract checks for read-only patrols and objectives outside their evidence."""
from __future__ import annotations

import httpx
import pytest

from app.qa_agent import service
from app.qa_agent.nl_planner import _deterministic_nl_plan
from app.qa_agent.pack_loader import discover_packs


@pytest.fixture(scope="module")
def pack():
    return discover_packs()["demo-webapp"]


@pytest.mark.parametrize(
    ("instruction", "suite_id", "missing"),
    [
        ("镜像站赛程本地日期和时区换算是否正确", "multi-site-i18n", "日期"),
        ("多语言首页的专题入口与配置下发是否一致", "multi-site-i18n", "配置"),
        ("看广告弹窗的每日频次限制", "ads-compliance", "频次"),
        ("核对两个设备的广告曝光次数", "ads-compliance", "频次"),
        ("热门球队与联赛配置及首页比赛交叉对比", "sports-extended-27", "热门"),
        ("检查热门球队的网页和接口是否一致", "sports-extended-27", "热门"),
    ],
)
def test_patrol_keeps_missing_business_observations(pack, instruction, suite_id, missing):
    plan = _deterministic_nl_plan(pack, instruction)
    assert plan["selected_suite_ids"] == [suite_id]
    assert plan["coverage"] == "partial"
    assert not plan["ai_used"] and plan["risk_level"] == "L0"
    suite = service._planned_suite(pack, plan)
    assert suite is not None
    assert any(step.kind == "review" and missing in step.title for step in suite.steps)
    if suite_id == "sports-extended-27":
        assert [step.id for step in suite.steps if step.kind != "review"] == ["EXT-B02"]


@pytest.mark.parametrize("instruction", ["多语言入口巡检", "检查广告遮挡和素材合规", "查热门球队接口"])
def test_supported_patrol_remains_executable_without_extra_review(pack, instruction):
    plan = _deterministic_nl_plan(pack, instruction)
    assert plan["coverage"] == "planned" and not plan["review"]
    suite = service._planned_suite(pack, plan)
    assert suite is not None and all(step.kind != "review" for step in suite.steps)


def test_a_review_without_executable_web_steps_is_not_partial_automation(pack):
    plan = _deterministic_nl_plan(pack, "安卓和苹果端的账号可以重复收藏吗")
    assert plan["coverage"] == "review"
    assert not plan["selected_suite_ids"] and plan["review"]
    assert service._planned_suite(pack, plan) is None


def test_agent_does_not_transfer_native_review_to_web_automation(db_session):
    with pytest.raises(service.APIException, match=r"^PLAN_REVIEW_REQUIRED:") as err:
        service.launch_agent_task(
            db_session, project_id=1, user_id=1, pack_slug="demo-webapp", instruction="原生 App 用户登录",
        )
    assert err.value.http_status == 422


def test_exploration_cannot_silently_drop_a_review_condition(db_session, monkeypatch):
    monkeypatch.setattr(service, "launch_exploration", lambda *a, **kw: pytest.fail("unexpected exploration"))
    monkeypatch.setattr(service, "launch_suite_run", lambda *a, **kw: pytest.fail("unexpected full suite"))
    with pytest.raises(service.APIException, match=r"^PLAN_REVIEW_REQUIRED:") as err:
        service.nl_dispatch(
            db_session, project_id=1, user_id=1, pack_slug="demo-webapp",
            instruction="探索多语言赛程页并比较各时区的日期", execute=True,
        )
    assert err.value.http_status == 422


def test_passing_team_list_cannot_complete_a_cross_check_on_dispatch_or_retest(db_session, tmp_path):
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"status": 200, "data": [{"name": "Example", "id": "team-42"}]})

    def factory(timeout):
        return httpx.Client(transport=httpx.MockTransport(respond))

    first = service.launch_agent_task(
        db_session, project_id=1, user_id=1, pack_slug="demo-webapp",
        instruction="检查热门球队和联赛配置是否一致", async_mode=False,
        http_client_factory=factory, artifacts_root=tmp_path,
    )
    second = service.retest_failed_cases(
        db_session, project_id=1, user_id=1, run_id=first["id"],
        runner=service.DeclarativeScenarioRunner(http_client_factory=factory, artifacts_root=tmp_path),
    )["run"]
    assert len(calls) == 2 and all(p.endswith("/hot_team") for p in calls)
    for run in (first, second):
        assert run["outcome"] == "PARTIAL"
        assert [(c["case_id"], c["outcome"]) for c in run["cases"]] == [
            ("EXT-B02", "PASS"), ("REVIEW-1", "BLOCKED")
        ]


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ("查 ScoreID 的印尼语地址", {"score_id": ["id"]}),
        ("多语言入口 site=score_id locale=id,en", {"score_id": ["id", "en"]}),
        ("语言入口 node=camel locale=ar", {"g3_tv": ["ar"], "camel_is": ["ar"]}),
        ("主站阿语入口", {"g3_tv": ["ar"]}),
        ("检查多语言入口 site=score_id,bball1 locale=en", {"score_id": ["en"], "bball1": ["en"]}),
        ("多语言入口 站点=主站，语种=pt-BR", {"g3_tv": ["pt-BR"]}),
    ],
)
def test_language_plan_selects_only_the_requested_registered_entries(pack, instruction, expected):
    plan = _deterministic_nl_plan(pack, instruction)
    assert plan["coverage"] == "planned"
    assert {k: v["locales"] for k, v in plan["matrix_scope"].items()} == expected
    suite = service._planned_suite(pack, plan)
    step, = suite.steps
    assert sum(len(s.locales) for s in step.patrol_config.sites) == sum(map(len, expected.values()))
    assert f"{len(expected)} 个站点" in suite.name
    assert all(s.test_url.endswith(".example.test") for s in step.patrol_config.sites)
    baseline = pack.suites["multi-site-i18n"].steps[0].patrol_config
    assert sum(len(s.locales) for s in baseline.sites) == 29


@pytest.mark.parametrize(
    "selector",
    ["site=unknown", "site=unknown,score_id", "node=camel9", "site=score_id node=camel",
     "locale=fr", "site=score_id locale=ar", "站点=不存在", "site="],
)
def test_invalid_matrix_selector_does_not_fall_back_to_all_sites(pack, selector):
    plan = _deterministic_nl_plan(pack, "巡检语言入口 " + selector)
    assert plan["coverage"] == "review" and plan["review"]
    assert not plan["selected_suite_ids"] and "matrix_scope" not in plan
    assert service._planned_suite(pack, plan) is None


def test_scope_revalidation_refuses_missing_targets_changed_nodes_or_extraneous_origins(pack):
    for replacement in ({"node": "camel"}, {"locales": ["fr"]}, {"origin": "https://example.invalid"}):
        plan = _deterministic_nl_plan(pack, "语言入口 site=score_id locale=id")
        plan["matrix_scope"]["score_id"].update(replacement)
        with pytest.raises(ValueError):
            service._planned_suite(pack, plan)
    plan["matrix_scope"] = {}
    with pytest.raises(ValueError):
        service._planned_suite(pack, plan)


def test_partial_language_selection_persists_review_on_success(pack):
    plan = _deterministic_nl_plan(pack, "多语言入口 site=score_id locale=id,ar")
    assert plan["coverage"] == "partial" and plan["matrix_scope"]["score_id"]["locales"] == ["id"]
    suite = service._planned_suite(pack, plan)
    assert [s.kind for s in suite.steps] == ["matrix_patrol", "review"]


def test_language_dispatch_binds_preview_retest_and_failure_history(db_session, tmp_path):
    calls = []

    def respond(request):
        calls.append((request.url.host, request.url.path, request.headers["node"]))
        return httpx.Response(404)

    runner = service.DeclarativeScenarioRunner(
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(respond)),
        artifacts_root=tmp_path,
    )
    options = dict(project_id=1, user_id=1, pack_slug="demo-webapp", runner=runner)
    text = "检查 ScoreID 印尼语入口"
    plan = service.nl_dispatch(db_session, instruction=text, **options)["plan"]
    with pytest.raises(service.APIException, match=r"^PLAN_CHANGED:"):
        service.nl_dispatch(
            db_session, instruction="检查 ScoreID 英语入口", execute=True, plan_digest=plan["plan_digest"], **options,
        )
    assert not calls
    first = service.nl_dispatch(
        db_session, instruction=text, execute=True, plan_digest=plan["plan_digest"], **options,
    )["runs"][0]
    other = service.nl_dispatch(db_session, instruction="ScoreID 英语入口", execute=True, **options)["runs"][0]
    second = service.retest_failed_cases(
        db_session, project_id=1, user_id=1, run_id=first["id"], runner=runner,
    )["run"]
    assert calls == [("id.example.test", path, "camel1_id") for path in ("/id", "/en", "/id")]
    for run, state in [(first, "new"), (other, "new"), (second, "ongoing")]:
        assert run["outcome"] == "FAIL"
        assert [i["state"] for i in run["summary"]["issue_history"]] == [state]
    assert first["summary"]["planned_scope"]["matrix_scope"] == second["summary"]["planned_scope"]["matrix_scope"]


@pytest.mark.parametrize(
    ("instruction", "expected", "coverage"),
    [
        ("检查篮球回放页面是否可达", ["WEB-REPLAY-BASK-01"], "planned"),
        ("巡检足球回放频道", ["WEB-REPLAY-01"], "planned"),
        ("足球录像的播放进度是否能跨端续播", ["WEB-REPLAY-01"], "partial"),
        ("回看比赛中途离开后从头开始", ["WEB-REPLAY-01", "WEB-REPLAY-BASK-01"], "partial"),
        ("安卓真机上的 Chrome 访问篮球回放入口", ["WEB-REPLAY-BASK-01"], "partial"),
        ("原生 App 篮球回放入口", [], "review"),
        ("公司会议录像如何续播", [], "review"),
    ],
)
def test_replay_page_check_cannot_claim_playback_or_native_coverage(pack, instruction, expected, coverage):
    plan = _deterministic_nl_plan(pack, instruction)
    assert plan["coverage"] == coverage
    suite = service._planned_suite(pack, plan)
    if not expected:
        assert suite is None and not plan["selected_suite_ids"]
        return
    assert [s.id for s in suite.steps if s.kind != "review"] == expected
    assert bool(plan["review"]) == (coverage == "partial")
    assert not any(s.kind in {"resolve", "http"} for s in suite.steps)
