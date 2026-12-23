"""Comprehensive v2 tests covering Milestones 1-5 & Stage 4 Multi-Project Reuse:
- AIQE tool_impls project-scoped OpenAPI & real run evidence
- Preflight readiness (READY/DEGRADED/BLOCKED, zero secret leak)
- Account Pool leasing, fencing token, TTL reclamation, auto-quarantine & human unlock
- All 3 CamelTv L1 controlled-write suites (write -> verify -> guaranteed finally rollback)
- Slow-Track AI Exploratory Agent (real local HTTP + Playwright Chromium) & YAML crystallization
- Locator Self-Heal diff, verification rerun & adoption
- Native Declarative Scheduler (autonomy, trigger, max_runs exhaustion, tick)
- Project Sources, Cancel Run, Markdown Export
- Stage 4 Zero-Code Multi-Project Reuse Proof on `packs/demo-mobile-app/`
- Alembic migration `20261209_qa_agent_v2` round-trip verification
"""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.aiqe.models.artifact import RunArtifact
from app.aiqe.models.run import NodeRun, RunAssertionResult, StepAttempt, TestRun
from app.aiqe.services.tool_impls import read_openapi, read_run_evidence
from app.core.db import Base
from app.core.exceptions import APIException
from app.models.api_asset import ApiEndpoint
from app.models.defect import Defect
from app.models.project import Project
from app.models.qa_agent import QaAgentAccountLease, QaAgentSchedule
from app.models.requirement import RequirementDocument
from app.models.user import User
from app.qa_agent import account_pool, scheduler, service
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.runner import DeclarativeScenarioRunner

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
PACKS_ROOT = REPO_ROOT / "packs"
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
    b"\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'qa_agent_v2.db'}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        db.add_all(
            [
                User(id=1, username="qa_lead", password="x", nickname="QA Lead"),
                Project(id=1, name="CamelTv Sports", code="cameltv"),
                Project(id=2, name="DemoMobileApp", code="demo-mobile-app"),
            ]
        )
        db.commit()
        yield db
    finally:
        db.close()
        engine.dispose()


def test_aiqe_tool_impls_project_openapi_and_real_run_evidence(db_session):
    db_session.add(
        ApiEndpoint(
            project_id=1,
            service_id=1,
            method="GET",
            path="/camel-service/ee/sports_live/home_match",
            summary="Fetch football matches",
        )
    )
    run = TestRun(
        id="run-ev-1",
        project_id=1,
        run_key="RUN-EV-1",
        source_type="api",
        status="COMPLETED",
        outcome="FAIL",
    )
    db_session.add(run)
    db_session.flush()
    node = NodeRun(
        id="node-ev-1",
        run_id=run.id,
        node_key="S01_match_list",
        driver_key="http",
        status="FAILED",
    )
    db_session.add(node)
    db_session.flush()
    attempt = StepAttempt(
        id="att-1",
        node_run_id=node.id,
        step_key="S01_step",
        attempt_no=1,
        status="FAILED",
    )
    db_session.add(attempt)
    db_session.flush()
    db_session.add(
        RunAssertionResult(
            id="asrt-1",
            step_attempt_id=attempt.id,
            assertion_key="code_eq_0",
            assertion_type="json_path",
            oracle_layer="STD",
            oracle_ref="camel-service",
            expected_json={"code": 0},
            actual_json={"code": 50001},
            status="FAIL",
            error_message="Unexpected code=50001",
        )
    )
    db_session.add(
        RunArtifact(
            id="art-1",
            run_id=run.id,
            node_run_id=node.id,
            project_id=1,
            artifact_type="SCREENSHOT",
            storage_uri="runs/run-ev-1/shot.png",
            mime_type="image/png",
            size_bytes=1234,
            sha256="a" * 64,
            redaction_status="sanitized",
        )
    )
    db_session.commit()

    openapi_res = read_openapi(db_session, project_id=1)
    assert openapi_res["source"] == "project_api_endpoints"
    assert openapi_res["path_count"] == 1
    assert openapi_res["items"][0]["path"] == "/camel-service/ee/sports_live/home_match"

    ev = read_run_evidence(db_session, project_id=1, run_id="run-ev-1")
    assert ev["outcome"] == "FAIL"
    assert len(ev["failed_nodes"]) == 1
    assert ev["failed_nodes"][0]["node_key"] == "S01_match_list"
    assert len(ev["failed_assertions"]) == 1
    assert ev["failed_assertions"][0]["key"] == "code_eq_0"
    assert len(ev["artifacts"]) == 1
    assert ev["artifacts"][0]["artifact_type"] == "SCREENSHOT"


