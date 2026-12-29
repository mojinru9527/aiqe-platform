"""VNext.17 Kernel Closure & Full Persistence Tests (100% project-agnostic)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import qa_agent_governance, qa_agent_orchestrator, qa_agent_senior
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.deps import CurrentUser, get_current_user, require_project
from app.models.environment import Environment
from app.models.qa_agent import QaAgentPack
from app.models.business_revision import QaBusinessRevision, QaContractLibrary
from app.models.qa_governance import (
    QaDefectLedger,
    QaEvalRevision,
    QaHealPatchReview,
    QaKnowledgeFeedbackLog,
    QaOrchestrationSessionRecord,
    QaReleaseVersion,
    QaRunTrace,
)
from app.qa_agent import governance_store, orchestrator_service
from app.qa_agent.code_sandbox import CodeActSandboxRunner, SandboxHttpGuard
from app.qa_agent.dual_attribution import HostResourceSnapshot, run_live_dual_attribution_probe
from app.qa_agent.orchestrator import (
    SubGoalSpec,
    apply_clarifications,
    execute_frozen_plan,
    understand_and_plan,
)
from app.qa_agent.pack_loader import validate_pack_security
from app.qa_agent.risk_policy import evaluate_autonomy
from app.qa_agent.schema import (
    ActorSpec,
    AuthProfile,
    EnvironmentProfile,
    ProjectPackConfig,
    ScenarioActionSpec,
    ScenarioSpec,
    StepSpec,
    SuiteSpec,
    TargetBoundaryConfig,
)
from app.services import environment_service


def _build_pack(*, prod_write_mode: str = "STRICT_READONLY", canary_owned: bool = True, with_teardown: bool = True) -> ProjectPackConfig:
    teardown = (
        [
            ScenarioActionSpec(
                id="td-1",
                title="Delete canary item",
                primitive="http_call",
                actor="canary_bot",
                params={"method": "DELETE", "url": "${env.api_url}/api/items/1"},
            )
        ]
        if with_teardown
        else []
    )
    suite_teardown = (
        [
            StepSpec(
                id="td-http",
                title="Cleanup canary item",
                kind="http",
                method="DELETE",
                url="${env.api_url}/api/items/1",
                auth_profile="canary_bot",
            )
        ]
        if with_teardown
        else []
    )
    return ProjectPackConfig(
        slug="generic-closure-app",
        display_name="Generic Closure App",
        target_boundary=TargetBoundaryConfig(
            allowed_origins=["https://test.example.com", "https://api-test.example.com", "https://prod.example.com"],
            prod_origins=["https://prod.example.com"],
            denied_paths=["/pay", "/withdraw", "/refund"],
        ),
        environments={
            "test": EnvironmentProfile(
                name="test",
                web_url="https://test.example.com",
                api_url="https://api-test.example.com",
                is_production=False,
            ),
            "prod": EnvironmentProfile(
                name="prod",
                web_url="https://prod.example.com",
                api_url="https://prod.example.com",
                is_production=True,
                prod_write_mode=prod_write_mode,  # type: ignore[arg-type]
            ),
        },
        actors={
            "canary_bot": ActorSpec(
                actor_id="canary_bot",
                role="member",
                auth_profile="canary_bot",
                canary_owned=canary_owned,
            )
        },
        auth_profiles={
            "canary_bot": AuthProfile(
                name="canary_bot",
                kind="http_login",
                environments=["test", "prod"],
                login_url="${env.api_url}/api/login",
                secret_ref="${SECRET:CANARY_BOT_TOKEN}",
                canary_owned=canary_owned,
            )
        },
        scenarios={
            "canary_create_item": ScenarioSpec(
                scenario_id="canary_create_item",
                name="受控金丝雀写入与零残留验证",
                environment="prod",
                risk_level="L2",
                tags=["canary", "write", "mutation"],
                actors=["canary_bot"],
                steps=[
                    ScenarioActionSpec(
                        id="w-1",
                        title="Create canary item",
                        primitive="http_call",
                        actor="canary_bot",
                        params={"method": "POST", "url": "${env.api_url}/api/items"},
                    )
                ],
                teardown_steps=teardown,
            )
        },
        suites={
            "canary_write_suite": SuiteSpec(
                suite_id="canary_write_suite",
                name="Canary Write Suite",
                environment="prod",
                risk_level="L2",
                steps=[
                    StepSpec(
                        id="st-1",
                        title="Create item",
                        kind="http",
                        method="POST",
                        url="${env.api_url}/api/items",
                        auth_profile="canary_bot",
                    )
                ],
                teardown_steps=suite_teardown,
            )
        },
    )


def _make_memory_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for tbl in (
        Environment.__table__,
        QaAgentPack.__table__,
        QaReleaseVersion.__table__,
        QaOrchestrationSessionRecord.__table__,
        QaRunTrace.__table__,
        QaDefectLedger.__table__,
        QaHealPatchReview.__table__,
        QaKnowledgeFeedbackLog.__table__,
        QaEvalRevision.__table__,
        QaBusinessRevision.__table__,
        QaContractLibrary.__table__,
    ):
        tbl.create(bind=engine, checkfirst=True)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)


# ── 1. Environment prod_write_mode & Alembic Single-Head Round-Trip ─────────


def test_environment_prod_write_mode_persistence():
    SessionLocal = _make_memory_db()
    with SessionLocal() as db:
        created = environment_service.create_environment(
            db,
            project_id=7,
            data={"name": "生产环境", "env_type": "prod", "base_url": "https://prod.example.com"},
        )
        assert created["is_production"] is True
        assert created["prod_write_mode"] == "STRICT_READONLY"

        updated = environment_service.update_environment(
            db,
            env_id=created["id"],
            project_id=7,
            data={"prod_write_mode": "CONTROLLED_CANARY"},
        )
        assert updated is not None
        assert updated["prod_write_mode"] == "CONTROLLED_CANARY"

        reloaded = environment_service.get_environment(db, env_id=created["id"], project_id=7)
        assert reloaded is not None
        assert reloaded["prod_write_mode"] == "CONTROLLED_CANARY"


def test_alembic_vnext17_single_head_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_ini = backend_dir / "alembic.ini"
    db_file = tmp_path / "vnext17_alembic.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setattr(settings, "database_url", db_url)

    cfg = AlembicConfig(str(alembic_ini))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    script = ScriptDirectory.from_config(cfg)
    assert len(script.get_heads()) == 1
    assert script.get_heads()[0] == "20261229_contract_library"
    assert script.get_revision(script.get_heads()[0]).down_revision == "20261228_business_revision"
    assert script.get_revision("20261228_business_revision").down_revision == "20261228_v50_defect_scope"

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    insp = inspect(eng)
    assert "qa_eval_revisions" in insp.get_table_names()
    assert "qa_business_revision" in insp.get_table_names()
    assert "qa_contract_library" in insp.get_table_names()
    if "environment" in insp.get_table_names():
        env_cols = {c["name"] for c in insp.get_columns("environment")}
        assert "prod_write_mode" in env_cols

    command.downgrade(cfg, "20261223_vnext15_qa_governance")
    insp2 = inspect(eng)
    assert "qa_eval_revisions" not in insp2.get_table_names()
    assert "qa_business_revision" not in insp2.get_table_names()
    assert "qa_contract_library" not in insp2.get_table_names()

    command.upgrade(cfg, "head")
    insp3 = inspect(eng)
    assert "qa_eval_revisions" in insp3.get_table_names()
    assert "qa_business_revision" in insp3.get_table_names()
    assert "qa_contract_library" in insp3.get_table_names()
    eng.dispose()


# ── 2. Production CONTROLLED_CANARY End-to-End Wiring ───────────────────────


def test_prod_canary_pack_loader_and_risk_policy_wiring():
    strict_pack = _build_pack(prod_write_mode="STRICT_READONLY", canary_owned=True, with_teardown=True)
    assert any("forbids mutating" in v for v in validate_pack_security(strict_pack))
    dec_strict = evaluate_autonomy(strict_pack, strict_pack.suites["canary_write_suite"], environment="prod", human_confirmed=True)
    assert dec_strict.allowed is False
    assert any("PROD_WRITE_FORBIDDEN" in b for b in dec_strict.blocked_reasons)

    # Missing canary_owned must still fail-closed
    bad_actor_pack = _build_pack(prod_write_mode="CONTROLLED_CANARY", canary_owned=False, with_teardown=True)
    assert any("canary_owned" in v for v in validate_pack_security(bad_actor_pack))
    dec_bad_actor = evaluate_autonomy(bad_actor_pack, bad_actor_pack.suites["canary_write_suite"], environment="prod", human_confirmed=True)
    assert dec_bad_actor.allowed is False

    # Valid CONTROLLED_CANARY pack passes security validation & L2 human-confirmed autonomy
    canary_pack = _build_pack(prod_write_mode="CONTROLLED_CANARY", canary_owned=True, with_teardown=True)
    assert validate_pack_security(canary_pack) == []
    dec_pending = evaluate_autonomy(canary_pack, canary_pack.suites["canary_write_suite"], environment="prod", human_confirmed=False)
    assert dec_pending.allowed is False
    assert dec_pending.approval_status == "PENDING"
    dec_ok = evaluate_autonomy(canary_pack, canary_pack.suites["canary_write_suite"], environment="prod", human_confirmed=True)
    assert dec_ok.allowed is True
    assert dec_ok.approval_status == "APPROVED"


def test_orchestrator_prod_canary_and_auto_root_cause_drilldown():
    canary_pack = _build_pack(prod_write_mode="CONTROLLED_CANARY", canary_owned=True, with_teardown=True)
    session = understand_and_plan(canary_pack, "执行受控金丝雀写入与零残留验证", environment="prod")
    assert session.state == "CLARIFY"
    assert any(q.question_id == "confirm_prod_canary" for q in session.clarifications)

    frozen = apply_clarifications(canary_pack, session, {"confirm_prod_canary": "confirm_prod_canary"})
    assert frozen.state == "PLAN_FROZEN"

    # Must block without human_confirmed=True or with max_retries > 0
    with pytest.raises(PermissionError, match="PROD_CANARY_HUMAN_CONFIRM_REQUIRED"):
        asyncio.run(execute_frozen_plan(canary_pack, frozen, expected_plan_digest=frozen.plan_digest, human_confirmed=False))
    with pytest.raises(PermissionError, match="PROD_CANARY_RETRY_FORBIDDEN"):
        asyncio.run(
            execute_frozen_plan(
                canary_pack,
                frozen,
                expected_plan_digest=frozen.plan_digest,
                human_confirmed=True,
                max_retries=1,
            )
        )

    # Auto root-cause drilldown on FAIL + code_act_sandbox sub-goal mode
    test_pack = _build_pack(prod_write_mode="CONTROLLED_CANARY", canary_owned=True, with_teardown=True)
    s_test = understand_and_plan(test_pack, "探索验证鉴权状态", environment="test")
    s_test.sub_goals = [
        SubGoalSpec(
            sub_goal_id="SG-FAIL",
            title="鉴权接口校验",
            mode="code_act_sandbox",
            target_ref="sandbox:auth_check",
            risk_level="L0",
        )
    ]
    from app.qa_agent.orchestrator import _compute_plan_digest

    s_test.state = "PLAN_FROZEN"
    s_test.plan_digest = _compute_plan_digest(s_test)

    async def _failing_sandbox(_pack: ProjectPackConfig, _goal: SubGoalSpec) -> dict[str, Any]:
        return {
            "outcome": "FAIL",
            "reason": "HTTP 403 forbidden on /api/protected",
            "http_status": 403,
            "response_headers": {"x-request-id": "req-rc-999"},
            "response_body": '{"code": 403, "msg": "role permission denied"}',
        }

    done = asyncio.run(
        execute_frozen_plan(
            test_pack,
            s_test,
            expected_plan_digest=s_test.plan_digest,
            sandbox_runner=_failing_sandbox,
        )
    )
    assert done.state == "REPORT"
    assert done.report is not None
    assert len(done.report["findings"]) == 1
    finding = done.report["findings"][0]
    assert "root_cause_card" in finding
    assert finding["root_cause"]
    assert finding["fix_suggestion"]


# ── 3. Code-Act Sandbox Runtime Boundary Guard & Live Dual Attribution ──────


def test_code_act_sandbox_blocks_unauthorized_origin_and_emits_trace():
    guard = SandboxHttpGuard(allowed_origins=["https://test.example.com"])
    runner = CodeActSandboxRunner(guard, timeout_seconds=15)

    ok_res = runner.run(
        """
