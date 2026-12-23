"""Regression tests for P0 closed-loop bug fixes across ReAct Agent, KB, and Eval Workbench."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models.eval_set import EvalItem, EvalSet
from app.models.knowledge import KnowledgeChunk, KnowledgeSource
from app.models.qa_agent import QaAgentRun
from app.qa_agent import service as qa_service
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.react_agent import run_react_qa_session
from app.services.eval import eval_service
from app.services.knowledge import business_kb_service, search_service

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKS_ROOT = REPO_ROOT / "packs"


def _load_sports_pack():
    return discover_packs(PACKS_ROOT)["demo-webapp"]


def test_react_agent_mobile_android_observation_passes(db_session, tmp_path: Path, monkeypatch):
    """Android real-device browser visit should satisfy 'Android' observation requirement instead of forcing BLOCKED."""
    pack = _load_sports_pack()
    turns = iter(
        [
            {
                "content": json.dumps(
                    {
                        "thought": "使用安卓真机打开首页检查页面可用性",
                        "action": "inspect_live_page",
                        "args": {"url_or_path": "/", "viewport": "mobile"},
                    },
                    ensure_ascii=False,
                )
            },
            {
                "content": json.dumps(
                    {
                        "thought": "页面已正常打开并获取安卓真机证据",
                        "action": "finish",
                        "args": {
                            "verdict": "PASS",
                            "summary": "Android Chrome 真机首页渲染正常",
                            "answer_markdown": "## 结论\nAndroid Chrome 首页渲染正常，无报错。",
                        },
                    },
                    ensure_ascii=False,
                )
            },
        ]
    )
    monkeypatch.setattr("app.services.ai_client.chat_completions_full", lambda *a, **kw: next(turns))
    monkeypatch.setattr(
        "app.qa_agent.mobile_devices.visit_browser_on_client",
        lambda url, **kw: {
            "final_url": url,
            "http_status": 200,
            "title": "CamelTV Mobile",
            "text": "Football Live Scores",
            "screenshot_png": b"\x89PNG\r\n\x1a\nfake",
            "console_errors": [],
            "failed_requests": [],
            "client_evidence": {
                "client_kind": "android_real_chrome",
                "real_device": True,
                "device_model": "Pixel 8",
            },
        },
    )

    res = run_react_qa_session(
        db_session,
        project_id=1,
        pack=pack,
        run_id="react-android-ok",
        instruction="请用 Android 真机验证首页是否正常打开",
        environment="test",
        client_target="android:pixel-8",
        artifacts_root=tmp_path,
    )
    assert res.outcome == "PASS"
    assert "Android Chrome" in res.summary["agent_summary"]


def test_react_agent_fail_preserves_detailed_ai_report(db_session, tmp_path: Path, monkeypatch):
    """When ReAct Agent detects a real bug and returns FAIL, keep the AI summary and markdown report."""
    pack = _load_sports_pack()
    turns = iter(
        [
            {
                "content": json.dumps(
                    {
                        "thought": "打开首页核对渲染状态",
                        "action": "inspect_live_page",
                        "args": {"url_or_path": "/"},
                    },
                    ensure_ascii=False,
                )
            },
            {
                "content": json.dumps(
                    {
                        "thought": "发现页面报错并输出详细故障定位",
                        "action": "finish",
                        "args": {
                            "verdict": "FAIL",
                            "summary": "首页赛事列表为空且存在 500 接口异常",
                            "answer_markdown": "## 缺陷定位\n- 接口 `/api/matches` 返回 500\n- 页面无兜底提示",
                        },
                    },
                    ensure_ascii=False,
                )
            },
        ]
    )
    monkeypatch.setattr("app.services.ai_client.chat_completions_full", lambda *a, **kw: next(turns))

    def fake_desktop_visit(url, **kw):
        return {
            "final_url": url,
            "http_status": 200,
            "title": "CamelTV",
            "text": "Error loading matches",
            "screenshot_png": b"\x89PNG\r\n\x1a\nfake",
            "console_errors": ["TypeError: undefined"],
            "failed_requests": [{"url": "/api/matches", "status": 500}],
        }

    res = run_react_qa_session(
        db_session,
        project_id=1,
        pack=pack,
        run_id="react-fail-report",
        instruction="检查 PC 首页赛事列表是否异常",
        environment="test",
        artifacts_root=tmp_path,
        browser_visitor=fake_desktop_visit,
    )
    assert res.outcome == "FAIL"
    assert res.summary["agent_summary"] == "首页赛事列表为空且存在 500 接口异常"
    assert "缺陷定位" in res.summary["agent_answer_markdown"]
    assert "执行轨迹" in res.summary["agent_answer_markdown"]


def test_launch_agent_task_sync_mode_forwards_client_target(db_session, monkeypatch):
    """Sync mode (async_mode=False) must forward client_target into run_react_qa_session."""
    captured: dict[str, object] = {}

    def fake_run_react(db, project_id, pack, **kwargs):
        captured["client_target"] = kwargs.get("client_target")
        from app.qa_agent.runner import RunExecutionResult

        return RunExecutionResult(
            outcome="PASS",
            total_cases=1,
            passed_cases=1,
            failed_cases=0,
            blocked_cases=0,
            summary={"mode": "react_agent", "agent_summary": "ok"},
            cases=[],
            artifacts=[],
        )

    monkeypatch.setattr("app.qa_agent.service.run_react_qa_session", fake_run_react)
    monkeypatch.setattr("app.qa_agent.react_agent.run_react_qa_session", fake_run_react)
    monkeypatch.setattr("app.qa_agent.service._deterministic_nl_plan", lambda *a, **kw: {"intent": "free"})

    qa_service.launch_agent_task(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        instruction="验证首页在安卓真机的表现",
        environment="test",
        async_mode=False,
        client_target="android:demo-serial",
    )
    assert captured["client_target"] == "android:demo-serial"


def test_kb_card_upsert_supersedes_old_and_default_search_excludes_superseded(db_session):
    """Updating a business card supersedes the previous source, and default search/listing excludes superseded."""
    first = business_kb_service.upsert_business_card(
        db_session,
        project_id=1,
        card_type="business_rule",
        title="赛事卡片规则",
        content="旧规则：只展示足球赛事卡片，唯一词旧版足球标识。",
        module_name="home",
    )
    second = business_kb_service.upsert_business_card(
        db_session,
        project_id=1,
        card_type="business_rule",
        title="赛事卡片规则",
        content="新规则：同时展示足球与篮球赛事卡片，唯一词新版双球标识。",
        module_name="home",
    )
    assert first["source_id"] != second["source_id"]

    old_src = db_session.get(KnowledgeSource, first["source_id"])
    assert old_src is not None
    assert old_src.status == "superseded"

    # Default hybrid_search must exclude superseded sources
    old_hits = search_service.hybrid_search(
        db_session, project_id=1, query="旧版足球标识", top_k=5, mode="keyword"
    )
    assert all(h.source_id != first["source_id"] for h in old_hits)

    new_hits = search_service.hybrid_search(
        db_session, project_id=1, query="新版双球标识", top_k=5, mode="keyword"
    )
    assert any(h.source_id == second["source_id"] for h in new_hits)

    # list_business_cards must not return superseded source
    cards = business_kb_service.list_business_cards(db_session, project_id=1, card_type="business_rule")
    returned_ids = {c["id"] for c in cards["items"]}
    assert first["source_id"] not in returned_ids
    assert second["source_id"] in returned_ids


def test_kb_route_embeds_after_commit(client, auth_headers, db_session, monkeypatch):
    """Business card route must call embed_pending_chunks_in_new_session only after db.commit()."""
    from sqlalchemy.orm import sessionmaker

    TestSession = sessionmaker(bind=db_session.get_bind(), autoflush=False, autocommit=False)
    observed_committed_chunks: list[int] = []

    def fake_embed(project_id: int, source_id: int | None = None, limit: int | None = None):
        with TestSession() as check_db:
            q = check_db.query(KnowledgeChunk).filter(KnowledgeChunk.project_id == project_id)
            if source_id is not None:
                q = q.filter(KnowledgeChunk.source_id == source_id)
            observed_committed_chunks.append(q.count())
        return {"embedded": 0, "skipped": 0}

    monkeypatch.setattr("app.api.v1.knowledge_business.embed_pending_chunks_in_new_session", fake_embed)

    resp = client.post(
        "/api/v1/knowledge/business-cards",
        headers=auth_headers,
        json={
            "card_type": "domain_glossary",
            "title": "事务提交后向量化验证",
            "content": "该知识卡片必须在主事务 commit 之后才触发独立 Session 向量化。",
            "module_name": "rag",
        },
    )
    assert resp.status_code == 201
    assert observed_committed_chunks == [1]


def test_eval_mobile_probe_desktop_no_fake_pass_and_multi_client_sync(db_session, monkeypatch):
    """mobile_probe on desktop_chromium must run real browser check; multi-client dispatch sync aggregates all runs."""
    es = EvalSet(
        project_id=1,
        pack_slug="demo-webapp",
        title="多端与真探活回归",
        target_version="15.0.0",
        scope_profile="lite",
        status="in_review",
        quality_score=95,
    )
    db_session.add(es)
    db_session.flush()

    probe_item = EvalItem(
        eval_set_id=es.id,
        item_code="EV-001",
        dimension="client_ux",
        title="桌面端真实页面探活",
        priority="P1",
        execution_mode="mobile_probe",
        target_clients_json=json.dumps(["desktop_chromium"]),
        executable_spec_json=json.dumps({"url": "https://test.www.example.com/"}),
        oracle_json=json.dumps({"expected": "HTTP 200 且无失败请求"}),
    )
    agent_item = EvalItem(
        eval_set_id=es.id,
        item_code="EV-002",
        dimension="contract",
        title="多端派发一致性校验",
        priority="P1",
        execution_mode="react_agent",
        target_clients_json=json.dumps(["desktop_chromium", "android:demo-1"]),
        executable_spec_json=json.dumps({"instruction": "校验首页列表"}),
        oracle_json=json.dumps({"expected": "双端均通过"}),
    )
    db_session.add_all([probe_item, agent_item])
    db_session.flush()

    # 1. Desktop mobile_probe returns HTTP 500 -> must FAIL (not fake PASS)
    monkeypatch.setattr(
        "app.qa_agent.mobile_devices.visit_browser_on_client",
        lambda url, **kw: {
            "final_url": url,
            "http_status": 500,
            "failed_requests": [{"url": url, "status": 500}],
            "console_errors": [],
        },
    )

    launched_clients: list[str] = []
    run_counter = {"n": 0}

    def fake_launch_agent(db, **kw):
        run_counter["n"] += 1
        rid = f"run-multi-{run_counter['n']}"
        client_t = str(kw.get("client_target") or "desktop_chromium")
        launched_clients.append(client_t)
        db.add(
            QaAgentRun(
                id=rid,
                project_id=1,
                pack_slug="demo-webapp",
                suite_id="react-agent",
                mode="react_agent",
                environment="test",
                status="COMPLETED",
                outcome="PASS" if run_counter["n"] == 1 else "FAIL",
                total_cases=1,
                passed_cases=1 if run_counter["n"] == 1 else 0,
                failed_cases=0 if run_counter["n"] == 1 else 1,
                blocked_cases=0,
                created_by=1,
            )
        )
        db.flush()
        return {"id": rid, "outcome": "RUNNING"}

    monkeypatch.setattr("app.qa_agent.service.launch_agent_task", fake_launch_agent)

    dispatched = eval_service.approve_and_dispatch_eval_set(
        db_session,
        project_id=1,
        eval_set_id=es.id,
        user_id=1,
        async_mode=True,
        client_targets=["desktop_chromium", "android:demo-1"],
    )
    db_session.flush()

    by_code = {it["item_code"]: it for it in dispatched["items"]}
    # mobile_probe on desktop_chromium returned 500 -> must be FAIL, never fake PASS
    assert by_code["EV-001"]["execution_outcome"] == "FAIL"
    # react_agent item dispatched to both clients
    assert launched_clients == ["desktop_chromium", "android:demo-1"]

    # Sync runs: run 1 PASS + run 2 FAIL -> aggregated outcome must be FAIL and emit defect KB patch
    synced = eval_service.sync_eval_set_runs(db_session, project_id=1, eval_set_id=es.id)
    synced_by_code = {it["item_code"]: it for it in synced["items"]}
    assert synced_by_code["EV-002"]["execution_outcome"] == "FAIL"
    assert synced["sync_meta"]["new_defect_patches"] >= 1
