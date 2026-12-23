"""VNext.1.1 device regressions. Never connect to a handset or Test5 in CI."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.eval import eval_generator as generator
from app.services.eval import eval_service as service
from app.services.eval import evidence


def test_generate_real_dual_device_plan(db_session):
    es = generator.generate_eval_set(db_session, 1, scope_profile="mobile_h5", user_id=1)
    detail = service.get_eval_set_detail(db_session, 1, es.id)
    assert detail["quality_score"] >= 80
    assert len(detail["items"]) == 3
    for it in detail["items"]:
        assert it["target_clients"] == ["android_real_chrome", "ios_real_safari"]
        assert it["execution_mode"] == "mobile_probe" and it["is_hard_gate"]


def test_broken_styles_cannot_pass_http_200():
    result = evidence.probe_result(
        "ios_real_safari",
        {
            "client_evidence": {"real_device": True, "client_kind": "ios_real_safari"},
            "http_status": 200,
            "failed_requests": [],
            "console_errors": [],
            "mobile_checks": {"horizontal_overflow": False, "missing_stylesheets": 2},
        },
        {"checks": ["horizontal_overflow == false"]},
    )
    assert result["outcome"] == "FAIL"


def test_ios_waits_for_right_safari_tab():
    from app.qa_agent.webkit_driver import find_page

    tab = SimpleNamespace(web_url="https://test.example/q/news", id_=2)
    other = SimpleNamespace(web_url="https://personal.example/", id_=1)

    class Inspector:
        calls = 0
        application_pages = {}

        async def get_open_pages(self):
            self.calls += 1
            if self.calls == 2:
                self.application_pages["safari"] = {1: other, 2: tab}
            return {"Other": {1: other}.values()}

    assert asyncio.run(find_page(Inspector(), SimpleNamespace(id_="safari"), "https://test.example/")) is tab


def test_transport_errors_are_observed_and_redacted():
    from app.qa_agent.mobile_page import BrowserEvents

    obs = {}
    events = BrowserEvents(obs, "https://test.example/")

    def event(method, **params):
        events.receive(dict(method=method, params=params))

    event("Network.responseReceived", type="Document", response=dict(url="https://other.example/", status=200))
    assert not obs["http_observed"]
    event("Network.responseReceived", type="Document", response=dict(url="https://test.example/", status=200))
    event("Network.requestWillBeSent", requestId="1", request={"url": "https://test.example/a.js?token=SECRET"})
    event("Network.loadingFailed", requestId="1", type="Script", errorText="net::ERR_CONNECTION_TIMED_OUT")
    event("Network.loadingFailed", requestId="2", canceled=True)
    event(
        "Network.responseReceived",
        type="StyleSheet",
        response=dict(url="https://test.example/main.css?uid=SECRET", status=404),
    )
    event(
        "Console.messageAdded",
        message={"source": "network", "level": "error", "text": "WebSocket wss://test/?token=SECRET"},
    )
    event("Console.messageRepeatCountUpdated", count=3)
    assert obs["http_observed"] and obs["http_status"] == 200
    assert len(obs["failed_requests"]) == 2 and obs["cancelled_requests"] == 1
    assert len(obs["console_errors"]) == 3 and "SECRET" not in json.dumps(obs)


def test_mixed_initial_news_not_erased_by_return():
    from app.services.eval.mobile_h5 import compare_news

    refs = {"football": ["f"], "basketball": ["b"], "aggregate": ["b", "f"]}
    views = [
        dict(phase=phase, sport=sport, stable=True, ids=keys, placeholders=[], locale="en", path="/q/news")
        for phase, sport, keys in [
            ("initial", "football", ["b", "f"]),
            ("switched", "basketball", ["b"]),
            ("returned", "football", ["f"]),
        ]
    ]
    checks = compare_news(views, refs)
    assert [it["status"] for it in checks] == ["FAIL", "PASS", "PASS"]
    assert checks[0]["mixed"] == ["b"] and checks[0]["aggregate_match"]
    views[0]["ids"] = ["f"]
    assert all(it["status"] == "PASS" for it in compare_news(views, refs))
    views[0]["placeholders"] = ["f"]
    assert compare_news(views, refs)[0]["status"] == "FAIL"
    assert compare_news(views[:1], refs)[-1]["status"] == "BLOCKED"


PNG = b"\x89PNG\r\n\x1a\nfixture"


def _visit(url, *, client_target, news, **kwargs):
    from app.services.eval.mobile_h5 import PHASES

    checks = dict(
        locale="en",
        active_sport="basketball" if url.endswith("basketball") else "football",
        matches=3,
        horizontal_overflow=False,
        broken_image_count=0,
        video_error_count=0,
        stylesheet_count=2,
        missing_stylesheets=0,
        nav_visible=True,
        viewport_cover=True,
        pending_visible_images=0,
    )
    visit = dict(
        client_evidence=dict(real_device=True, client_kind=client_target),
        final_url=url,
        visible=True,
        network_observed=True,
        console_observed=True,
        http_observed=True,
        http_status=200,
        failed_requests=[],
        console_errors=[],
        undefined_iframes=[],
        mobile_checks=checks,
        screenshot_png=PNG,
    )
    if news:
        visit["phase_screenshots"] = {phase: PNG for phase, _ in PHASES}
        visit["news_views"] = [
            dict(
                phase=phase,
                sport=sport,
                ids=[sport],
                placeholders=[],
                locale="en",
                path="/q/news",
                stable=True,
                missing_stylesheets=0,
                nav_visible=True,
                pending_visible_images=0,
            )
            for phase, sport in PHASES
        ]
    return visit


@pytest.fixture
def real_plan(tmp_path, db_session, monkeypatch):
    from app.qa_agent import mobile_devices
    from app.services.eval import mobile_h5

    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(mobile_devices, "visit_browser_on_client", _visit)
    monkeypatch.setattr(mobile_h5, "references", lambda _: {"football": ["football"], "basketball": ["basketball"]})
    return generator.generate_eval_set(db_session, 1, scope_profile="mobile_h5", user_id=1)


def test_six_probes_freeze_sync_and_download(real_plan, db_session, client, auth_headers, tmp_path):
    from app.services.eval import mobile_h5

    eid = real_plan.id
    item = service.get_eval_set_detail(db_session, 1, eid)["items"][0]
    with pytest.raises(ValueError, match="固定"):
        service.update_eval_item(db_session, 1, eid, item["id"], execution_mode="manual_only")
    first = service.approve_and_dispatch_eval_set(db_session, 1, eid, user_id=1, client_override="desktop_chromium")
    assert len(first["dispatched_runs"]) == 6
    assert first["release_verdict"] == "GO"
    assert service.sync_eval_set_runs(db_session, 1, eid)["items"] == first["items"]
    assert not service.approve_and_dispatch_eval_set(db_session, 1, eid, user_id=1)["dispatched_runs"]
    digest = first["dispatched_runs"][0]["device"]["screenshots"]["initial"]
    url = f"/api/v1/eval-sets/{eid}/screenshots/{digest}"
    response = client.get(url, headers=auth_headers)
    assert response.content == PNG and "no-store" in response.headers["cache-control"]
    assert mobile_h5.get_screenshot(db_session, 2, eid, digest) is None
    assert mobile_h5.get_screenshot(db_session, 1, eid, "../secret") is None
    next(tmp_path.rglob("*.png")).write_bytes(b"spoof")
    assert client.get(url, headers=auth_headers).status_code == 404


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("pending", "BLOCKED"),
        ("console_observed", "BLOCKED"),
        ("network_observed", "BLOCKED"),
        ("http_observed", "BLOCKED"),
        ("unstable", "BLOCKED"),
        ("missing_phase", "BLOCKED"),
        ("missing_png", "BLOCKED"),
        ("placeholder", "FAIL"),
        ("mixed", "FAIL"),
        ("websocket", "FAIL"),
        ("stylesheet", "FAIL"),
        ("navigation", "FAIL"),
    ],
)
def test_one_ios_problem_survives_sync(real_plan, db_session, monkeypatch, fault, expected):
    from app.qa_agent import mobile_devices

    def damaged(url, **kw):
        result = _visit(url, **kw)
        if not kw["news"] or kw["client_target"] != "ios_real_safari":
            return result
        views = result["news_views"]
        if fault == "pending":
            result["mobile_checks"]["pending_visible_images"] = 1
        elif fault == "unstable":
            views[0]["stable"] = False
        elif fault == "missing_phase":
            del views[1]
        elif fault == "missing_png":
            del result["phase_screenshots"]["switched"]
        elif fault == "placeholder":
            views[2]["placeholders"] = ["football"]
        elif fault == "mixed":
            views[0]["ids"] = ["basketball"]
        elif fault == "websocket":
            result["console_errors"] = ["websocket"]
        elif fault == "stylesheet":
            views[1]["missing_stylesheets"] = 1
        elif fault == "navigation":
            views[2]["nav_visible"] = False
        else:
            result[fault] = False
        return result

    monkeypatch.setattr(mobile_devices, "visit_browser_on_client", damaged)
    result = service.approve_and_dispatch_eval_set(db_session, 1, real_plan.id, user_id=1)
    last = result["dispatched_runs"][-1]
    assert last["outcome"] == expected
    for _ in range(2):
        updated = service.sync_eval_set_runs(db_session, 1, real_plan.id)
        assert updated["release_verdict"] == ("NO_GO" if expected == "FAIL" else "BLOCKED")
        assert updated["items"][-1]["execution_summary"]["records"][-1] == last


def test_dom_and_visibility_in_chromium():
    from playwright.sync_api import sync_playwright

    from app.qa_agent.mobile_page import READ_PAGE

    html = """<html lang="en"><link rel="stylesheet" href="/lost.css">
    <button class="newsSportTab-football newsSportTab-active">Football</button>
    <a href="/news/detail/123">this is title</a>
    <a style="display:none" href="/news/detail/456">discard</a>
    <img width="20" height="20" src="/icon.png" style="position:absolute;left:110vw">
    </html>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 740})
        page.route(
            "**/*",
            lambda r: (
                r.fulfill(body=html, content_type="text/html")
                if r.request.resource_type == "document"
                else r.fulfill(status=404, body="missing")
            ),
        )
        page.goto("https://example.test/q/news")
        page.evaluate("Object.defineProperty(document.images[0], 'complete', {value:false})")
        state = json.loads(page.evaluate(READ_PAGE))
        assert state["news"]["ids"] == state["news"]["placeholders"] == ["123"]
        assert state["mobile_checks"]["nav_visible"] and state["mobile_checks"]["missing_stylesheets"] == 1
        assert state["mobile_checks"]["pending_visible_images"] == 0
        page.evaluate("document.images[0].style.left='20px'")
        assert json.loads(page.evaluate(READ_PAGE))["mobile_checks"]["pending_visible_images"] == 1
        browser.close()