import json
emit_trace("probe-1", thought="check math", action={"op": "add"}, observation={"sum": 2}, status="PASS")
print(json.dumps({"ok": True}))
"""
    )
    assert ok_res.outcome == "PASS"
    assert len(ok_res.trace_steps) == 1
    assert ok_res.trace_steps[0].step_id == "probe-1"

    blocked_res = runner.run(
        """
import httpx
with httpx.Client() as c:
    c.get("https://evil.example.org/steal")
"""
    )
    assert blocked_res.outcome == "BLOCKED"
    assert "ORIGIN_NOT_ALLOWED" in blocked_res.blocked_reason


def test_live_dual_attribution_stops_on_429_and_enforces_host_guard():
    call_count = {"n": 0}

    def _mock_429_transport(request: httpx.Request) -> httpx.Response:
        if "ref.example.com" in str(request.url):
            return httpx.Response(200, json={"ok": True})
        call_count["n"] += 1
        if call_count["n"] >= 3:
            return httpx.Response(429, headers={"Retry-After": "15", "X-Request-Id": "rl-req-3"})
        return httpx.Response(200, headers={"X-Request-Id": f"rl-req-{call_count['n']}"})

    res = run_live_dual_attribution_probe(
        target_url="https://api-test.example.com/api/feed",
        reference_url="https://ref.example.com/health",
        ramp_steps=(1, 2, 4),
        expected_429_window=3,
        client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_mock_429_transport)),
        host_sampler=lambda: HostResourceSnapshot(cpu_percent=18.0, available_mem_mb=4096.0),
    )
    assert res["probe_meta"]["stopped_early_reason"] == "first_429_detected"
    assert res["probe_meta"]["executed_requests"] == 3
    assert res["report"]["verdict"] == "HEALTHY_WITHIN_BUDGET"
    assert res["report"]["rate_limit_observation"]["retry_after"] == "15"

    # Host saturation triggers immediate cutoff before sending requests
    res_sat = run_live_dual_attribution_probe(
        target_url="https://api-test.example.com/api/feed",
        client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_mock_429_transport)),
        host_sampler=lambda: HostResourceSnapshot(cpu_percent=96.0, available_mem_mb=128.0),
    )
    assert res_sat["probe_meta"]["executed_requests"] == 0
    assert res_sat["report"]["verdict"] == "CLIENT_OR_PROXY_SATURATION"

    # Denied path refused fail-closed
    with pytest.raises(PermissionError, match="DENIED_PATH_BLOCKED"):
        run_live_dual_attribution_probe(target_url="https://api-test.example.com/pay/checkout")


# ── 4. Playwright SPA Discovery Mode & Full API Persistence Round-Trips ─────


def test_spa_discovery_mode_merges_browser_rendered_dom():
    spa_shell = "<html><head><title>Loading...</title></head><body><div id='root'></div></body></html>"

    def _static_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=spa_shell)

    def _fake_browser(_url: str, _origin: str, _max: int) -> dict[str, Any]:
        return {
            "http_status": 200,
            "title": "Rendered SPA App",
            "routes": [{"url": "https://spa.example.com/dashboard", "path": "/dashboard"}],
            "controls": [{"tag": "button", "type": "button", "identifier": "run-btn", "selector": '[data-testid="run-btn"]', "aria_label": "Run"}],
            "xhr_urls": ["https://spa.example.com/api/v1/bootstrap"],
        }

    res = governance_store.discover_onboarding_site(
        target_url="https://spa.example.com/",
        use_browser=True,
        client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_static_transport)),
        browser_discover_fn=_fake_browser,
    )
    assert res["discovery_mode"] == "playwright_spa"
    assert res["title"] == "Rendered SPA App"
    assert any(r["path"] == "/dashboard" for r in res["discovered_routes"])
    assert "https://spa.example.com/api/v1/bootstrap" in res["discovered_xhr_endpoints"]


def test_vnext17_full_api_persistence_roundtrips(monkeypatch: pytest.MonkeyPatch):
    orchestrator_service.clear_sessions()
    SessionLocal = _make_memory_db()
    pack = _build_pack(prod_write_mode="CONTROLLED_CANARY", canary_owned=True, with_teardown=True)
    monkeypatch.setattr(orchestrator_service, "discover_packs", lambda: {pack.slug: pack})
    monkeypatch.setattr(qa_agent_governance, "discover_packs", lambda: {pack.slug: pack})
    monkeypatch.setattr(qa_agent_senior.service, "discover_packs", lambda *args: {pack.slug: pack})

    app = FastAPI()
    app.include_router(qa_agent_governance.router, prefix="/api/v1")
    app.include_router(qa_agent_senior.router, prefix="/api/v1")
    app.include_router(qa_agent_orchestrator.router, prefix="/api/v1")

    def _override_db():
        with SessionLocal() as db:
            yield db
            db.commit()

    def _override_user() -> CurrentUser:
        from types import SimpleNamespace

        return CurrentUser(
            user=SimpleNamespace(id=9, username="qa-closure", email="qa@example.com"),  # type: ignore[arg-type]
            permissions=["*"],
            project_id=7,
        )

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[require_project] = _override_user
    client = TestClient(app)

    # 1) Onboarding rules save + knowledge-feedback readback
    r_rules = client.post(
        "/api/v1/qa-agent/onboarding/rules",
        json={"pack_slug": pack.slug, "rules": ["鉴权失效必须返回 401", {"title": "严禁触碰资金路径", "detail": "拦截 /pay"}]},
    )
    assert r_rules.status_code == 200
    assert r_rules.json()["data"]["applied_count"] == 2

    r_fb = client.get(f"/api/v1/qa-agent/knowledge-feedback?pack_slug={pack.slug}")
    assert r_fb.status_code == 200
    assert r_fb.json()["data"]["total"] == 2

    # 2) Eval revision generate -> latest -> inline PUT edit -> diff
    r_gen = client.post(
        "/api/v1/qa-agent/eval-revisions/generate",
        json={"pack_slug": pack.slug, "version_code": "v2.0.0", "requirements": "1. 登录鉴权校验\n2. 列表分页筛选"},
    )
    assert r_gen.status_code == 200
    gen_data = r_gen.json()["data"]
    rev_id = gen_data["revision_id"]
    assert rev_id

    r_latest = client.get(f"/api/v1/qa-agent/eval-revisions/latest?pack_slug={pack.slug}&version_code=v2.0.0")
    assert r_latest.status_code == 200
    assert r_latest.json()["data"]["revision_id"] == rev_id

    edited_cases = list(gen_data["cases"])
    edited_cases[0]["steps"] = ["自定义步骤1：构造无效 Token", "自定义步骤2：验证返回 401"]
    edited_cases[0]["oracle"] = {"expected_behavior": "严格拦截并返回 401"}
    r_put = client.put(f"/api/v1/qa-agent/eval-revisions/{rev_id}", json={"cases": edited_cases})
    assert r_put.status_code == 200
    assert r_put.json()["data"]["cases"][0]["steps"][0].startswith("自定义步骤1")

    # 3) Automation prefs GET/PUT persistence
    r_prefs = client.put(
        f"/api/v1/qa-agent/packs/{pack.slug}/automation-prefs",
        json={
            "required_suite_ids": ["canary_write_suite"],
            "alert_channel": "feishu",
            "alert_webhook": "https://open.example.com/hook/demo",
            "notify_on_fail_only": True,
        },
    )
    assert r_prefs.status_code == 200
    r_prefs_get = client.get(f"/api/v1/qa-agent/packs/{pack.slug}/automation-prefs")
    assert r_prefs_get.status_code == 200
    assert r_prefs_get.json()["data"]["required_suite_ids"] == ["canary_write_suite"]
    assert r_prefs_get.json()["data"]["alert_channel"] == "feishu"

    # 4) Canary validate endpoint
    r_canary = client.post(
        "/api/v1/qa-agent/canary/validate",
        json={
            "pack_slug": pack.slug,
            "environment": "prod",
            "run_id": "run-17",
            "actor_id": "canary_bot",
            "payload": {"title": "[QA-CANARY-run-17] smoke"},
            "human_confirmed": True,
            "max_retries": 0,
            "target_urls": ["https://prod.example.com/api/items"],
        },
    )
    assert r_canary.status_code == 200
    assert r_canary.json()["data"]["allowed"] is True

    # 5) Orchestrate plan -> sandbox-probe -> trace persistence -> feedback-candidates -> cancel
    r_plan = client.post(
        "/api/v1/qa-agent/orchestrate/plan",
        json={"pack_slug": pack.slug, "instruction": "只读核验首页加载", "environment": "test"},
    )
    assert r_plan.status_code == 200
    sid = r_plan.json()["data"]["session_id"]

    r_probe = client.post(
        f"/api/v1/qa-agent/orchestrate/{sid}/sandbox-probe",
        json={"code": 'emit_trace("sb-1", thought="probe ok", action={"kind":"http"}, observation={"ok":True}, status="PASS")'},
    )
    assert r_probe.status_code == 200
    assert r_probe.json()["data"]["outcome"] == "PASS"

    r_trace = client.get(f"/api/v1/qa-agent/orchestrate/{sid}/trace")
    assert r_trace.status_code == 200
    assert r_trace.json()["data"]["total_steps"] >= 1

    r_cands = client.get(f"/api/v1/qa-agent/orchestrate/{sid}/feedback-candidates")
    assert r_cands.status_code == 200
    assert r_cands.json()["data"]["session_id"] == sid

    r_cancel = client.post(f"/api/v1/qa-agent/orchestrate/{sid}/cancel", json={"reason": "人工中止"})
    assert r_cancel.status_code == 200
    assert r_cancel.json()["data"]["state"] == "CANCELLED"