def test_preflight_ready_degraded_blocked_without_secret_leakage(db_session, monkeypatch):
    secret_val = "SUPER_SECRET_COOKIE_XYZ_987654"
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", secret_val)
    monkeypatch.setenv("SPORTS_API_AUTH", "Bearer TOP_SECRET_JWT_ABC")

    # 1. Reachable URLs -> READY or DEGRADED (if no AI config)
    ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))
    res_ok = service.preflight_pack(
        db_session,
        1,
        "demo-webapp",
        environment="test",
        client_factory=lambda t: httpx.Client(transport=ok_transport, timeout=t),
        packs_root=PACKS_ROOT,
    )
    assert res_ok["ok"] is True
    assert res_ok["status"] in {"READY", "DEGRADED"}
    assert secret_val not in json.dumps(res_ok)
    assert "TOP_SECRET_JWT_ABC" not in json.dumps(res_ok)

    # 2. Unreachable web/api -> BLOCKED
    def _fail(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    res_bad = service.preflight_pack(
        db_session,
        1,
        "demo-webapp",
        environment="test",
        client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(_fail), timeout=t),
        packs_root=PACKS_ROOT,
    )
    assert res_bad["ok"] is False
    assert res_bad["status"] == "BLOCKED"
    assert len(res_bad["unblock_actions"]) >= 1


def test_account_pool_exclusive_lease_fencing_ttl_quarantine_and_unlock(db_session):
    reg = account_pool.register_account(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        role="user",
        account_label="test5-user-slot-1",
        secret_ref="${SECRET:SPORTS_API_AUTH}",
    )
    assert reg["status"] == "FREE"

    # Run 1 acquires exclusive lease
    lease1 = account_pool.acquire_lease(
        db_session, project_id=1, pack_slug="demo-webapp", role="user", run_id="run-1", ttl_seconds=120
    )
    assert lease1["status"] == "LEASED"
    assert lease1["fencing_token"] == 1
    assert account_pool.verify_fencing_token(db_session, lease_id=lease1["id"], run_id="run-1", fencing_token=1) is True

    # Run 2 concurrently tries to lease -> rejected with ACCOUNT_POOL_BUSY
    with pytest.raises(APIException) as exc_busy:
        account_pool.acquire_lease(
            db_session, project_id=1, pack_slug="demo-webapp", role="user", run_id="run-2", ttl_seconds=120
        )
    assert "ACCOUNT_POOL_BUSY" in exc_busy.value.msg

    # Simulate TTL expiration -> Run 2 reclaims lease with fencing_token=2
    row = db_session.get(QaAgentAccountLease, lease1["id"])
    row.leased_until = datetime.now(UTC) - timedelta(seconds=10)
    db_session.flush()

    lease2 = account_pool.acquire_lease(
        db_session, project_id=1, pack_slug="demo-webapp", role="user", run_id="run-2", ttl_seconds=120
    )
    assert lease2["fencing_token"] == 2
    assert lease2["holder_run_id"] == "run-2"
    # Stale Run 1 is rejected!
    assert account_pool.verify_fencing_token(db_session, lease_id=lease1["id"], run_id="run-1", fencing_token=1) is False
    with pytest.raises(APIException) as exc_stale:
        account_pool.release_lease(
            db_session, lease_id=lease1["id"], run_id="run-1", fencing_token=1, logout_verified=True
        )
    assert "STALE_FENCING_TOKEN" in exc_stale.value.msg

    # Run 2 releases WITHOUT logout verification -> auto QUARANTINED!
    rel_q = account_pool.release_lease(
        db_session, lease_id=lease2["id"], run_id="run-2", fencing_token=2, logout_verified=False, error_note="logout 500"
    )
    assert rel_q["status"] == "QUARANTINED"

    # Run 3 cannot lease a quarantined account
    with pytest.raises(APIException):
        account_pool.acquire_lease(db_session, project_id=1, pack_slug="demo-webapp", role="user", run_id="run-3")

    # Human operator unlocks after inspection
    unlocked = account_pool.unlock_account(
        db_session, project_id=1, lease_id=lease2["id"], user_id=1, note="Verified session cleared in admin"
    )
    assert unlocked["status"] == "FREE"
    assert unlocked["last_logout_verified"] is True


