"""VNext.15: Controlled Code-Act Sandbox, Production Canary Zero-Residue & 6-Table Governance Persistence Tests."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import create_engine, inspect

from app.qa_agent import governance_store, orchestrator_service
from app.qa_agent.code_sandbox import (
    CodeActSandboxRunner,
    RunTraceStep,
    SandboxHttpGuard,
    crystallize_probe_to_asset,
    validate_sandbox_script,
)
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.prod_canary import (
    CanarySnapshot,
    ProdCanaryOrchestrator,
    format_canary_tag,
    validate_canary_cleanup_targets,
    validate_prod_canary_guardrails,
)
from app.qa_agent.release_governance import evaluate_release_readiness
from app.qa_agent.schema import ActorSpec, EnvironmentProfile, ProjectPackConfig, TargetBoundaryConfig


def _build_canary_pack(*, prod_write_mode: str = "CONTROLLED_CANARY") -> ProjectPackConfig:
    return ProjectPackConfig(
        slug="canary-demo-pack",
        display_name="Canary Demo Pack",
        pack_version="v2",
        environments={
            "test": EnvironmentProfile(
                name="test",
                is_production=False,
                web_url="https://test.example.org",
                api_url="https://api-test.example.org",
            ),
            "prod": EnvironmentProfile(
                name="prod",
                is_production=True,
                prod_write_mode=prod_write_mode,  # type: ignore[arg-type]
                web_url="https://app.example.org",
                api_url="https://api.example.org",
            ),
        },
        target_boundary=TargetBoundaryConfig(
            allowed_origins=["https://test.example.org", "https://api-test.example.org", "https://api.example.org"],
            prod_origins=["https://app.example.org", "https://api.example.org"],
        ),
        actors={
            "qa_canary_bot": ActorSpec(actor_id="qa_canary_bot", role="member", canary_owned=True),
            "regular_user": ActorSpec(actor_id="regular_user", role="member", canary_owned=False),
        },
    )


# ── A1: Controlled Code-Act Sandbox ─────────────────────────────────────────


def test_code_sandbox_static_ast_fail_closed_and_whitelist():
    unsafe_samples = [
        "import os\nos.system('id')",
        "import subprocess\nsubprocess.run(['echo', 'hi'])",
        "eval('1+1')",
        "exec('x=1')",
        "open('/etc/passwd', 'w')",
        "import socket\nsocket.socket()",
        "().__class__.__bases__[0].__subclasses__()",
        "from . import secret",
        "def broken(:",
    ]
    for code in unsafe_samples:
        audit = validate_sandbox_script(code)
        assert not audit.ok, f"Expected AST audit to reject: {code}"
        assert audit.violations

    safe_code = """
import json
import re
import unicodedata
from urllib.parse import urlsplit
import httpx

data = json.dumps({"ok": True, "norm": unicodedata.normalize("NFC", "e\\u0301")})
assert re.search(r"true", data, re.I)
assert urlsplit("https://test.example.org/items").path == "/items"
"""
    safe_audit = validate_sandbox_script(safe_code)
    assert safe_audit.ok, f"Unexpected AST violations: {safe_audit.violations}"
    assert "httpx" in safe_audit.imports


def test_code_sandbox_http_and_playwright_route_guards():
    guard = SandboxHttpGuard(
        allowed_origins=["https://test.example.org", "https://api-test.example.org"],
        denied_paths=["/pay", "/withdraw", "/refund"],
    )
    assert guard.check_url("https://api-test.example.org/v1/health")[0] is True
    assert guard.check_url("wss://api-test.example.org/ws")[0] is True

    # Out-of-origin, denied paths, and SSRF private IPs must fail closed
    assert guard.check_url("https://evil.example.net/v1/health")[0] is False
    assert guard.check_url("https://api-test.example.org/v1/pay/order")[0] is False
    assert guard.check_url("https://api-test.example.org/v1/refund/123")[0] is False
    assert guard.check_url("http://169.254.169.254/latest/meta-data")[0] is False
    assert guard.check_url("http://127.0.0.1:8000/admin")[0] is False

    # Playwright route handler aborts disallowed URLs and continues allowed URLs
    handler = guard.build_playwright_route_handler()
    events: list[str] = []

    class _FakeRoute:
        def __init__(self, url: str) -> None:
            self.request = type("Req", (), {"url": url})()

        def abort(self, reason: str) -> str:
            events.append(f"abort:{reason}")
            return "aborted"

        def continue_(self) -> str:
            events.append("continue")
            return "continued"

    assert handler(_FakeRoute("https://test.example.org/home")) == "continued"
    assert handler(_FakeRoute("https://test.example.org/withdraw/now")) == "aborted"
    assert events == ["continue", "abort:blockedbyclient"]


def test_code_sandbox_runner_exec_redaction_timeout_and_crystallize():
    guard = SandboxHttpGuard(
        allowed_origins=["https://api-test.example.org"],
        denied_paths=["/pay", "/withdraw", "/refund"],
    )
    runner = CodeActSandboxRunner(guard, timeout_seconds=5)

    # 1. Passing script emits whitebox trace and redacts secrets
    cleanup_calls: list[str] = []
    ok_script = """
