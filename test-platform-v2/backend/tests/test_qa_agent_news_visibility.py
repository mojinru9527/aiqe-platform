"""The admin selection is the oracle. Neither caller variables nor the visible list are."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.runner import DeclarativeScenarioRunner
from app.qa_agent.verification.checks import Unavailable, now_ms
from app.qa_agent.verification.news import (
    ADMIN_QUERY,
    VISIBLE_LIST,
    Article,
    selected_nodes,
    site_map,
    sport_name,
)
from app.qa_agent.verification.news_browser import _observed_node


@pytest.fixture(scope="module")
def pack():
    return discover_packs()["demo-webapp"]


@pytest.fixture
def article():
    return {
        "id": "1001",
        "news_id": "match-preview",
        "sport_live_news_title": "Next   game",
        "sportType": "basketball",
        "nodes": ["bball1", "camel"],
        "language": "0",
        "audit_status": 1,
        "sport_live_news_show": "1",
        "groupId": "g7",
    }


@pytest.mark.parametrize(
    ("sport", "nodes", "expected"),
    [
        ("basketball", ["bball1", "camel"], True),
        ("football", ["bball1", "camel"], False),
        ("basketball", ["camel1_g2", "bball1"], False),
        ("football", [], False),
        ("basketball", "camel1_id,camel1_g2", False),
        ("basketball", '["camel", "bball1", "camel"]', True),
        ("篮球", "bball1， camel", True),
        ("2", "", False),
    ],
)
def test_both_conditions_are_required(article, sport, nodes, expected):
    item = Article.from_admin({**article, "nodes": nodes})
    assert item.expected(sport, "camel") is expected
    assert sport_name(1) == "football"


@pytest.mark.parametrize(
    "invalid", [None, [None], [True], {}, "null", ["undefined"], "null, *", "[", "camel,,bball1", 0]
)
def test_missing_or_invalid_selection_cannot_mean_all_sites(invalid):
    with pytest.raises(Unavailable):
        selected_nodes(invalid)


def test_matrix_is_site_scoped_even_when_nodes_are_shared(pack):
    sites = site_map(pack, pack.environments["test"])
    assert len(sites) == 9
    assert sites["g3_tv"].node == sites["camel_is"].node == "camel"
    assert sites["bball1"].node == "bball1"
    assert sites["g5_goals365"].news_path == "/news"
    assert sites["g6_camello"].node == "camel1_g6"


@pytest.fixture
def run(pack, tmp_path, monkeypatch, article):
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", "session=private-test-only")
    calls = []
    state = {"admin": [article], "public": [article], "pc": True, "h5": True}

    def handle(req: httpx.Request):
        calls.append(req)
        if req.url.path == ADMIN_QUERY:
            form = parse_qs(req.content.decode())
            assert req.url.host == "admin.example.test"
            assert req.headers["cookie"] == "session=private-test-only"
            assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")
            if "translation" in state and form.get("news_id") != [article["news_id"]]:
                translated = state["translation"]
                assert form.get("language") == ["5"] or form.get("news_id") == [translated["news_id"]]
                rows = [translated]
            else:
                assert form["news_id"] == [article["news_id"]]
                rows = state["admin"]
        else:
            assert req.url.path == VISIBLE_LIST
            assert req.url.host == "api.example.test"
            assert "cookie" not in req.headers
            body = json.loads(req.content)
            filters = {f["key"]: f["value1"] for f in body["queryList"]}
            spanish = "translation" in state and req.headers["node"] == "camel1_g6"
            assert filters["language"] == ("5" if spanish else "0")
            assert body["page"] == 1 and body["size"] == 15
            rows = [state["translation"]] if spanish else state["public"]
            if state.get("auto"):
                rows = (
                    [article]
                    if filters["sportType"] == article["sportType"] and req.headers["node"] in article["nodes"]
                    else []
                )
                if state.get("mix") and filters["sportType"] == "football":
                    rows = [{**article, "news_id": "other-key", "sportType": "football"}]
                if state.get("extra") and filters["sportType"] == "basketball":
                    rows.append({**article, "news_id": "other-basketball"})
            if state.get("opposite") and filters["sportType"] != article["sportType"]:
                rows = [{**article, "news_id": "foreign", "sportType": filters["sportType"]}]
            if "news_id" in filters:
                rows = state["exact"]
        return httpx.Response(
            200,
            json={
                "status": 200,
                "data": {
                    "records": rows,
                    "current": state.get("page", 1),
                    "size": 15,
                    "total": 16 if len(rows) == 15 and "exact" in state else len(rows),
                },
            },
        )

    def browser(url, *, client, sports, **kwargs):
        if kwargs.get("locale") == "es" and "translation" in state:
            translated = state["translation"]
            return {"views": [{
                **view(url, client, "football"), "locale": "es",
                "links": [{"key": translated["news_id"], "title": translated["sport_live_news_title"]}],
            }]}
        if state.get("mix"):
            clean = view(url, client, "football")
            clean.update(links=[{"key": "other-key"}], empty=False)
            basketball = view(url, client, "basketball")
            return {
                "views": [
                    {**clean, "links": state.get("first_links", clean["links"] + basketball["links"])},
                    {**basketball, "phase": "switched", "url": url + "#sport=basketball"},
                    {**clean, "phase": "returned", "url": url + "#sport=football"},
                ]
            }
        views = [view(url, client, s) for s in sports]
        if len(views) == 2:
            views[1]["phase"] = "switched"
            if not state.get("truncated"):
                views.append({**view(url, client, sports[0]), "phase": "returned"})
        return {"views": state.get("views") or views}

    def view(url, client, sport):
        if state[client] is None:
            raise TimeoutError("do not echo test session")
        visible = state[client]
        if state.get("auto"):
            visible = sport == "basketball" and "mirror2." not in url
        links = [{"key": state.get("link", article["news_id"]), "title": "Next game"}] if visible else []
        if state.get("extra_link") and client in state.get("extra_clients", ["pc", "h5"]):
            links.append({"key": state["extra_link"], "title": "Other article"})
        return {
            "client": state.get("force_client", client),
            "url": state.get("url", url),
            "locale": "en",
            "observed_ms": state.get("observed_ms", now_ms()),
            "phase": "initial",
            "sport": sport,
            "links": links,
            "empty": state.get("empty_marker", not links),
            "node": state.get("sent_node"),
        }

    def execute(**params):
        if not {"sport", "sportType", "sports"}.intersection(params):
            params["sport"] = "basketball"
        runner = DeclarativeScenarioRunner(
            http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handle), timeout=t),
            news_visitor=browser,
            evidence_reader=state.get("reader"),
            artifacts_root=tmp_path,
        )
        return runner.run_suite(
            pack,
            pack.suites["cross-end-sync"],
            run_id="news-run",
            extra_vars={"news_id": article["news_id"], **params},
        )

    return execute, state, calls


def test_multilingual_retest_pins_the_translated_cms_record(run, article):
    execute, state, calls = run
    article.update(sportType="football", nodes=["camel", "camel1_g6"])
    translated = {**article, "id": "1002", "news_id": "not-a-derived-suffix",
                  "language": "5", "sport_live_news_title": "Partido"}
    state["translation"] = translated
    single = execute(site="g6_camello", sport="football")
    assert single.outcome == "BLOCKED"
    assert any("同组译稿" in row["actual"] and row["scope"]["locale"] == "es"
               for row in single.cases[0]["assertions"])
    assert all(r.url.path == ADMIN_QUERY for r in calls)
    calls.clear()
    params = {"sites": ["g3_tv", "g6_camello"], "sport": "football"}
    result = execute(**params)
    assert result.outcome == "PASS", result.cases
    assert sum(r.url.path == ADMIN_QUERY for r in calls) == 3
    assert all("cookie" not in r.headers for r in calls if r.url.path == VISIBLE_LIST)
    retained = result.summary["targets"]["news_variant_refs"]
    assert len(retained) == 1 and retained[0].startswith("es:")
    translated["id"] = "9999"
    retest = execute(**params, news_variant_refs=retained)
    assert retest.outcome == "BLOCKED"
    assert any("译稿标识已变化" in a["actual"] for a in retest.cases[0]["assertions"])


def test_news_multi_site_matrix_admin_once_scoped_headers_and_per_device_proof(run, tmp_path):
    execute, state, calls = run
    state["auto"] = True
    result = execute(sites=["主站", "g4_camel2"], sports=["football", "basketball"])
    assert result.outcome == "PASS", result.cases
    assertions = result.cases[0]["assertions"]
    assert len(assertions) == 19
    assert {a["path"] for a in assertions} == {"内容管理 / 资讯列表", "API", "PC", "H5"}
    assert len({a["ref"] for a in assertions}) == len(assertions)
    assert [r.url.path for r in calls].count(ADMIN_QUERY) == 1
    assert parse_qs(calls[0].content.decode()) == {"news_id": ["match-preview"], "current": ["1"], "size": ["3"]}
    assert [r.headers.get("node") for r in calls[1:]] == ["camel", "camel", "camel2", "camel2"]
    assert sum(a["expected"] == "应展示" for a in assertions) == 3
    assert sum(a["expected"] == "应隐藏" for a in assertions) == 13
    for artifact in tmp_path.rglob("*.json"):
        assert "private-test-only" not in artifact.read_text(encoding="utf8")


@pytest.mark.parametrize("problem", [
    "valid", "wrong_group", "wrong_language", "duplicate", "truncated", "replaced", "nodes", "sport", "offline",
])
def test_match_translated_cms_row_and_reconfirm_id(article, problem):
    from app.qa_agent.verification.news_check import _translated_article

    translated = {**article, "news_id": "independent-id", "id": "1077", "language": "5"}
    changes = {
        "wrong_group": {"groupId": "unrelated"}, "wrong_language": {"language": "4"},
        "nodes": {"nodes": ["camel"]}, "sport": {"sportType": "football"}, "offline": {"audit_status": 0},
    }
    translated.update(changes.get(problem, {}))
    calls = []

    def query(form):
        calls.append(form)
        if "language" in form:
            assert form["current"] == 1 and form["size"] == 50
            rows = [dict(translated, groupId="other"), translated]
            if problem == "duplicate":
                rows.append(dict(translated, id="1088"))
            return rows, len(rows) + int(problem == "truncated")
        assert form == {"current": 1, "size": 3, "news_id": "independent-id"}
        return [dict(translated, id="1099") if problem == "replaced" else translated], 1

    source = Article.from_admin(article)
    if problem == "valid":
        result = _translated_article(source, "5", query)
        assert result.record_id == "1077" and result.group_id == source.group_id and len(calls) == 2
    else:
        with pytest.raises(Unavailable):
            _translated_article(source, "5", query)


@pytest.mark.parametrize(
    ("state_key", "value", "outcome"),
    [
        ("pc", False, "FAIL"),
        ("h5", None, "BLOCKED"),
        ("link", "same-title-other-id", "FAIL"),
        ("force_client", "pc", "BLOCKED"),
        ("sent_node", "camel1_g2", "BLOCKED"),
        ("url", "https://www.example.com/q/news", "BLOCKED"),
        ("page", 2, "BLOCKED"),
        ("public", [], "FAIL"),
        ("observed_ms", 100, "BLOCKED"),
    ],
)
def test_missing_wrong_or_misrouted_observer_never_passes(run, state_key, value, outcome):
    execute, state, _ = run
    state[state_key] = value
    result = execute()
    assert result.outcome == outcome, result.cases
    assert "do not echo" not in str(result.cases)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("news_id", "other"),
        ("audit_status", 0),
        ("sport_live_news_show", "0"),
        ("nodes", None),
        ("sportType", "unknown"),
        ("id", ""),
        ("language", "1"),
    ],
)
def test_reject_unusable_admin_evidence(run, article, field, value):
    execute, state, calls = run
    state["admin"] = [{**article, field: value}]
    assert execute().outcome == "BLOCKED"
    assert len(calls) == 1


@pytest.mark.parametrize("field", ["id", "groupId", "sport_live_news_title", "nodes"])
def test_identity_mismatch_in_same_public_key_is_a_failure(run, article, field):
    execute, state, _ = run
    state["public"] = [{**article, field: "changed"}]
    assert execute().outcome == "FAIL"


def test_unselected_site_must_hide_even_if_title_matches(run, article):
    execute, state, _ = run
    article["nodes"] = ["bball1", "camel1_g2"]
    assert execute().outcome == "FAIL"
    state.update(public=[], pc=False, h5=False)
    assert execute().outcome == "PASS"


def test_empty_node_listing_requires_a_visible_empty_state(run, article):
    execute, state, _ = run
    article["nodes"] = ["bball1", "camel"]
    state.update(public=[], pc=False, h5=False, empty_marker=False)
    assert execute(site="g4_camel2").outcome == "BLOCKED"
    state["empty_marker"] = True
    assert execute(site="g4_camel2").outcome == "PASS"
    state["pc"] = True
    assert execute(site="g4_camel2").outcome == "FAIL"


def test_never_infer_absence_from_the_first_page(run, article):
    execute, state, calls = run
    state.update(public=[{**article, "news_id": str(i)} for i in range(15)], exact=[article], h5=False)
    assert execute().outcome == "BLOCKED"
    assert len(calls) == 3
    assert json.loads(calls[-1].content)["queryList"][-1]["key"] == "news_id"


def test_unmapped_site_and_unavailable_native_client_never_fall_back(run):
    execute, state, calls = run
    state["auto"] = True
    assert execute(site="unknown").outcome == "BLOCKED"
    assert not calls
    assert execute(clients=["pc", "h5", "android", "ios"]).outcome == "BLOCKED"
    assert execute(site="bball1").outcome == "PASS"


@pytest.mark.parametrize(
    ("site", "sport", "extra", "outcome", "requests"),
    [
        ("主站", "football", None, "PASS", 1),
        ("主站", "football", "foreign", "FAIL", 2),
        ("主站", "basketball", "foreign", "FAIL", 2),
        ("主站", "football", "unverified", "BLOCKED", 2),
        ("bball1", "basketball", None, "PASS", 1),
        ("bball1", "basketball", "foreign", "BLOCKED", 1),
        ("g2_score", "football", "unverified", "BLOCKED", 1),
    ],
)
def test_single_sport_does_not_hide_other_list_errors(run, article, site, sport, extra, outcome, requests):
    execute, state, calls = run
    article.update(sportType=sport, nodes=["camel", "bball1", "camel1_g2"])
    state.update(opposite=True, extra_link=extra)
    result = execute(site=site, sport=sport)
    assert result.outcome == outcome, result.cases
    public = [r for r in calls if r.url.path == VISIBLE_LIST]
    assert len(public) == requests
    assert all(len(json.loads(r.content)["queryList"]) == 2 for r in public)
    checks = result.cases[0]["assertions"]
    assert {c["path"] for c in checks if c["expected"] == "应展示" and c["status"] == "PASS"} == {"PC", "H5", "API"}
    if extra:
        assert {c["path"] for c in checks if c["status"] == outcome} == {"PC", "H5"}


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [(set(), None), ({"camel"}, "camel"), ({""}, ""), ({"camel", "camel3"}, ""), ({"", "camel"}, "")],
)
def test_initial_render_checks_consistency_of_all_observed_request_nodes(nodes, expected):
    assert _observed_node(nodes) == expected


@pytest.mark.parametrize(
    ("node", "extra", "outcome", "reads"),
    [
        ("bball1", "foreign", "FAIL", 2),
        ("bball1", "unknown", "BLOCKED", 2),
        ("bball1", "", "PASS", 1),
        ("camel", "foreign", "BLOCKED", 1),
        (None, "foreign", "BLOCKED", 1),
    ],
)
def test_single_column_cross_checks_other_feed_only_after_node_confirmation(run, node, extra, outcome, reads):
    execute, state, calls = run
    state.update(opposite=True, sent_node=node, extra_link=extra)
    result = execute(site="bball1", sport="basketball")
    assert result.outcome == outcome, result.cases
    public = [r for r in calls if r.url.path == VISIBLE_LIST]
    assert len(public) == reads
    assert all(r.headers["node"] == "bball1" for r in public)
    if outcome == "FAIL":
        checks = result.cases[0]["assertions"]
        assert {c["path"] for c in checks if c["scope"].get("mixed") == 1} == {"PC", "H5"}
        assert all(c["scope"]["request_node"] == "bball1" for c in checks if c["scope"].get("phase")
                   and c["expected"] == "应展示")


def test_only_the_affected_client_fails_on_a_single_requested_tab(run):
    execute, state, calls = run
    state.update(opposite=True, extra_link="foreign", extra_clients=["h5"])
    result = execute(site="主站", sport="basketball")
    assert result.outcome == "FAIL"
    assert [c["path"] for c in result.cases[0]["assertions"] if c["status"] == "FAIL"] == ["H5"]
    assert len(calls) == 3


def test_node_conflict_blocks_article_verdict_without_exposing_arbitrary_header(run):
    execute, state, _ = run
    state["sent_node"] = "unknown-private-header"
    result = execute(site="bball1", sport="basketball")
    assert result.outcome == "BLOCKED"
    rows = [c for c in result.cases[0]["assertions"] if c["scope"].get("node_conflict")]
    assert {c["path"] for c in rows} == {"PC", "H5"}
    assert all(c["status"] == "BLOCKED" and "node" in c["actual"] for c in rows)
    assert "unknown-private-header" not in str(result.cases)


def test_public_diagnostic_bounds_follow_up_and_never_counts_uncertain_keys(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    diagnostic = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/qa/check_news_first_paint.py"))
    explain = diagnostic["_explain_missing"]
    calls = []

    def fetch(sport, key=""):
        calls.append((sport, key))
        if sport == "basketball":
            return {"keys": {"basket", "wrong", "missing"}, "total": 3}
        if key == "missing":
            raise Unavailable("no response")
        if key == "wrong":
            return {"keys": {"unfiltered"}, "total": 1}
        return {"keys": {key}, "total": 1} if key == "later" else {"keys": set(), "total": 0}

    page = {"keys": {str(i) for i in range(15)}, "total": 35}
    result = explain("football", page, {"later", "basket", "wrong", "missing"}, fetch)
    assert result["found_by_key"] == result["absent_from_sport"] == result["matched_other_first"] == 1
    assert result["unresolved"] == 2
    assert result["extra_requests"] == len(calls) == 5
    calls.clear()
    assert explain("football", page, {str(i) for i in range(16)}, fetch) == {"unresolved": 16}
    assert explain("football", page, {"a" * 241}, fetch) == {"unresolved": 1}
    assert not calls
    assert explain("football", {**page, "total": 15}, {"basket"}, fetch)["matched_other_first"] == 1
    assert calls == [("basketball", "")]


def test_api_leak_into_wrong_sport_is_positive_evidence_even_when_ui_is_clean(run):
    execute, state, _ = run
    state.update(pc=False, h5=False)
    result = execute(sport="football")
    assert result.outcome == "FAIL"
    assert result.cases[0]["assertions"][1]["actual"] == "误展示"


def test_first_paint_mixing_survives_clean_tab_switches(run):
    execute, state, calls = run
    state.update(auto=True, mix=True)
    result = execute(sports=["football", "basketball"])
    assert result.outcome == "FAIL"
    checks = result.cases[0]["assertions"]
    for source in ("PC", "H5"):
        views = [c for c in checks if c["path"] == source]
        assert {v["scope"]["phase"] for v in views if v["status"] == "PASS"} == {"switched", "returned"}
        assert any(v["status"] == "FAIL" and v["scope"].get("mixed") == 1 for v in views)
    assert len(calls) == 3  # one admin sample and one public call per tab


@pytest.mark.parametrize(
    ("scenario", "outcome"),
    [
        ("independent", "PASS"),
        ("same_device", "BLOCKED"),
        ("same_proof", "BLOCKED"),
        ("old", "BLOCKED"),
        ("another_site", "BLOCKED"),
        ("wrong_title", "FAIL"),
        ("webview", "BLOCKED"),
        ("wrong_sport", "BLOCKED"),
        ("missing", "FAIL"),
    ],
)
def test_native_news_requires_scoped_independent_evidence(run, scenario, outcome, pack, article, monkeypatch):
    execute, state, _ = run
    # Only this test has a provisioned iPhone mapping.
    channels = pack.suites["cross-end-sync"].steps[0].patrol_config.native_news_channels
    monkeypatch.setitem(channels, "ios", channels["android"].model_copy(deep=True))
    article["nodes"].append("app")
    seen = []

    def reader(source, scope):
        assert source == "device"
        seen.append(scope.copy())
        platform = scope["client"]
        if scenario == "another_site":
            scope["site"] = "camel_is"
        if scenario == "wrong_sport":
            scope["sport"] = "football"
        return {
            "scope": scope,
            "observed_ms": 1 if scenario == "old" else now_ms(),
            "complete": True,
            "ref": "private-ref" if scenario == "same_proof" else f"private-ref-{platform}",
            "service_version": "test-build",
            "summary": {
                "platform": platform,
                "device_id": "private-id" if scenario == "same_device" else f"private-id-{platform}",
                "native": scenario != "webview",
                "visible": scenario != "missing",
                "title": "another" if scenario == "wrong_title" else "Next game",
            },
        }

    state["reader"] = reader
    result = execute(sites=["www.example.com"], clients=["pc", "h5", "android", "ios"])
    assert result.outcome == outcome, result.cases
    assert {s["role"] for s in seen} == {"viewer:android", "viewer:ios"}
    assert all(s["site"] == "app" and s["node"] == "app" and s["record_id"] == "1001" for s in seen)
    assert "private-id" not in str(result.cases) and "private-ref" not in str(result.cases)


@pytest.mark.parametrize("app_selected", [True, False])
def test_native_channel_is_scoped_once_across_websites(run, article, app_selected):
    execute, state, calls = run
    state["auto"] = True
    if app_selected:
        article["nodes"].append("app")
    scopes = []

    def observe(source, scope):
        scopes.append(scope)
        return {
            "scope": scope, "observed_ms": now_ms(), "complete": True,
            "ref": "independent-capture", "service_version": "build",
            "summary": {"platform": "android", "device_id": "phone", "native": True,
                        "visible": app_selected, "title": "Next game"},
        }

    state["reader"] = observe
    result = execute(sites=["主站", "g4_camel2"], clients=["pc", "android"])
    assert result.outcome == "PASS", result.cases
    assert len(scopes) == 1 and scopes[0]["node"] == "app"
    assert [(r.headers["node"], r.headers["device"]) for r in calls[1:]] == [
        ("camel", "WEB"), ("camel2", "WEB"), ("app", "ANDROID")
    ]
    native = [a for a in result.cases[0]["assertions"] if a["path"].startswith("ANDROID")]
    assert len(native) == 2
    assert all(a["scope"]["node_selected"] is app_selected for a in native)


def test_unconfigured_iphone_is_pending_and_never_uses_a_web_node(run):
    execute, state, calls = run
    state["reader"] = lambda *_: pytest.fail("missing native node must not trigger a device probe")
    result = execute(sites=["主站"], clients=["ios"])
    assert result.outcome == "BLOCKED"
    assert "iPhone" in str(result.cases) and "Windows" in str(result.cases)
    assert [r.headers["node"] for r in calls[1:]] == ["camel"]


@pytest.mark.parametrize(
    "targets",
    [
        {"site": "主站", "node": "bball1"},
        {"sites": ["主站", "bball1"], "node": "camel"},
        {"site": "主站", "sites": ["bball1"]},
        {"sport": "football", "sports": ["basketball"]},
        {"node": "camel"},
    ],
)
def test_ambiguous_or_conflicting_targets_cannot_choose_a_default(run, targets):
    execute, _, calls = run
    assert execute(**targets).outcome == "BLOCKED"
    assert not calls


def test_partial_switch_is_not_a_complete_two_sport_check(run):
    execute, state, _ = run
    state.update(auto=True, truncated=True)
    result = execute(sports=["football", "basketball"], site="主站", node="camel")
    assert result.outcome == "BLOCKED"
    assert any("首屏、切换和切回" in msg for msg in result.cases[0]["reasons"])


def test_control_records_are_unambiguous_before_proving_a_negative(run, article):
    execute, state, _ = run
    state.update(public=[{**article, "news_id": "other"}] * 2, pc=False, h5=False)
    article["nodes"] = []
    assert execute().outcome == "BLOCKED"


@pytest.mark.parametrize(
    ("first_key", "expected"),
    [("other-basketball", "FAIL"), ("unclassified", "BLOCKED")],
)
def test_first_paint_requires_an_independent_sport_check_even_when_the_target_is_absent(run, first_key, expected):
    execute, state, _ = run
    state.update({"mix": True, "extra": True, "auto": True, "first_links": [{"key": first_key}]})
    result = execute(sites=["主站"], sports=["football", "basketball"])
    checks = [
        a
        for a in result.cases[0]["assertions"]
        if a["expected"] == "当前球类列表无跨球类混显" and a["scope"]["phase"] == "initial"
    ]
    assert len(checks) == 2 and {a["status"] for a in checks} == {expected}
    assert result.outcome == expected


@pytest.mark.parametrize(
    ("scenario", "paths", "outcome"),
    [
        ("foreign-nav", [], "BLOCKED"),
        ("login-redirect", ["/nav"], "BLOCKED"),
        ("session-expired", ["/nav"], "BLOCKED"),
        ("empty", ["/nav"], "BLOCKED"),
        ("foreign-menu", ["/nav"], "FAIL"),
        ("unsafe-menu", ["/nav"], "FAIL"),
        ("unsafe-method", ["/nav"], "FAIL"),
        ("form-denied", ["/nav", ADMIN_QUERY], "FAIL"),
        ("form-ok", ["/nav", ADMIN_QUERY], "PASS"),
    ],
)
def test_admin_menu_never_forwards_login_or_approves_an_unverified_query(
    pack,
    tmp_path,
    monkeypatch,
    scenario,
    paths,
    outcome,
):
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", "session=isolated-admin")
    suite = pack.suites["admin-66-menus"].model_copy(deep=True)
    cfg = suite.steps[0].patrol_config
    cfg.menus = [m for m in cfg.menus if m.api_probe == ADMIN_QUERY]
    assert len(cfg.menus) == 1
    if scenario == "foreign-nav":
        cfg.nav_api_url = pack.environments["test"].api_url + "/nav"
    if scenario == "unsafe-menu":
        cfg.menus[0].api_probe = "/news/save"
        cfg.menus[0].api_method = "GET"
    if scenario == "unsafe-method":
        cfg.menus[0].api_method = "DELETE"
    if scenario == "empty":
        cfg.menus = []
    calls = []

    def handle(req):
        calls.append(req.url.path)
        assert req.url.host == "admin.example.test" and req.headers["cookie"] == "session=isolated-admin"
        if req.url.path == "/nav":
            if scenario == "login-redirect":
                return httpx.Response(302, headers={"location": "/login"})
            if scenario == "session-expired":
                return httpx.Response(200, json={"status": 401})
            if scenario == "foreign-menu":
                return httpx.Response(200, json=[{"title": "unknown", "href": "https://other.invalid/read"}])
            return httpx.Response(200, json=[])
        assert req.method == "POST" and req.url.path == ADMIN_QUERY
        assert parse_qs(req.content.decode()) == {"page": ["1"], "limit": ["5"]}
        return httpx.Response(200, json={"status": 403 if scenario == "form-denied" else 200})

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handle), timeout=t),
        artifacts_root=tmp_path,
    )
    result = runner.run_suite(pack, suite, run_id="admin-test")
    assert calls == paths
    assert result.outcome == outcome, result.cases
