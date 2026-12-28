"""M1 Verification: Unified AgentRuntime, SSE Event Stream, Executor Binding & LLM-First Brain."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.core.exceptions import APIException
from app.models import qa_agent as _qa_models  # noqa: F401
from app.models import qa_governance as _gov_models  # noqa: F401
from app.models.qa_governance import QaDefectLedger, QaEvalRevision
from app.qa_agent import governance_store, orchestrator_service
from app.qa_agent.engine import (
    AgentRuntime,
    RunEventBroker,
    build_default_executors,
    diagnose_root_cause_with_llm,
    generate_eval_cases_with_llm,
)
from app.qa_agent.eval_revision import generate_eval_suite, parse_requirement_points
from app.qa_agent.pack_loader import discover_packs, parse_suite_yaml
from app.qa_agent.runner import default_artifacts_root


def _make_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _mock_http_factory(status_code: int = 200, body: dict | None = None, headers: dict | None = None):
    payload = body if body is not None else {"code": 0, "data": {"ok": True}}
    resp_headers = headers or {"content-type": "application/json"}

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload, headers=resp_headers, request=request)

    transport = httpx.MockTransport(_handler)
    return lambda timeout: httpx.Client(transport=transport, timeout=timeout, trust_env=False)


def test_sse_broker_redacts_secrets_and_replays_last_event_id():
    broker = RunEventBroker()
    ev1 = broker.publish(
        "run-red",
        "step_started",
        {"authorization": "Bearer super-secret-token", "note": "step 1", "api_key": "sk-123456"},
        secrets=["super-secret-token"],
    )
    ev2 = broker.publish("run-red", "thought", {"thought": "checking headers"})
    ev3 = broker.publish("run-red", "run_completed", {"status": "COMPLETED"})

    assert ev1.seq == 1 and ev2.seq == 2 and ev3.seq == 3
    dumped = json.dumps(ev1.model_dump(mode="json"))
    assert "super-secret-token" not in dumped
    assert "sk-123456" not in dumped

    replayed = broker.list_events("run-red", since_seq=1)
    assert [e["seq"] for e in replayed] == [2, 3]

    async def _collect() -> list[str]:
        frames: list[str] = []
        async for chunk in broker.stream_sse("run-red", last_event_id=1, heartbeat_seconds=0.1):
            frames.append(chunk)
        return frames

    frames = asyncio.run(_collect())
    assert len(frames) == 2
    assert "id: 2\nevent: thought\n" in frames[0]
    assert "id: 3\nevent: run_completed\n" in frames[1]


def test_orchestrator_auto_binds_all_real_executors_without_not_bound():
    orchestrator_service.clear_sessions()
    db = _make_db()
    try:
        # 1. Pack v2 scenario (previously returned scenario_executor_not_bound)
        plan_v2 = orchestrator_service.create_plan(
            project_id=10,
            pack_slug="demo-webapp",
            instruction="多角色账号隔离与单页断网恢复",
            clarifications={"confirm_stateful_scope": "confirm_execute"},
            db=db,
        )
        assert plan_v2["state"] == "PLAN_FROZEN"
        done_v2 = orchestrator_service.run_frozen_session(
            project_id=10,
            session_id=plan_v2["session_id"],
            plan_digest=plan_v2["plan_digest"],
            human_confirmed=True,
            db=db,
        )
        reasons_v2 = " ".join(str(r.get("reason") or "") for r in done_v2["report"]["sub_goal_results"])
        assert "not_bound" not in reasons_v2

        # 2. Code-Act sandbox runner & build_default_executors return all 4 keys
        pack = discover_packs()["demo-webapp"]
        executors = build_default_executors(db, 10, 1, run_id="run-bind-check", pack=pack)
        assert {"scenario_executor", "suite_runner", "react_runner", "sandbox_runner"} == set(executors.keys())
        sbx_res = asyncio.run(
            executors["sandbox_runner"](
                pack,
                SimpleNamespace(sub_goal_id="SG-SBX", instruction_excerpt='print("hello-sandbox")'),
            )
        )
        assert sbx_res["outcome"] == "BLOCKED"
        assert "SANDBOX_NO_EVIDENCE" in sbx_res["reason"]
        assert "hello-sandbox" in sbx_res["stdout"]
    finally:
        db.close()


def test_llm_first_eval_generation_and_honest_fallback():
    db = _make_db()
    pack = discover_packs()["demo-webapp"]
    pts = parse_requirement_points("1. 会员权益生效与过期降级；\n2. 后台配置保存需 ETag 并发锁")
    try:
        # 1. Unconfigured LLM -> explicit DETERMINISTIC_FALLBACK provenance
        with patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=None):
            fallback = generate_eval_cases_with_llm(db, 1, pack=pack, version_code="v2.0", points=pts)
        assert fallback["used_llm"] is False
        assert fallback["generation_mode"] == "DETERMINISTIC_FALLBACK"
        assert fallback["degraded_reason"]

        rev_fb = generate_eval_suite(
            pack_slug="demo-webapp",
            version_code="v2.0",
            requirements=pts,
            generation_mode=fallback["generation_mode"],
            degraded_reason=fallback["degraded_reason"],
        )
        assert rev_fb.generation_mode == "DETERMINISTIC_FALLBACK"

        # 2. Configured LLM -> LLM_FIRST cases & clarifications injected cleanly
        fake_cfg = SimpleNamespace(provider_id=1, model="gemini-2.5-pro", api_base_url="https://llm.example.test")
        fake_llm_reply = {
            "content": json.dumps(
                {
                    "cases": [
                        {
                            "case_id": "LLM-LIFE-01",
                            "dimension": "lifecycle_ui",
                            "priority": "P0",
                            "title": "会员到期临界点降级并拒绝过期 Token",
                            "preconditions": "准备已过期测试账号",
                            "steps": ["访问权益中心", "直调受保护接口确认返回 403"],
                            "oracle": {"expected_behavior": "立即降级且返回 403", "execution_hint": "api_multi_role"},
                            "requirement_ref": "REQ-01",
                        }
                    ],
                    "clarification_questions": [
                        {
                            "question_id": "CLR-LLM-01",
                            "category": "time_boundary",
                            "severity": "BLOCKER",
                            "question": "到期时间以 UTC 还是用户本地时区为准？",
                            "why_it_matters": "防止跨时区提前失效或超期放行",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            "model_name": "gemini-2.5-pro",
        }
        with (
            patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=fake_cfg),
            patch("app.qa_agent.engine.llm_brain.ai_client.chat_completions_full", return_value=fake_llm_reply),
        ):
            llm_out = generate_eval_cases_with_llm(db, 1, pack=pack, version_code="v2.0", points=pts)

        assert llm_out["used_llm"] is True
        assert llm_out["generation_mode"] == "LLM_FIRST"
        assert llm_out["model_used"] == "gemini-2.5-pro"
        assert llm_out["cases"][0].case_id == "LLM-LIFE-01"
        assert llm_out["clarification_questions"][0].question_id == "CLR-LLM-01"

        rev_llm = generate_eval_suite(
            pack_slug="demo-webapp",
            version_code="v2.0",
            requirements=pts,
            llm_cases=llm_out["cases"],
            llm_clarifications=llm_out["clarification_questions"],
            generation_mode=llm_out["generation_mode"],
            model_used=llm_out["model_used"],
        )
        assert rev_llm.generation_mode == "LLM_FIRST"
        assert rev_llm.model_used == "gemini-2.5-pro"
        assert rev_llm.coverage.covered_points == 2  # REQ-02 auto-covered by gap fill!

        # 3. Root-cause diagnosis uses LLM when configured and falls back cleanly otherwise
        rc_reply = {
            "content": json.dumps(
                {
                    "root_cause_category": "MISSING_OPTIMISTIC_LOCK",
                    "severity": "P1",
                    "root_cause_summary": "配置保存接口缺少 ETag 校验导致并发静默覆盖",
                    "fix_suggestion": "返回 ETag 并在 PUT 时校验 If-Match 返回 412",
                    "confidence": 0.93,
                },
                ensure_ascii=False,
            ),
            "model_name": "gemini-2.5-pro",
        }
        with (
            patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=fake_cfg),
            patch("app.qa_agent.engine.llm_brain.ai_client.chat_completions_full", return_value=rc_reply),
        ):
            card = diagnose_root_cause_with_llm(
                db,
                1,
                case_id="REQ-02",
                title="配置并发覆盖",
                failure_reason="missing ETag header",
                http_status=200,
            )
        assert card.root_cause_category == "MISSING_OPTIMISTIC_LOCK"
        assert card.confidence == pytest.approx(0.93)
    finally:
        db.close()


def test_unified_runtime_hitl_gate_confirm_steer_cancel_and_crystallize():
    db = _make_db()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)
    try:
        # 1. Production mutating request pauses at AWAITING_CONFIRM gate (fail-closed)
        gated = rt.start_run(
            db,
            project_id=1,
            user_id=7,
            pack_slug="demo-webapp",
            instruction="在生产环境执行账号隔离与断网测试",
            environment="prod_readonly",
            sync_mode=True,
        )
        assert gated["status"] == "AWAITING_CONFIRM"
        run_id = gated["run_id"]
        assert any(e["event_type"] == "confirm_required" for e in broker.list_events(run_id))

        # 2. User intervenes with readonly_only clarification -> resumes & completes
        with patch("app.qa_agent.engine.executors.build_react_runner") as mock_react:
            async def _fake_react(_pack, goal):
                assert goal.risk_level == "L0"
                return {
                    "outcome": "PASS",
                    "reason": "readonly verified",
                    "teardown_verified": True,
                    "duration_ms": 120,
                    "assertions": [{"label": "首页响应", "passed": True}],
                    "react_trace": [{"status": "PASS", "action": "inspect_live_page", "args": {"url_or_path": "/verified"}}],
                }
            mock_react.return_value = _fake_react
            done = rt.intervene(
                db,
                project_id=1,
                user_id=7,
                run_id=run_id,
                action="clarify",
                payload={"answers": {"prod_write_blocked": "readonly_only"}},
                sync_mode=True,
            )
        assert done["status"] == "COMPLETED"
        assert done["report"]["release_verdict"] == "GO"

        # 3. Snapshot recovery & sidebar list
        snap = rt.get_run_snapshot(db, project_id=1, run_id=run_id)
        assert snap["status"] == "COMPLETED"
        assert len(snap["steps"]) >= 1
        listed = rt.list_runs(db, project_id=1)
        assert listed["total"] == 1 and listed["items"][0]["run_id"] == run_id

        # A confirmed production run cannot become an auto-approved suite.
        assert not snap["can_crystallize"]
        with pytest.raises(APIException) as unsafe:
            rt.crystallize_run(db, project_id=1, user_id=7, run_id=run_id)
        assert unsafe.value.http_status == 422
        with patch("app.qa_agent.engine.executors.build_react_runner", return_value=_fake_react):
            safe = rt.start_run(db, project_id=1, user_id=7, pack_slug="demo-webapp",
                                instruction="检查网页首页", environment="test", sync_mode=True)
        assert rt.get_run_snapshot(db, project_id=1, run_id=safe["run_id"])["can_crystallize"]
        crys = rt.crystallize_run(db, project_id=1, user_id=7, run_id=safe["run_id"], name="M1 Crystallized Suite")
        assert crys["step_count"] >= 1
        parsed = parse_suite_yaml(crys["yaml_spec"])
        assert parsed.suite_id == crys["suite_id"]

        # A terminal report is immutable, even if a stale UI sends another command.
        for action in ("pause", "resume", "steer", "cancel"):
            with pytest.raises(APIException) as ended:
                rt.intervene(db, project_id=1, user_id=7, run_id=run_id, action=action)
            assert ended.value.http_status == 409
        assert rt.get_run_snapshot(db, project_id=1, run_id=run_id)["status"] == "COMPLETED"

        # 6. Project isolation enforced
        with pytest.raises(APIException) as exc:
            rt.get_run_snapshot(db, project_id=999, run_id=run_id)
        assert exc.value.http_status == 404
    finally:
        db.close()


def test_targeted_eval_case_run_writes_back_revision_and_defect_ledger():
    db = _make_db()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)
    try:
        rev = generate_eval_suite(
            pack_slug="demo-webapp",
            version_code="v17.0-demo",
            requirements="1. 首页广告白名单缓存 TTL 校验",
        )
        saved_rev = governance_store.save_eval_revision(
            db,
            project_id=2,
            pack_slug="demo-webapp",
            version_code="v17.0-demo",
            version_id=None,
            revision_dict=rev.model_dump(mode="json"),
        )
        db.commit()
        rev_id = saved_rev["revision_id"]
        target_cid = saved_rev["cases"][0]["case_id"]

        with patch("app.qa_agent.engine.executors.build_react_runner") as mock_react:
            async def _failing_react(_pack, _goal):
                return {
                    "outcome": "FAIL",
                    "reason": "x-cache HIT age=618s missing ETag",
                    "http_status": 200,
                    "response_headers": {"x-cache": "HIT", "age": "618"},
                    "teardown_verified": True,
                    "duration_ms": 210,
                }
            mock_react.return_value = _failing_react
            res = rt.start_run(
                db,
                project_id=2,
                user_id=3,
                pack_slug="demo-webapp",
                revision_id=rev_id,
                case_ids=[target_cid],
                sync_mode=True,
            )

        assert res["status"] == "COMPLETED"
        assert res["report"]["release_verdict"] == "NO_GO"
        assert any(e["event_type"] == "defect_created" for e in broker.list_events(res["run_id"]))
        assert any(e["event_type"] == "case_updated" for e in broker.list_events(res["run_id"]))

        # Verify write-back persisted in QaEvalRevision & QaDefectLedger
        reloaded = db.get(QaEvalRevision, rev_id)
        updated_case = next(c for c in reloaded.revision_json["cases"] if c["case_id"] == target_cid)
        assert updated_case["status"] == "FAIL"
        assert updated_case["root_cause_card"] is not None
        ledger_rows = db.query(QaDefectLedger).filter(QaDefectLedger.project_id == 2).all()
        assert len(ledger_rows) == 1
    finally:
        db.close()


def test_health_summary_and_artifact_traversal_guard():
    db = _make_db()
    rt = AgentRuntime()
    try:
        health = rt.get_health_summary(db, project_id=1, pack_slug="demo-webapp", environment="test", probe_env=False)
        assert {"env_status", "env_latency_ms", "online_devices", "llm_ready", "vlm_ready", "model_name"} <= set(health.keys())

        # Create a session referencing an escaping artifact path and verify 403
        evil_path = str((default_artifacts_root().parent / "escape_secret.txt").resolve())
        governance_store.upsert_orchestration_session(
            db,
            project_id=1,
            session_dict={
                "session_id": "run-trav",
                "pack_slug": "demo-webapp",
                "environment": "test",
                "instruction": "traversal check",
                "state": "COMPLETED",
                "artifacts": [{"id": "art-evil", "path": evil_path, "mime_type": "text/plain"}],
            },
            mode="unified_run",
        )
        db.commit()
        with pytest.raises(APIException) as exc:
            rt.get_run_artifact_file(db, project_id=1, run_id="run-trav", artifact_id="art-evil")
        assert exc.value.http_status == 403

        # Confirm new routes mounted cleanly in OpenAPI without clashing with legacy /qa-agent/runs
        from app.main import app as fastapi_app

        paths = set(fastapi_app.openapi()["paths"].keys())
        assert "/api/v1/qa-agent/runs" in paths  # legacy preserved
        assert "/api/v1/qa-agent/v2/runs" in paths
        assert "/api/v1/qa-agent/v2/runs/{run_id}/events" in paths
        assert "/api/v1/qa-agent/v2/runs/{run_id}/intervene" in paths
        assert "/api/v1/qa-agent/v2/runs/{run_id}/artifacts/{artifact_id}" in paths
        assert "/api/v1/qa-agent/v2/runs/{run_id}/crystallize" in paths
        assert "/api/v1/qa-agent/health-summary" in paths
    finally:
        db.close()