import json
emit_trace(
    "probe-1",
    thought="Check normalization and redact token",
    action={"kind": "check", "token": "TOP_SECRET_CANARY_TOKEN_999"},
    observation={"status": 200, "auth": "Bearer TOP_SECRET_CANARY_TOKEN_999"},
    assertions=[{"expected": 200, "actual": 200, "passed": True}],
    duration_ms=12,
)
print("done TOP_SECRET_CANARY_TOKEN_999")
"""
    res = runner.run(
        ok_script,
        run_id="run-safe-1",
        known_secrets=["TOP_SECRET_CANARY_TOKEN_999"],
        on_cleanup=lambda: cleanup_calls.append("cleaned"),
    )
    assert res.outcome == "PASS"
    assert res.cleanup_invoked is True
    assert cleanup_calls == ["cleaned"]
    assert len(res.trace_steps) == 1
    assert "TOP_SECRET_CANARY_TOKEN_999" not in res.stdout
    assert "TOP_SECRET_CANARY_TOKEN_999" not in json.dumps(res.trace_steps[0].model_dump(mode="json"))
    assert len(res.result_proof) == 64

    asset = crystallize_probe_to_asset(
        pack_slug="demo-webapp",
        title="Unicode & Contract Probe",
        code=ok_script,
        result=res,
    )
    assert asset["schema_version"] == "code_act_asset/v1"
    assert len(asset["asset_digest"]) == 64

    # 2. Runtime httpx guard blocks denied path inside subprocess
    blocked_http_script = """
import httpx
with httpx.Client() as c:
    c.get("https://api-test.example.org/pay/checkout")
