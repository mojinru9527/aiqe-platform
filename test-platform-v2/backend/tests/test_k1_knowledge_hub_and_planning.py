"""K1 Verification: Unified Test Knowledge Hub, LLM Knowledge-Driven Planning & Env-Blocker Guard."""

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
from app.models import qa_agent as _qa_models  # noqa: F401
from app.models import qa_governance as _gov_models  # noqa: F401
from app.models.qa_governance import QaDefectLedger
from app.qa_agent import governance_store
from app.qa_agent.engine import (
    AgentRuntime,
    RunEventBroker,
    classify_env_blocker,
    create_custom_knowledge_rule,
    delete_custom_knowledge_rule,
    plan_mission_with_knowledge,
    preview_pack_doc,
    retrieve_test_knowledge,
    update_defect_ledger_status,
)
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


def _get_demo_pack():
    packs = discover_packs()
    assert packs
    return next((p for p in packs.values() if p.slug == "demo-webapp"), next(iter(packs.values())))


def test_knowledge_hub_retrieval_crud_and_doc_preview():
    db = _make_db()
    pack = _get_demo_pack()
    try:
        created = create_custom_knowledge_rule(
            db,
            project_id=1,
            pack_slug=pack.slug,
            title="鉴权响应头必须包含 X-Content-Type-Options",
            detail="所有登录态 API 应返回 X-Content-Type-Options: nosniff 且不得泄露堆栈",
            redline=True,
            applied_by="qa-lead",
        )
        assert created["id"]
        assert created["source"] == "manual_rule"

        governance_store.upsert_defect_ledger_entry(
            db,
            project_id=1,
            pack_slug=pack.slug,
            fingerprint="fp-k1-auth-01",
            title="鉴权接口缺少 nosniff 安全头",
            severity="P1",
            root_cause="网关未配置安全响应头策略",
            status="OPEN",
        )
        db.commit()

        res = retrieve_test_knowledge(
            db,
            project_id=1,
            pack=pack,
            query="核对登录鉴权响应头与敏感信息泄露",
            top_k=8,
        )
        assert res["items"]
        titles = [it["title"] for it in res["items"]]
        assert any("X-Content-Type-Options" in t for t in titles)
        assert any(it["source"] == "defect_guard" for it in res["items"])
        assert res["stats"]["flywheel_rules"] >= 1
        assert res["stats"]["defect_guards"] >= 1

        # Update defect ledger status cleanly
        updated = update_defect_ledger_status(
            db,
            project_id=1,
            fingerprint="fp-k1-auth-01",
            status="ENV_BLOCKED",
            note="DNS 不可达误报",
        )
        assert updated["status"] == "ENV_BLOCKED"

        # Preview existing doc on disk, 404 missing declared doc, & reject traversal
        from pathlib import Path

        kdir = Path(pack.pack_dir) / "knowledge" if pack.pack_dir else None
        existing_md = sorted(kdir.glob("*.md"))[0] if kdir and kdir.is_dir() and list(kdir.glob("*.md")) else None
        if existing_md is not None:
            pv = preview_pack_doc(pack, doc_path=f"knowledge/{existing_md.name}")
            assert pv["char_count"] > 0
        with pytest.raises(APIException) as exc:
            preview_pack_doc(pack, doc_path="../../etc/passwd")
        assert exc.value.http_status in (403, 404)

        # Delete custom rule cleanly
        deleted = delete_custom_knowledge_rule(db, project_id=1, rule_id=f"fb-{created['id']}")
        assert deleted["deleted"] is True
    finally:
        db.close()


