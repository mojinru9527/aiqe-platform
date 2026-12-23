"""Unit & integration tests for Senior QA Evaluator (7-dim Eval Set, Dual Scorer, Risk Waiver, KB Evolution)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.models.eval_set import EvalSet, EvalWaiver
from app.models.knowledge import KnowledgeSource
from app.services.eval import eval_generator, eval_scorer, eval_service
from app.services.knowledge import business_kb_service, search_service
from tests.eval_proof import proof


def test_layer1_quality_scorer_catches_hallucination_and_vague_oracle():
    items = [
        {
            "item_code": "EV-001",
            "dimension": "contract",
            "priority": "P0",
            "source_trace": {"ac_ref": "AC-1"},
            "target_clients": ["desktop_chromium"],
            "executable_spec": {"api_path": "/api/nonexistent/hallucinated", "risk_level": "L1"},
            "oracle": {"expected": "显示正常"},
        }
    ]
    res = eval_scorer.score_eval_set_quality(
        items,
        ac_ids=["AC-1", "AC-2"],
        scope_profile="standard",
        api_catalog_paths={"/camel-service/ee/sports_live/home_match"},
        expected_impact_modules=["camel-service"],
    )
    assert res["passed_threshold"] is False
    assert "AC-2" in res["missing_ac_ids"]
    assert any("hallucinated" in p for p in res["hallucinated_paths"])
    assert "EV-001" in res["vague_item_codes"]


def test_generate_review_freeze_waive_and_kb_evolution_end_to_end(db_session):
    # Seed an old active rule in KB so KB Diff & supersede can be verified
    old_card = business_kb_service.upsert_business_card(
        db_session,
        project_id=1,
        card_type="business_rule",
        title="首页球类展示旧规则",
        content="首页默认仅展示足球赛事，不展示篮球混合流。",
        module_name="home",
    )
    old_source_id = old_card["source_id"]
    assert old_source_id is not None

    # 1. Generate 7-dim Standard EvalSet (deterministic mode without external LLM)
    es = eval_generator.generate_eval_set(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        title="v14.2 首页支持足球与篮球切换",
        requirement_text="1. 首页顶部支持足球与篮球 Tab 切换\n2. 移动端 Chrome 与 Safari 无横向溢出且无广告遮挡",
        target_version="14.2.0",
        scope_profile="standard",
        target_clients=["api", "desktop_chromium", "android_real_chrome", "ios_real_safari"],
        user_id=1,
        use_ai=False,
    )
    detail = eval_service.serialize_eval_set_detail(db_session, es)
    assert detail["quality_score"] >= 80.0
    assert detail["status"] == "in_review"
    assert len(detail["ambiguities"]) >= 1
    # Standard profile explicitly records skipped 'resilience_concurrency' in exclusions
    assert any(ex["dimension"] == "resilience_concurrency" for ex in detail["exclusions"])
    assert len(detail["knowledge_patches"]) >= 1

    # 2. Human review: add a boundary item & propose KB patch
    detail = eval_service.add_human_eval_item(
        db_session,
        1,
        es.id,
        dimension="client_ux",
        title="阿语 RTL 下比分牌不反转",
        priority="P2",
        target_clients=["android_real_chrome", "ios_real_safari"],
        oracle_expected="dir == 'rtl' 且比分牌数值顺序与英文一致，horizontal_overflow == false",
        propose_kb_patch=True,
    )
    assert any(it["review_action"] == "added_by_human" for it in detail["items"])

    # Exercise manual scoring without spoofing automatic results.
    for row in detail["items"]:
        eval_service.update_eval_item(db_session, 1, es.id, row["id"], execution_mode="manual_only")

    # 3. Approve & freeze (dry_run_dispatch=True to avoid live network in unit test)
    frozen = eval_service.approve_and_dispatch_eval_set(
        db_session, 1, es.id, user_id=1, dry_run_dispatch=True
    )
    assert frozen["status"] == "approved_frozen"
    assert len(frozen["eval_set_hash"]) == 64

    # Frozen eval set cannot be edited
    with pytest.raises(ValueError, match="已冻结"):
        eval_service.update_eval_item(db_session, 1, es.id, frozen["items"][0]["id"], title="illegal edit")

    eval_service.approve_and_dispatch_eval_set(db_session, 1, es.id, user_id=1)
    # 4. Record execution outcomes: all PASS except one P0 (hard gate) and one P1
    p0_item = next(it for it in frozen["items"] if it["priority"] == "P0")
    p1_item = next(it for it in frozen["items"] if it["priority"] == "P1")
    for it in frozen["items"]:
        outcome = "FAIL" if it["id"] in {p0_item["id"], p1_item["id"]} else "PASS"
        for client in it["target_clients"]:
            eval_service.record_item_outcome(db_session, 1, es.id, it["id"], outcome=outcome, user_id=1, summary={"note": "实测比分记录", "client":client, **proof((it["id"],client))})

    after_fail = eval_service.get_eval_set_detail(db_session, 1, es.id)
    assert after_fail["release_verdict"] == "NO_GO"

    # Iron Rule: P0 hard gate CANNOT be risk-waived
    with pytest.raises(ValueError, match="P0 红线"):
        eval_service.waive_eval_item(
            db_session, 1, es.id, p0_item["id"], user_id=1, waiver_type="risk_waive", business_reason="想强上", approver_name="PM"
        )

    with pytest.raises(ValueError,match="红线"):
        eval_service.record_item_outcome(db_session,1,es.id,p0_item["id"],outcome="PASS",user_id=1,
            summary={"note":"修复后通过","client":p0_item["target_clients"][0],**proof("retry")})
    draft=eval_service.create_retest_draft(db_session,1,es.id,user_id=1)
    es=db_session.get(EvalSet,draft["id"])
    eval_service.approve_and_dispatch_eval_set(db_session,1,es.id,user_id=1)
    p1_item=next(it for it in draft["items"] if it["priority"]=="P1")
    for it in draft["items"]:
        for client in it["target_clients"]:
            eval_service.record_item_outcome(db_session,1,es.id,it["id"],user_id=1,
                outcome="FAIL" if it["id"]==p1_item["id"] else "PASS",
                summary={"note":"修复后核对比分","client":client,**proof((it["id"],client))})

    # Iron Rule: P1 waiver requires approver_name
    with pytest.raises(ValueError, match="approver_name"):
        eval_service.waive_eval_item(
            db_session, 1, es.id, p1_item["id"], user_id=1, waiver_type="risk_waive", business_reason="边缘样式延迟修复"
        )

    # Valid P1 waiver -> WAIVED_FAIL (never PASS!) and verdict becomes CONDITIONAL_GO
    waived = eval_service.waive_eval_item(
        db_session,
        1,
        es.id,
        p1_item["id"],
        user_id=1,
        waiver_type="risk_waive",
        business_reason="非主链路样式微偏，下版本 v14.3.0 修复",
        approver_name="产品负责人-张三",
        ttl_days=14,
    )
    assert waived["release_verdict"] == "CONDITIONAL_GO"
    p1_after = next(it for it in waived["items"] if it["id"] == p1_item["id"])
    assert p1_after["execution_outcome"] == "WAIVED_FAIL"

    # Iron Rule: Expired waiver flips WAIVED_FAIL back to FAIL -> NO_GO!
    waiver_row = db_session.get(EvalWaiver, waived["waivers"][0]["id"])
    waiver_row.expires_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.flush()
    recheck = eval_service.recompute_release_readiness(db_session, es)
    assert recheck["release_verdict"] == "NO_GO"
    assert waiver_row.status == "expired"

    # 5. Cross-version KB evolution: apply update patch -> old source becomes 'superseded' and excluded from exclude_superseded search
    patch = next(p for p in after_fail["knowledge_patches"] if p["status"] == "pending")
    applied = eval_service.apply_knowledge_patch(db_session, 1, patch["id"], user_id=1, decision="apply")
    assert applied["patch"]["status"] == "applied"
    if patch["target_source_id"] == old_source_id:
        old_src = db_session.get(KnowledgeSource, old_source_id)
        assert old_src.status == "superseded"
        hits_filtered = search_service.hybrid_search(
            db_session, project_id=1, query="首页默认仅展示足球赛事", top_k=5, exclude_superseded=True
        )
        assert all(h.source_id != old_source_id for h in hits_filtered)


def test_auto_create_defect_on_waiver_and_sync_eval_set_runs(db_session):
    from app.models.defect import Defect
    from app.models.eval_set import EvalItem
    from app.models.qa_agent import QaAgentRun

    es = eval_generator.generate_eval_set(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        title="同步执行与豁免转缺陷测试",
        requirement_text="1. 首页广告不遮挡导航",
        target_version="14.2.1",
        scope_profile="lite",
        user_id=1,
        use_ai=False,
    )
    items = list(db_session.query(EvalItem).filter(EvalItem.eval_set_id == es.id).all())
    p1_item = next(it for it in items if it.priority == "P1" and it.execution_mode == "mobile_probe")

    # Simulate a completed failed QaAgentRun bound to p1_item
    run = QaAgentRun(
        id="run-eval-sync-001",
        project_id=1,
        pack_slug="demo-webapp",
        suite_id="react-agent",
        suite_name="广告遮挡核验",
        environment="test",
        mode="react_agent",
        risk_level="L0",
        approval_status="AUTO_APPROVED",
        status="COMPLETED",
        outcome="FAIL",
        total_cases=1,
        passed_cases=0,
        failed_cases=1,
        blocked_cases=0,
        created_by=1,
    )
    db_session.add(run)
    p1_item.latest_run_id = run.id
    p1_item.target_clients_json = '["desktop_chromium"]'
    p1_item.execution_summary_json = (
        '{"run_ids":["run-eval-sync-001"],"records":[{"client":"desktop_chromium","run_id":"run-eval-sync-001"}]}'
    )
    es.status = "running"
    db_session.flush()

    synced = eval_service.sync_eval_set_runs(db_session, 1, es.id)
    assert synced["sync_meta"]["synced_count"] == 1
    assert synced["sync_meta"]["new_defect_patches"] == 1
    assert any(p["card_type"] == "defect_pattern" for p in synced["knowledge_patches"])

    # Waive with auto_create_defect=True -> creates a real Defect row and links it
    waived = eval_service.waive_eval_item(
        db_session,
        1,
        es.id,
        p1_item.id,
        user_id=1,
        waiver_type="risk_waive",
        business_reason="非核心页面样式微遮挡，先上线下周修",
        approver_name="产品经理-李四",
        auto_create_defect=True,
    )
    linked_id = waived["waivers"][0]["linked_defect_id"]
    assert linked_id is not None
    defect_row = db_session.get(Defect, linked_id)
    assert defect_row is not None
    assert defect_row.status == "open"
    assert "WAIVE-" in defect_row.defect_id