def test_initial_evidence_preserved_if_list_changes_or_tab_fails(monkeypatch):
    from app.qa_agent.mobile_page import READ_PAGE, capture, same_origin
    from app.services.eval.mobile_h5 import compare_news

    assert same_origin("about:blank", "about:blank")
    assert not same_origin("about:blank", "https://example.test/")
    url = "https://example.test/q/news"
    obs = {}
    samples = iter(["basketball", "basketball", "football"])
    images = iter([b"mixed", b"clean"])

    async def evaluate(script):
        if script != READ_PAGE:
            raise TimeoutError()
        key = next(samples)
        return json.dumps(
            dict(
                final_url=url,
                visible=True,
                news=dict(path="/q/news", sport="football", locale="en", ids=[key], placeholders=[]),
                mobile_checks=dict(
                    pending_visible_images=int(key == "basketball"), nav_visible=True, missing_stylesheets=0
                ),
            )
        )

    async def screenshot(_):
        return next(images)

    async def no_wait(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    asyncio.run(capture(obs, url, evaluate, screenshot, news=True))
    assert obs["phase_screenshots"] == {"initial": b"mixed"}
    phases = compare_news(obs["news_views"], {"football": ["football"], "basketball": ["basketball"]})
    assert [p["status"] for p in phases] == ["FAIL", "BLOCKED", "BLOCKED"]


def test_unavailable_reference_and_unknown_id_never_pass():
    from app.services.eval.mobile_h5 import compare_news

    views = _visit("https://example.test/q/news", client_target="ios_real_safari", news=True)["news_views"]
    assert all(p["status"] == "BLOCKED" for p in compare_news(views, {"football": ["football"]}))
    views[0]["ids"] = ["new"]
    assert compare_news(views, {"football": ["football"], "basketball": ["basketball"]})[0]["status"] == "BLOCKED"