def test_three_cameltv_l1_suites_write_verify_and_guaranteed_rollback(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_API_AUTH", "Bearer mock-user-token")
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", "JSESSIONID=mock-admin-session")

    state: dict[str, object] = {
        "favorites": set(),
        "feedbacks": {},
        "news": {},
        "logout_calls": 0,
        "fail_news_detail": False,
    }

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body = json.loads(req.content.decode("utf-8")) if req.content else {}

        if path.endswith("/client/demo/login"):
            return httpx.Response(200, json={"code": 0, "data": {"token": "mock-jwt"}})
        if path.endswith("/client/logout") or path.endswith("/logout"):
            state["logout_calls"] = int(state["logout_calls"]) + 1
            return httpx.Response(200, json={"code": 0})
        if path.endswith("/client/userInfo"):
            return httpx.Response(401)

        # 1. Favorites L1 cycle
        if path.endswith("/favorites/add"):
            state["favorites"].add(body["matchId"])
            return httpx.Response(200, json={"code": 0, "data": {"id": "fav-101"}})
        if path.endswith("/favorites/list"):
            return httpx.Response(200, json={"code": 0, "data": list(state["favorites"])})
        if path.endswith("/favorites/cancel"):
            state["favorites"].discard(body["matchId"])
            return httpx.Response(200, json={"code": 0})

        # 2. Feedback L1 validation & archive
        if path.endswith("/feedback/list_qa"):
            return httpx.Response(200, json={"code": 0, "data": list(state["feedbacks"])})
        if path.endswith("/feedback/submit"):
            if not body.get("content"):
                return httpx.Response(422, json={"code": 422, "msg": "content cannot be empty"})
            fid = "fb-202"
            state["feedbacks"][fid] = body["content"]
            return httpx.Response(200, json={"code": 0, "data": {"id": fid}})
        if path.endswith("/feedback/archive"):
            state["feedbacks"].pop(body.get("id"), None)
            return httpx.Response(200, json={"code": 0})

        # 3. Admin news create -> public detail sync -> rollback
        if path.endswith("/News/list_qa"):
            return httpx.Response(200, json={"code": 0, "data": list(state["news"])})
        if path.endswith("/News/create_qa"):
            nid = "news-303"
            state["news"][nid] = body["title"]
            return httpx.Response(200, json={"code": 0, "data": {"id": nid, "title": body["title"]}})
        if path.endswith("/news/detail"):
            if state["fail_news_detail"]:
                return httpx.Response(500, json={"code": 500, "msg": "injected sync failure"})
            nid = req.url.params.get("id")
            return httpx.Response(200, json={"code": 0, "data": {"id": nid, "title": state["news"].get(nid, "")}})
        if path.endswith("/News/unpublish_qa"):
            state["news"].pop(body.get("id"), None)
            return httpx.Response(200, json={"code": 0})

        return httpx.Response(404, json={"code": 404})

    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "l1_artifacts",
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handler), timeout=t),
    )

    for suite_id in ("l1-favorites-cycle", "l1-feedback-validation", "l1-admin-news-sync-rollback"):
        # Without human_confirmed -> PENDING_CONFIRM
        pending = service.launch_suite_run(
            db_session, project_id=1, user_id=1, pack_slug="demo-webapp", suite_id=suite_id, runner=runner, packs_root=PACKS_ROOT
        )
        assert pending["approval_status"] == "PENDING"
        assert pending["status"] == "PENDING_CONFIRM"

        # With human_confirmed=True -> executes & rolls back
        ok = service.launch_suite_run(
            db_session,
            project_id=1,
            user_id=1,
            pack_slug="demo-webapp",
            suite_id=suite_id,
            human_confirmed=True,
            runner=runner,
            packs_root=PACKS_ROOT,
        )
        assert ok["outcome"] == "PASS", f"{suite_id} failed: {ok['cases']}"
        assert ok["summary"]["teardown_count"] == 1
        assert ok["summary"]["teardown_verified"] is True

    # Verify ALL written data was rolled back cleanly!
    assert len(state["favorites"]) == 0
    assert len(state["feedbacks"]) == 0
    assert len(state["news"]) == 0

    # Template hash reuse: second run of l1-favorites-cycle auto-approves without human_confirmed!
    reuse = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="demo-webapp", suite_id="l1-favorites-cycle", runner=runner, packs_root=PACKS_ROOT
    )
    assert reuse["outcome"] == "PASS"
    assert reuse["approval_status"] in {"APPROVED", "AUTO_APPROVED"}

    # Fault injection: even when intermediate news sync step FAILS, finally rollback MUST still delete created news!
    state["fail_news_detail"] = True
    failed_run = service.launch_suite_run(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        suite_id="l1-admin-news-sync-rollback",
        human_confirmed=True,
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert failed_run["outcome"] == "FAIL"
    assert failed_run["summary"]["teardown_verified"] is True
    assert len(state["news"]) == 0  # Rollback proved!


def test_explorer_real_local_http_and_crystallize_to_passing_yaml(db_session, tmp_path):
    pages = {
        "/": (
            200,
            "<html><head><title>Local QA Home</title></head>"
            "<body><h1>Welcome to Local QA Platform Home</h1>"
            "<p>This healthy homepage renders full content for automated exploratory testing.</p>"
            "<input type='button' class='modal-close' value='Close' disabled>"
            "<a href='/about'>About</a><a href='/broken'>Broken</a></body></html>",
        ),
        "/about": (
            200,
            "<html><head><title>About Page</title></head>"
            "<body><h1>About Us</h1><p>Clean healthy page with rich product description and documentation.</p></body></html>",
        ),
        "/broken": (
            200,
            "<html><head><title>Broken Page</title></head>"
            "<body><h1>Broken Demo Page</h1><p>This page intentionally injects an undefined iframe and console error.</p>"
            "<iframe src='https://undefined/bad'></iframe>"
            "<script>console.error('Uncaught demo failure');</script></body></html>",
        ),
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            code, html = pages.get(self.path, (404, "Not Found"))
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format, *args):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{port}"
        service.upsert_pack(
            db_session,
            2,
            1,
            slug="local-explore-demo",
            display_name="Local Explore Demo",
            platforms=["web"],
            environments={"test": {"name": "test", "is_production": False, "web_url": base_url}},
            target_boundary={"allowed_origins": [base_url]},
            packs_root=PACKS_ROOT,
        )

        # Real Playwright Chromium exploratory crawl!
        exp_run = service.launch_exploration(
            db_session,
            project_id=2,
            user_id=1,
            pack_slug="local-explore-demo",
            start_url=f"{base_url}/",
            max_pages=4,
            artifacts_root=tmp_path / "exp_art",
            packs_root=PACKS_ROOT,
        )
        assert exp_run["mode"] == "explore"
        assert exp_run["total_cases"] == 3
        assert exp_run["passed_cases"] == 2  # / and /about
        assert exp_run["failed_cases"] == 1  # /broken caught undefined iframe + console error!
        assert len(exp_run["artifacts"]) >= 3  # Real PNG screenshots saved
        first_page = next((tmp_path / "exp_art").rglob("EXP-01_explore_obs.json"))
        observation = json.loads(first_page.read_text(encoding="utf-8"))
        assert observation["dismissed_overlays"] == 0
        assert observation["interaction_warnings"] == [
            {"action": "dismiss_overlay", "selector": ".modal-close", "error": "TimeoutError"}
        ]

        # Crystallize healthy journeys into a reusable YAML regression suite
        cryst = service.crystallize_exploration(
            db_session,
            project_id=2,
            user_id=1,
            run_id=exp_run["id"],
            suite_id="crystallized-smoke",
            save_to_pack=True,
            packs_root=PACKS_ROOT,
        )
        assert cryst["saved"] is True
        assert "crystallized-smoke" in cryst["yaml"]

        # Re-run the crystallized YAML suite with real Playwright Chromium -> 100% PASS!
        re_run = service.launch_suite_run(
            db_session,
            project_id=2,
            user_id=1,
            pack_slug="local-explore-demo",
            suite_id="crystallized-smoke",
            runner=DeclarativeScenarioRunner(artifacts_root=tmp_path / "cryst_art"),
            packs_root=PACKS_ROOT,
        )
        assert re_run["outcome"] == "PASS"
        assert re_run["passed_cases"] == 2
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_locator_self_heal_verify_and_adopt(db_session, tmp_path):
    service.upsert_pack(
        db_session,
        1,
        1,
        slug="heal-demo",
        display_name="Self Heal Demo",
        platforms=["web"],
        environments={"test": {"name": "test", "is_production": False, "web_url": "https://demo.local"}},
        target_boundary={"allowed_origins": ["https://demo.local"]},
        packs_root=PACKS_ROOT,
    )
    yaml_spec = """
suite_id: heal-suite
name: Selector Self-Heal Suite
risk_level: L0
environment: test
steps:
  - id: UI-01
    title: Check login button
    kind: browser
    platform: web
    url: "${env.web_url}/login"
    assertions:
      - kind: selector_visible
        path: ".btn-old-login"
"""
    service.save_suite_to_pack(db_session, 1, 1, "heal-demo", yaml_spec, packs_root=PACKS_ROOT)

    def mock_visitor(url, **kwargs):
        checks = kwargs.get("check_selectors") or []
        return {
            "http_status": 200,
            "final_url": url,
            "title": "Login",
            "text": "Login",
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "visible_selectors": {s: (s == "[data-testid='login-btn']") for s in checks},
            "screenshot_png": TINY_PNG,
        }

    runner = DeclarativeScenarioRunner(artifacts_root=tmp_path / "heal", browser_visitor=mock_visitor)
    fail_run = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="heal-demo", suite_id="heal-suite", runner=runner, packs_root=PACKS_ROOT
    )
    assert fail_run["outcome"] == "FAIL"

    healed = service.apply_self_heal(
        db_session,
        project_id=1,
        user_id=1,
        run_id=fail_run["id"],
        case_id="UI-01",
        old_selector=".btn-old-login",
        new_selector="[data-testid='login-btn']",
        verify_run=True,
        adopt=True,
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert healed["adopted"] is True
    assert ".btn-old-login" in json.dumps(healed["diff"])
    assert "[data-testid='login-btn']" in json.dumps(healed["diff"])
    assert healed["verification_run"]["outcome"] == "PASS"

    # Re-run adopted suite from pack -> PASS!
    rerun = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="heal-demo", suite_id="heal-suite", runner=runner, packs_root=PACKS_ROOT
    )
    assert rerun["outcome"] == "PASS"


