"""Comprehensive tests for Generic Declarative QA Agent Engine, CamelTv Packs,
L0/L1/L2 Risk Autonomy, Batch Patrols, Gemini Multimodal AI Client, Case Compiler,
and Multimodal Vision Diagnosis."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.db import Base
from app.core.exceptions import APIException
from app.models.defect import Defect
from app.models.project import Project
from app.models.user import User
from app.qa_agent import service
from app.qa_agent.change_detector import diff_openapi_specs
from app.qa_agent.pack_loader import discover_packs, parse_suite_yaml
from app.qa_agent.risk_policy import evaluate_autonomy
from app.qa_agent.runner import DeclarativeScenarioRunner
from app.qa_agent.schema import SuiteSpec
from app.services import ai_client

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKS_ROOT = REPO_ROOT / "packs"
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
    b"\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'qa_agent_test.db'}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        user = User(id=1, username="tester", password="x", nickname="Senior QA")
        proj = Project(id=1, name="CamelTv Sports", code="cameltv")
        db.add_all([user, proj])
        db.commit()
        yield db
    finally:
        db.close()
        engine.dispose()


def test_discover_cameltv_and_demo_mobile_packs():
    packs = discover_packs(PACKS_ROOT)
    assert "demo-webapp" in packs
    assert "demo-mobile-app" in packs

    camel = packs["demo-webapp"]
    assert {"smoke-core", "admin-66-menus", "multi-site-i18n", "ads-compliance", "cross-end-sync"} <= set(camel.suites)

    # Verify all 16 admin domains & 66 menus are declared
    admin_suite = camel.suites["admin-66-menus"]
    menus = admin_suite.steps[0].patrol_config.menus
    domains = {m.domain_id for m in menus}
    assert len(domains) == 16
    assert len(menus) == 66

    # Verify all 9 active calibrated mirror sites & 9 languages are declared
    matrix_suite = camel.suites["multi-site-i18n"]
    sites = matrix_suite.steps[0].patrol_config.sites
    assert len(sites) == 9
    assert set(sites[0].locales) == {"en", "ar", "es", "id", "pt-BR", "pt-PT", "tr", "bn", "hi"}

    # Verify zero-backend-code second project pack loads cleanly
    fw = packs["demo-mobile-app"]
    assert "smoke-readonly" in fw.suites
    assert fw.risk_policy.l0_auto_run is True


def test_risk_tiered_autonomy_l0_l1_l2_and_prod_guard():
    camel = discover_packs(PACKS_ROOT)["demo-webapp"]

    # L0 test readonly -> auto approved
    d0 = evaluate_autonomy(camel, camel.suites["smoke-core"], environment="test")
    assert d0.allowed is True
    assert d0.auto_approved is True
    assert d0.approval_status == "AUTO_APPROVED"

    # L0 hitting forbidden financial path -> hard blocked
    bad_suite = SuiteSpec.model_validate(
        {
            "suite_id": "bad-pay",
            "name": "Bad pay check",
            "risk_level": "L0",
            "environment": "test",
            "steps": [{
                "id": "P1", "title": "Pay", "kind": "http",
                "url": "https://api.example.test/pay/order", "method": "GET",
            }],
        }
    )
    d_bad = evaluate_autonomy(camel, bad_suite, environment="test")
    assert d_bad.allowed is False
    assert d_bad.approval_status == "BLOCKED"

    # L1 write without teardown -> blocked
    l1_no_td = SuiteSpec.model_validate(
        {
            "suite_id": "l1-no-td",
            "name": "Write no teardown",
            "risk_level": "L1",
            "environment": "test",
            "steps": [{
                "id": "W1", "title": "Fav", "kind": "http", "risk_level": "L1",
                "url": "https://api.example.test/camel-service/fav/add", "method": "POST",
            }],
        }
    )
    d_l1_bad = evaluate_autonomy(camel, l1_no_td, environment="test")
    assert d_l1_bad.allowed is False
    assert any("L1_TEARDOWN_REQUIRED" in r for r in d_l1_bad.blocked_reasons)

    # L1 write WITH teardown -> PENDING first time, APPROVED with template hash reuse
    l1_ok = SuiteSpec.model_validate(
        {
            "suite_id": "l1-ok",
            "name": "Write with teardown",
            "risk_level": "L1",
            "environment": "test",
            "steps": [{
                "id": "W1", "title": "Fav", "kind": "http", "risk_level": "L1",
                "url": "https://api.example.test/camel-service/fav/add", "method": "POST",
            }],
            "teardown_steps": [{
                "id": "T1", "title": "Unfav", "kind": "http",
                "url": "https://api.example.test/camel-service/fav/remove", "method": "POST",
            }],
        }
    )
    d_l1_pending = evaluate_autonomy(camel, l1_ok, environment="test")
    assert d_l1_pending.allowed is False
    assert d_l1_pending.approval_status == "PENDING"
    d_l1_reused = evaluate_autonomy(
        camel, l1_ok, environment="test", approved_template_hashes={d_l1_pending.template_hash}
    )
    assert d_l1_reused.allowed is True
    assert d_l1_reused.approval_status == "APPROVED"

    # Prod write -> ALWAYS forbidden even with human_confirmed=True
    d_prod_write = evaluate_autonomy(camel, l1_ok, environment="prod_readonly", human_confirmed=True)
    assert d_prod_write.allowed is False
    assert any("PROD_WRITE_FORBIDDEN" in r for r in d_prod_write.blocked_reasons)

    # L2 prod readonly -> PENDING until human_confirmed
    d_prod_ro = evaluate_autonomy(
        camel, camel.suites["multi-site-i18n"], environment="prod_readonly", human_confirmed=False
    )
    assert d_prod_ro.risk_level == "L2"
    assert d_prod_ro.allowed is False
    d_prod_ro_ok = evaluate_autonomy(
        camel, camel.suites["multi-site-i18n"], environment="prod_readonly", human_confirmed=True
    )
    assert d_prod_ro_ok.allowed is True


def test_batch_patrols_admin_66_menus_matrix_and_ads_compliance(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", "session=super-secret-cookie-123456")
    camel = discover_packs(PACKS_ROOT)["demo-webapp"]
    visited_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        visited_urls.append(url)
        if "/logout" in url:
            return httpx.Response(200, json={"code": 0, "msg": "ok"})
        if "admin.example.test" in url:
            return httpx.Response(200, json={"code": 0, "data": {"records": [{"id": 1}]}})
        if "/account-service/ee/ads/activity/get" in url:
            assert request.method == "POST" and request.headers.get("deviceId")
            assert json.loads(request.content)["displayPage"] == "INDEX"
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "data": {
                        "displayPage": "INDEX",
                        "adPagePositionData": {
                            "front": [
                                {
                                    "img": "https://cdn.example.com/ok-banner.png",
                                    "jump": "https://bestfungamestoday.com/promo",
                                },
                                {"img": "https://cdn.example.com/broken.png"},
                            ],
                        },
                    },
                },
            )
        if "broken.png" in url:
            return httpx.Response(404)
        if "ok-banner.png" in url:
            return httpx.Response(200)
        if "/ar" in url:
            # Missing dir="rtl" AND has undefined iframe on Arabic to prove detector catches real issues!
            return httpx.Response(
                200,
                text='<html><head><title>Camel AR</title></head>'
                     '<body><iframe src="https://undefined/xyz"></iframe></body></html>',
            )
        return httpx.Response(200, text="<html><head><title>Camel Live</title></head><body>OK</body></html>")

    transport = httpx.MockTransport(handler)

    def fake_browser(url, **kw):
        return {
            "final_url": url,
            "http_status": 200,
            "title": "Camel Live",
            "dir": "ltr",
            "text": "Camel Live Football",
            "console_errors": [],
            "failed_requests": [],
            "popups": ["https://bc.game/bonus"],
            "forbidden_popups": ["https://bc.game/bonus"],
            "undefined_iframes": ["https://undefined/abc"],
            "visible_selectors": {},
            "occluded_selectors": ["button"],
            "screenshot_png": TINY_PNG,
        }

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=transport, timeout=t),
        browser_visitor=fake_browser,
        artifacts_root=tmp_path / "artifacts",
    )

    # 1. Admin 66 menus patrol
    res_admin = runner.run_suite(camel, camel.suites["admin-66-menus"], run_id="run-admin-66")
    assert res_admin.outcome == "PASS"
    assert res_admin.cases[0]["detail"]["total_menus"] == 66
    # Verify cookie secret is never leaked into artifacts
    for art in res_admin.artifacts:
        raw = Path(art["path"]).read_text(encoding="utf-8", errors="ignore")
        assert "super-secret-cookie-123456" not in raw

    # 2. 9 sites × locales matrix catches missing RTL and undefined iframe
    res_matrix = runner.run_suite(camel, camel.suites["multi-site-i18n"], run_id="run-matrix")
    assert res_matrix.outcome == "FAIL"
    assert res_matrix.cases[0]["detail"]["total_checks"] >= 28
    assert any("rtl" in r.lower() or "undefined" in r.lower() for r in res_matrix.cases[0]["reasons"])

    # 3. Ads compliance catches broken PNG, gambling popunder, undefined iframe, and occluded button + saves screenshot
    res_ads = runner.run_suite(camel, camel.suites["ads-compliance"], run_id="run-ads")
    assert res_ads.outcome == "FAIL"
    detail = res_ads.cases[0]["detail"]
    assert detail["catalog"]["assets_checked"] == 2
    assert any("broken.png" in x for x in detail["broken_assets"])
    assert "bestfungamestoday.com" in detail["forbidden_hits"]
    assert not any("bestfungamestoday.com" in url for url in visited_urls)
    assert any("bc.game" in x for x in detail["forbidden_hits"])
    assert any("button" in x for x in detail["occluded_hits"])
    assert any(a["mime_type"] == "image/png" for a in res_ads.artifacts)


def test_gemini_native_and_multimodal_ai_client(monkeypatch):
    captured: dict = {}

    def fake_post(url, *, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30, "totalTokenCount": 150},
            },
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    cfg = SimpleNamespace(
        provider_id=1,
        provider_type="gemini_native",
        api_base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key="AIza-test-key",
        model="gemini-2.5-pro",
    )
    res = ai_client.call_configured_full(
        cfg,
        project_id=1,
        system_prompt="You are a QA vision expert.",
        user_message="Inspect screenshot.",
        max_tokens=512,
        json_mode=True,
        images=[{"mime_type": "image/png", "data_base64": "AAAA"}],
    )
    assert res["content"] == '{"ok": true}'
    assert res["usage"]["total_tokens"] == 150
    assert captured["url"].endswith("/models/gemini-2.5-pro:generateContent")
    assert captured["headers"]["x-goog-api-key"] == "AIza-test-key"
    parts = captured["json"]["contents"][0]["parts"]
    assert parts[1]["inline_data"]["mime_type"] == "image/png"
    assert captured["json"]["generationConfig"]["responseMimeType"] == "application/json"


def test_phase3_swagger_diff_ai_compile_sandbox_promote_and_multimodal_diagnosis(db_session, tmp_path, monkeypatch):
    # 1. Swagger Diff
    base_spec = {"paths": {"/camel-service/ee/sports_live/match/list": {"get": {"summary": "old"}}}}
    cand_spec = {
        "paths": {
            "/camel-service/ee/sports_live/match/list": {"get": {"summary": "updated"}},
            "/camel-service/ee/basketball/boxscore": {"get": {"summary": "篮球技术统计"}},
        }
    }
    diff = diff_openapi_specs(base_spec, cand_spec)
    assert diff["added_count"] == 1
    assert diff["modified_count"] == 1
    assert diff["added"][0]["path"] == "/camel-service/ee/basketball/boxscore"

    # 2. Mock Gemini LLM returning directly executable SuiteSpec JSON
    compiled_json = {
        "suite_id": "gen-basketball-boxscore",
        "name": "AI编译：篮球技术统计接口验收",
        "description": "根据 Swagger Diff 自动编译",
        "category": "generated",
        "risk_level": "L0",
        "environment": "test",
        "tags": ["ai-compiled", "basketball"],
        "steps": [
            {
                "id": "TC-BB-01",
                "title": "篮球技术统计只读契约校验",
                "kind": "http",
                "platform": "api",
                "risk_level": "L0",
                "url": "${env.api_url}/camel-service/ee/basketball/boxscore",
                "method": "GET",
                "assertions": [
                    {"kind": "status_in", "expected": [200], "oracle_ref": "swagger_diff"},
                    {"kind": "json_path_eq", "path": "code", "expected": 0, "oracle_ref": "swagger_diff"},
                ],
                "oracle_ref": "swagger_diff",
            }
        ],
    }

    calls: list[dict] = []

    def fake_chat(db, project_id, **kwargs):
        calls.append(kwargs)
        if kwargs.get("images") is not None or "视觉" in kwargs.get("system_prompt", ""):
            return {
                "content": json.dumps(
                    {
                        "root_cause_category": "AD_OCCLUSION",
                        "severity": "P0",
                        "summary": "首页广告层遮挡核心按钮并触发博彩 popunder",
                        "visual_findings": ["截图顶部广告弹窗覆盖 REGISTER 按钮"],
                        "evidence_analysis": "ads_compliance 检测到 bc.game 弹窗与 button 遮挡",
                        "reproduction_steps": ["打开首页", "观察广告层遮挡按钮"],
                        "locator_self_heal_diff": "",
                        "defect_draft": {
                            "title": "[WEB] 首页广告弹窗遮挡注册按钮并触发违规外链",
                            "severity": "P0",
                            "description": "复现发现广告层遮挡交互元素，附 SHA256 截图证据。",
                            "reproduction_steps": ["打开 Test5 首页", "检查广告位与按钮可点击性"],
                        },
                        "human_review_required": True,
                    },
                    ensure_ascii=False,
                ),
                "model_provider": "gemini_native",
                "model_name": "gemini-2.5-pro",
                "usage": {"total_tokens": 300},
            }
        return {
            "content": json.dumps(compiled_json, ensure_ascii=False),
            "model_provider": "gemini_native",
            "model_name": "gemini-2.5-pro",
            "usage": {"total_tokens": 250},
        }

    monkeypatch.setattr(ai_client, "chat_completions_full", fake_chat)

    compiled = service.compile_case_from_changes(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        goal="验收篮球技术统计新接口",
        source_type="swagger_diff",
        inline_endpoints=diff["added"],
        packs_root=PACKS_ROOT,
    )
    assert compiled["status"] == "DRAFT"
    assert parse_suite_yaml(compiled["yaml_spec"]).suite_id == "gen-basketball-boxscore"

    # 3. Sandbox trial run
    mock_http = httpx.MockTransport(lambda req: httpx.Response(200, json={"code": 0, "data": {"points": 102}}))
    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=mock_http, timeout=t),
        artifacts_root=tmp_path / "artifacts",
    )
    sandbox_res = service.sandbox_run_compiled_case(
        db_session,
        project_id=1,
        user_id=1,
        case_id=compiled["id"],
        runner=runner,
        packs_root=PACKS_ROOT,
    )
    assert sandbox_res["compiled"]["status"] == "SANDBOX_PASSED"
    assert sandbox_res["run"]["outcome"] == "PASS"

    # 4. Promote straight into Project Pack
    promoted = service.promote_compiled_case(
        db_session,
        project_id=1,
        user_id=1,
        case_id=compiled["id"],
        review_note="预期已核对",
        packs_root=PACKS_ROOT,
    )
    assert promoted["status"] == "PROMOTED"
    pack_after = service.get_pack(db_session, 1, "demo-webapp", packs_root=PACKS_ROOT)
    assert "gen-basketball-boxscore" in pack_after["suite_details"]

    # 5. Multimodal diagnosis with actual PNG screenshot sent to Gemini + L2 Defect submit
    fail_runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"code": 0, "data": []})),
            timeout=t,
        ),
        browser_visitor=lambda url, **kw: {
            "final_url": url,
            "http_status": 200,
            "title": "Camel",
            "dir": "ltr",
            "text": "Register",
            "console_errors": [],
            "failed_requests": [],
            "popups": ["https://bc.game"],
            "forbidden_popups": ["https://bc.game"],
            "undefined_iframes": [],
            "visible_selectors": {},
            "occluded_selectors": ["button"],
            "screenshot_png": TINY_PNG,
        },
        artifacts_root=tmp_path / "artifacts",
    )
    run_ads = service.launch_suite_run(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        suite_id="ads-compliance",
        runner=fail_runner,
        packs_root=PACKS_ROOT,
    )
    assert run_ads["outcome"] == "FAIL"
    diag = service.diagnose_run(db_session, project_id=1, user_id=1, run_id=run_ads["id"])
    assert diag["root_cause_category"] == "AD_OCCLUSION"
    assert diag["model_meta"]["multimodal_used"] is True
    assert diag["model_meta"]["screenshot_count"] == 1
    assert calls[-1]["images"] and len(calls[-1]["images"]) == 1

    # L2 human confirmation guard on defect submit
    with pytest.raises(APIException, match=r"^L2_CONFIRM_REQUIRED:") as confirmation:
        service.create_defect_for_run(
            db_session, project_id=1, user_id=1, run_id=run_ads["id"],
            title=diag["defect_draft"]["title"], description=diag["defect_draft"]["description"],
            severity="P0", human_confirmed=False,
        )
    assert confirmation.value.http_status == 422
    defect = service.create_defect_for_run(
        db_session, project_id=1, user_id=1, run_id=run_ads["id"],
        title=diag["defect_draft"]["title"], description=diag["defect_draft"]["description"],
        severity="P0", human_confirmed=True,
    )
    assert defect["defect_id"].startswith("DEF-")
    assert db_session.get(Defect, defect["id"]) is not None


def test_alembic_migration_upgrade_downgrade_upgrade(tmp_path):
    """Verify 20261209_qa_agent_engine migration is cleanly reversible and idempotent."""
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect as sa_inspect

    mig_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "20261209_qa_agent_engine.py"
    spec = importlib.util.spec_from_file_location("qa_agent_mig", mig_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    engine = create_engine(f"sqlite:///{tmp_path / 'mig_test.db'}", future=True)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
            tables_up = set(sa_inspect(conn).get_table_names())
            assert {"qa_agent_packs", "qa_agent_runs", "qa_agent_generated_cases"} <= tables_up
            # Idempotent second upgrade
            mod.upgrade()
            mod.downgrade()
            tables_down = set(sa_inspect(conn).get_table_names())
            assert not ({"qa_agent_packs", "qa_agent_runs", "qa_agent_generated_cases"} & tables_down)
            mod.upgrade()
            tables_recreated = set(sa_inspect(conn).get_table_names())
            assert {"qa_agent_packs", "qa_agent_runs", "qa_agent_generated_cases"} <= tables_recreated
    engine.dispose()

