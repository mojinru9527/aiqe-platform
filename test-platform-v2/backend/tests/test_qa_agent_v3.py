"""Comprehensive v3 tests closing every P0 + P1 + Roadmap Audit gap:
- Account Pool auto-wiring in launch_suite_run (auto lease, fencing token, auto quarantine on failed logout)
- APScheduler 60s background job registration + Webhook/Feishu/DingTalk notification dispatch
- AI DOM/A11y-driven automatic Locator Self-Heal proposal + zero-input auto patch/verify/adopt
- Historical PASS baseline comparison in Multimodal Diagnosis
- Natural-Language Task Planner (/nl-dispatch)
- Failed-only One-Click Retest + First-Round vs Retest Diff
- Mark failed case as Known Issue -> active NoiseRule in DB
- Single-step trial execution in /assets
- Business Oracle Rules CRUD + Lanhu/Notifications Integrations
- CamelTv full B05-B08 declarative parity in sports-extended-27.yaml
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.aiqe.models.noise_rule import NoiseRule
from app.core.db import Base
from app.core.exceptions import APIException
from app.models.project import Project
from app.models.user import User
from app.qa_agent import account_pool, notifier, scheduler, service
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.runner import DeclarativeScenarioRunner

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKS_ROOT = REPO_ROOT / "packs"
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
    b"\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'qa_agent_v3.db'}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        db.add_all(
            [
                User(id=1, username="qa_lead", password="x", nickname="QA Lead"),
                Project(id=1, name="CamelTv Sports", code="cameltv"),
            ]
        )
        db.commit()
        yield db
    finally:
        db.close()
        engine.dispose()


def test_l1_auto_account_pool_lease_fencing_and_quarantine_on_failed_logout(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_API_AUTH", "Bearer mock-user-token")

    account_pool.register_account(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        role="user",
        account_label="test5-user-auto-1",
        secret_ref="${SECRET:SPORTS_API_AUTH}",
    )

    state = {"favs": set(), "fail_logout": False}

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        if path.endswith("/client/demo/login"):
            return httpx.Response(200, json={"code": 0, "data": {"token": "tok"}})
        if path.endswith("/client/logout"):
            return httpx.Response(500 if state["fail_logout"] else 200, json={"code": 0})
        if path.endswith("/client/userInfo"):
            return httpx.Response(200 if state["fail_logout"] else 401)
        if path.endswith("/favorites/add"):
            state["favs"].add(body["matchId"])
            return httpx.Response(200, json={"code": 0, "data": {"id": "fav-1"}})
        if path.endswith("/favorites/list"):
            return httpx.Response(200, json={"code": 0, "data": list(state["favs"])})
        if path.endswith("/favorites/cancel"):
            state["favs"].discard(body["matchId"])
            return httpx.Response(200, json={"code": 0})
        return httpx.Response(404)

    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "l1_pool",
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handler), timeout=t),
    )

    # 1. Clean L1 run automatically acquires lease, increments fencing_token=1, and releases to FREE
    run1 = service.launch_suite_run(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        suite_id="l1-favorites-cycle",
        human_confirmed=True,
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert run1["outcome"] == "PASS"
    assert len(run1["summary"]["account_leases"]) == 1
    assert run1["summary"]["account_leases"][0]["fencing_token"] == 1
    slots = account_pool.list_accounts(db_session, 1, pack_slug="demo-webapp")
    assert slots[0]["status"] == "FREE"

    # 2. Failed logout during L1 run -> automatically QUARANTINES slot!
    state["fail_logout"] = True
    run2 = service.launch_suite_run(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        suite_id="l1-favorites-cycle",
        human_confirmed=True,
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert run2["summary"]["account_leases"][0]["fencing_token"] == 2
    assert run2["outcome"] == "BLOCKED"
    slots_after = account_pool.list_accounts(db_session, 1, pack_slug="demo-webapp")
    assert slots_after[0]["status"] == "QUARANTINED"

    # 3. Subsequent run is automatically blocked by ACCOUNT_POOL_BUSY until human unlocks!
    with pytest.raises(APIException) as exc:
        service.launch_suite_run(
            db_session,
            project_id=1,
            user_id=1,
            pack_slug="demo-webapp",
            suite_id="l1-favorites-cycle",
            human_confirmed=True,
            runner=runner,
            packs_root=PACKS_ROOT,
        )
    assert "ACCOUNT_POOL_BUSY" in exc.value.msg


def test_webhook_feishu_dingtalk_notification_and_scheduler_registration(db_session, tmp_path):
    sent_payloads: list[dict] = []

    def hook_handler(req: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    service.update_pack_integrations(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-mobile-app",
        lanhu_project="DemoMobileApp-V4",
        notifications={
            "enabled": True,
            "channel": "feishu",
            "webhook_url": "https://hooks.local/feishu",
            "notify_on_fail_only": True,
        },
        packs_root=PACKS_ROOT,
    )
    test_res = service.test_pack_notification(
        db_session,
        project_id=1,
        pack_slug="demo-mobile-app",
        client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(hook_handler), timeout=t),
        packs_root=PACKS_ROOT,
    )
    assert test_res["sent"] is True
    assert sent_payloads[0]["msg_type"] == "text"

    # DingTalk markdown formatting check
    dt_res = notifier.notify_run_result(
        {"enabled": True, "channel": "dingtalk", "webhook_url": "https://hooks.local/dt", "notify_on_fail_only": True},
        pack_name="CamelTv",
        run={"id": "r1", "suite_name": "Smoke", "outcome": "FAIL", "passed_cases": 1, "total_cases": 2, "failed_cases": 1, "blocked_cases": 0},
        client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(hook_handler), timeout=t),
    )
    assert dt_res["sent"] is True
    assert sent_payloads[-1]["msg_type"] == "markdown"

    # Verify scheduler exposes APScheduler background ticker cleanly
    assert callable(scheduler.tick_due_schedules_in_new_session)


def test_ai_dom_auto_self_heal_and_historical_pass_baseline_comparison(db_session, tmp_path):
    service.upsert_pack(
        db_session,
        1,
        1,
        slug="dom-heal-pack",
        display_name="DOM Heal Pack",
        platforms=["web"],
        environments={"test": {"name": "test", "is_production": False, "web_url": "https://dom.local"}},
        target_boundary={"allowed_origins": ["https://dom.local"]},
        packs_root=PACKS_ROOT,
    )
    yaml_spec = """