def test_declarative_scheduler_autonomy_trigger_budget_and_tick(db_session, tmp_path):
    mock_http = httpx.MockTransport(lambda req: httpx.Response(200, json={"code": 0, "data": {"records": [{"id": 1, "name": "EPL"}]}}))
    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "sched",
        http_client_factory=lambda t: httpx.Client(transport=mock_http, timeout=t),
    )

    # L1 schedule without human_confirmed rejected
    with pytest.raises(APIException):
        scheduler.create_schedule(
            db_session,
            project_id=1,
            user_id=1,
            pack_slug="demo-webapp",
            suite_id="l1-favorites-cycle",
            name="Unconfirmed L1",
            human_confirmed=False,
            packs_root=PACKS_ROOT,
        )

    # L0 schedule allowed with max_runs=2
    sc = scheduler.create_schedule(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-mobile-app",
        suite_id="smoke-readonly",
        name="DemoMobileApp Hourly Smoke",
        interval_minutes=30,
        max_runs=2,
        packs_root=PACKS_ROOT,
    )
    assert sc["enabled"] is True

    # Manual trigger #1
    t1 = scheduler.trigger_schedule(
        db_session, project_id=1, user_id=1, schedule_id=sc["id"], runner=runner, packs_root=PACKS_ROOT
    )
    assert t1["schedule"]["total_runs"] == 1
    assert t1["schedule"]["enabled"] is True

    # Mark due & run tick_due_schedules -> triggers run #2 and auto-pauses at max_runs=2
    row = db_session.get(QaAgentSchedule, sc["id"])
    row.next_run_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.flush()
    ticked = scheduler.tick_due_schedules(db_session, project_id=1, runner=runner, packs_root=PACKS_ROOT)
    assert len(ticked) == 1
    assert ticked[0]["schedule"]["total_runs"] == 2
    assert ticked[0]["schedule"]["enabled"] is False

    # Trigger #3 blocked by budget exhaustion
    with pytest.raises(APIException) as exc_budget:
        scheduler.trigger_schedule(
            db_session, project_id=1, user_id=1, schedule_id=sc["id"], runner=runner, packs_root=PACKS_ROOT
        )
    assert "SCHEDULE_BUDGET_EXHAUSTED" in exc_budget.value.msg