def test_knowledge_driven_llm_plan_avoids_static_suite_hijack():
    db = _make_db()
    pack = _get_demo_pack()
    try:
        create_custom_knowledge_rule(
            db,
            project_id=1,
            pack_slug=pack.slug,
            title="安全响应头核查基线",
            detail="检查 X-Content-Type-Options 与 Set-Cookie HttpOnly",
            applied_by="qa",
        )

        captured: list[dict] = []

        def _fake_chat(_db, _pid, *, system_prompt, user_message, **_kwargs):
            captured.append(json.loads(user_message))
            return {
                "model_name": "deepseek-v4-flash",
                "content": json.dumps(
                    {
                        "route": "react_custom",
                        "rationale": "用户要求核查鉴权响应头与敏感信息泄露，命中安全响应头基线，应走定制 ReAct 只读探测",
                        "sub_goals": [
                            {
                                "title": "核查鉴权响应头与敏感信息泄露",
                                "mode": "react_subgoal",
                                "target_ref": "react:focused_probe",
                                "instruction_excerpt": "验证 X-Content-Type-Options、Cookie 与响应体无堆栈泄露",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
            }

        fake_cfg = SimpleNamespace(model="deepseek-v4-flash")
        with (
            patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=fake_cfg),
            patch("app.qa_agent.engine.llm_brain.ai_client.chat_completions_full", side_effect=_fake_chat),
        ):
            session, prov = plan_mission_with_knowledge(
                db,
                1,
                pack=pack,
                instruction="帮我核对登录鉴权响应头并检查是否存在敏感信息泄露",
                environment="test",
            )
        assert prov["mode"] == "LLM_KNOWLEDGE_PLAN"
        assert prov["model_used"] == "deepseek-v4-flash"
        assert prov["knowledge_hits"]
        assert len(session.sub_goals) == 1
        assert session.sub_goals[0].mode == "react_subgoal"
        assert captured and captured[0]["retrieved_knowledge"]
    finally:
        db.close()


def test_env_blocker_prevents_filing_fake_p1_defect():
    is_blk, msg = classify_env_blocker("ConnectError: [Errno 11001] getaddrinfo failed", "", 0)
    assert is_blk is True
    assert "环境阻塞" in msg

    is_blk_http, _ = classify_env_blocker("HTTP 500 Internal Server Error", "空指针异常", 500)
    assert is_blk_http is False

    is_blk_rc, _ = classify_env_blocker("assertion_failed", "与 REQ-01 的业务实现无关，属环境阻塞", 0)
    assert is_blk_rc is False

    is_blk_http0, _ = classify_env_blocker(
        "核验未通过，存在失败步骤",
        "HTTP 状态为 0 且响应头、响应体和 Console 均为空，被误报为泄露校验不通过",
        0,
    )
    assert is_blk_http0 is False

    db = _make_db()
    pack = _get_demo_pack()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)
    try:
        def _boom_exec(*_args, **_kwargs):
            return {"outcome": "FAIL", "reason": "ConnectError: [Errno 11001] getaddrinfo failed", "http_status": 0}

        async def _async_boom(*_args, **_kwargs):
            return _boom_exec()

        with (
            patch("app.qa_agent.engine.runtime.AgentRuntime._resolve_pack", return_value=pack),
            patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=None),
            patch(
                "app.qa_agent.engine.runtime.build_default_executors",
                return_value={
                    "react_runner": _async_boom,
                    "suite_runner": _async_boom,
                    "sandbox_runner": _async_boom,
                    "scenario_executor": SimpleNamespace(execute=_async_boom),
                },
            ),
        ):
            res = rt.start_run(
                db,
                project_id=1,
                pack_slug=pack.slug,
                instruction="检查首页连通性",
                sync_mode=True,
                http_client_factory=lambda t: httpx.Client(timeout=t, trust_env=False),
            )
        assert res["findings"] == []
        assert res["sub_goal_results"][0]["outcome"] == "BLOCKED"
        assert db.query(QaDefectLedger).count() == 0
    finally:
        db.close()


def test_day0_partial_preflight_baseline_probe_and_inherit_llm(monkeypatch):
    from app.models.ai_provider import AiProvider
    from app.qa_agent.engine import build_react_runner, inherit_default_ai_provider
    from app.qa_agent.orchestrator import SubGoalSpec

    db = _make_db()
    pack = _get_demo_pack()
    try:
        # 1. Partial reachability: web_url 200, secondary h5_url DNS failure -> DEGRADED, ok=True, severity=WARN
        def _partial_factory(_t: int):
            def _handler(request: httpx.Request) -> httpx.Response:
                if "m." in str(request.url):
                    raise httpx.ConnectError("[Errno 11001] getaddrinfo failed", request=request)
                return httpx.Response(200, text="<html>ok</html>", headers={"x-content-type-options": "nosniff"}, request=request)

            return httpx.Client(transport=httpx.MockTransport(_handler), timeout=5.0, trust_env=False)

        pf = governance_store.run_onboarding_preflight(
            db,
            project_id=9,
            urls={"web_url": "https://app.example.test", "h5_url": "https://m.example.test"},
            auth_slots=["TEST_SLOT"],
            denied_paths=["/pay", "/withdraw", "/refund"],
            client_factory=_partial_factory,
        )
        assert pf["ok"] is True
        assert pf["status"] == "DEGRADED"
        reach = next(c for c in pf["checks"] if c["key"] == "reachability")
        assert reach["severity"] == "WARN"
        assert any("getaddrinfo" in str(d.get("error", "")) for d in reach["details"])

        # 2. Deterministic Day-0 baseline probe when no LLM is configured
        events: list[tuple[str, dict]] = []
        runner = build_react_runner(
            db,
            9,
            run_id="run-day0-base",
            environment="test",
            on_event=lambda et, ep: events.append((et, ep)),
            http_client_factory=_partial_factory,
        )
        goal = SubGoalSpec(sub_goal_id="SG-01", title="首页核验", mode="react_subgoal", target_ref="react:probe")
        import asyncio

        with patch("app.qa_agent.engine.llm_brain.ai_client.resolve_config", return_value=None):
            res = asyncio.run(runner(pack, goal))
        assert res["outcome"] == "FAIL"
        assert any(not a["passed"] and "Strict-Transport-Security" in a["label"] for a in res["assertions"])
        assert len(res["assertions"]) >= 4
        assert any(et == "network_captured" for et, _ in events)
        assert "尚未配置 AI 模型" in res["reason"]

        # 3. Inherit default AI provider without exposing plaintext key
        db.add(
            AiProvider(
                project_id=1,
                name="Platform Default",
                provider_type="openai_compatible",
                api_base_url="https://api.example.test/v1",
                api_key_encrypted="ENC::SUPER_SECRET_CIPHERTEXT",
                models='["deepseek-v4-flash"]',
                default_model="deepseek-v4-flash",
                is_default=True,
                enabled=True,
            )
        )
        db.commit()
        monkeypatch.setenv("AIQE_SHARED_PROVIDER_ID", str(db.query(AiProvider).one().id))
        monkeypatch.setattr("app.services.ai_config_service.ai_config_service.test_connection", lambda *args: {"ok": True})
        inherited = inherit_default_ai_provider(db, project_id=9)
        assert inherited["inherited"] is True
        assert inherited["default_model"] == "deepseek-v4-flash"
        assert "api_key" not in inherited
        assert "SUPER_SECRET" not in json.dumps(inherited)

        # Calling again returns already_configured cleanly
        again = inherit_default_ai_provider(db, project_id=9)
        assert again["already_configured"] is True
    finally:
        db.close()