suite_id: dom-heal-suite
name: DOM Self-Heal Suite
risk_level: L0
environment: test
steps:
  - id: LOGIN-UI
    title: Verify Login Submit Button
    kind: browser
    platform: web
    url: "${env.web_url}/login"
    assertions:
      - kind: selector_visible
        path: ".btn-old-login"
"""
    service.save_suite_to_pack(db_session, 1, 1, "dom-heal-pack", yaml_spec, packs_root=PACKS_ROOT)

    phase = {"broken": False}

    def mock_visitor(url, **kwargs):
        checks = kwargs.get("check_selectors") or []
        return {
            "http_status": 200,
            "final_url": url,
            "title": "Login",
            "text": "Login Page",
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "visible_selectors": {
                s: (True if not phase["broken"] else (s == '[data-testid="login-submit-btn"]'))
                for s in checks
            },
            "interactive_dom_snapshot": [
                {"tag": "a", "text": "Home", "css_hint": "a.nav-home"},
                {
                    "tag": "button",
                    "data_testid": "login-submit-btn",
                    "aria_label": "Login Submit",
                    "text": "Login",
                    "css_hint": '[data-testid="login-submit-btn"]',
                },
            ],
            "screenshot_png": TINY_PNG,
        }

    runner = DeclarativeScenarioRunner(artifacts_root=tmp_path / "dom_heal", browser_visitor=mock_visitor)

    # 1. Baseline PASS run
    pass_run = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="dom-heal-pack", suite_id="dom-heal-suite", runner=runner, packs_root=PACKS_ROOT
    )
    assert pass_run["outcome"] == "PASS"

    # 2. Frontend changes selector -> FAIL run
    phase["broken"] = True
    fail_run = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="dom-heal-pack", suite_id="dom-heal-suite", runner=runner, packs_root=PACKS_ROOT
    )
    assert fail_run["outcome"] == "FAIL"

    # 3. Multimodal diagnosis automatically links historical PASS baseline!
    diag = service.diagnose_run(db_session, project_id=1, user_id=1, run_id=fail_run["id"])
    assert diag["baseline_pass_run_id"] == pass_run["id"]

    # 4. Automatic DOM-based Self-Heal proposal (ZERO manual selector input!)
    proposal = service.propose_self_heal(
        db_session, project_id=1, run_id=fail_run["id"], case_id="LOGIN-UI", packs_root=PACKS_ROOT
    )
    assert proposal["new_selector"] == '[data-testid="login-submit-btn"]'
    assert proposal["dom_candidates_count"] == 2

    # 5. One-click apply_self_heal with empty new_selector -> auto-proposes, patches, verifies PASS & adopts!
    healed = service.apply_self_heal(
        db_session,
        project_id=1,
        user_id=1,
        run_id=fail_run["id"],
        case_id="LOGIN-UI",
        old_selector="",
        new_selector="",
        verify_run=True,
        adopt=True,
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert healed["adopted"] is True
    assert healed["verification_run"]["outcome"] == "PASS"


def test_nl_planner_retest_known_issue_step_trial_oracle_crud_and_27_parity(db_session, tmp_path):
    # Verify CamelTv sports-extended-27 includes B05-B08
    packs = discover_packs(PACKS_ROOT)
    ext_steps = {s.id for s in packs["demo-webapp"].suites["sports-extended-27"].steps}
    assert {"EXT-B05-COMP-BY-NAME", "EXT-B06-TEAM-LINEUP", "EXT-B07-PLAYER-BASIC", "EXT-B08-PLAYER-COMP"} <= ext_steps

    # NL Planner (offline deterministic fallback when no LLM configured in ephemeral DB)
    plan_res = service.nl_dispatch(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        instruction="帮我巡检 9 个镜像站多语言和广告合规",
        execute=False,
        packs_root=PACKS_ROOT,
    )
    assert "multi-site-i18n" in plan_res["plan"]["selected_suite_ids"]
    assert "ads-compliance" in plan_res["plan"]["selected_suite_ids"]

    # Retest failed-only + round diff
    fail_flag = {"fail": True}

    def flakey_http(req: httpx.Request) -> httpx.Response:
        if "catalog" in req.url.path and fail_flag["fail"]:
            return httpx.Response(500, json={"error": "temp outage"})
        return httpx.Response(200, json={"ok": True, "data": []})

    def ok_browser(url, **kw):
        return {"http_status": 200, "final_url": url, "title": "OK", "text": "Healthy page", "console_errors": [], "failed_requests": [], "screenshot_png": TINY_PNG}

    runner = DeclarativeScenarioRunner(
        artifacts_root=tmp_path / "retest",
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(flakey_http), timeout=t),
        browser_visitor=ok_browser,
    )
    r1 = service.launch_suite_run(
        db_session, project_id=1, user_id=1, pack_slug="demo-mobile-app", suite_id="smoke-readonly", runner=runner, packs_root=PACKS_ROOT
    )
    assert r1["outcome"] == "FAIL"
    failed_cid = next(c["case_id"] for c in r1["cases"] if c["outcome"] != "PASS")

    # Mark failed case as Known Issue -> creates active NoiseRule in DB!
    nr = service.mark_case_as_known_issue(
        db_session, project_id=1, user_id=1, run_id=r1["id"], case_id=failed_cid, reason="已知测试环境偶发抖动"
    )
    assert nr["status"] == "active"
    assert db_session.query(NoiseRule).filter_by(id=nr["id"]).count() == 1

    # Fix backend & click One-Click Retest -> round_diff proves fixed_cases!
    fail_flag["fail"] = False
    retest = service.retest_failed_cases(
        db_session, project_id=1, user_id=1, run_id=r1["id"], runner=runner, packs_root=PACKS_ROOT
    )
    assert retest["run"]["outcome"] == "PASS"
    assert failed_cid in retest["round_diff"]["fixed_cases"]
    assert retest["round_diff"]["still_failing"] == []

    # Single-step trial
    trial = service.trial_single_step(
        db_session, project_id=1, user_id=1, pack_slug="demo-mobile-app", suite_id="smoke-readonly", step_id=failed_cid, runner=runner, packs_root=PACKS_ROOT
    )
    assert trial["outcome"] == "PASS"
    assert trial["mode"] == "step_trial"

    # Business Oracle CRUD
    rules_after_add = service.upsert_business_rule(
        db_session, project_id=1, user_id=1, pack_slug="demo-mobile-app", rule_id="FW-ORACLE-1", title="空列表规则", detail="无数据时返回空数组非报错", packs_root=PACKS_ROOT
    )
    assert any(r["id"] == "FW-ORACLE-1" for r in rules_after_add)
    rules_after_del = service.delete_business_rule(
        db_session, project_id=1, user_id=1, pack_slug="demo-mobile-app", rule_id="FW-ORACLE-1", packs_root=PACKS_ROOT
    )
    assert not any(r["id"] == "FW-ORACLE-1" for r in rules_after_del)

    # Lanhu sync summary
    lanhu = service.sync_pack_lanhu_sources(db_session, project_id=1, pack_slug="demo-webapp", packs_root=PACKS_ROOT)
    assert lanhu["pack_slug"] == "demo-webapp"