def test_sources_cancel_and_markdown_export(db_session, tmp_path):
    db_session.add(ApiEndpoint(project_id=1, service_id=1, method="GET", path="/camel-service/ee/sports_live/hot_team", summary="Hot Team"))
    db_session.add(RequirementDocument(project_id=1, title="16.0.0 Basketball Spec", content="Basketball details"))
    db_session.commit()

    src = service.list_project_sources(db_session, 1, pack_slug="demo-webapp", packs_root=PACKS_ROOT)
    assert any(ep["path"] == "/camel-service/ee/sports_live/hot_team" for ep in src["endpoints"])
    assert any("Basketball" in r["title"] for r in src["requirements"])

    # Run a suite & export markdown
    mock_http = httpx.MockTransport(lambda req: httpx.Response(200, json={"code": 0, "data": []}))
    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "md",
        http_client_factory=lambda t: httpx.Client(transport=mock_http, timeout=t),
    )
    run = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="demo-mobile-app", suite_id="smoke-readonly", runner=runner, packs_root=PACKS_ROOT
    )
    md = service.export_run_markdown(db_session, 1, run["id"])
    assert md["filename"].endswith(".md")
    assert "# 验收与测试报告" in md["markdown"]

    canceled = service.cancel_run(db_session, 1, 1, run["id"])
    assert canceled["progress"]["cancel_requested"] is True


