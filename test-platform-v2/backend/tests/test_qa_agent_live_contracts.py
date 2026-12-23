"""Test5 contract regressions. Fixtures cannot produce a live acceptance result."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.risk_policy import evaluate_autonomy
from app.qa_agent.runner import (
    ArtifactRecorder, DeclarativeScenarioRunner, _article_state_read, _logout_verified, _record_console_error,
)


@pytest.fixture
def pack():
    return discover_packs()["demo-webapp"].model_copy(deep=True)


@pytest.mark.parametrize("targets", [
    {"clients": ["pc", "android"]}, {"device": "iOS"}, {"account_scope": "app"}, {"Node": "app"},
])
def test_native_targets_cannot_borrow_web_login_even_with_l1_approval(pack, targets):
    suite = pack.suites["l1-test5-live-write-rollback"]
    decision = evaluate_autonomy(pack, suite, human_confirmed=True, extra_vars=targets)
    assert not decision.allowed and "ACCOUNT_SCOPE_MISMATCH" in decision.reason
    web = evaluate_autonomy(pack, suite, human_confirmed=True, extra_vars={"clients": ["pc", "h5"]})
    assert web.allowed


def runner_for(handler, tmp_path, **obs):
    def visit(url, **options):
        assert options["read_boundary"] and options["read_api"]
        return {
            "final_url": url,
            "http_status": 200,
            "screenshot_png": b"page",
            "visible_selectors": {"button": True},
            **obs,
        }

    return DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handler)),
        browser_visitor=visit, artifacts_root=tmp_path,
    )


@pytest.mark.parametrize(
    "payload,business",
    [
        ({"status": 400, "data": {}}, 400),
        ({"status": 200, "code": 401, "data": []}, 200),
        ({"status": 200, "data": {"displayPage": "INDEX", "adPagePositionData": {}}}, 200),
        ({"status": 200, "data": {"displayPage": "MATCH", "adPagePositionData": {"ad": []}}}, 200),
        ({"data": {"displayPage": "INDEX", "adPagePositionData": {}}}, None),
        ({"code": False, "data": []}, None),
        ({"code": 0, "data": [{"img": "https://cdn.example.com/other.png"}]}, 0),
        ({"code": 0, "data": {"displayPage": "INDEX",
          "adPagePositionData": {"img": "https://cdn.example.com@wrong.example/no-read.png"}}}, 0),
        ({"code": 0, "data": [{"img": "https://unapproved.example/no-read.png"}]}, 0),
        ({"code": 0, "data": [{"img": "https://cdn.example.com@wrong.example/no-read.png"}]}, 0),
    ],
)
def test_catalog_without_usable_material_cannot_pass(pack, tmp_path, payload, business):
    calls = []

    def handler(req):
        calls.append(req)
        assert req.method == "POST"
        assert UUID(req.headers["deviceid"]).version == 4
        assert json.loads(req.content) == {"sportType": "football", "displayPlatform": "PC", "displayPage": "INDEX"}
        return httpx.Response(200, json=payload)

    result = runner_for(handler, tmp_path).run_suite(pack, pack.suites["ads-compliance"], run_id="ads")
    assert result.outcome == "BLOCKED"
    assert result.cases[0]["error_code"] == "ADS_EVIDENCE_MISSING"
    assert result.cases[0]["detail"]["catalog"]["business"] == business
    assert [a["status"] for a in result.cases[0]["assertions"]] == ["BLOCKED"] * 3
    assert len(calls) == 1


@pytest.mark.parametrize("asset_status,outcome", [(200, "PASS"), (404, "FAIL"), (302, "BLOCKED")])
def test_catalog_checks_only_allowed_asset_without_identity_or_redirects(pack, tmp_path, asset_status, outcome):
    calls = []

    def handler(req):
        calls.append(req.method)
        if req.method == "POST":
            return httpx.Response(200, json={"status": 200, "data": {
                "displayPage": "INDEX", "adPagePositionData": {
                    "front": [{"url": "https://cdn.example.com/banner.png?sig=private-signed-value"}],
                },
            }}, headers={"Set-Cookie": "account=private; Path=/"})
        assert req.method == "HEAD" and req.url.host == "cdn.example.com"
        assert not {"cookie", "authorization", "deviceid", "node"}.intersection(req.headers)
        return httpx.Response(asset_status, headers={"Location": "https://elsewhere.example/banner.png"})

    result = runner_for(handler, tmp_path).run_suite(pack, pack.suites["ads-compliance"], run_id="ads")
    assert calls == ["POST", "HEAD"]
    assert result.outcome == outcome
    assert result.cases[0]["detail"]["catalog"]["assets_checked"] == 1
    assert "private-signed-value" not in str(result.cases)


def test_explicit_ui_violation_has_priority_over_empty_catalog(pack, tmp_path):
    def handler(req):
        return httpx.Response(200, json={"status": 200, "data": {}})

    runner = runner_for(handler, tmp_path, occluded_selectors=["button"])
    result = runner.run_suite(pack, pack.suites["ads-compliance"], run_id="ads")
    assert result.outcome == "FAIL"
    assert result.cases[0]["detail"]["missing"]


@pytest.mark.parametrize("observation", [
    {"final_url": "https://app.example.test/login"},
    {"visible_selectors": {"not_a_target": True}},
    {"screenshot_png": b""},
    {"blocked_methods": ["POST"]},
])
def test_asset_reachability_does_not_prove_page_visibility(pack, tmp_path, observation):
    def handler(req):
        if req.method == "HEAD":
            return httpx.Response(200)
        return httpx.Response(200, json={"status": 200, "data": {
            "displayPage": "INDEX", "adPagePositionData": {"item": "https://cdn.example.com/visible.jpg"},
        }})

    result = runner_for(handler, tmp_path, **observation).run_suite(pack, pack.suites["ads-compliance"], run_id="ads")
    assert result.outcome == "BLOCKED"
    assert [a["status"] for a in result.cases[0]["assertions"]] == ["PASS", "BLOCKED", "BLOCKED"]


def test_console_exclusion_is_exact_and_retains_policy_counts():
    obs = {"console_errors": [], "policy_abort_errors": 0}
    aborted = "https://external.example/tag.js?value=private"
    chromium = "Failed to load resource: net::ERR_FAILED"
    for url, text in ((aborted, chromium), (aborted, "TypeError"), (aborted + "1", chromium), ("", chromium)):
        msg = SimpleNamespace(location={"url": url}, type="error", text=text)
        _record_console_error(obs, msg, {aborted})
    assert obs["policy_abort_errors"] == 1
    assert obs["console_errors"] == ["TypeError", chromium, chromium]
    assert "private" not in str(obs)


def test_article_state_is_only_for_anonymous_tips_get(pack):
    boundary = pack.target_boundary
    env = pack.environments["test"]
    url = env.api_url + "/camel-service/ee/article/refund_activity_state"
    request = SimpleNamespace(method="GET", url=url, headers={})

    def allowed(page="/tips", headers=None):
        return _article_state_read(request, boundary, env.api_url, env.web_url + page, headers or {})

    assert allowed()
    assert not allowed(page="/")
    assert not allowed(headers={"Authorization": "private"})
    for name in ("uid", "Cookie", "authorization", "accessToken"):
        request.headers = {name: "private"}
        assert not allowed()
    request.headers = {}
    request.method = "POST"
    assert not allowed()
    request.method = "GET"
    for location in [url + "?id=1", url + "/extra", env.api_url + "/refund", url.replace("api.", "other.")]:
        request.url = location
        assert not allowed()
    request.url = url
    boundary.denied_paths.append("/article")
    assert not allowed()


@pytest.mark.parametrize(
    "before,after,verified",
    [
        (200, 401, True), (200, 403, True), (200, 200, False), (200, 400, False),
        (401, 401, False), (400, 403, False), ("missing_collection", 401, False), ("exception", 401, False),
    ],
)
def test_real_profile_checks_authenticated_baseline_and_denial_even_on_http_200(
    pack, tmp_path, before, after, verified,
):
    calls = []
    profile = pack.auth_profiles["user_test5_live"]

    def handler(req):
        assert req.method == "POST" and req.headers["accessToken"] == "transient-original"
        calls.append(req.url.path.rsplit("/", 1)[-1])
        if calls[-1] == "logout":
            return httpx.Response(200, json={"status": 200}, headers={"Set-Cookie": "other=do-not-use"})
        assert calls[-1] == "list_favorite_team" and dict(req.url.params) == {"page": "1", "size": "1"}
        assert "cookie" not in req.headers
        code = before if len(calls) == 1 else after
        if code == "exception":
            raise httpx.ReadTimeout("down")
        if code == "missing_collection":
            return httpx.Response(200, json={"status": 200, "data": {}})
        return httpx.Response(200, json={"status": code, "data": {"records": []} if code == 200 else None})

    runner = runner_for(handler, tmp_path)
    states = {profile.name: {"profile": profile, "logged_in": True, "headers": {"accessToken": "transient-original"}}}
    records = runner._cleanup_auth_sessions(
        pack, states, pack.environments["test"].model_dump(), {}, [], ArtifactRecorder("auth", tmp_path),
    )
    assert calls == ["list_favorite_team", "logout", "list_favorite_team"]
    assert records[0]["logout_verified"] is verified
    assert records[0]["probe_business"] == after
    assert records[0]["baseline_verified"] is (before == 200)
    artifact = next((tmp_path / "auth").glob("*logout.json"))
    assert "transient-original" not in artifact.read_text(encoding="utf8")


def test_post_probe_must_be_an_approved_read(pack):
    suite = pack.suites["l1-test5-live-write-rollback"]
    first = evaluate_autonomy(pack, suite)
    assert first.approval_status == "PENDING"
    profile = pack.auth_profiles["user_test5_live"]
    profile.verify_url = pack.environments["test"].api_url + "/camel-service/ee/sports_live/favorite"
    changed = evaluate_autonomy(pack, suite)
    assert first.template_hash != changed.template_hash
    assert any("AUTH_PROBE_UNSAFE" in reason for reason in changed.blocked_reasons)


@pytest.mark.parametrize("probe", [
    httpx.Response(200, json={"status": 200, "code": 401}),
    httpx.Response(200, json={"status": 403, "success": True}),
    httpx.Response(200, json={"status": 403, "data": {"records": []}}),
    httpx.Response(401, json={"status": 200}),
    httpx.Response(302, headers={"location": "/login"}),
    httpx.Response(200, json={"status": 401.0}),
    httpx.Response(400, json={"code": 401}),
])
def test_logout_does_not_accept_an_ambiguous_denial(probe):
    assert not _logout_verified(httpx.Response(200, json={"status": 200}), probe, api_probe=True)


def test_logout_requires_a_clean_receipt_for_an_api_probe():
    probe = httpx.Response(403)
    for body in ({}, {"status": 400}, {"status": 200, "code": False}, {"success": False}):
        assert not _logout_verified(httpx.Response(200, json=body), probe, api_probe=True)
    assert _logout_verified(httpx.Response(200, json={"status": 200}), probe, api_probe=True)


def test_test5_explicit_access_token_denial_requires_protected_read_and_profile(pack, tmp_path):
    profile = pack.auth_profiles["user_test5_live"]
    denial = {"code": 10000, "msg": "Invalid AccessToken", "success": False}
    for readable, configured in ((True, True), (False, True), (True, False)):
        calls = []

        def handler(req, calls=calls, readable=readable):
            calls.append(req.url.path.rsplit("/", 1)[-1])
            assert req.headers["accessToken"] == "transient-original"
            if calls[-1] == "logout":
                return httpx.Response(200, json={"status": 200, "data": True})
            if len(calls) == 1 and readable:
                return httpx.Response(200, json={"status": 200, "data": {"records": []}})
            return httpx.Response(200, json=denial)

        chosen = profile if configured else profile.model_copy(update={"verify_invalid_token_status": None})
        states = {profile.name: {"profile": chosen, "logged_in": True, "headers": {"accessToken": "transient-original"}}}
        records = runner_for(handler, tmp_path)._cleanup_auth_sessions(
            pack, states, pack.environments["test"].model_dump(), {}, [], ArtifactRecorder("auth", tmp_path),
        )
        assert calls == ["list_favorite_team", "logout", "list_favorite_team"]
        assert records[0]["logout_verified"] is (readable and configured)


@pytest.mark.parametrize("overrides", [
    {"success": None}, {"success": True}, {"msg": ""}, {"msg": "Request failed"},
    {"msg": "Invalid AccessToken or wrong parameter"}, {"message": "ok"},
    {"status": 200}, {"code": 10000.0}, {"code": "10000"}, {"code": 10001},
    {"records": []}, {"data": {}}, {"data": []}, {"data": False}, {"data": {"records": []}},
])
def test_test5_rejects_ambiguous_access_token_denials(overrides):
    denial = {"code": 10000, "msg": "Invalid AccessToken", "success": False, **overrides}
    assert not _logout_verified(httpx.Response(200, json={"status": 200}), httpx.Response(200, json=denial),
                                api_probe=True, invalid_token_status=10000)


def test_test5_invalid_access_token_does_not_override_failed_logout_or_http_error():
    denial = {"code": 10000, "msg": "Invalid AccessToken", "success": False}
    receipt = httpx.Response(200, json={"status": 200})
    probe = httpx.Response(200, json=denial)
    assert not _logout_verified(receipt, probe, invalid_token_status=10000)
    assert not _logout_verified(receipt, httpx.Response(500, json=denial), api_probe=True, invalid_token_status=10000)
    assert not _logout_verified(httpx.Response(200, json={"status": 200, "data": False}), probe,
                                api_probe=True, invalid_token_status=10000)


@pytest.mark.parametrize(
    "target,html_lang,last_http,visited,outcome",
    [
        ("/", "en", 200, ["/en", "/"], "PASS"),
        ("/", "es", 200, ["/en", "/"], "FAIL"),
        ("/", "", 200, ["/en", "/"], "FAIL"),
        ("/es/en", "", 404, ["/en", "/es/en"], "FAIL"),
        ("/en", "", 308, ["/en"], "FAIL"),
        ("/login", "", 307, ["/en"], "FAIL"),
        ("/en?new=1", "", 307, ["/en"], "FAIL"),
        ("https://elsewhere.example/en", "", 307, ["/en"], "FAIL"),
    ],
)
def test_matrix_redirects_preserve_origin_and_language(pack, tmp_path, target, html_lang, last_http, visited, outcome):
    suite = pack.suites["multi-site-i18n"]
    cfg = suite.steps[0].patrol_config
    cfg.sites = cfg.sites[:1]
    cfg.sites[0].locales = ["en"]
    paths = []

    def handler(req):
        assert req.url.host == "app.example.test"
        assert req.headers["Accept-Language"] == "en" and req.headers["node"] == "camel"
        paths.append(req.url.path)
        if len(paths) == 1:
            return httpx.Response(308 if target == "/en" else 307, headers={"Location": target})
        return httpx.Response(last_http, text=f'<html lang="{html_lang}"><body>Live</body></html>')

    result = runner_for(handler, tmp_path).run_suite(pack, suite, run_id="locale")
    assert paths == visited
    assert result.outcome == outcome
    row = result.cases[0]["detail"]["rows"][0]
    assert row["http_status"] == last_http
    assert row["redirect_statuses"] and row["final_path"] == visited[-1]