"""
    blocked_res = runner.run(blocked_http_script, run_id="run-denied-1")
    assert blocked_res.outcome == "BLOCKED"
    assert "DENIED_PATH_BLOCKED" in blocked_res.blocked_reason

    # 3. Timeout kills process and triggers cleanup callback
    fast_runner = CodeActSandboxRunner(guard, timeout_seconds=1)
    timeout_cleanups: list[str] = []
    timeout_res = fast_runner.run(
        "import time\ntime.sleep(10)\n",
        run_id="run-timeout-1",
        on_cleanup=lambda: timeout_cleanups.append("killed-cleanup"),
    )
    assert timeout_res.outcome == "TIMEOUT"
    assert timeout_res.timed_out is True
    assert timeout_res.cleanup_invoked is True
    assert timeout_cleanups == ["killed-cleanup"]


# ── A2: Production Dual-Mode & Zero-Residue Canary ──────────────────────────


def test_prod_canary_four_guardrails_and_strict_readonly_default():
    # Default mode is STRICT_READONLY (100% backward compatible)
    strict_pack = _build_canary_pack(prod_write_mode="STRICT_READONLY")
    assert strict_pack.environments["prod"].prod_write_mode == "STRICT_READONLY"
    dec_strict = validate_prod_canary_guardrails(
        strict_pack,
        environment="prod",
        run_id="r1",
        actor_id="qa_canary_bot",
        payload={"text": format_canary_tag("r1")},
        human_confirmed=True,
        max_retries=0,
    )
    assert not dec_strict.allowed
    assert any("PROD_STRICT_READONLY" in v for v in dec_strict.violations)

    canary_pack = _build_canary_pack(prod_write_mode="CONTROLLED_CANARY")

    # Missing all 4 guardrails fails closed with exact violation codes
    dec_bad = validate_prod_canary_guardrails(
        canary_pack,
        environment="prod",
        run_id="r2",
        actor_id="regular_user",
        payload={"text": "untagged message"},
        human_confirmed=False,
        max_retries=2,
        target_urls=["https://api.example.org/v1/withdraw/execute"],
    )
    assert not dec_bad.allowed
    joined = " | ".join(dec_bad.violations)
    assert "CANARY_ACTOR_NOT_OWNED" in joined
    assert "CANARY_TAG_MISSING" in joined
    assert "CANARY_HUMAN_CONFIRM_REQUIRED" in joined
    assert "CANARY_WRITE_RETRY_FORBIDDEN" in joined
    assert "CANARY_DENIED_PATH_LOCKED" in joined

    # Cleanup targeting an ID not created by this run MUST fail closed
    with pytest.raises(PermissionError, match="CANARY_CLEANUP_TARGET_UNTRACKED"):
        validate_canary_cleanup_targets(["real-user-msg-999"], ["canary-msg-1"])


def test_prod_canary_orchestrator_clean_pass_failure_cleanup_and_residue_block():
    pack = _build_canary_pack(prod_write_mode="CONTROLLED_CANARY")
    orch = ProdCanaryOrchestrator()

    # 1. Clean PASS with 0 residue
    store: dict[str, str] = {"real-1": "customer", "real-2": "customer"}

    def read_probe() -> CanarySnapshot:
        c_ids = [k for k, owner in store.items() if owner == "qa_canary_bot"]
        n_ids = [k for k, owner in store.items() if owner != "qa_canary_bot"]
        return CanarySnapshot(
            total_count=len(store),
            canary_account_count=len(c_ids),
            canary_ids=c_ids,
            non_canary_ids=n_ids,
        )

    def write_action(tag: str, payload: dict) -> list[str]:
        assert tag in payload["content"]
        store["canary-101"] = "qa_canary_bot"
        return ["canary-101"]

    def cleanup_action(ids: list[str]) -> None:
        for cid in ids:
            store.pop(cid, None)

    clean_report = asyncio.run(
        orch.execute(
            pack,
            environment="prod",
            run_id="can-001",
            actor_id="qa_canary_bot",
            payload={"content": f"hello {format_canary_tag('can-001')}"},
            human_confirmed=True,
            read_probe=read_probe,
            write_action=write_action,
            verify_action=lambda ids: "canary-101" in store and ids == ["canary-101"],
            cleanup_action=cleanup_action,
            target_urls=["https://api.example.org/v1/messages"],
        )
    )
    assert clean_report.status == "CLEAN_PASS"
    assert clean_report.zero_residue_verified is True
    assert clean_report.canary_account_residue == 0
    assert clean_report.non_canary_baseline_intact is True
    assert clean_report.release_blocked is False
    assert clean_report.cleaned_ids == ["canary-101"]
    assert len(clean_report.reconciliation_proof) == 64

    # 2. Failure during verify STILL executes finally cleanup -> CLEAN_AFTER_FAILURE
    def failing_verify(_ids: list[str]) -> bool:
        raise RuntimeError("assertion boom")

    fail_clean = asyncio.run(
        orch.execute(
            pack,
            environment="prod",
            run_id="can-002",
            actor_id="qa_canary_bot",
            payload={"content": f"fail {format_canary_tag('can-002')}"},
            human_confirmed=True,
            read_probe=read_probe,
            write_action=write_action,
            verify_action=failing_verify,
            cleanup_action=cleanup_action,
        )
    )
    assert fail_clean.status == "CLEAN_AFTER_FAILURE"
    assert fail_clean.cleanup_executed is True
    assert fail_clean.zero_residue_verified is True
    assert fail_clean.canary_account_residue == 0

    # 3. Residue left behind -> RESIDUE_DETECTED & blocks release decision!
    residue_report = asyncio.run(
        orch.execute(
            pack,
            environment="prod",
            run_id="can-003",
            actor_id="qa_canary_bot",
            payload={"content": f"leak {format_canary_tag('can-003')}"},
            human_confirmed=True,
            read_probe=read_probe,
            write_action=write_action,
            cleanup_action=lambda _ids: None,  # Buggy cleanup leaves canary-101 behind
        )
    )
    assert residue_report.status == "RESIDUE_DETECTED"
    assert residue_report.zero_residue_verified is False
    assert residue_report.canary_account_residue == 1
    assert residue_report.release_blocked is True

    decision = evaluate_release_readiness(
        {
            "session_id": "orch-canary-3",
            "pack_slug": pack.slug,
            "environment": "prod",
            "summary": {"total_sub_goals": 1, "passed": 1, "failed": 0, "blocked": 0},
            "sub_goal_results": [{"outcome": "PASS", "teardown_verified": True}],
            "findings": [],
            "canary_reconciliation": residue_report.model_dump(mode="json"),
        }
    )
    assert decision.release_verdict == "NO_GO"
    assert "PROD_CANARY_RESIDUE_DETECTED" in decision.blocking_gates


# ── A3: 6 DB Tables, Alembic Round-Trip & Governance REST APIs ──────────────


def test_alembic_vnext15_migration_upgrade_downgrade_upgrade(monkeypatch):
    from alembic import command
    from alembic.config import Config
    from app.core.config import settings

    backend_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "vnext15_mig.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setattr(settings, "database_url", db_url)
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)

        # Stamp baseline down_revision on isolated SQLite file
        conn = sqlite3.connect(db_file)
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)")
        conn.execute("INSERT INTO alembic_version (version_num) VALUES ('20261217_eval_workbench')")
        conn.commit()
        conn.close()

        expected_tables = {
            "qa_release_versions",
            "qa_orchestration_sessions",
            "qa_run_traces",
            "qa_defect_ledger",
            "qa_heal_patch_reviews",
            "qa_knowledge_feedback_logs",
        }

        command.upgrade(cfg, "head")
        eng = create_engine(db_url)
        assert expected_tables.issubset(set(inspect(eng).get_table_names()))
        eng.dispose()

        command.downgrade(cfg, "20261217_eval_workbench")
        eng = create_engine(db_url)
        assert not expected_tables.intersection(set(inspect(eng).get_table_names()))
        eng.dispose()

        command.upgrade(cfg, "head")
        eng = create_engine(db_url)
        assert expected_tables.issubset(set(inspect(eng).get_table_names()))
        eng.dispose()


def test_vnext15_governance_rest_apis_and_persistence(client, db_session, admin_user, auth_headers):
    orchestrator_service.clear_sessions()

    # 1. Onboarding site discovery (mocked httpx)
    def _mock_transport(request: httpx.Request) -> httpx.Response:
        html = """
        <html><head><title>Demo Target Portal</title></head>
        <body>
          <a href="/dashboard">Dashboard</a>
          <a href="/settings">Settings</a>
          <a href="https://external.invalid/ad">External</a>
          <button data-testid="submit-btn">Submit</button>
          <script>fetch("/api/v1/orders");</script>
        </body></html>
        """
        return httpx.Response(200, text=html)

    mock_factory = lambda timeout: httpx.Client(transport=httpx.MockTransport(_mock_transport), timeout=timeout)
    with patch.object(governance_store, "discover_onboarding_site", wraps=governance_store.discover_onboarding_site):
        disc = governance_store.discover_onboarding_site(
            target_url="https://demo.example.org",
            api_url="https://api.example.org",
            client_factory=mock_factory,
        )
        assert disc["reachable"] is True
        assert disc["title"] == "Demo Target Portal"
        assert len(disc["discovered_routes"]) == 2
        assert any(c["selector"] == '[data-testid="submit-btn"]' for c in disc["discovered_controls"])
        assert "https://api.example.org/api/v1/orders" in disc["discovered_xhr_endpoints"]

    # 2. Onboarding 4-item preflight
    pf = governance_store.run_onboarding_preflight(
        db_session,
        project_id=1,
        urls={"web_url": "https://demo.example.org"},
        denied_paths=["/pay", "/withdraw", "/refund"],
        client_factory=mock_factory,
    )
    assert pf["ok"] is True
    assert len(pf["checks"]) == 4
    assert {c["key"] for c in pf["checks"]} == {
        "reachability",
        "auth_readiness",
        "security_guardrails",
        "llm_connectivity",
    }

    # 3. Create & list release versions via REST API
    r_create = client.post(
        "/api/v1/qa-agent/versions",
        json={"version_code": "v2.5.0", "title": "VNext.15 验收版本", "pack_slug": "demo-webapp"},
        headers=auth_headers,
    )
    assert r_create.status_code == 200
    ver = r_create.json()["data"]
    version_id = ver["id"]
    assert ver["status"] == "TESTING"

    r_list = client.get("/api/v1/qa-agent/versions?pack_slug=demo-webapp", headers=auth_headers)
    assert r_list.status_code == 200
    assert r_list.json()["data"]["total"] == 1

    # 4. Plan + persist orchestration session + clear memory + reload from DB
    r_plan = client.post(
        "/api/v1/qa-agent/orchestrate/plan",
        json={
            "pack_slug": "demo-webapp",
            "instruction": "只读检查首页健康状态",
            "environment": "test",
            "version_id": version_id,
        },
        headers=auth_headers,
    )
    assert r_plan.status_code == 200
    sess = r_plan.json()["data"]
    sid = sess["session_id"]

    # Wipe in-memory cache and verify DB hydration & sessions list endpoint
    orchestrator_service.clear_sessions()
    r_sessions = client.get(
        f"/api/v1/qa-agent/orchestrate/sessions?version_id={version_id}",
        headers=auth_headers,
    )
    assert r_sessions.status_code == 200
    assert r_sessions.json()["data"]["total"] == 1
    assert r_sessions.json()["data"]["items"][0]["session_id"] == sid

    r_get = client.get(f"/api/v1/qa-agent/orchestrate/{sid}", headers=auth_headers)
    assert r_get.status_code == 200
    assert r_get.json()["data"]["session_id"] == sid

    # 5. Persist whitebox trace steps & verify GET /trace redacts sensitive fields
    governance_store.append_run_traces(
        db_session,
        project_id=1,
        session_id=sid,
        steps=[
            RunTraceStep(
                step_index=0,
                step_id="S-01",
                status="PASS",
                thought="验证首页响应与权限头",
                action={"method": "GET", "url": "https://demo.example.org/"},
                observation={"status": 200, "token": "Bearer secret_abc_123456"},
                screenshot_ref="/artifacts/s01.png",
                assertions=[{"expected": 200, "actual": 200, "passed": True}],
                duration_ms=85,
            )
        ],
        known_secrets=["secret_abc_123456"],
    )
    db_session.commit()

    r_trace = client.get(f"/api/v1/qa-agent/orchestrate/{sid}/trace", headers=auth_headers)
    assert r_trace.status_code == 200
    trace_data = r_trace.json()["data"]
    assert trace_data["total_steps"] == 1
    assert "secret_abc_123456" not in json.dumps(trace_data)

    # 6. Knowledge feedback flywheel increments version fed_back_count
    r_fb = client.post(
        f"/api/v1/qa-agent/orchestrate/{sid}/feedback",
        json={
            "version_id": version_id,
            "items": [
                {"item_type": "rule", "title": "首页首屏加载耗时 <= 1500ms", "payload": {"max_ms": 1500}},
                {"item_type": "element", "title": "主导航按钮选择器", "payload": {"selector": "[data-testid='nav']"}},
            ],
        },
        headers=auth_headers,
    )
    assert r_fb.status_code == 200
    assert r_fb.json()["data"]["applied_count"] == 2

    # 7. 3-state signoff validation: CONDITIONAL_GO without waiver fails; with waiver succeeds
    r_bad_sign = client.post(
        f"/api/v1/qa-agent/versions/{version_id}/signoff",
        json={"status": "CONDITIONAL_GO", "sign_note": "no waiver"},
        headers=auth_headers,
    )
    assert r_bad_sign.status_code == 400

    r_ok_sign = client.post(
        f"/api/v1/qa-agent/versions/{version_id}/signoff",
        json={
            "status": "CONDITIONAL_GO",
            "sign_note": "1 项 P2 样式豁免",
            "waiver": {"reason": "低优先级样式微调下版本修复", "approver": "qa.lead", "ticket": "QA-402"},
        },
        headers=auth_headers,
    )
    assert r_ok_sign.status_code == 200
    signed = r_ok_sign.json()["data"]
    assert signed["status"] == "CONDITIONAL_GO"
    assert signed["fed_back_count"] == 2
    assert signed["waiver"]["ticket"] == "QA-402"


def test_external_private_pack_canary_write_and_zero_residue(db_session, monkeypatch, tmp_path):
    """Verify hot-plugged external private pack via QA_AGENT_PACKS_DIR runs canary + trace cleanly."""
    pack_dir = tmp_path / "external-canary-pack"
    pack_dir.mkdir(parents=True)
    (pack_dir / "project.yaml").write_text(
        """