def test_stage4_demo_mobile_zero_code_reuse_e2e(db_session, tmp_path):
    """Stage 4 proof: onboard & run full Agent loop on `demo-mobile-app` pack with ZERO backend project code."""
    packs = discover_packs(PACKS_ROOT)
    assert "demo-mobile-app" in packs

    # 1. Preflight
    ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, text="<html><title>DemoMobileApp</title></html>"))
    pf = service.preflight_pack(
        db_session,
        2,
        "demo-mobile-app",
        client_factory=lambda t: httpx.Client(transport=ok_transport, timeout=t),
        packs_root=PACKS_ROOT,
    )
    assert pf["ok"] is True

    # 2. Run smoke suite where /api/health returns 500 to verify full diagnose -> L2 defect creation loop
    def fw_handler(req: httpx.Request) -> httpx.Response:
        if "health" in req.url.path:
            return httpx.Response(500, json={"error": "upstream db timeout"})
        return httpx.Response(200, text="<html><title>DemoMobileApp</title></html>")

    def fw_browser(url, **kwargs):
        return {
            "http_status": 200,
            "final_url": url,
            "title": "DemoMobileApp Home",
            "text": "DemoMobileApp",
            "console_errors": ["TypeError: cannot read properties of undefined"],
            "page_errors": [],
            "failed_requests": [],
            "screenshot_png": TINY_PNG,
        }

    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "fw_art",
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(fw_handler), timeout=t),
        browser_visitor=fw_browser,
    )
    run = service.launch_suite_run(
        db_session, project_id=2, user_id=1, pack_slug="demo-mobile-app", suite_id="smoke-readonly", runner=runner, packs_root=PACKS_ROOT
    )
    assert run["outcome"] == "FAIL"

    # 3. AI Multimodal Diagnosis (heuristic fallback when no live key configured)
    diag = service.diagnose_run(db_session, project_id=2, user_id=1, run_id=run["id"])
    assert diag["root_cause_category"]
    assert diag["defect_draft"] is not None

    # 4. L2 Defect creation after human confirmation
    defect = service.create_defect_for_run(
        db_session,
        project_id=2,
        user_id=1,
        run_id=run["id"],
        title=diag["defect_draft"]["title"],
        description=diag["defect_draft"]["description"],
        severity="P1",
        human_confirmed=True,
    )
    assert defect["defect_id"]
    assert db_session.query(Defect).filter_by(project_id=2).count() == 1


def test_alembic_v2_migration_roundtrip(tmp_path):
    db_file = tmp_path / "alembic_v2.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    env = {**os.environ, "DATABASE_URL": db_url}

    # Upgrade to head + idempotent re-run
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(BACKEND_ROOT), env=env, check=True)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(BACKEND_ROOT), env=env, check=True)
    eng = create_engine(db_url)
    insp = inspect(eng)
    tables = set(insp.get_table_names())
    assert {
        "qa_agent_packs",
        "qa_agent_runs",
        "qa_agent_generated_cases",
        "qa_agent_account_leases",
        "qa_agent_schedules",
    } <= tables
    run_cols = {c["name"] for c in insp.get_columns("qa_agent_runs")}
    assert "progress_json" in run_cols
    eng.dispose()

    # Downgrade one step & re-upgrade cleanly
    subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261209_qa_agent_engine"],
        cwd=str(BACKEND_ROOT),
        env=env,
        check=True,
    )
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(BACKEND_ROOT), env=env, check=True)
    eng2 = create_engine(db_url)
    assert "qa_agent_account_leases" in set(inspect(eng2).get_table_names())
    eng2.dispose()
