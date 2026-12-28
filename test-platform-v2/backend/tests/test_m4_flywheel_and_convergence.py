"""M4 Verification: Closed-Loop Knowledge Flywheel & Dual-Track Convergence Cleanup."""

from __future__ import annotations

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
from app.main import app
from app.models import qa_agent as _qa_models  # noqa: F401
from app.models import qa_governance as _gov_models  # noqa: F401
from app.models.qa_governance import QaKnowledgeFeedbackLog
from app.qa_agent import governance_store
from app.qa_agent.engine import (
    AgentRuntime,
    RunEventBroker,
    diagnose_root_cause_with_llm,
    generate_eval_cases_with_llm,
    load_approved_selector_overrides,
    load_effective_knowledge_rules,
)
from app.qa_agent.eval_revision import parse_requirement_points
from app.qa_agent.pack_loader import discover_packs


def _make_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _mock_http_factory(status_code: int = 200):
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"code": 0, "data": {"ok": True}}, request=request)

    transport = httpx.MockTransport(_handler)
    return lambda timeout: httpx.Client(transport=transport, timeout=timeout, trust_env=False)


def _get_demo_pack():
    packs = discover_packs()
    assert packs, "Expected at least one pack under packs/"
    return next(iter(packs.values()))


def test_flywheel_feedback_loop_into_llm_planning_root_cause_and_runtime():
    db = _make_db()
    pack = _get_demo_pack()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)

    try:
        # 1. Seed a completed run with a finding
        session_id = "run-m4-seed-001"
        governance_store.upsert_orchestration_session(
            db,
            project_id=1,
            session_dict={
                "session_id": session_id,
                "pack_slug": pack.slug,
                "environment": "test",
                "state": "REPORT",
                "runtime_status": "COMPLETED",
                "instruction": "检查订单并发提交幂等性",
                "report": {
                    "findings": [
                        {
                            "fingerprint": "fp-m4-001",
                            "sub_goal_id": "SG-01",
                            "title": "并发提交订单出现重复扣款",
                            "severity": "P0",
                            "reason": "duplicate charge on parallel POST",
                            "root_cause": "缺少幂等键校验",
                            "fix_suggestion": "服务端增加 Idempotency-Key 唯一索引校验",
                        }
                    ],
                    "sub_goal_results": [],
                },
            },
            mode="unified_run",
        )
        db.commit()

        # 2. Submit feedback derived automatically from the run finding
        fb_res = rt.submit_run_feedback(
            db,
            project_id=1,
            run_id=session_id,
            applied_by="qa-lead",
        )
        assert fb_res["applied_count"] == 1
        assert fb_res["pack_slug"] == pack.slug
        stored = db.query(QaKnowledgeFeedbackLog).filter_by(project_id=1, session_id=session_id).all()
        assert len(stored) == 1
        assert "并发提交订单出现重复扣款" in stored[0].title

        # 3. Record an approved self-heal selector override
        governance_store.upsert_heal_patch_review(
            db,
            project_id=1,
            proposal_id="heal-m4-001",
            pack_slug=pack.slug,
            session_id=session_id,
            status="APPROVED",
            reviewer="qa-lead",
            payload={
                "page_ref": "checkout",
                "control_ref": "submit_btn",
                "new_selector": "[data-testid='checkout-submit-v2']",
            },
        )
        db.commit()

        # 4. Verify ordering: feedback flywheel first, then approved heal, then pack baseline
        effective = load_effective_knowledge_rules(db, project_id=1, pack_slug=pack.slug, pack=pack)
        assert effective
        assert effective[0]["source"] == "feedback_flywheel"
        assert "并发提交订单出现重复扣款" in effective[0]["title"]
        assert any(r["source"] == "approved_heal" for r in effective)

        overrides = load_approved_selector_overrides(db, project_id=1, pack_slug=pack.slug)
        assert overrides.get("checkout.submit_btn") == "[data-testid='checkout-submit-v2']"

        # 5. Verify LLM eval planning injects both flywheel rules and approved selectors
        captured_prompts: list[dict] = []

        def _fake_chat(_db, _pid, *, system_prompt, user_message, **_kwargs):
            payload = json.loads(user_message)
            captured_prompts.append(payload)
            if "baseline_category" in payload:
                return {
                    "model_name": "mock-llm",
                    "content": json.dumps(
                        {
                            "root_cause_category": "MISSING_OPTIMISTIC_LOCK",
                            "severity": "P0",
                            "root_cause_summary": "命中历史防线：缺少幂等键校验",
                            "fix_suggestion": "校验 Idempotency-Key",
                            "confidence": 0.92,
                        },
                        ensure_ascii=False,
                    ),
                }
            return {
                "model_name": "mock-llm",
                "content": json.dumps(
                    {
                        "cases": [
                            {
                                "case_id": "CONC-IDEM-01",
                                "dimension": "concurrency",
                                "priority": "P0",
                                "title": "并发提交验证 Idempotency-Key 去重",
                                "steps": ["并发发送两次订单请求", "校验仅扣款一次"],
                                "oracle": {"expected_behavior": "仅产生一笔有效订单", "execution_hint": "api_multi_role"},
                                "requirement_ref": "REQ-01",
                            }
                        ],
                        "clarification_questions": [],
                    },
                    ensure_ascii=False,
                ),
            }

        fake_cfg = SimpleNamespace(model="mock-llm")
        points = parse_requirement_points("1. 支持用户提交订单并防止重复扣款")
        with (
            patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=fake_cfg),
            patch("app.qa_agent.engine.llm_brain.ai_client.chat_completions_full", side_effect=_fake_chat),
            patch("app.qa_agent.engine.runtime.AgentRuntime._resolve_pack", return_value=pack),
        ):
            llm_res = generate_eval_cases_with_llm(
                db,
                1,
                pack=pack,
                version_code="v4.0.0",
                points=points,
            )
            assert llm_res["used_llm"] is True
            assert llm_res["flywheel_rules_injected"] >= 2
            eval_prompt = captured_prompts[0]
            assert any("并发提交订单出现重复扣款" in r["title"] for r in eval_prompt["business_rules"] if r.get("source") == "feedback_flywheel")
            assert eval_prompt["approved_selector_overrides"]["checkout.submit_btn"] == "[data-testid='checkout-submit-v2']"

            # 6. Verify root-cause diagnosis also receives learned flywheel rules
            rc_card = diagnose_root_cause_with_llm(
                db,
                1,
                case_id="CASE-01",
                title="订单重复提交",
                failure_reason="duplicate charge",
                pack_slug=pack.slug,
            )
            assert rc_card.root_cause_category == "MISSING_OPTIMISTIC_LOCK"
            diag_prompt = captured_prompts[1]
            assert any("并发提交订单出现重复扣款" in r["title"] for r in diag_prompt["learned_business_rules"])

            # 7. Verify next start_run emits flywheel_rules_count >= 1 on run_started
            run_res = rt.start_run(
                db,
                project_id=1,
                pack_slug=pack.slug,
                instruction="检查首页连通性",
                sync_mode=True,
                http_client_factory=_mock_http_factory(200),
            )
            events = broker.list_events(run_res["run_id"])
            started = next(e for e in events if e["event_type"] == "run_started")
            assert started["payload"]["flywheel_rules_count"] >= 2
    finally:
        db.close()