slug: external-canary-pack
display_name: External Canary Pack
pack_version: v2
environments:
  prod:
    name: prod
    is_production: true
    prod_write_mode: CONTROLLED_CANARY
    web_url: https://portal.external-demo.example
    api_url: https://api.external-demo.example
target_boundary:
  allowed_origins:
    - https://portal.external-demo.example
    - https://api.external-demo.example
  prod_origins:
    - https://portal.external-demo.example
    - https://api.external-demo.example
""",
        encoding="utf-8",
    )
    (pack_dir / "actors.yaml").write_text(
        """
actors:
  canary_tester:
    actor_id: canary_tester
    role: member
    canary_owned: true
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("QA_AGENT_PACKS_DIR", str(tmp_path))
    packs = discover_packs()
    assert "external-canary-pack" in packs
    ext_pack = packs["external-canary-pack"]
    assert ext_pack.environments["prod"].prod_write_mode == "CONTROLLED_CANARY"
    assert ext_pack.actors["canary_tester"].canary_owned is True

    items: dict[str, str] = {"baseline-a": "real_user"}

    def _probe() -> CanarySnapshot:
        c = [k for k, v in items.items() if v == "canary_tester"]
        n = [k for k, v in items.items() if v != "canary_tester"]
        return CanarySnapshot(total_count=len(items), canary_account_count=len(c), canary_ids=c, non_canary_ids=n)

    def _write(tag: str, payload: dict) -> list[str]:
        assert tag in payload["msg"]
        items["canary-ext-1"] = "canary_tester"
        return ["canary-ext-1"]

    def _clean(ids: list[str]) -> None:
        for i in ids:
            items.pop(i, None)

    report = asyncio.run(
        ProdCanaryOrchestrator().execute(
            ext_pack,
            environment="prod",
            run_id="ext-run-9",
            actor_id="canary_tester",
            payload={"msg": f"smoke {format_canary_tag('ext-run-9')}"},
            human_confirmed=True,
            read_probe=_probe,
            write_action=_write,
            cleanup_action=_clean,
        )
    )
    assert report.status == "CLEAN_PASS"
    assert report.zero_residue_verified is True

    # Persist whitebox trace for the external pack canary run
    saved = governance_store.append_run_traces(
        db_session,
        project_id=1,
        session_id="ext-canary-session-9",
        steps=[
            RunTraceStep(
                step_index=0,
                step_id="canary-reconcile",
                status="PASS",
                thought="Execute controlled production canary write and zero-residue reconciliation",
                action={"actor": "canary_tester", "tag": report.canary_tag},
                observation={"status": report.status, "residue": report.canary_account_residue},
                duration_ms=42,
            )
        ],
    )
    assert len(saved) == 1
    assert saved[0]["observation"]["residue"] == 0