def test_submit_run_feedback_rejects_empty_run_without_items():
    db = _make_db()
    pack = _get_demo_pack()
    rt = AgentRuntime(broker=RunEventBroker())
    try:
        governance_store.upsert_orchestration_session(
            db,
            project_id=1,
            session_dict={
                "session_id": "run-m4-empty",
                "pack_slug": pack.slug,
                "environment": "test",
                "state": "REPORT",
                "runtime_status": "COMPLETED",
                "report": {"findings": [], "sub_goal_results": []},
            },
            mode="unified_run",
        )
        db.commit()
        with pytest.raises(APIException) as exc:
            rt.submit_run_feedback(db, project_id=1, run_id="run-m4-empty", applied_by="qa")
        assert exc.value.http_status == 400
    finally:
        db.close()


def test_openapi_feedback_active_and_legacy_aiqe_deprecated():
    spec = app.openapi()
    paths = spec["paths"]

    fb_path = "/api/v1/qa-agent/v2/runs/{run_id}/feedback"
    assert fb_path in paths, f"Missing {fb_path} in OpenAPI schema"
    assert "post" in paths[fb_path]
    assert not paths[fb_path]["post"].get("deprecated", False)

    aiqe_ops = [
        (p, m, op)
        for p, methods in paths.items()
        if p.startswith("/api/v1/aiqe/")
        for m, op in methods.items()
        if m in ("get", "post", "put", "patch", "delete")
    ]
    assert aiqe_ops, "Expected legacy /api/v1/aiqe/* routes to remain mounted for compatibility"
    non_deprecated = [(p, m) for p, m, op in aiqe_ops if not op.get("deprecated", False)]
    assert not non_deprecated, f"Legacy AIQE routes missing deprecated=True: {non_deprecated[:10]}"
